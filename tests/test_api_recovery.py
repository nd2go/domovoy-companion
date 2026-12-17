"""Check paid request recovery without network access."""

import asyncio
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from homebox_companion.ai import llm, vision_profiles
from homebox_companion.ai import vision_budget as budget
from homebox_companion.ai.vision_backend import LiteLLMBackend, run_vision
from homebox_companion.ai.vision_contract import VisionBackendError, VisionRequest
from homebox_companion.core import config, persistent_settings
from server.services import draft_store as store
from server.services.api_recovery import Recovery

RESULT = {"items": [{"name": "Boots", "size": "42"}]}
PROFILE = "test-profile"
DRAFT = str(uuid4())
SCOPE = "test-collection-alice"


@pytest.fixture
def provider(tmp_path, monkeypatch):
    monkeypatch.setattr(persistent_settings, "DATA_DIR", tmp_path)
    root = tmp_path / "drafts"
    for name, value in (
        ("ROOT", root),
        ("DB", root / "drafts.sqlite3"),
        ("PHOTOS", root / "photos"),
        ("DERIVED", root / "derived"),
    ):
        monkeypatch.setattr(store, name, value)
    store.create(DRAFT, SCOPE, "alice", "dev", "local", "shelf")
    photo = tmp_path / "input"
    photo.write_bytes(b"test")
    store.add_photo(
        DRAFT, SCOPE, "overview", photo, "boots.png", "image/png", 4, hashlib.sha256(b"test").hexdigest(), 20
    )
    store.update(DRAFT, SCOPE, 0, {"note": "keep"})
    monkeypatch.setattr(config.settings, "vision_budget", config.VisionBudget())
    profile = SimpleNamespace(credentials=SimpleNamespace(api_key="mock", model="model"), revision=PROFILE)
    monkeypatch.setattr(vision_profiles, "resolve_vision_profile", lambda: profile)
    router = SimpleNamespace(acompletion=AsyncMock(return_value=RESULT))

    async def dispatch(*args, **kwargs):
        scan = budget.active.get()
        assert scan
        with store.connection() as db:
            assert db.execute("SELECT state FROM operations WHERE id LIKE 'api:%'").fetchone()
        return await scan.dispatch(router, {})

    monkeypatch.setattr(llm, "_litellm_vision_completion", dispatch)
    return router.acompletion


async def detect(retry=None, image="dGVzdA==", scope=SCOPE):
    bind = Recovery(DRAFT, scope, PROFILE, "detect", retry)
    token = budget.card.set(budget.Card("alice", DRAFT, "detect", bind))
    try:
        request = VisionRequest(
            backend="litellm",
            system_prompt="private system",
            user_prompt="private user",
            expected_keys=["items"],
            image_data_uris=["data:image/png;base64," + image],
        )
        return await run_vision(request, LiteLLMBackend(), None)
    finally:
        budget.card.reset(token)


@pytest.mark.asyncio
async def test_double_submit_reload_and_confirmed_save(provider):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def pause(**kwargs):
        entered.set()
        await release.wait()
        return RESULT

    provider.side_effect = pause
    task = asyncio.create_task(detect())
    try:
        await asyncio.wait_for(entered.wait(), 3)
        with pytest.raises(VisionBackendError) as busy:
            await detect()
        assert busy.value.reason == "api_busy"
    finally:
        release.set()
        await task
    store.update(DRAFT, SCOPE, 1, {"note": "keep"})
    assert await detect() == RESULT
    assert provider.await_count == 1
    with pytest.raises(VisionBackendError):
        await detect(scope="other")
    with store.connection() as db:
        state = db.execute("SELECT state FROM operations").fetchone()[0]
        assert "private" not in state and "dGVzdA==" not in state
        db.execute("INSERT INTO operations VALUES(?, 'confirmed', 2, ?)", (DRAFT, '{"complete":true}'))
    with pytest.raises(VisionBackendError) as saved:
        await detect()
    assert saved.value.reason == "draft_changed"
    assert provider.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", [TimeoutError(), RuntimeError("quota"), {"unexpected": True}, asyncio.CancelledError()]
)
async def test_unknown_survives_restart_and_requires_fresh_consent(provider, failure):
    provider.side_effect = [failure, TimeoutError(), RESULT]
    with pytest.raises((VisionBackendError, asyncio.CancelledError)):
        await detect()
    with pytest.raises(VisionBackendError) as first:
        await detect()
    assert first.value.reason == "api_unknown" and first.value.retry_id
    with pytest.raises(VisionBackendError):
        await detect(first.value.retry_id, image="YQ==")
    assert provider.await_count == 1
    with pytest.raises(VisionBackendError):
        await detect(first.value.retry_id)
    with pytest.raises(VisionBackendError) as second:
        await detect(first.value.retry_id)
    assert first.value.retry_id != second.value.retry_id
    assert provider.await_count == 2
    assert await detect(second.value.retry_id) == RESULT
    assert await detect() == RESULT
    assert provider.await_count == 3
    assert store.read(DRAFT, SCOPE)["state"] == {"note": "keep"}
    assert store.photo_path(DRAFT, SCOPE, "overview")[0].read_bytes() == b"test"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["revision", "collection", "profile"])
async def test_reject_late_result(provider, change, monkeypatch):
    async def edit(**kwargs):
        if change == "revision":
            store.update(DRAFT, SCOPE, 1, {"note": "new"})
        elif change == "profile":
            monkeypatch.setattr(vision_profiles, "resolve_vision_profile", lambda: SimpleNamespace(revision="another"))
        else:
            with store.connection() as db:
                db.execute("UPDATE drafts SET scope='other'")
        return RESULT

    provider.side_effect = edit
    with pytest.raises(VisionBackendError) as error:
        await detect()
    assert error.value.reason in {"draft_changed", "profile_changed"}
    assert provider.await_count == 1
    with store.connection() as db:
        assert "Boots" not in db.execute("SELECT state FROM operations").fetchone()[0]


@pytest.mark.asyncio
async def test_local_rejection_and_image_change(provider, monkeypatch):
    monkeypatch.setattr(config.settings.vision_budget, "day_nano", 1)
    with pytest.raises(VisionBackendError) as error:
        await detect()
    assert error.value.reason == "budget"
    provider.assert_not_awaited()
    monkeypatch.setattr(config.settings, "vision_budget", config.VisionBudget())
    assert await detect() == RESULT
    assert await detect(image="YQ==") == RESULT
    assert provider.await_count == 2
