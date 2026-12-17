"""Store operation receipts in the draft journal. Always read current stock from Homebox."""

import hashlib
import json

from fastapi import HTTPException

from .draft_store import connection


def fingerprint(item: dict) -> str:
    encoded = json.dumps(item, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def events(scope: str, entity: str) -> list[dict]:
    with connection() as db:
        return [
            json.loads(row[0])
            for row in db.execute(
                "SELECT state FROM stock_events WHERE scope=? AND entity_id=? ORDER BY revision DESC LIMIT 50",
                (scope, entity),
            )
        ]


def find(scope: str, operation: str) -> dict | None:
    with connection() as db:
        row = db.execute(
            "SELECT state FROM stock_events WHERE scope=? AND operation_id=?", (scope, operation)
        ).fetchone()
        return json.loads(row[0]) if row else None


def pending_split(scope: str) -> bool:
    with connection() as db:
        return (
            db.execute(
                """SELECT 1 FROM stock_events WHERE scope=? AND
            json_extract(state,'$.status')='uncertain' AND json_extract(state,'$.request.action')='split'
            LIMIT 1""",
                (scope,),
            ).fetchone()
            is not None
        )


def reserve(scope: str, event: dict):
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        entity = event["entity_id"]
        latest = db.execute(
            "SELECT revision,state FROM stock_events WHERE scope=? AND entity_id=? ORDER BY revision DESC LIMIT 1",
            (scope, entity),
        ).fetchone()
        if event["revision"] != (latest[0] if latest else 0) + 1 or (
            latest and json.loads(latest[1])["status"] == "uncertain"
        ):
            raise HTTPException(409, "Refresh stock and check the last change.")
        if not db.execute(
            "INSERT OR IGNORE INTO stock_events(scope,entity_id,revision,operation_id,state) VALUES(?,?,?,?,?)",
            (scope, entity, event["revision"], event["request"]["operation_id"], json.dumps(event)),
        ).rowcount:
            raise HTTPException(409, "That operation ID is in use.")


def commit(scope: str, event: dict):
    with connection() as db:
        if not db.execute(
            "UPDATE stock_events SET state=? WHERE scope=? AND entity_id=? AND revision=? AND operation_id=?",
            (json.dumps(event), scope, event["entity_id"], event["revision"], event["request"]["operation_id"]),
        ).rowcount:
            raise HTTPException(409, "Check the operation journal.")
