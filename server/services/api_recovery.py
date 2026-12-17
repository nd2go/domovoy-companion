"""Recover paid vision requests in the verified draft."""

import hashlib
import json
from dataclasses import dataclass, field
from uuid import uuid4

from homebox_companion.ai import vision_budget, vision_profiles
from homebox_companion.ai.vision_contract import MAX_RESULT_BYTES, VisionBackendError, VisionRequest, bounded_json

from . import draft_store


def changed():
    return VisionBackendError("not_ready", reason="draft_changed")


@dataclass
class Recovery:
    draft: str
    scope: str
    profile: str
    action: str
    retry: str | None = None
    originals: list[str] = field(default_factory=list)
    revision: int = field(init=False)

    def __post_init__(self):
        with draft_store.connection() as db:
            self.revision = self._revision(db)

    def _revision(self, db):
        row = db.execute(
            """SELECT revision FROM drafts WHERE id=? AND scope=?
               AND NOT EXISTS (SELECT 1 FROM operations WHERE draft_id=drafts.id AND id='confirmed')""",
            (self.draft, self.scope),
        ).fetchone()
        if row is None:
            raise changed()
        return row[0]

    def _check(self, db):
        if self._revision(db) != self.revision:
            raise changed()
        if vision_profiles.resolve_vision_profile().revision != self.profile:
            raise VisionBackendError("not_ready", reason="profile_changed")

    def _key(self, request: VisionRequest):
        # A reload can change the HTTP ID and the autosave counter.
        inputs = request.model_dump(exclude={"request_id", "timeout_seconds", "image_data_uris"})
        inputs.update(
            scope=self.scope,
            profile=self.profile,
            action=self.action,
            originals=self.originals,
            images=[hashlib.sha256(image.encode()).hexdigest() for image in request.image_data_uris],
        )
        return "api:" + hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()

    async def complete(self, request: VisionRequest, send):
        key = self._key(request)
        attempt = str(uuid4())
        pending = json.dumps({"pending": attempt})
        with draft_store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._check(db)
            previous = db.execute(
                "SELECT state FROM operations WHERE draft_id=? AND id=?", (self.draft, key)
            ).fetchone()
            if previous:
                state = json.loads(previous[0])
                if "result" in state:
                    return state["result"]
                if self.retry is None or self.retry != state["pending"]:
                    raise VisionBackendError("not_ready", reason="api_unknown", retry_id=state["pending"])
            elif self.retry is not None:
                raise changed()
            count, size = db.execute(
                "SELECT count(*),coalesce(sum(length(state)),0) FROM operations WHERE draft_id=? AND id LIKE 'api:%'",
                (self.draft,),
            ).fetchone()
            if (not previous and count >= 128) or size + MAX_RESULT_BYTES + 32 > 32 * 1024 * 1024:
                raise VisionBackendError("not_ready", reason="api_full")
            db.execute(
                """INSERT INTO operations (draft_id,id,revision,state) VALUES (?,?,?,?)
                   ON CONFLICT(draft_id,id) DO UPDATE SET revision=excluded.revision,state=excluded.state""",
                (self.draft, key, self.revision, pending),
            )
        try:
            result = await send()
        except BaseException:
            scan = vision_budget.active.get()
            # A local rejection before the first reservation has no remote effect.
            if scan is not None and not scan.attempt and not previous:
                with draft_store.connection() as db:
                    db.execute(
                        "DELETE FROM operations WHERE draft_id=? AND id=? AND state=?", (self.draft, key, pending)
                    )
            raise
        encoded = bounded_json({"result": result}, MAX_RESULT_BYTES + 32)
        with draft_store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._check(db)
            row = db.execute(
                "UPDATE operations SET state=? WHERE draft_id=? AND id=? AND revision=? AND state=?",
                (encoded, self.draft, key, self.revision, pending),
            )
            if row.rowcount != 1:
                raise changed()
        return result
