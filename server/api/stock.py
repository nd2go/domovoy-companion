"""Confirm one inventory change and reconcile ambiguous Homebox responses."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from homebox_companion import HomeboxCompanionError, HomeboxGateway
from homebox_companion.homebox.relationships import item_update_payload

from ..dependencies import get_verified_gateway
from ..services import save_store, stock_store
from .drafts import Scope, storage_call
from .items import _check_child_locations

router = APIRouter(prefix="/inventory/stock")
Gateway = Annotated[HomeboxGateway, Depends(get_verified_gateway)]
Limit = Annotated[int, Field(strict=True, ge=0, le=2**53 - 1)]
Signature = Annotated[str, Field(pattern="^[a-f0-9]{64}$")]


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    revision: Limit
    fingerprint: Signature


class Change(Check):
    action: Literal["consume", "recount", "move"]
    amount: Limit | None = None
    parent_id: UUID | None = None
    comment: str = Field(default="", max_length=512)


def snapshot(item: dict) -> dict:
    return {"quantity": item["quantity"], "parent_id": (item.get("parent") or {}).get("id")}


def fingerprint(item: dict) -> str:
    encoded = json.dumps(item, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


async def read_item(gateway: HomeboxGateway, entity: str) -> dict:
    item = await gateway.get_item(entity)
    if item.get("id") != entity or item.get("archived") or (item.get("entityType") or {}).get("isLocation"):
        raise HTTPException(404, "Active stock item not found.")
    quantity = item.get("quantity")
    if type(quantity) is not int or not 0 <= quantity <= 2**53 - 1:
        raise HTTPException(409, "Check the item quantity in Homebox.")
    return item


async def prepare(gateway: HomeboxGateway, current: dict, body: Change) -> tuple[dict, dict]:
    _check_child_locations(current)
    target = snapshot(current)
    if body.action == "move":
        if not body.parent_id or body.amount is not None:
            raise HTTPException(422, "Choose one destination.")
        parent = str(body.parent_id)
        destination = await gateway.get_item(parent)
        path = await gateway.get_item_path(parent)
        if (
            destination.get("id") != parent
            or destination.get("archived")
            or not path
            or path[-1]["id"] != parent
            or any(p["id"] == current["id"] for p in path)
        ):
            raise HTTPException(409, "Choose an active destination outside this item.")
        target["parent_id"] = parent
        payload = item_update_payload(current, parent_id=parent)
    else:
        if body.amount is None or body.parent_id is not None:
            raise HTTPException(422, "Enter one quantity.")
        target["quantity"] = body.amount if body.action == "recount" else current["quantity"] - body.amount
        if target["quantity"] < 0:
            raise HTTPException(422, "The quantity cannot be negative.")
        payload = item_update_payload(current)
        payload["quantity"] = target["quantity"]
    if target == snapshot(current):
        raise HTTPException(422, "No change requested.")
    return payload, target


@router.get("/{item_id}")
async def stock(item_id: UUID, scope: Scope, gateway: Gateway):
    entity = str(item_id)
    history = await storage_call(stock_store.events, scope.key, entity)
    current = await read_item(gateway, entity)
    return {
        **snapshot(current),
        "name": current["name"],
        "parent": (current.get("parent") or {}).get("name"),
        "fingerprint": fingerprint(current),
        "revision": history[0]["revision"] if history else 0,
        "history": history,
    }


@router.post("/{item_id}")
async def confirm(item_id: UUID, body: Change, scope: Scope, gateway: Gateway):
    entity = str(item_id)
    request = body.model_dump(mode="json")
    with save_store.writer(entity) as writer:
        if not writer:
            raise HTTPException(409, "A change is in progress.")
        previous = await storage_call(stock_store.find, scope.key, str(body.operation_id))
        if previous:
            if previous["entity_id"] != entity or previous["request"] != request:
                raise HTTPException(409, "This operation ID belongs to another change.")
            return previous
        current = await read_item(gateway, entity)
        if fingerprint(current) != body.fingerprint:
            raise HTTPException(409, "The item changed. Check the current values.")
        payload, target = await prepare(gateway, current, body)
        event = dict(
            entity_id=entity,
            request=request,
            revision=body.revision + 1,
            before=snapshot(current),
            after=target,
            status="uncertain",
            created_at=datetime.now(UTC).isoformat(),
        )
        await storage_call(stock_store.reserve, scope.key, event)
        # Recheck after the journal write. A timeout can leave the receipt uncertain.
        try:
            if fingerprint(await read_item(gateway, entity)) == body.fingerprint:
                await gateway.update_item(entity, payload)
                stored = await read_item(gateway, entity)
                if snapshot(stored) == target:
                    event["status"] = "confirmed"
                    await storage_call(stock_store.commit, scope.key, event)
        except HomeboxCompanionError, TimeoutError:
            return event
        return event


@router.post("/{item_id}/reconcile")
async def reconcile(item_id: UUID, body: Check, scope: Scope, gateway: Gateway):
    entity = str(item_id)
    with save_store.writer(entity) as writer:
        if not writer:
            raise HTTPException(409, "Wait for the current change.")
        event = await storage_call(stock_store.find, scope.key, str(body.operation_id))
        if not event or event["entity_id"] != entity or event["revision"] != body.revision:
            raise HTTPException(409, "Check the pending operation.")
        if event["status"] != "uncertain":
            return event
        current = await read_item(gateway, entity)
        if fingerprint(current) != body.fingerprint:
            raise HTTPException(409, "Read the current values before reconciliation.")
        event.update(status="reconciled", observed=snapshot(current), checked_at=datetime.now(UTC).isoformat())
        await storage_call(stock_store.commit, scope.key, event)
        return event
