"""Read the latest area and box sessions for one draft scope."""

import json
from datetime import UTC, datetime

from . import draft_store
from .packing_store import _progress


def snapshots(scope):
    entries: dict[str, dict] = {}
    if not draft_store.DB.is_file():
        return entries
    with draft_store.connection() as db:
        db.execute("BEGIN")
        for row in db.execute("SELECT state FROM area_sessions WHERE scope=? ORDER BY rowid", (scope,)):
            area = json.loads(row["state"])
            photo = area.get("photo") or {}
            issues = []
            if not area["finished_at"] and photo:
                issues.append({"status": photo["status"]})
            entries[area["entity_id"]] = dict(
                session_id=area["session_id"],
                started_at=area["started_at"],
                finished_at=area["finished_at"],
                last_at=area["finished_at"] or area["started_at"],
                confirmed_ids=[],
                blockers=issues,
                reopened=bool(area["previous"] and not area["finished_at"]),
            )

        boxes = {}
        for row in db.execute("SELECT response, action FROM packing_events WHERE scope=? ORDER BY revision", (scope,)):
            event = json.loads(row["response"])
            key = event["box_id"]
            previous = boxes.get(key)
            if not previous or previous["session_id"] != event["session_id"]:
                previous = dict(
                    started_at=event["updated_at"], session_id=event["session_id"], reopened=row["action"] == "reopen"
                )
                boxes[key] = previous
            previous.update(last_at=event["updated_at"], finished_at=event["updated_at"] if event["closed"] else None)
        for key, box in boxes.items():
            box.update(_progress(db, box["session_id"]))
            if key not in entries or entries[key]["last_at"] < box["last_at"]:
                entries[key] = box

        for row in db.execute(
            """SELECT d.id,d.state AS draft,d.updated_at,o.state AS operation,
                      EXISTS(SELECT 1 FROM photos p WHERE p.draft_id=d.id) AS has_photos
               FROM drafts d LEFT JOIN packing_links l ON l.draft_id=d.id
               LEFT JOIN operations o ON o.draft_id=d.id AND o.id='confirmed'
               WHERE d.scope=? AND l.draft_id IS NULL""",
            (scope,),
        ):
            op = json.loads(row["operation"]) if row["operation"] else None
            if op and op["complete"]:
                continue
            draft = json.loads(row["draft"])
            targets = {}
            if op:
                for index, item in enumerate(op["items"]):
                    status = op["rows"][index]["status"]
                    if status != "saved":
                        targets[item.get("parent_id") or item.get("location_id")] = status
            else:
                receipt = draft.get("submission")
                pending = any(receipt.values()) if isinstance(receipt, dict) else bool(receipt)
                if (
                    not pending
                    and not row["has_photos"]
                    and not any(
                        draft.get(key)
                        for key in ("images", "detectedItems", "confirmedItems", "activeReviewDraft", "extraPhotos")
                    )
                ):
                    continue
                target = draft.get("parentItemId") or draft.get("locationId")
                if isinstance(target, str):
                    targets[target] = "draft"
            for target, status in targets.items():
                if isinstance(target, str):
                    entry = entries.setdefault(
                        target,
                        dict(
                            session_id=None,
                            started_at=None,
                            finished_at=None,
                            last_at=None,
                            confirmed_ids=[],
                            blockers=[],
                            reopened=False,
                        ),
                    )
                    updated = datetime.fromtimestamp(row["updated_at"], UTC).isoformat()
                    entry["last_at"] = max(entry["last_at"] or "", updated)
                    entry["blockers"].append({"draft_id": row["id"], "status": status})
    return entries


def state(entry):
    if not entry:
        return "not_started"
    if entry["blockers"]:
        return "needs_review"
    if entry["finished_at"]:
        return "complete"
    return "recount_required" if entry["reopened"] else "in_progress"
