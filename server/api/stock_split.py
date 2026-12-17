"""Split stock with one create request and a check of both records at each step."""

from uuid import UUID, uuid4

from fastapi import HTTPException

from homebox_companion import HomeboxGateway
from homebox_companion.core.inventory_search import Search
from homebox_companion.homebox import ItemCreate
from homebox_companion.homebox.relationships import item_update_payload

from ..services import gallery, stock_store
from ..services.stock_store import fingerprint
from .drafts import storage_call
from .inventory_search import search


def content(item: dict) -> dict:
    # Each part has its own identity. Keep the photos and purchase record on the source.
    payload = item_update_payload(item)
    return {
        "name": payload["name"],
        "description": payload.get("description") or "",
        "manufacturer": payload.get("manufacturer") or "",
        "modelNumber": payload.get("modelNumber") or "",
        "tagIds": sorted(payload["tagIds"]),
        "fields": sorted(
            [
                {k: v for k, v in field.items() if k != "id" and v is not None}
                for field in payload["fields"]
                if field["name"] != gallery.FIELD
            ],
            key=lambda f: f["name"],
        ),
    }


def initialize(event: dict, current: dict):
    event["split"] = {
        "marker": "Split " + str(uuid4()),
        "source_hash": fingerprint(content(current)),
        "target_id": None,
        "quantity": event["request"]["amount"],
        "parent_id": event["request"]["parent_id"],
    }


def active(item: dict, entity: str | None, values: dict):
    if (
        item.get("id") != entity
        or item.get("archived")
        or item.get("serialNumber")
        or (item.get("parent") or {}).get("id") != values["parent_id"]
        or item.get("quantity") != values["quantity"]
    ):
        raise HTTPException(409, "The split changed. Check both records in Homebox.")


async def locate(gateway: HomeboxGateway, split: dict) -> str | None:
    matches = []

    def visit(row):
        if row["name"] == split["marker"]:
            matches.append(row["id"])

    found = await search(gateway, Search(), visit=visit)
    if not found["complete"] or len(matches) > 1:
        raise HTTPException(409, "Check the pending split in Homebox. No new item was requested.")
    return matches[0] if matches else None


async def execute(gateway: HomeboxGateway, scope: str, event: dict, current: dict, *, create: bool) -> dict:
    split = event["split"]
    source = event["entity_id"]
    remaining = event["after"]
    expected = content(current)
    if fingerprint(expected) != split["source_hash"]:
        raise HTTPException(409, "Check the source details before completing the split.")
    if not split["target_id"]:
        if create:
            item = ItemCreate(name=split["marker"], quantity=split["quantity"], parent_id=split["parent_id"])
            response = await gateway.create_item(item)
            split["target_id"] = str(UUID(response["id"]))
        else:
            split["target_id"] = await locate(gateway, split)
            if not split["target_id"]:
                active(current, source, event["before"])
                if fingerprint(current) != event["request"]["fingerprint"]:
                    raise HTTPException(409, "Verify the source and destination in Homebox.")
                event.update(status="reconciled", observed=event["before"])
                await storage_call(stock_store.commit, scope, event)
                return event
        await storage_call(stock_store.commit, scope, event)

    key = split["target_id"]
    new = await gateway.get_item(key)
    active(new, key, split)
    placeholder = new["name"] == split["marker"]
    if placeholder:
        if (
            new.get("fields")
            or new.get("attachments")
            or new.get("tags")
            or new.get("description")
            or new.get("syncChildEntityLocations")
        ):
            raise HTTPException(409, "The pending item has edits.")
    elif content(new) != expected:
        raise HTTPException(409, "The split item has edits.")
    before = event["before"]
    current = await gateway.get_item(source)
    if fingerprint(content(current)) != split["source_hash"] or current.get("syncChildEntityLocations"):
        raise HTTPException(409, "The source changed.")
    if current["quantity"] == before["quantity"]:
        active(current, source, before)
        if not placeholder or fingerprint(current) != event["request"]["fingerprint"]:
            raise HTTPException(409, "Check the original amount.")
        payload = item_update_payload(current)
        payload["quantity"] = remaining["quantity"]
        await gateway.update_item(source, payload)
        current = await gateway.get_item(source)
    active(current, source, remaining)
    if content(current) != expected:
        raise HTTPException(409, "Check the source details.")
    if placeholder:
        if await gateway.get_item(key) != new:
            raise HTTPException(409, "The destination changed.")
        await gateway.update_item(key, {**item_update_payload(new), **expected})
        new = await gateway.get_item(key)
    active(new, key, split)
    current = await gateway.get_item(source)
    active(current, source, remaining)
    if (
        content(new) != expected
        or content(current) != expected
        or new["quantity"] + current["quantity"] != before["quantity"]
    ):
        raise HTTPException(409, "Check both parts of the split.")
    event["status"] = "confirmed"
    await storage_call(stock_store.commit, scope, event)
    return event
