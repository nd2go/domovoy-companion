"""Confirm a draft once and keep each Homebox entity ID across retries."""

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from homebox_companion import HomeboxAuthError, HomeboxCompanionError, HomeboxGateway
from homebox_companion.core.counts import UNITS
from homebox_companion.homebox import ItemCreate
from homebox_companion.homebox.asset_id import normalize_asset_id
from homebox_companion.homebox.relationships import item_update_payload, location_override_for_parent
from homebox_companion.tools.vision.models import HomeboxItemField

from ..dependencies import get_verified_gateway
from ..schemas.items import ItemInput
from ..services import availability, draft_store, gallery, save_photos, save_store
from .drafts import Scope, storage_call
from .inventory_schema import check_submission
from .items import _check_child_locations

router = APIRouter(prefix="/drafts/{draft_id}/save")
Gateway = Annotated[HomeboxGateway, Depends(get_verified_gateway)]


class ConfirmedItem(ItemInput):
    reviewed: bool = Field(default=False, strict=True)
    asset_id: str | None = Field(default=None, max_length=64)


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    revision: int = Field(strict=True, ge=0)
    items: list[ConfirmedItem] = Field(min_length=1, max_length=50)
    photos: list[list[save_photos.Selection]] | None = Field(default=None, max_length=50)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    revision: int = Field(strict=True, ge=0)
    attempt: UUID
    action: Literal["link", "create_new", "defer"]
    entity_id: UUID | None = None
    fingerprint: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


async def _read(draft_id: UUID, scope: Scope) -> dict | None:
    try:
        return await storage_call(save_store.read, str(draft_id), scope.key)
    except KeyError as error:
        raise HTTPException(404, "Draft not found") from error


async def _commit(draft_id: UUID, scope: Scope, op: dict, initial: bool = False) -> None:
    op["complete"] = all(row["status"] == "saved" for row in op["rows"])
    # Do not release the writer while the SQLite thread can still change this row.
    task = asyncio.create_task(storage_call(save_store.write, str(draft_id), scope.key, op, initial))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise
    except (KeyError, FileExistsError) as error:
        raise HTTPException(409, "The draft changed") from error


def _status(op: dict) -> dict:
    return {key: op[key] for key in ("operation_id", "revision", "items", "photos", "complete", "rows") if key in op}


def _item_id(value: object) -> str:
    try:
        return str(UUID(str(value)))
    except ValueError as error:
        raise HTTPException(422, "Invalid Homebox ID") from error


def _parent(item: ConfirmedItem) -> str | None:
    return item.parent_id or item.location_id


async def _basic(gateway: HomeboxGateway, item: ConfirmedItem) -> ItemCreate:
    payload = ItemCreate(
        name=item.name,
        quantity=item.quantity,
        description=item.description or "",
        parent_id=_parent(item),
        tag_ids=item.tag_ids,
    )
    if item.parent_id and item.location_id and item.parent_id != item.location_id:
        parent = await gateway.get_item(item.parent_id)
        override = location_override_for_parent(parent, item.location_id)
        if override:
            payload.location_id = override
    return payload


def _matches(item: ConfirmedItem, current: dict) -> bool:
    tags = {tag["id"] for tag in current.get("tags") or []}
    return (
        current.get("name") == item.name
        and current.get("quantity") == item.quantity
        and (current.get("description") or "") == (item.description or "")
        and (current.get("parent") or {}).get("id") == _parent(item)
        and set(item.tag_ids or []) <= tags
        and not (current.get("entityType") or {}).get("isLocation")
    )


def _changes(current: dict, item: ConfirmedItem) -> dict | None:
    fields = {
        "assetId": item.asset_id or None,
        "manufacturer": item.manufacturer,
        "modelNumber": item.model_number,
        "serialNumber": item.serial_number,
        "purchasePrice": item.purchase_price,
        "purchaseFrom": item.purchase_from,
        "notes": item.notes,
        "insured": True if item.insured else None,
    }
    changes = {key: value for key, value in fields.items() if value is not None and current.get(key) != value}
    payload = item_update_payload(current)
    if item.translation_conflicts(payload["fields"]):
        raise HTTPException(409, "Check the existing translation before retrying")
    by_name = {field["name"]: field for field in payload["fields"]}
    changed = False
    for name, value in (item.custom_fields or {}).items():
        existing = by_name.get(name)
        if existing and existing.get("type") != "text":
            raise HTTPException(409, "The existing field has a different type")
        if existing and existing.get("textValue") == value:
            continue
        changed = True
        if existing:
            existing["textValue"] = value
        else:
            payload["fields"].append(HomeboxItemField(name=name, textValue=value).model_dump(by_alias=True))
    if not changes and not changed:
        return None
    _check_child_locations(current)
    return {**payload, **changes}


async def _run_row(draft_id: UUID, scope: Scope, gateway: Gateway, op: dict, index: int, item: ConfirmedItem) -> None:
    row = op["rows"][index]
    if item.reviewed:
        item.custom_fields = {**(item.custom_fields or {}), "reviewed_at": op["reviewed_at"]}
    if row["status"] == "pending":
        payload = await _basic(gateway, item)
        # A crash at any point after this commit requires a decision before another POST.
        row.update(status="uncertain", attempt=str(uuid4()))
        await _commit(draft_id, scope, op)
        created = await gateway.create_item(payload)
        try:
            entity_id = str(UUID(str(created["id"])))
        except TypeError, KeyError, ValueError:
            return
        row.update(status="incomplete", entity_id=entity_id)
        await _commit(draft_id, scope, op)
    if row["status"] != "incomplete":
        return
    entity_id = row["entity_id"]
    current = await gateway.get_item(entity_id)
    if current.get("id") != entity_id or not _matches(item, current):
        return
    payload = _changes(current, item)
    if payload is not None:
        await gateway.update_item(entity_id, payload)
        stored = await gateway.get_item(entity_id)
        if stored.get("id") != entity_id or not _matches(item, stored) or _changes(stored, item) is not None:
            return
    if row.get("photos"):

        async def checkpoint() -> None:
            await _commit(draft_id, scope, op)

        if not await save_photos.finish(gateway, row, str(draft_id), scope.key, checkpoint):
            return
    row["status"] = "saved"
    await _commit(draft_id, scope, op)


async def _run(
    draft_id: UUID, scope: Scope, gateway: Gateway, op: dict, items: list[ConfirmedItem], indexes: list[int]
) -> dict:
    for index in indexes:
        try:
            await _run_row(draft_id, scope, gateway, op, index, items[index])
        except HomeboxAuthError:
            raise
        except HomeboxCompanionError:
            # The journal already records the last step. Other rows can still finish.
            continue
    return _status(op)


@router.get("")
async def status(draft_id: UUID, scope: Scope) -> dict:
    op = await _read(draft_id, scope)
    if not op:
        raise HTTPException(404, "No confirmed operation")
    return _status(op)


async def bound_confirmation(draft_id: UUID, body: Confirmation, scope: Scope) -> Confirmation:
    try:
        draft = await storage_call(draft_store.read, str(draft_id), scope.key)
    except KeyError as error:
        raise HTTPException(404, "Draft not found") from error
    if packing := draft.get("packing"):
        for item in body.items:
            if any(value and value != packing["box_id"] for value in (item.parent_id, item.location_id)):
                raise HTTPException(409, "The item must use the box assigned to this draft")
            item.parent_id = packing["box_id"]
    return body


@router.post("")
async def confirm(
    request: Request,
    draft_id: UUID,
    body: Annotated[Confirmation, Depends(bound_confirmation)],
    scope: Scope,
    gateway: Gateway,
    response: Response,
) -> dict:
    for item in body.items:
        fields = item.custom_fields or {}
        if item.reviewed:
            if not fields.get("source_note", "").strip() or fields.get("quantity_unit") not in UNITS:
                raise HTTPException(422, "Specify the source and count unit before review.")
            if fields["quantity_unit"] == "piece":
                fields["quantity_unit"] = "pcs"
        try:
            item.asset_id = normalize_asset_id(item.asset_id) or None
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
    frozen = body.model_dump(mode="json")
    # Keep confirmations from the first journal version comparable.
    for saved in frozen["items"]:
        if not saved["reviewed"]:
            del saved["reviewed"]
        if saved["asset_id"] is None:
            del saved["asset_id"]
    for group in frozen.get("photos") or []:
        for photo in group:
            if photo["role"] is None:
                del photo["role"]
            if not photo["cover"]:
                del photo["cover"]
    if body.photos is None:
        frozen.pop("photos")
    elif len(body.photos) != len(body.items):
        raise HTTPException(422, "Each item needs a photo list")
    if len(json.dumps(frozen, ensure_ascii=False).encode()) > 2 * 1024 * 1024:
        raise HTTPException(413, "Confirmation exceeds 2 MiB")
    for item in body.items:
        if {gallery.FIELD, availability.FIELD}.intersection(item.custom_fields or {}):
            raise HTTPException(422, "This inventory field is reserved")
        if len(item.description or "") > 1000:
            raise HTTPException(422, "Description exceeds 1000 characters")
        if len(item.tag_ids or []) > 256 or len(item.custom_fields or {}) > 512:
            raise HTTPException(422, "Too many tags or custom fields")
        for value in (item.location_id, item.parent_id, *(item.tag_ids or [])):
            if value is not None and _item_id(value) != value:
                raise HTTPException(422, "Use canonical Homebox IDs")
    with save_store.writer(str(draft_id)) as writer:
        op = await _read(draft_id, scope)
        if op:
            if op.get("photos") != frozen.get("photos") or any(op.get(key) != value for key, value in frozen.items()):
                raise HTTPException(409, "A different confirmation exists")
            if not writer or op["complete"]:
                return _status(op)
        elif not writer:
            # The first writer is still checking the schema. No operation exists yet.
            response.status_code = 202
            response.headers["Retry-After"] = "1"
            return {"status": "confirming", "complete": False}
        await check_submission(gateway, body.items)
        if not op:
            rows = [{"status": "pending", "entity_id": None} for _ in body.items]
            if body.photos is not None:
                await save_photos.prepare(str(draft_id), scope.key, rows, body.photos, request.app.state.settings)
            op = dict(frozen, rows=rows)
            if any(item.reviewed for item in body.items):
                op["reviewed_at"] = datetime.now(UTC).isoformat()
            await _commit(draft_id, scope, op, initial=True)
        indexes = [i for i, row in enumerate(op["rows"]) if row["status"] in {"pending", "incomplete"}]
        return await _run(draft_id, scope, gateway, op, body.items, indexes)


def _uncertain(op: dict | None, index: int) -> dict:
    if not op or not 0 <= index < len(op["rows"]):
        raise HTTPException(404, "Save row not found")
    if op["rows"][index]["status"] != "uncertain":
        raise HTTPException(409, "This row does not need a decision")
    return op


def _fingerprint(entity: dict) -> str:
    return hashlib.sha256(json.dumps(entity, sort_keys=True).encode()).hexdigest()


@router.get("/{index}/candidates")
async def candidates(draft_id: UUID, index: int, scope: Scope, gateway: Gateway) -> list[dict]:
    op = _uncertain(await _read(draft_id, scope), index)
    item = ConfirmedItem.model_validate(op["items"][index])
    results = await gateway.list_items(query=item.name, page_size=10)
    matches = []
    for summary in results.get("items", [])[:10]:
        entity = await gateway.get_item(_item_id(summary["id"]))
        if _matches(item, entity) and not any(row["entity_id"] == entity.get("id") for row in op["rows"]):
            matches.append(
                {
                    "id": entity["id"],
                    "name": entity["name"],
                    "parent_id": _parent(item),
                    "quantity": entity["quantity"],
                    "created_at": entity.get("createdAt"),
                    "fingerprint": _fingerprint(entity),
                }
            )
    return matches


@router.post("/{index}/resolve")
async def resolve(draft_id: UUID, index: int, body: Decision, scope: Scope, gateway: Gateway) -> dict:
    _uncertain(await _read(draft_id, scope), index)
    with save_store.writer(str(draft_id)) as writer:
        if not writer:
            raise HTTPException(409, "Confirmation in progress")
        op = _uncertain(await _read(draft_id, scope), index)
        row = op["rows"][index]
        if (op["operation_id"], op["revision"], row["attempt"]) != (
            str(body.operation_id),
            body.revision,
            str(body.attempt),
        ):
            raise HTTPException(409, "The decision is stale")
        if body.action == "defer":
            return _status(op)
        items = [ConfirmedItem.model_validate(raw) for raw in op["items"]]
        await check_submission(gateway, [items[index]])
        if body.action == "link":
            if body.entity_id is None or not body.fingerprint:
                raise HTTPException(422, "Select a verified candidate")
            entity_id = str(body.entity_id)
            entity = await gateway.get_item(entity_id)
            if (
                entity.get("id") != entity_id
                or _fingerprint(entity) != body.fingerprint
                or not _matches(items[index], entity)
                or any(entry["entity_id"] == entity_id for entry in op["rows"])
            ):
                raise HTTPException(409, "Select a current matching item")
            row.update(status="incomplete", entity_id=entity_id)
            await _commit(draft_id, scope, op)
        else:
            if body.entity_id is not None or body.fingerprint is not None:
                raise HTTPException(422, "Do not select a candidate for a new item")
            row["status"] = "pending"
        return await _run(draft_id, scope, gateway, op, items, [index])


@router.post("/{index}/photos/{photo_id}/resolve")
async def resolve_photo(
    draft_id: UUID, index: int, photo_id: UUID, body: save_photos.Decision, scope: Scope, gateway: Gateway
) -> dict:
    await _read(draft_id, scope)
    with save_store.writer(str(draft_id)) as writer:
        if not writer:
            raise HTTPException(409, "Confirmation in progress")
        op = await _read(draft_id, scope)
        if not op or not 0 <= index < len(op["rows"]):
            raise HTTPException(404, "Save row not found")
        if (op["operation_id"], op["revision"]) != (str(body.operation_id), body.revision):
            raise HTTPException(409, "The decision is stale")
        await save_photos.resolve(gateway, op["rows"][index], str(photo_id), body)
        await _commit(draft_id, scope, op)
        return _status(op)
