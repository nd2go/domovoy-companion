"""Store the confirmed operation separately from editable draft state."""

import fcntl
import json
import os
from contextlib import contextmanager
from uuid import UUID

from . import draft_store


@contextmanager
def writer(draft_id: str):
    # Bound the number of lock files. A process exit releases the lock.
    draft_store.ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = draft_store.ROOT / f".save-{UUID(draft_id).int % 256:02x}.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def read(draft_id: str, scope: str) -> dict | None:
    with draft_store.connection() as db:
        db.execute("BEGIN")
        draft_store._record(db, draft_id, scope)
        row = db.execute("SELECT state FROM operations WHERE draft_id=? AND id='confirmed'", (draft_id,)).fetchone()
        return json.loads(row[0]) if row else None


def write(draft_id: str, scope: str, operation: dict, initial: bool = False) -> None:
    encoded = json.dumps(operation, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    revision = operation["revision"]
    with draft_store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        record = draft_store._record(db, draft_id, scope)
        if record["revision"] != revision:
            raise FileExistsError("Draft revision changed")
        packing = db.execute("SELECT session_id,box_id FROM packing_links WHERE draft_id=?", (draft_id,)).fetchone()
        if packing:
            if any(item.get("parent_id") != packing["box_id"] for item in operation["items"]):
                raise FileExistsError("Draft box changed")
            if operation["complete"]:
                db.executemany(
                    "INSERT OR IGNORE INTO packing_items(session_id,entity_id) VALUES (?,?)",
                    [(packing["session_id"], item["entity_id"]) for item in operation["rows"]],
                )
        if initial:
            db.execute(
                "INSERT INTO operations (draft_id, id, revision, state) VALUES (?, 'confirmed', ?, ?)",
                (draft_id, revision, encoded),
            )
        else:
            cursor = db.execute(
                "UPDATE operations SET state=? WHERE draft_id=? AND id='confirmed' AND revision=?",
                (encoded, draft_id, revision),
            )
            if cursor.rowcount != 1:
                raise FileExistsError("The operation changed")
