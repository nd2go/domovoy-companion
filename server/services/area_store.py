"""Keep manual survey sessions and their attachment receipts."""

import json
from datetime import UTC, datetime
from uuid import uuid4

from . import draft_store
from .packing_store import Conflict, _latest, _progress


def _current(db, scope, area, session=None):
    if session:
        row = db.execute(
            "SELECT state FROM area_sessions WHERE scope=? AND area_id=? AND session_id=?", (scope, area, session)
        ).fetchone()
    else:
        row = db.execute(
            "SELECT state FROM area_sessions WHERE scope=? AND area_id=? ORDER BY rowid DESC LIMIT 1", (scope, area)
        ).fetchone()
    return json.loads(row[0]) if row else None


def read(scope, area, session):
    with draft_store.connection() as db:
        state = _current(db, scope, area, session)
        if not state:
            raise Conflict("Check the selected area and session.")
        return state


def start(scope, area, previous):
    with draft_store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        current = _current(db, scope, area)
        if current and not current["finished_at"]:
            if current["previous"] == previous:
                return
            raise Conflict("Refresh the active area session.")
        if (current and current["session_id"]) != previous:
            raise Conflict("Refresh the area before starting.")
        session = str(uuid4())
        state = dict(
            session_id=session,
            entity_id=area,
            previous=previous,
            started_at=datetime.now(UTC).isoformat(),
            finished_at=None,
            photo=None,
            draft_id=str(uuid4()),
            photo_id=str(uuid4()),
        )
        db.execute("INSERT INTO area_sessions VALUES(?,?,?,?)", (scope, area, session, json.dumps(state)))


def _boxes(db, scope, area, children):
    boxes = []
    blockers = []
    for key, name in children.items():
        event = _latest(db, scope, key)
        if not event:
            continue
        closed = event["action"] == "finish"
        boxes.append({"id": key, "name": name, "closed": closed})
        if not closed:
            progress = _progress(db, event["session_id"])
            for blocker in progress["blockers"] or [{"status": "open"}]:
                blockers.append({"box_id": key, "name": name, **blocker})
    for row in db.execute(
        """
        SELECT d.id,o.state FROM drafts d JOIN operations o ON o.draft_id=d.id
        LEFT JOIN packing_links l ON l.draft_id=d.id
        WHERE d.scope=? AND o.id='confirmed' AND l.draft_id IS NULL
        """,
        (scope,),
    ):
        operation = json.loads(row["state"])
        if operation["complete"]:
            continue
        for index, item in enumerate(operation["items"]):
            parent = item.get("parent_id") or item.get("location_id")
            status = operation["rows"][index]["status"]
            if status != "saved" and (parent == area or parent in children):
                blockers.append(
                    dict(draft_id=row["id"], status=status, name=children.get(parent, item["name"]), index=index)
                )
    return boxes, blockers


def inspect_area(scope, area, children):
    with draft_store.connection() as db:
        db.execute("BEGIN")
        boxes, blockers = _boxes(db, scope, area, children)
        rows = db.execute(
            "SELECT state FROM area_sessions WHERE scope=? AND area_id=? ORDER BY rowid DESC LIMIT 50", (scope, area)
        )
        history = []
        for row in rows:
            state = json.loads(row[0])
            event = {key: state[key] for key in ("session_id", "entity_id", "started_at", "finished_at")}
            photo = state["photo"] or {}
            event.update(has_photo=bool(photo), attachment_id=photo.get("attachment_id"))
            history.append(event)
        return dict(boxes=boxes, blockers=blockers, history=history)


def save(scope, state, children=None):
    area = state["entity_id"]
    session = state["session_id"]
    with draft_store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        current = _current(db, scope, area)
        if not current or current["session_id"] != session or current["finished_at"]:
            raise Conflict("Refresh the area before confirming.")
        if children is not None:
            _, blockers = _boxes(db, scope, area, children)
            if blockers:
                raise Conflict("Finish the listed boxes first.", blockers)
            if state["photo"]["status"] != "verified":
                raise Conflict("Check the overview in Homebox.")
            state["finished_at"] = datetime.now(UTC).isoformat()
        db.execute(
            "UPDATE area_sessions SET state=? WHERE scope=? AND session_id=?", (json.dumps(state), scope, session)
        )
