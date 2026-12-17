"""Store packing events and Homebox references in the draft database."""

import json
from datetime import UTC, datetime
from uuid import uuid4

from . import draft_store


class Conflict(Exception):
    def __init__(self, reason, blockers=None):
        self.detail = {"reason": reason, "blockers": blockers or []}


def _latest(db, scope, box=None):
    if box is None:
        return db.execute(
            "SELECT * FROM packing_events WHERE scope=? ORDER BY revision DESC LIMIT 1", (scope,)
        ).fetchone()
    return db.execute(
        """SELECT * FROM packing_events WHERE scope=? AND box_id=?
        ORDER BY revision DESC LIMIT 1""",
        (scope, box),
    ).fetchone()


def _progress(db, session):
    blockers = []
    for row in db.execute(
        """
        SELECT l.draft_id,o.state FROM packing_links l LEFT JOIN operations o
        ON o.draft_id=l.draft_id AND o.id='confirmed' WHERE l.session_id=? ORDER BY l.draft_id
    """,
        (session,),
    ):
        if not row["state"]:
            blockers.append({"draft_id": row["draft_id"], "status": "draft"})
            continue
        op = json.loads(row["state"])
        if not op["complete"]:
            for index, item in enumerate(op["rows"]):
                if item["status"] != "saved":
                    blockers.append(
                        {
                            "draft_id": row["draft_id"],
                            "operation_id": op["operation_id"],
                            "index": index,
                            "status": item["status"],
                        }
                    )
    confirmed = [
        row[0]
        for row in db.execute("SELECT entity_id FROM packing_items WHERE session_id=? ORDER BY entity_id", (session,))
    ]
    return {"blockers": blockers, "confirmed_ids": confirmed}


def state(scope):
    with draft_store.connection() as db:
        db.execute("BEGIN")
        latest = _latest(db, scope)
        if latest is None:
            return dict(revision=0, box_id=None, session_id=None, closed=False, blockers=[], confirmed_ids=[])
        snapshot = json.loads(latest["response"])
        if not snapshot["closed"]:
            snapshot.update(_progress(db, latest["session_id"]))
        return snapshot


def _check(db, scope, change):
    previous = db.execute(
        "SELECT * FROM packing_events WHERE scope=? AND operation_id=?", (scope, change["operation_id"])
    ).fetchone()
    if previous:
        if (previous["action"], previous["box_id"], previous["revision"]) != (
            change["action"],
            change["box_id"],
            change["revision"] + 1,
        ):
            raise Conflict("Operation ID already used")
        return json.loads(previous["response"])
    current = _latest(db, scope)
    if change["revision"] != (current["revision"] if current else 0):
        raise Conflict("Packing revision changed")
    if change["action"] == "finish" and (not current or current["box_id"] != change["box_id"]):
        raise Conflict("Select the box first")
    return None


def prepare(scope, change):
    with draft_store.connection() as db:
        db.execute("BEGIN")
        replay = _check(db, scope, change)
        if replay or change["action"] != "finish":
            return replay, []
        latest = _latest(db, scope)
        progress = _progress(db, latest["session_id"])
        if progress["blockers"]:
            raise Conflict("Finish the listed drafts", progress["blockers"])
        return None, progress["confirmed_ids"]


def commit(scope, change, verified):
    with draft_store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        replay = _check(db, scope, change)
        if replay:
            return replay
        box = change["box_id"]
        action = change["action"]
        previous = _latest(db, scope, box)
        closed = previous is not None and previous["action"] == "finish"
        if closed != (action == "reopen"):
            raise Conflict("Reopen a closed box before packing")
        session = previous["session_id"] if previous and not closed else str(uuid4())
        progress = _progress(db, session)
        if action == "finish":
            if progress["blockers"]:
                raise Conflict("Finish the listed drafts", progress["blockers"])
            if verified != progress["confirmed_ids"]:
                raise Conflict("Box contents changed")
        answer = dict(
            **progress,
            revision=change["revision"] + 1,
            box_id=box,
            session_id=session,
            closed=action == "finish",
            operation_id=change["operation_id"],
            updated_at=datetime.now(UTC).isoformat(),
        )
        db.execute(
            """INSERT INTO packing_events(scope,revision,operation_id,box_id,session_id,action,response)
            VALUES(?,?,?,?,?,?,?)""",
            (scope, answer["revision"], change["operation_id"], box, session, action, json.dumps(answer)),
        )
        return answer
