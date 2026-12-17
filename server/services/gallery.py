"""Keep the display order and roles in Homebox. Check the actual primary flag on each read."""

import json
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict

from homebox_companion import HomeboxGateway
from homebox_companion.homebox.relationships import item_update_payload
from homebox_companion.tools.vision.models import HomeboxItemField

FIELD = "domovoy_gallery_v1"
Role = Literal["overview", "label", "nameplate", "serial", "detail", "other"]


class Cover(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attachment_id: UUID
    previous: UUID | None


class View(BaseModel):
    id: UUID
    role: Role


def photos(item: dict) -> dict[str, dict]:
    found = {}
    for entry in item.get("attachments") or []:
        if entry.get("type") != "photo":
            continue
        key = entry.get("id")
        try:
            if str(UUID(str(key))) != key or key in found or len(found) >= 256:
                raise ValueError
        except ValueError as exc:
            raise HTTPException(409, "Check the photo IDs in Homebox") from exc
        found[key] = entry
    return found


def primary(current: dict[str, dict]) -> str | None:
    choices = [key for key, entry in current.items() if entry.get("primary")]
    if len(choices) > 1:
        raise HTTPException(409, "Check the primary photo in Homebox")
    return choices[0] if choices else None


def layout(item: dict) -> list[dict]:
    current = photos(item)
    result = []
    records = [f for f in item.get("fields") or [] if f.get("name") == FIELD]
    if records:
        try:
            data = records[0].get("textValue")
            if len(records) != 1 or not isinstance(data, str) or len(data) > 32768:
                raise ValueError
            views = json.loads(data)
            if not isinstance(views, list) or len(views) > 256:
                raise ValueError
            for raw in views:
                view = View.model_validate(raw)
                if current.pop(str(view.id), None) is not None:
                    result.append(view.model_dump(mode="json"))
        except (ValueError, RecursionError) as exc:
            raise HTTPException(409, "Check the saved gallery in Homebox") from exc
    result.extend({"id": key, "role": "other"} for key in current)
    return result


async def read_item(gateway: HomeboxGateway, entity: str) -> dict:
    item = await gateway.get_item(entity)
    if item.get("id") != entity or item.get("archived") or (item.get("entityType") or {}).get("isLocation"):
        raise HTTPException(404, "Active item not found")
    return item


async def record(gateway: HomeboxGateway, entity: str, row: dict) -> None:
    views = [{"id": p["attachment_id"], "role": p["role"]} for p in row["photos"]]
    item = await read_item(gateway, entity)
    if not {v["id"] for v in views}.issubset(photos(item)):
        raise HTTPException(409, "Photos changed before confirmation")
    encoded = json.dumps(views, separators=(",", ":"))
    payload = item_update_payload(item)
    fields = [f for f in payload["fields"] if f["name"] == FIELD]
    if fields:
        if len(fields) == 1 and fields[0].get("textValue") == encoded:
            return
        raise HTTPException(409, "Check the existing gallery before saving")
    if item.get("syncChildEntityLocations"):
        raise HTTPException(409, "Check child locations in Homebox")
    payload["fields"].append(HomeboxItemField(name=FIELD, textValue=encoded).model_dump(by_alias=True))
    await gateway.update_item(entity, payload)
    stored = await read_item(gateway, entity)
    if not any(f.get("name") == FIELD and f.get("textValue") == encoded for f in stored.get("fields") or []):
        raise HTTPException(409, "Could not verify the gallery")


async def change(gateway: HomeboxGateway, entity: str, body: Cover) -> str:
    current = photos(await read_item(gateway, entity))
    selected = str(body.attachment_id)
    if selected not in current:
        raise HTTPException(404, "This photo does not belong to this item")
    actual = primary(current)
    if actual == selected:
        return selected
    if actual != (str(body.previous) if body.previous else None):
        raise HTTPException(409, "The cover changed. Check the gallery again.")
    await gateway.set_primary_photo(entity, selected, current[selected]["title"])
    stored = photos(await read_item(gateway, entity))
    if stored.keys() != current.keys() or primary(stored) != selected:
        raise HTTPException(409, "Could not verify the cover")
    return selected
