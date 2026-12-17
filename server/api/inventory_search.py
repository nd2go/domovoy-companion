"""Read active items from the verified Homebox collection."""

import asyncio
import json
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from homebox_companion import HomeboxGateway
from homebox_companion.core.counts import UNITS, count_fields, page_counts
from homebox_companion.core.inventory_schema import ID

from ..dependencies import get_verified_gateway
from .drafts import Scope
from .inventory_schema import homebox

router = APIRouter(prefix="/inventory")
MAX_ITEMS = 10_000
NATIVE = {"manufacturer": "manufacturer", "model_number": "modelNumber", "serial_number": "serialNumber"}


class Search(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: str = Field(default="", max_length=200)
    location_id: UUID | None = None
    tag: list[UUID] = Field(default_factory=list, max_length=16)
    field: list[str] = Field(default_factory=list, max_length=16)
    unknown: list[str] = Field(default_factory=list, max_length=16)
    reviewed: bool | None = None
    pageSize: int = Field(default=100, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=MAX_ITEMS)
    limit: int = Field(default=20, ge=1, le=50)

    def criteria(self) -> dict[str, str]:
        result = {}
        for expression in self.field:
            name, _, value = expression.partition("=")
            if not ID.fullmatch(name) or not value.strip() or len(value) > 500 or name in result:
                raise HTTPException(422, "Specify one key=value per field.")
            result[name] = value.strip()
        if any(not ID.fullmatch(name) or name in result for name in self.unknown):
            raise HTTPException(422, "Check the unknown property names.")
        return result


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
        if field.get("type") == "text" and isinstance(field.get("textValue"), str):
            values[name] = field["textValue"]
    for key, native in NATIVE.items():
        if item.get(native):
            values[key] = item[native]
    return values


def has_review(values: dict) -> bool:
    try:
        return datetime.fromisoformat(values.get("reviewed_at", "")).tzinfo is not None
    except ValueError:
        return False


async def match(gateway, row, query: Search, exact: dict, tags: set[str]):
    key = identifier(row["id"])
    item = await homebox(gateway, f"/entities/{key}")
    if item["id"] != key or item["archived"] is not False or item["quantity"] != row["quantity"]:
        raise Incomplete
    if row.get("updatedAt") and item.get("updatedAt") != row["updatedAt"]:
        raise Incomplete
    if not tags.issubset({identifier(tag["id"]) for tag in item["tags"] or []}):
        return None
    fields = text_fields(item)
    reviewed = has_review(fields)
    if query.reviewed is not None and reviewed != query.reviewed:
        return None
    if any(fields.get(k, "").strip() != v for k, v in exact.items()):
        return None
    if any(fields.get(k, "").strip() for k in query.unknown):
        return None
    text = query.q.strip().casefold()
    if text and not any(
        text in part.casefold() for part in (item["name"], item.get("description") or "", *fields.values())
    ):
        return None

    raw = await homebox(gateway, f"/entities/{key}/path")
    path = [{"id": identifier(part["id"]), "name": part["name"]} for part in raw]
    ids = [part["id"] for part in path]
    if not ids or ids[-1] != key or len(ids) != len(set(ids)):
        raise Incomplete
    if query.location_id and str(query.location_id) not in ids[:-1]:
        return None
    counts = count_fields(item)
    unit = counts.get("quantity_unit")
    qty = item["quantity"]
    known = type(qty) is int and 0 <= qty < 2**63 and unit in UNITS
    record = {
        "id": key,
        "name": item["name"],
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
    return record, {"quantity": qty, "fields": [{"name": k, "textValue": v} for k, v in counts.items()]}


async def search(gateway: HomeboxGateway, query: Search) -> dict:
    exact = query.criteria()
    tags = {str(tag) for tag in query.tag}
    seen: set[str] = set()
    records = []
    verified = []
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
                        *(match(gateway, row, query, exact, tags) for row in rows[start : start + 4]),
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
                        record, counts = result
                        index = unreviewed + len(verified)
                        if query.offset <= index < query.offset + query.limit:
                            records.append(record)
                        if record["reviewed"]:
                            verified.append(counts)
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
        "known_contents": totals["known_contents"] if complete else None,
        "unreviewed_records": unreviewed if complete else None,
        "unknown_count_records": totals["rows_without_unit"] if complete else None,
        "has_more": query.offset + len(records) < matched if complete else None,
    }


@router.get("/search")
async def search_items(
    request: Request,
    scope: Scope,
    gateway: Annotated[HomeboxGateway, Depends(get_verified_gateway)],
    query: Annotated[Search, Query()],
):
    active = getattr(request.app.state, "inventory_search_active", 0)
    if active >= 2:
        raise HTTPException(429, "Too many inventory searches.")
    request.app.state.inventory_search_active = active + 1
    try:
        return {"collection_id": scope.collection, **await search(gateway, query)}
    finally:
        request.app.state.inventory_search_active -= 1
