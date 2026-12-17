"""Exercise API budget checks without provider credentials."""

import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from homebox_companion.ai import vision_budget as budget
from homebox_companion.ai.vision_contract import VisionBackendError
from homebox_companion.core import config, llm_router, persistent_settings

PRICE = dict(model="fixture", input_nano=1, output_nano=4, max_input=100, max_output=25)


@pytest.fixture(autouse=True)
def policy(tmp_path, monkeypatch):
    monkeypatch.setattr(persistent_settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(
        config.settings, "vision_budget", config.VisionBudget(price=config.VisionPrice.model_validate(PRICE))
    )
    token = budget.card.set(budget.Card("alice", "card", "correct"))
    yield config.settings.vision_budget
    budget.card.reset(token)


def current_scan():
    current = budget.active.get()
    assert current is not None
    return current


def answer(content='{"items":[]}'):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
    )


def mock_router(monkeypatch, *results):
    module = importlib.import_module("homebox_companion.ai.json_completion")
    router = SimpleNamespace(acompletion=AsyncMock(side_effect=results))
    monkeypatch.setattr(module, "get_router", lambda: router)
    monkeypatch.setattr(module, "is_rate_limiting_enabled", lambda: False)
    return module, router


@pytest.mark.asyncio
async def test_real_json_repair_and_card_report(policy, monkeypatch, tmp_path):
    module, router = mock_router(monkeypatch, answer("bad"), answer())
    policy.request_nano = 230
    policy.day_nano = 250
    with budget.scan("fixture", 3):
        assert await module.json_completion([{"role": "user", "content": "SECRET_IMAGE"}], expected_keys=["items"]) == {
            "items": []
        }
    assert router.acompletion.await_count == 2
    for call in router.acompletion.await_args_list:
        assert call.kwargs["num_retries"] == call.kwargs["max_retries"] == 0
        assert call.kwargs["fallbacks"] == []
    view = budget.report("alice", "fixture", "card")
    assert view["day"] == view["month"]
    assert view["day"]["scans"] == 1 and view["day"]["calls"] == 2
    assert view["day"]["average_nano"] == view["card"]["cost_nano"] == 60
    assert view["day"]["held_nano"] == 0 and view["blocked"] == ["day"]
    assert [r["attempt"] for r in view["recent"]] == [1, 0]
    assert all(r["action"] == "correct" and r["photos"] == 3 and r["input_tokens"] == 10 for r in view["recent"])
    assert not budget.report("bob", "fixture", "card")["recent"]
    assert b"SECRET_IMAGE" not in (tmp_path / "drafts" / "drafts.sqlite3").read_bytes()


@pytest.mark.asyncio
async def test_no_room_for_repair(monkeypatch, policy):
    module, router = mock_router(monkeypatch, answer("bad"), answer())
    policy.request_nano = 229
    with pytest.raises(VisionBackendError) as error, budget.scan("fixture", 1):
        await module.json_completion([{"role": "user", "content": "test"}], expected_keys=["items"])
    assert error.value.reason == "budget"
    assert router.acompletion.await_count == 1
    assert budget.report("alice", "fixture")["day"]["failures"] == 1


@pytest.mark.asyncio
async def test_admission_timeout_restart_and_reconcile(policy):
    policy.month_nano = 200
    started = asyncio.Event()
    release = asyncio.Event()

    async def timeout(**kwargs):
        started.set()
        await release.wait()
        raise TimeoutError

    router = SimpleNamespace(acompletion=timeout)

    async def send():
        with budget.scan("fixture", 2):
            await current_scan().dispatch(router, {})

    task = asyncio.create_task(send())
    await asyncio.wait_for(started.wait(), 5)
    try:
        with pytest.raises(VisionBackendError) as error:
            await send()
        assert error.value.reason == "api_busy"
    finally:
        release.set()
        with pytest.raises(TimeoutError):
            await task
    report = budget.report("alice", "fixture")
    assert report["month"]["held_nano"] == 200 and report["warnings"] == ["month"]
    assert report["recent"][0]["result"] == "timeout"
    with pytest.raises(VisionBackendError) as error:
        await send()
    assert error.value.reason == "budget"
    budget.reconcile(report["recent"][0]["id"], 10, 5)
    with pytest.raises(ValueError):
        budget.reconcile(report["recent"][0]["id"], 0, 0)
    assert budget.report("alice", "fixture")["month"]["cost_nano"] == 30
    assert budget.report("alice", "fixture")["month"]["held_nano"] == 0


@pytest.mark.parametrize("limit", ["request_nano", "day_nano", "month_nano"])
def test_unknown_price_and_zero_limit(policy, limit):
    setattr(policy, limit, 0)
    for model in ["fixture", "other"]:
        with pytest.raises(VisionBackendError) as error, budget.scan(model, 1):
            current_scan().reserve()
        assert error.value.reason == "budget"
    setattr(policy, limit, 5000)
    with pytest.raises(VisionBackendError), budget.scan("other", 1):
        current_scan().reserve()
    assert budget.report("alice", "fixture")["recent"] == []


def test_disabled_and_missing_usage(policy):
    with budget.scan("other", 1):
        current_scan().reserve()
    view = budget.report("alice", "other")
    assert view["day"]["unknown"] == 1
    assert view["reservation_nano"] is None and view["day"]["average_nano"] is None
    policy.day_nano = 500
    assert budget.report("alice", "fixture")["blocked"] == ["day"]


def test_bad_server_price():
    with pytest.raises(ValidationError):
        config.VisionBudget(day_nano=-1)
    with pytest.raises(ValidationError):
        config.VisionPrice.model_validate(PRICE | {"output_nano": 0})


def test_api_router_excludes_fallback_and_preserves_chat(monkeypatch):
    creds = SimpleNamespace(model="fixture", api_key="", api_base=None, profile_name="fixture")
    router = {}
    monkeypatch.setattr(llm_router, "Router", lambda **kw: router.update(kw))
    monkeypatch.setattr(llm_router, "_vision_router", None)
    monkeypatch.setattr(llm_router, "_router_revision", None)
    chat = llm_router._router
    profile = SimpleNamespace(revision="test", credentials=creds, fallback=object())
    llm_router._get_profile_router(profile)
    assert router["num_retries"] == 0 and router["fallbacks"] == []
    assert len(router["model_list"]) == 1
    assert llm_router._router is chat


def test_missing_usage_after_process_exit(policy, tmp_path):
    import os
    import subprocess
    import sys

    policy.day_nano = 200
    with budget.scan("fixture", 1):
        row_id = current_scan().reserve()
        with pytest.raises(VisionBackendError):
            budget.reconcile(row_id, 0, 0)
    script = """
import sys
from pathlib import Path
from homebox_companion.ai import vision_budget
from homebox_companion.core import persistent_settings
persistent_settings.DATA_DIR = Path(sys.argv[1])
view = vision_budget.report("alice","fixture")
assert view["day"]["held_nano"] == 200 and view["blocked"] == ["day"]
"""
    subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        check=True,
        env={**os.environ, "HBC_VISION_BUDGET": policy.model_dump_json()},
    )
    budget.reconcile(row_id, 0, 0)
    assert budget.report("alice", "fixture")["day"]["held_nano"] == 0


@pytest.mark.asyncio
async def test_usage_endpoint_only_reports_verified_owner():
    from uuid import uuid4

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from server.api.tools.vision import router
    from server.dependencies import get_verified_gateway

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_verified_gateway] = lambda: SimpleNamespace(
        access=SimpleNamespace(identity_scope="alice")
    )
    draft = str(uuid4())
    budget.Scan("first", "fixture", 2, budget.Card("alice", draft, "detect")).reserve()
    budget.Scan("second", "fixture", 2, budget.Card("bob", draft, "detect")).reserve()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/usage", params={"draft_id": draft})
        assert response.status_code == 200
        assert response.json()["card"]["held_nano"] == 200
        assert len(response.json()["recent"]) == 1
        assert (await client.get("/usage", params={"draft_id": "bad"})).status_code == 422
