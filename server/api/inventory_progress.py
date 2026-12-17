"""Join manual sessions to the current Homebox hierarchy."""

import asyncio
from collections import Counter
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from homebox_companion import HomeboxGateway

from ..dependencies import get_verified_gateway
from ..services import progress_store
from .drafts import Scope, storage_call
from .inventory_schema import homebox
from .inventory_search import Incomplete, Search, capacity, identifier, search

router = APIRouter(prefix="/inventory")


def visible_rows(tree, active, events, complete):
    seen = set()
    rows = []

    def visit(branches, depth, location):
        if depth > 40:
            raise ValueError
        for branch in branches:
            key = identifier(branch["id"])
            if key in seen or len(seen) >= 20000:
                raise ValueError
            seen.add(key)
            if key not in active:
                continue
            is_room = branch["type"] == "location"
            parent = key if is_room else location
            children = branch["children"] or []
            if not (is_room or key in events or any(child["id"] in active for child in children)):
                continue
            event = events.get(key, {})
            row = dict(
                id=key,
                name=branch["name"],
                depth=depth,
                location_id=parent,
                state=progress_store.state(event),
                started_at=event.get("started_at"),
                finished_at=event.get("finished_at"),
                last_at=event.get("last_at"),
                blockers=event.get("blockers", []),
                confirmed_ids=event.get("confirmed_ids", []),
                records=active[key]["records"],
                by_unit=dict(active[key]["units"]),
                unreviewed=active[key]["unreviewed"],
            )
            rows.append(row)
            start = len(rows)
            visit(children, depth + 1, parent)
            if row["state"] == "complete":
                if any(child["state"] == "needs_review" for child in rows[start:]):
                    row["state"] = "needs_review"
                elif any(
                    child["state"] != "complete" or (child.get("last_at") or "") > event["finished_at"]
                    for child in rows[start:]
                ):
                    row["state"] = "recount_required"
                elif set(row["confirmed_ids"]) - active[key]["members"]:
                    row["state"] = "recount_required"

    visit(tree, 0, None)
    if active.keys() - seen:
        complete = False
    if not complete:
        for row in rows:
            row.update(records=None, by_unit=None, unreviewed=None)
            if row["state"] == "complete":
                row["state"] = "needs_review"
    last = max((row for row in rows if row["last_at"]), key=lambda row: row["last_at"], default=None)
    return dict(complete=complete, rows=rows, last_id=last["id"] if last else None)


def empty():
    return dict(records=0, units=Counter(), unreviewed=0, members=set())


@router.get("/progress", dependencies=[Depends(capacity)])
@router.get("/get_inventory_status", dependencies=[Depends(capacity)])
@router.get("/list_locations", dependencies=[Depends(capacity)])
async def inventory_progress(scope: Scope, gateway: Annotated[HomeboxGateway, Depends(get_verified_gateway)]):
    active = {}
    known = set()

    def add(record):
        key = record["id"]
        known.add(key)
        active.setdefault(key, empty())
        if len(record["path"]) > 40:
            raise ValueError
        for part in record["path"][:-1]:
            parent = active.setdefault(part["id"], empty())
            parent["records"] += 1
            parent["members"].add(key)
            if record["reviewed"] and record["unit"]:
                parent["units"][record["unit"]] += record["quantity"]
            else:
                parent["unreviewed"] += 1

    try:
        async with asyncio.timeout(55):
            tree = await homebox(gateway, "/entities/tree?withItems=true")
            expected = None
            for page in range(1, 101):
                rooms = await homebox(gateway, f"/entities?isLocation=true&page={page}&pageSize=100")
                if expected is None:
                    expected = rooms["total"]
                if (
                    type(expected) is not int
                    or expected < 0
                    or rooms["total"] != expected
                    or rooms["page"] != page
                    or len(rooms["items"]) != min(100, expected - len(active))
                ):
                    raise Incomplete
                for room in rooms["items"]:
                    key = identifier(room["id"])
                    if key in active:
                        raise Incomplete
                    active[key] = empty()
                if len(active) == expected:
                    break
            else:
                raise Incomplete
            known.update(active)
            result = await search(gateway, Search(), visit=add)
            events = await storage_call(progress_store.snapshots, scope.key)
            result = visible_rows(
                tree,
                {k: v for k, v in active.items() if k in known},
                events,
                result["complete"] and len(active) == len(known),
            )
            return {"collection_id": scope.collection, "absence_confirmed": False, **result}
    except (Incomplete, TimeoutError, KeyError, ValueError, TypeError) as exc:
        raise HTTPException(503, "Check the inventory hierarchy again.") from exc
