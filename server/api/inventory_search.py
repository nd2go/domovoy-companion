"""Read active items from the verified Homebox collection."""

import asyncio
import json
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from PIL import Image

from homebox_companion import HomeboxGateway
from homebox_companion.core import inventory_words
from homebox_companion.core.counts import UNITS, count_fields, page_counts
from homebox_companion.core.inventory_compatibility import MatchQuery, MatchResult, compare_accessory
from homebox_companion.core.inventory_filters import compile_filters
from homebox_companion.core.inventory_search import MAX_ITEMS, Search, SearchResult

from ..dependencies import get_verified_gateway
from ..services import availability, gallery, item_matches, progress_store, save_store, stock_store
from ..services.image_processing import gallery_preview, run_image_processing
from .drafts import Scope, storage_call
from .inventory_schema import homebox, read_state
from .inventory_schema import scope as schema_scope

router = APIRouter(prefix="/inventory")
NATIVE = {"manufacturer": "manufacturer", "model_number": "modelNumber", "serial_number": "serialNumber"}


class Incomplete(Exception):
    """Stop when a page or a record cannot support an exact answer."""


def identifier(value) -> str:
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise Incomplete
    return value


def text_fields(item: dict) -> dict[str, str]:
    values = {}
    seen = set()
    for field in item["fields"] or []:
        name = field["name"]
        if not isinstance(name, str) or name in seen:
            raise Incomplete
        seen.add(name)
        if name == gallery.FIELD:
            continue
        if field.get("type") == "text" and isinstance(field.get("textValue"), str):
            values[name] = field["textValue"]
    for key, native in NATIVE.items():
        if item.get(native):
            values[key] = item[native]
    return values


def in_category(schema, key, root):
    seen = set()
    while key and key not in seen:
        if key == root:
            return True
        seen.add(key)
        key = schema["categories"].get(key, {}).get("parent")
    return False


def has_review(values: dict) -> bool:
    try:
        return datetime.fromisoformat(values.get("reviewed_at", "")).tzinfo is not None
    except ValueError:
        return False


async def match(gateway, row, query: Search, exact: dict, tags: set[str], schema, conditions, wanted):
    key = identifier(row["id"])
    if query.item_id and str(query.item_id) != key:
        return None
    item = await homebox(gateway, f"/entities/{key}")
    if item["id"] != key or item["archived"] is not False or item["quantity"] != row["quantity"]:
        raise Incomplete
    if row.get("updatedAt") and item.get("updatedAt") != row["updatedAt"]:
        raise Incomplete
    if not tags.issubset({identifier(tag["id"]) for tag in item["tags"] or []}):
        return None
    fields = text_fields(item)
    if query.category and not in_category(schema, fields.get("inventory_category"), query.category):
        return None
    reviewed = has_review(fields)
    if query.reviewed is not None and reviewed != query.reviewed:
        return None
    if any(fields.get(k, "").strip() != v for k, v in exact.items()):
        return None
    if any(fields.get(k, "").strip() for k in query.unknown):
        return None
    if not all(condition.accepts(schema, fields) for condition in conditions):
        return None
    raw = await homebox(gateway, f"/entities/{key}/path")
    path = [{"id": identifier(part["id"]), "name": part["name"]} for part in raw]
    ids = [part["id"] for part in path]
    if not ids or ids[-1] != key or len(ids) != len(set(ids)):
        raise Incomplete
    if query.location_id and str(query.location_id) not in ids[:-1]:
        return None
    if not inventory_words.matches(wanted, item, fields, path, schema):
        return None
    counts = count_fields(item)
    unit = counts.get("quantity_unit")
    qty = item["quantity"]
    known = type(qty) is int and 0 <= qty < 2**63 and unit in UNITS
    photos = [a for a in item.get("attachments") or [] if a.get("type") == "photo"]
    photo_ids = [identifier(photo["id"]) for photo in photos]
    covers = [photo["id"] for photo in photos if photo.get("primary")]
    if len(covers) > 1 or len(photo_ids) != len(set(photo_ids)):
        raise Incomplete
    if any(field.get("name") == gallery.FIELD for field in item.get("fields") or []):
        photo_ids = [v["id"] for v in gallery.layout(item)]
    record = {
        "photo_ids": photo_ids,
        "primary_photo_id": covers[0] if covers else None,
        "id": key,
        "name": item["name"],
        "description": item.get("description"),
        "quantity": qty,
        "unit": unit if known else None,
        "fields": fields,
        "path": path,
        "link": f"/item/{key}",
        "reviewed": reviewed,
        "source_note": fields.get("source_note"),
        "reviewed_at": fields.get("reviewed_at"),
    }
    if len(json.dumps(record, ensure_ascii=False).encode()) > 32768:
        raise Incomplete
    return record, item, {"quantity": qty, "fields": [{"name": k, "textValue": v} for k, v in counts.items()]}


async def search(gateway: HomeboxGateway, query: Search, visit=None, visit_detail=None) -> dict:
    try:
        exact = query.criteria()
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    schema = {}
    if query.filters is not None or query.category or query.q.strip():
        registry = await asyncio.to_thread(read_state, await schema_scope(gateway))
        schema = registry["schema"]
        if query.category and query.category not in schema["categories"]:
            raise HTTPException(422, "Unknown category.")
    try:
        wanted, conditions = inventory_words.prepare(query.q, schema)
        if query.filters is not None:
            conditions.extend(compile_filters(schema, query.filters, set(exact) | set(query.unknown)))
    except ValueError:
        raise HTTPException(422, "Check the terms, field names, values, units and bounds.") from None
    tags = {str(tag) for tag in query.tag}
    seen: set[str] = set()
    records = []
    verified = []
    available = []
    unknown_status = 0
    unreviewed = 0
    expected = None
    complete = False
    try:
        async with asyncio.timeout(45):
            page = 1
            while len(seen) < MAX_ITEMS:
                data = await homebox(gateway, f"/entities?page={page}&pageSize={query.pageSize}")
                if expected is None:
                    expected = data["total"]
                rows = data["items"]
                if (
                    type(expected) is not int
                    or expected < 0
                    or data["total"] != expected
                    or data["page"] != page
                    or data["pageSize"] != query.pageSize
                    or not isinstance(rows, list)
                    or len(rows) != min(query.pageSize, expected - len(seen))
                ):
                    raise Incomplete
                for row in rows:
                    key = identifier(row["id"])
                    if key in seen or len(seen) >= MAX_ITEMS:
                        raise Incomplete
                    seen.add(key)
                for start in range(0, len(rows), 4):
                    results = await asyncio.gather(
                        *(
                            match(gateway, row, query, exact, tags, schema, conditions, wanted)
                            for row in rows[start : start + 4]
                        ),
                        return_exceptions=True,
                    )
                    for error in results:
                        if isinstance(error, HTTPException) and error.status_code in {401, 403}:
                            raise error
                    for result in results:
                        if isinstance(result, BaseException):
                            raise result
                        if result is None:
                            continue
                        record, item, counts = result
                        if visit_detail:
                            visit_detail(record, item)
                        if visit:
                            visit(record)
                        index = unreviewed + len(verified)
                        if query.offset <= index < query.offset + query.limit:
                            records.append(record)
                        if record["reviewed"]:
                            verified.append(counts)
                            status = availability.read(item.get("fields"))
                            if status in {"available", "stored"}:
                                available.append(counts)
                            elif status is None:
                                unknown_status += 1
                        else:
                            unreviewed += 1
                if len(seen) == expected:
                    complete = True
                    break
                page += 1
    except HTTPException as error:
        if error.status_code in {401, 403}:
            raise
    except Incomplete, TimeoutError, ValueError, TypeError, KeyError, AttributeError:
        pass
    totals = page_counts(verified)
    matched = unreviewed + len(verified)
    return {
        "items": records,
        "complete": complete,
        "observed_records": matched,
        "matched_records": matched if complete else None,
        "total_quantity": totals["by_unit"].get("pcs", 0) if complete else None,
        "by_unit": totals["by_unit"] if complete else None,
        "available_by_unit": page_counts(available)["by_unit"] if complete else None,
        "unknown_availability_records": unknown_status if complete else None,
        "known_contents": totals["known_contents"] if complete else None,
        "unreviewed_records": unreviewed if complete else None,
        "unknown_count_records": totals["rows_without_unit"] if complete else None,
        "has_more": query.offset + len(records) < matched if complete else None,
    }


async def capacity(request: Request):
    active = getattr(request.app.state, "inventory_search_active", 0)
    if active >= 2:
        raise HTTPException(429, "Too many inventory searches.")
    request.app.state.inventory_search_active = active + 1
    try:
        yield
    finally:
        request.app.state.inventory_search_active -= 1


@router.get("/search", response_model=SearchResult, dependencies=[Depends(capacity)])
@router.get("/search_items", response_model=SearchResult, dependencies=[Depends(capacity)])
async def search_items(
    scope: Scope,
    gateway: Annotated[HomeboxGateway, Depends(get_verified_gateway)],
    query: Annotated[Search, Query()],
):
    result = await search(gateway, query)
    if await storage_call(stock_store.pending_split, scope.key):
        result.update(
            complete=False,
            matched_records=None,
            has_more=None,
            total_quantity=None,
            by_unit=None,
            known_contents=None,
            available_by_unit=None,
            unknown_availability_records=None,
            unreviewed_records=None,
            unknown_count_records=None,
        )
    events = await storage_call(progress_store.snapshots, scope.key)
    for record in result["items"]:
        for node in record["path"][:-1]:
            node["progress"] = progress_store.state(events.get(node["id"]))
    coverage = progress_store.state(events.get(str(query.location_id))) if query.location_id else "unknown"
    return {"collection_id": scope.collection, "coverage": coverage, "absence_confirmed": False, **result}


Gateway = Annotated[HomeboxGateway, Depends(get_verified_gateway)]


@router.post("/possible_matches", dependencies=[Depends(capacity)])
async def possible_matches(body: item_matches.Probe, scope: Scope, gateway: Gateway):
    visit, candidates = item_matches.compare(body)
    result = await search(gateway, Search(), visit_detail=visit)
    if not result["complete"]:
        raise HTTPException(503, "The comparison is incomplete. Check the collection again.")
    return {"items": candidates[:10], "more": len(candidates) > 10}


@router.get("/gallery/{item_id}")
async def get_gallery(item_id: UUID, scope: Scope, gateway: Gateway):
    item = await gallery.read_item(gateway, str(item_id))
    return {"photos": gallery.layout(item), "primary": gallery.primary(gallery.photos(item))}


_preview_limit = asyncio.Semaphore(2)


@router.get("/gallery/{item_id}/{attachment_id}/preview")
async def preview_photo(item_id: UUID, attachment_id: UUID, scope: Scope, gateway: Gateway, request: Request):
    async with _preview_limit:
        item = await gallery.read_item(gateway, str(item_id))
        if str(attachment_id) not in gallery.photos(item):
            raise HTTPException(404, "Photo not found on this item")
        data = await gateway.read_photo(
            str(item_id), str(attachment_id), request.app.state.settings.max_upload_size_bytes
        )
        try:
            content = await run_image_processing(gallery_preview, data)
        except (ValueError, OSError, EOFError, SyntaxError, Image.DecompressionBombError) as error:
            raise HTTPException(415, "Cannot preview this photo") from error
        return Response(content, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


@router.put("/gallery/{item_id}/cover")
async def choose_cover(item_id: UUID, body: gallery.Cover, scope: Scope, gateway: Gateway):
    with save_store.writer(str(item_id)) as writer:
        if not writer:
            raise HTTPException(409, "Wait for the current change")
        return {"primary": await gallery.change(gateway, str(item_id), body)}


Criteria = Annotated[Search, Query()]


@router.get("/get_item", response_model=SearchResult, dependencies=[Depends(capacity)])
async def get_item(scope: Scope, gateway: Gateway, query: Criteria):
    if not query.item_id or query.offset:
        raise HTTPException(422, "Specify one item ID without an offset.")
    return await search_items(scope, gateway, query)


@router.get("/list_container", response_model=SearchResult, dependencies=[Depends(capacity)])
async def list_container(scope: Scope, gateway: Gateway, query: Criteria):
    if not query.location_id:
        raise HTTPException(422, "Specify the container ID.")
    return await search_items(scope, gateway, query)


@router.get("/count_items", response_model=SearchResult, dependencies=[Depends(capacity)])
async def count_items(scope: Scope, gateway: Gateway, query: Criteria):
    result = await search_items(scope, gateway, query)
    return {**result, "items": [], "has_more": False if result["complete"] else None}


@router.get("/find_compatible", response_model=MatchResult, dependencies=[Depends(capacity)])
async def find_compatible(scope: Scope, gateway: Gateway, query: Annotated[MatchQuery, Query()]):
    if query.item_id == query.candidate_id:
        raise HTTPException(422, "Choose two different items.")
    schema = (await asyncio.to_thread(read_state, await schema_scope(gateway)))["schema"]
    reference = None
    page = []
    total = 0

    def collect(record):
        nonlocal reference, total
        key = record["id"]
        if key == str(query.item_id):
            reference = record
            return
        if query.candidate_id and str(query.candidate_id) != key:
            return
        fields = record["fields"]
        if query.kind == "drill":
            if not in_category(schema, fields.get("inventory_category"), "drill"):
                return
            if any(fields.get(k) for k in ("chuck_type", "chuck_min_mm", "chuck_max_mm")):
                return
        elif not query.candidate_id and fields.get("accessory_role") != query.kind:
            return
        if query.offset <= total < query.offset + query.limit:
            page.append(record)
        total += 1

    results = await search(gateway, Search(), visit=collect)
    base = dict(collection_id=scope.collection, kind=query.kind, absence_confirmed=False)
    if not results["complete"]:
        return dict(**base, complete=False, reference=None, comparisons=[], matched_records=None, has_more=None)
    if not reference or (
        query.kind == "drill" and not in_category(schema, reference["fields"].get("inventory_category"), "drill")
    ):
        raise HTTPException(404, "Select an active reference item in this collection.")
    if query.candidate_id and not total:
        raise HTTPException(404, "Select an active accessory in this collection.")
    return dict(
        **base,
        reference=reference,
        complete=True,
        matched_records=total,
        has_more=query.offset + len(page) < total,
        comparisons=[compare_accessory(schema, query.kind, reference, other) for other in page],
    )
