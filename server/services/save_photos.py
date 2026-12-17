"""Verify uploads on the confirmed entity before a retry or primary selection."""

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from typing import Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from homebox_companion import HomeboxGateway
from homebox_companion.ai.images import compress_image_for_upload
from homebox_companion.core.config import Settings
from homebox_companion.core.exceptions import HomeboxAPIError

from . import draft_store, gallery
from .image_processing import run_image_processing

Checkpoint = Callable[[], Awaitable[None]]


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    photo_id: UUID
    role: gallery.Role | None = None
    cover: bool = Field(default=False, strict=True)
    derived: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    revision: int = Field(strict=True, ge=0)
    attempt: UUID
    action: Literal["link", "retry"]
    attachment_id: UUID | None = None


def _source(draft_id: str, scope: str, selection: Selection, settings: Settings) -> dict:
    try:
        _, original = draft_store.photo_path(draft_id, scope, str(selection.photo_id))
        source = original
        if selection.derived:
            _, source = draft_store.derived_path(draft_id, scope, selection.derived)
    except KeyError as error:
        raise HTTPException(404, "Draft photo not found") from error
    if source["size"] > settings.max_upload_size_bytes:
        raise HTTPException(413, "Photo exceeds upload limit")
    name = original["filename"]
    if any(ord(char) < 32 for char in name):
        raise HTTPException(422, "Invalid photo name")
    return {
        "photo_id": str(selection.photo_id),
        "derived": selection.derived,
        "filename": name,
        "source_checksum": source["checksum"],
        "original_checksum": original["checksum"],
        "original_mime": original["mime"],
        "quality": list(settings.image_quality_params),
        "limit": settings.max_upload_size_bytes,
        "status": "pending",
        "attachment_id": None,
    }


async def prepare(
    draft_id: str, scope: str, rows: list[dict], photos: list[list[Selection]], settings: Settings
) -> None:
    if sum(map(len, photos)) > 200:
        raise HTTPException(422, "Too many photos in the batch")
    for row, selections in zip(rows, photos, strict=True):
        if len(selections) > settings.capture_max_images or len({s.photo_id for s in selections}) != len(selections):
            raise HTTPException(422, "Check the number and IDs of the selected photos")
        if selections:
            row["photos"] = [await asyncio.to_thread(_source, draft_id, scope, s, settings) for s in selections]
            if len({photo["original_checksum"] for photo in row["photos"]}) != len(selections):
                raise HTTPException(422, "Remove the repeated photo from this item before saving")
            if any(s.role is not None or s.cover for s in selections):
                if sum(s.cover for s in selections) > 1 or any(s.derived for s in selections):
                    raise HTTPException(422, "Select at most one cover and keep the original photos")
                for photo, view in zip(row["photos"], selections, strict=True):
                    photo["role"] = view.role or "other"
                first = next((s for s in selections if s.role == "overview"), selections[0])
                row["cover_id"] = str(next((s for s in selections if s.cover), first).photo_id)
            row["primary"] = "pending"


def _encode(draft_id: str, scope: str, photo: dict) -> tuple[bytes, str]:
    if photo["derived"]:
        path, meta = draft_store.derived_path(draft_id, scope, photo["derived"])
    else:
        path, meta = draft_store.photo_path(draft_id, scope, photo["photo_id"])
    with path.open("rb") as source:
        original = source.read(meta["size"] + 1)
    if len(original) != meta["size"] or hashlib.sha256(original).hexdigest() != photo["source_checksum"]:
        raise HTTPException(409, "The selected photo changed")
    # Old receipts and explicit edits keep their recorded upload settings.
    if not photo["derived"] and photo.get("original_mime"):
        return original, photo["original_mime"]
    content, mime = compress_image_for_upload(original, *photo["quality"])
    if not content or len(content) > photo["limit"]:
        raise HTTPException(413, "The encoded photo exceeds the upload limit")
    return content, mime


async def _photos(gateway: HomeboxGateway, entity: str) -> dict[str, dict]:
    current = await gateway.get_item(entity)
    if current.get("id") != entity:
        raise HTTPException(409, "The confirmed item changed")
    result = {}
    for entry in current.get("attachments") or []:
        if entry.get("type") == "photo":
            try:
                key = str(UUID(str(entry.get("id"))))
            except ValueError as error:
                raise HTTPException(502, "Invalid attachment ID") from error
            result[key] = entry
    if len(result) > 256:
        raise HTTPException(409, "Check the attachments on this item")
    return result


async def _candidates(gateway: HomeboxGateway, entity: str, photo: dict, current: dict) -> list[str]:
    added = current.keys() - set(photo["before"])
    if len(added) > 10:
        raise HTTPException(409, "Too many new attachments to check")
    return [
        key for key in sorted(added) if await gateway.attachment_matches(entity, key, photo["size"], photo["checksum"])
    ]


def _verified(photo: dict, attachment: str) -> None:
    photo.update(status="verified", attachment_id=attachment)
    for key in ("before", "candidates", "attempt"):
        photo.pop(key, None)


async def upload_one(
    gateway: HomeboxGateway, entity: str, photo: dict, draft_id: str, scope: str, checkpoint: Checkpoint
) -> bool:
    current = await _photos(gateway, entity)
    if photo["status"] == "verified":
        key = photo["attachment_id"]
        return key in current and await gateway.attachment_matches(entity, key, photo["size"], photo["checksum"])
    if photo["status"] in {"uncertain", "rejected", "retry_requested"}:
        matches = await _candidates(gateway, entity, photo, current)
        if len(matches) == 1:
            _verified(photo, matches[0])
            await checkpoint()
            return True
        if (
            matches
            or photo["status"] == "uncertain"
            or (photo["status"] == "rejected" and current.keys() - set(photo["before"]))
        ):
            photo.update(status="uncertain", candidates=matches)
            await checkpoint()
            return False

    if len(current) >= 256:
        raise HTTPException(409, "Check the number of attachments before upload")
    content, mime = await run_image_processing(_encode, draft_id, scope, photo)
    checksum = hashlib.sha256(content).hexdigest()
    if photo.get("checksum", checksum) != checksum:
        raise HTTPException(409, "The encoded photo changed")
    # Persist the pre-upload IDs before the only call that can add an attachment.
    photo.update(
        status="uncertain",
        attempt=str(uuid4()),
        checksum=checksum,
        size=len(content),
        mime=mime,
        before=sorted(current),
        candidates=[],
    )
    await checkpoint()
    try:
        await gateway.upload_attachment(
            item_id=entity, file_bytes=content, filename=photo["filename"], mime_type=mime, attachment_type="photo"
        )
    except HomeboxAPIError as error:
        if error.context.get("upload_rejected"):
            photo["status"] = "rejected"
            await checkpoint()
        raise
    matches = await _candidates(gateway, entity, photo, await _photos(gateway, entity))
    if len(matches) != 1:
        photo["candidates"] = matches
        await checkpoint()
        return False
    _verified(photo, matches[0])
    await checkpoint()
    return True


async def finish(gateway: HomeboxGateway, row: dict, draft_id: str, scope: str, checkpoint: Checkpoint) -> bool:
    entity = row["entity_id"]
    for photo in row["photos"]:
        if not await upload_one(gateway, entity, photo, draft_id, scope, checkpoint):
            return False

    selected = row.get("cover_id", row["photos"][0]["photo_id"])
    primary = next(p["attachment_id"] for p in row["photos"] if p["photo_id"] == selected)
    if "cover_id" in row:
        await gallery.record(gateway, entity, row)
    expected = {p["attachment_id"] for p in row["photos"]}
    current = await _photos(gateway, entity)
    if not expected.issubset(current):
        return False
    if not current[primary].get("primary"):
        row["primary"] = "checking"
        await checkpoint()
        await gateway.set_primary_photo(entity, primary, current[primary]["title"])
        current = await _photos(gateway, entity)
    if not expected.issubset(current) or gallery.primary(current) != primary:
        return False
    row["primary"] = "verified"
    return True


async def resolve(gateway: HomeboxGateway, row: dict, photo_id: str, body: Decision) -> None:
    photo = next((p for p in row.get("photos", []) if p["photo_id"] == photo_id), None)
    if not photo or photo["status"] != "uncertain" or photo["attempt"] != str(body.attempt):
        raise HTTPException(409, "The photo decision is stale")
    entity = row["entity_id"]
    current = await _photos(gateway, entity)
    matches = await _candidates(gateway, entity, photo, current)
    if body.action == "link":
        if str(body.attachment_id) not in matches:
            raise HTTPException(409, "Select a current matching photo")
        _verified(photo, str(body.attachment_id))
    else:
        if body.attachment_id is not None or matches:
            raise HTTPException(409, "Check the matching photos first")
        # Check for a late attachment again when the next confirmation starts.
        photo.update(status="retry_requested")
