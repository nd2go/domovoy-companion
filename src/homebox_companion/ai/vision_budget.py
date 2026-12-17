"""Keep a durable reservation for each API vision call."""

from __future__ import annotations

import fcntl
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import uuid4

from ..core import config, persistent_settings
from .vision_contract import VisionBackendError


class Recovery(Protocol):
    originals: list[str]

    async def complete(self, request, send) -> dict[str, Any]: ...


@dataclass(frozen=True)
class Card:
    owner: str
    draft: str | None
    action: str
    recovery: Recovery | None = None


card: ContextVar[Card | None] = ContextVar("vision_card", default=None)


def quote(model: str | None):
    policy = config.settings.vision_budget
    price = policy.price
    if not price or model != price.model:
        return None
    return price.input_nano * price.max_input + price.output_nano * price.max_output


@contextmanager
def database():
    directory = persistent_settings.DATA_DIR / "drafts"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / "drafts.sqlite3", timeout=1)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS vision_calls (
              id INTEGER PRIMARY KEY, scan TEXT NOT NULL, owner TEXT NOT NULL, draft TEXT, action TEXT NOT NULL,
              started TEXT NOT NULL, model TEXT NOT NULL, photos INTEGER NOT NULL, attempt INTEGER NOT NULL,
              basis TEXT, reserved INTEGER, cost INTEGER, input_tokens INTEGER, output_tokens INTEGER,
              elapsed_ms INTEGER, result TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS vision_by_time ON vision_calls(started);
            CREATE INDEX IF NOT EXISTS vision_by_owner ON vision_calls(owner,started);
            CREATE INDEX IF NOT EXISTS vision_by_scan ON vision_calls(scan);
        """)
        yield db


def periods(now: datetime):
    return {"day": now.date().isoformat(), "month": now.strftime("%Y-%m") + "-01"}


def totals(db, where, args):
    return dict(
        db.execute(
            f"""
        SELECT COUNT(*) AS calls,COUNT(DISTINCT scan) AS scans,
          COUNT(DISTINCT CASE WHEN result IN ('failed','timeout','pending') THEN scan END) AS failures,
          COALESCE(SUM(cost),0) AS cost_nano, COALESCE(SUM(reserved),0) AS held_nano,
          COUNT(CASE WHEN cost IS NULL AND reserved IS NULL THEN 1 END) AS unknown,
          COALESCE(SUM(input_tokens),0) AS input_tokens, COALESCE(SUM(output_tokens),0) AS output_tokens
        FROM vision_calls WHERE {where}
    """,
            args,
        ).fetchone()
    )


def limits(db, now, scan_id, ceiling):
    policy = config.settings.vision_budget
    for name, start in periods(now).items():
        yield name, getattr(policy, name + "_nano"), totals(db, "started >= ?", (start,)), ceiling
    yield "request", policy.request_nano, totals(db, "scan = ?", (scan_id,)), ceiling


def exceeds(limit, amounts, ceiling):
    return limit is not None and (
        ceiling is None or amounts["unknown"] or amounts["cost_nano"] + amounts["held_nano"] + ceiling > limit
    )


@dataclass
class Scan:
    id: str
    model: str
    photos: int
    context: Card
    attempt: int = 0

    def reserve(self):
        now = datetime.now(UTC)
        ceiling = quote(self.model)
        price = config.settings.vision_budget.price
        with database() as db, db:
            db.execute("BEGIN IMMEDIATE")
            if any(exceeds(limit, amounts, cost) for _, limit, amounts, cost in limits(db, now, self.id, ceiling)):
                raise VisionBackendError("not_ready", reason="budget")
            row = db.execute(
                """
                INSERT INTO vision_calls(scan,owner,draft,action,started,model,photos,attempt,basis,reserved,result)
                VALUES (?,?,?,?,?,?,?,?,?,?,'pending')
            """,
                (
                    self.id,
                    self.context.owner,
                    self.context.draft,
                    self.context.action,
                    now.isoformat(),
                    self.model,
                    self.photos,
                    self.attempt,
                    price.model_dump_json() if price and ceiling is not None else None,
                    ceiling,
                ),
            )
            self.attempt += 1
            return row.lastrowid

    async def dispatch(self, router, kwargs):
        row_id = self.reserve()
        start = time.monotonic()
        result = "failed"
        prompt = output = None
        try:
            response = await router.acompletion(**kwargs, num_retries=0, max_retries=0, fallbacks=[])
            usage = getattr(response, "usage", None)
            prompt = getattr(usage, "prompt_tokens", None)
            output = getattr(usage, "completion_tokens", None)
            result = "success"
            return response
        except TimeoutError:
            result = "timeout"
            raise
        finally:
            elapsed = round((time.monotonic() - start) * 1000)
            with database() as db, db:
                if not all(type(count) is int and 0 <= count <= 100_000_000 for count in (prompt, output)):
                    prompt = output = None
                db.execute(
                    "UPDATE vision_calls SET elapsed_ms=?,result=?,input_tokens=?,output_tokens=? WHERE id=?",
                    (elapsed, result, prompt, output, row_id),
                )
                if prompt is not None and output is not None:
                    settle(db, row_id, prompt, output)


def settle(db, row_id, prompt: int, output: int):
    row = db.execute("SELECT basis FROM vision_calls WHERE id=? AND cost IS NULL", (row_id,)).fetchone()
    if row and row["basis"]:
        price = json.loads(row["basis"])
        cost = prompt * price["input_nano"] + output * price["output_nano"]
        db.execute(
            "UPDATE vision_calls SET cost=?, reserved=NULL, input_tokens=?, output_tokens=? WHERE id=?",
            (cost, prompt, output, row_id),
        )


active: ContextVar[Scan | None] = ContextVar("vision_scan", default=None)


@contextmanager
def scan(model: str, photos: int):
    """Hold one local dispatch slot across analysis, repair and validation."""
    directory = persistent_settings.DATA_DIR / "drafts"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "dispatch.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise VisionBackendError("not_ready", reason="api_busy") from None
        current = Scan(str(uuid4()), model, photos, card.get() or Card("local", None, "vision"))
        token = active.set(current)
        try:
            yield
        except BaseException:
            if current.attempt:
                with database() as db, db:
                    db.execute(
                        "UPDATE vision_calls SET result='failed' WHERE scan=? AND result='success' AND attempt=?",
                        (current.id, current.attempt - 1),
                    )
            raise
        finally:
            active.reset(token)


def reconcile(row_id: int, prompt: int, output: int):
    """Apply confirmed provider counts once while the dispatch slot is free."""
    if not all(type(count) is int and 0 <= count <= 100_000_000 for count in (prompt, output)):
        raise ValueError("Invalid token count")
    with scan("reconcile", 0), database() as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT reserved FROM vision_calls WHERE id=?", (row_id,)).fetchone()
        if not row or row["reserved"] is None:
            raise ValueError("No open reservation")
        settle(db, row_id, prompt, output)
        db.execute("UPDATE vision_calls SET result='failed' WHERE id=? AND result='pending'", (row_id,))


def report(owner: str, model: str | None, draft: str | None = None) -> dict[str, Any]:
    now = datetime.now(UTC)
    ceiling = quote(model)
    policy = config.settings.vision_budget
    with database() as db, db:
        db.execute("BEGIN")
        result: dict[str, Any] = {
            "model": model,
            "reservation_nano": ceiling,
            "limits": {},
            "warnings": [],
            "blocked": [],
        }
        for name, limit, amounts, cost in limits(db, now, "", ceiling):
            result["limits"][name] = limit
            if exceeds(limit, amounts, cost):
                result["blocked"].append(name)
            if limit is not None and (amounts["cost_nano"] + amounts["held_nano"]) * 100 >= limit * policy.warn_percent:
                result["warnings"].append(name)
        for name, start in periods(now).items():
            summary = totals(db, "started >= ? AND owner=?", (start, owner))
            summary["average_nano"] = (
                summary["cost_nano"] // summary["scans"]
                if summary["scans"] and not summary["unknown"] and not summary["held_nano"]
                else None
            )
            result[name] = summary
        where, params = ("owner=? AND draft=?", (owner, draft)) if draft else ("owner=?", (owner,))
        if draft:
            result["card"] = totals(db, where, params)
        result["recent"] = [
            dict(row)
            for row in db.execute(
                f"""
            SELECT id,draft,action,started,model,photos,attempt,basis,reserved,cost,
                input_tokens,output_tokens,elapsed_ms,result
            FROM vision_calls WHERE {where} ORDER BY id DESC LIMIT 50""",
                params,
            )
        ]
        return result
