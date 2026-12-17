"""Manage the active box for a verified Homebox user and collection."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from homebox_companion import HomeboxGateway

from ..dependencies import get_verified_gateway
from ..services import packing_store
from .drafts import Scope, storage_call

router = APIRouter(prefix="/packing")


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["select", "finish", "reopen"]
    box_id: UUID
    operation_id: UUID
    revision: int = Field(ge=0, le=2**63 - 2, strict=True)


@router.get("")
async def active_box(scope: Scope, gateway: Annotated[HomeboxGateway, Depends(get_verified_gateway)]):
    state = await storage_call(packing_store.state, scope.key)
    if state["box_id"] and not state["closed"]:
        box = await gateway.get_item(state["box_id"])
        if box.get("id") != state["box_id"] or box.get("archived"):
            raise HTTPException(409, "Check the current box in Homebox.")
        if box.get("name"):
            state["box_name"] = box["name"]
        location = box.get("location") or {}
        parent = box.get("parent") or {}
        if not location and (parent.get("entityType") or {}).get("isLocation"):
            location = parent
        if location.get("id") and location.get("name"):
            state["location"] = {"id": location["id"], "name": location["name"]}
    return state


@router.post("")
async def change_box(body: Change, scope: Scope, gateway: Annotated[HomeboxGateway, Depends(get_verified_gateway)]):
    change = body.model_dump(mode="json")
    try:
        replay, confirmed = await storage_call(packing_store.prepare, scope.key, change)
        if replay:
            return replay
        box = await gateway.get_item(change["box_id"])
        if box.get("id") != change["box_id"] or box.get("archived"):
            raise packing_store.Conflict("Select an available Homebox container")
        for entity in confirmed:
            current = await gateway.get_item(entity)
            if current.get("id") != entity or (current.get("parent") or {}).get("id") != change["box_id"]:
                raise packing_store.Conflict(
                    "Check the saved item", [{"entity_id": entity, "status": "parent_changed"}]
                )
        return await storage_call(packing_store.commit, scope.key, change, confirmed)
    except packing_store.Conflict as exc:
        raise HTTPException(409, exc.detail) from exc
