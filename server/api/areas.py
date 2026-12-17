"""Confirm a manual inventory step with one original Homebox photo."""

import asyncio
import hashlib
from dataclasses import replace
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict

from homebox_companion import HomeboxGateway

from ..dependencies import get_verified_gateway
from ..services import area_store, draft_store, save_photos, save_store
from ..services.packing_store import Conflict
from .drafts import Scope, storage_call, upload_original
from .inventory_schema import homebox

router = APIRouter(prefix="/packing/areas/{entity_id}")
Gateway = Annotated[HomeboxGateway, Depends(get_verified_gateway)]


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    previous: UUID | None


async def children(gateway, area):
    parent = await homebox(gateway, f"/entities/{area}")
    if parent.get("id") != area or parent.get("archived") is not False:
        raise HTTPException(409, "Choose an active room or cabinet.")
    result = {}
    expected = None
    for page in range(1, 21):
        data = await homebox(gateway, f"/entities?parentIds={area}&page={page}&pageSize=100")
        if expected is None:
            expected = data.get("total")
        if type(expected) is not int or expected < 0 or data.get("page") != page or data.get("total") != expected:
            break
        for child in data["items"]:
            key = child["id"]
            if key in result or (child.get("parent") or {}).get("id") != area:
                raise HTTPException(409, "Check the box locations again.")
            result[key] = child["name"]
        if len(result) == expected:
            return result
        if not data["items"]:
            break
    raise HTTPException(409, "Cannot confirm the full list of boxes.")


@router.get("")
async def status(entity_id: UUID, scope: Scope, gateway: Gateway):
    area = str(entity_id)
    return await storage_call(area_store.inspect_area, scope.key, area, await children(gateway, area))


@router.post("/start")
async def start(entity_id: UUID, body: Start, scope: Scope, gateway: Gateway):
    area = str(entity_id)
    current = await children(gateway, area)
    try:
        await storage_call(area_store.start, scope.key, area, str(body.previous) if body.previous else None)
    except Conflict as exc:
        raise HTTPException(409, exc.detail) from exc
    return await storage_call(area_store.inspect_area, scope.key, area, current)


async def finish_session(entity_id, session_id, scope, gateway, request, file):
    area = str(entity_id)
    state = await storage_call(area_store.read, scope.key, area, str(session_id))
    # Keep these source files outside the queue of editable item drafts.
    internal = replace(scope, key="area:" + scope.key)
    draft = state["draft_id"]
    photo_id = UUID(state["photo_id"])

    async def checkpoint():
        task = asyncio.create_task(storage_call(area_store.save, scope.key, state))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    if file and state["photo"]:
        if (
            file.size != state["photo"].get("size", file.size)
            or not file.size
            or file.size > request.app.state.settings.max_upload_size_bytes
        ):
            raise Conflict("Check the original photo for this session.")
        digest = await asyncio.to_thread(hashlib.file_digest, file.file, "sha256")
        if digest.hexdigest() != state["photo"]["original_checksum"]:
            raise Conflict("This session already has another photo.")

    if not state["finished_at"]:
        current = await status(entity_id, scope, gateway)
        if current["blockers"]:
            raise Conflict("Finish the listed boxes first.", current["blockers"])
        if not state["photo"]:
            if not file:
                raise HTTPException(422, "Select an overview photo.")
            await storage_call(
                draft_store.create,
                draft,
                internal.key,
                scope.owner,
                scope.environment,
                scope.instance,
                scope.collection,
            )
            await upload_original(UUID(draft), photo_id, file, internal, request)
            rows = [{}]
            await save_photos.prepare(
                draft, internal.key, rows, [[save_photos.Selection(photo_id=photo_id)]], request.app.state.settings
            )
            state["photo"] = rows[0]["photos"][0]
            await checkpoint()

        valid = await save_photos.upload_one(gateway, area, state["photo"], draft, internal.key, checkpoint)
        if not valid:
            raise Conflict("Check the original photo in Homebox before continuing.")
        await storage_call(area_store.save, scope.key, state, await children(gateway, area))

    try:
        await storage_call(draft_store.delete, draft, internal.key)
    except KeyError:
        pass
    return dict(
        session_id=state["session_id"],
        entity_id=area,
        finished_at=state["finished_at"],
        attachment_id=state["photo"]["attachment_id"],
    )


@router.post("/{session_id}/finish")
async def finish(
    entity_id: UUID,
    session_id: UUID,
    scope: Scope,
    gateway: Gateway,
    request: Request,
    file: Annotated[UploadFile | None, File()] = None,
):
    try:
        await storage_call(area_store.read, scope.key, str(entity_id), str(session_id))
        with save_store.writer(str(session_id)) as writer:
            if not writer:
                raise Conflict("A confirmation is in progress.")
            return await finish_session(entity_id, session_id, scope, gateway, request, file)
    except Conflict as exc:
        raise HTTPException(409, exc.detail) from exc
