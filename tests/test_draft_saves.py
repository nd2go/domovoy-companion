"""Interruption, replay and identity checks for draft confirmation."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from homebox_companion.core.config import Settings
from homebox_companion.core.exceptions import HomeboxTimeoutError
from server.api.drafts import DraftScope, verified_scope
from server.app import create_app
from server.dependencies import get_gateway, get_verified_gateway
from server.services import draft_store


@pytest.fixture
def case(tmp_path, monkeypatch):
    for name, path in (("ROOT", "drafts"), ("DB", "drafts/data.db"), ("PHOTOS", "originals"), ("DERIVED", "derived")):
        monkeypatch.setattr(draft_store, name, tmp_path / path)
    scope = DraftScope("a", "owner", "dev", "installation", "collection")
    draft_id, parent, entity_id, tag = (str(uuid4()) for _ in range(4))
    draft_store.create(draft_id, scope.key, scope.owner, scope.environment, scope.instance, scope.collection)
    current = {
        "id": entity_id,
        "name": "Box contents",
        "quantity": 1,
        "parent": {"id": parent},
        "locationId": str(uuid4()),
        "tags": [{"id": tag}],
        "warrantyDetails": "Keep warranty",
        "fields": [{"name": "prior", "id": str(uuid4()), "type": "number", "numberValue": 123}],
    }
    gateway = MagicMock()
    gateway.create_item = AsyncMock(return_value={"id": entity_id})
    gateway.get_item = AsyncMock(return_value=current)
    gateway.list_items = AsyncMock(return_value={"items": [current]})
    gateway.update_item = AsyncMock()
    item = {"name": current["name"], "parent_id": parent, "tag_ids": [tag]}
    body = {"operation_id": str(uuid4()), "revision": 0, "items": [item]}
    url = f"/api/drafts/{draft_id}/save"
    active = [scope]

    def start():
        app = create_app(Settings(_env_file=None, homebox_api_key=SecretStr("hb_test"), disable_update_check=True))
        app.dependency_overrides[verified_scope] = lambda: active[0]
        app.dependency_overrides[get_gateway] = lambda: gateway
        app.dependency_overrides[get_verified_gateway] = lambda: gateway
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"X-Companion-Request": "1"}
        )

    return SimpleNamespace(start=start, gateway=gateway, body=body, url=url, active=active, entity=current)


def change_box(box, revision, action="select"):
    return {"operation_id": str(uuid4()), "action": action, "revision": revision, "box_id": box}


@pytest.mark.asyncio
async def test_box_binding_replay_and_recovery(case):
    from server.services import area_store, packing_store, progress_store

    box = case.body["items"][0]["parent_id"]
    other, draft, second = (str(uuid4()) for _ in range(3))
    case.gateway.get_item.side_effect = lambda key: case.entity if key == case.entity["id"] else {"id": key}
    path = "/api/packing"
    url = "/api/drafts/" + draft
    select = change_box(box, 0)
    async with case.start() as client:
        assert (await client.get(path)).json()["revision"] == 0
        selected = (await client.post(path, json=select)).json()
        assert selected["revision"] == 1
        assert (await client.post("/api/drafts", json={"id": draft})).json()["packing"]["box_id"] == box
        assert (await client.post(path, json=change_box(other, 1))).status_code == 200
        assert (await client.post("/api/drafts", json={"id": draft})).json()["packing"]["box_id"] == box
        assert (await client.post("/api/drafts", json={"id": second})).json()["packing"]["box_id"] == other
        assert (await client.post("/api/drafts", json={"id": str(uuid4()), "packing_session": None})).status_code == 409
        assert (
            await client.post("/api/drafts", json={"id": str(uuid4()), "packing_session": str(uuid4())})
        ).status_code == 409
        assert (await client.post("/api/drafts", json={"id": draft, "packing_session": selected["session_id"]})).json()[
            "packing"
        ]["box_id"] == box
        assert (await client.post(path, json=change_box(box, 1))).status_code == 409
        assert (await client.post(path, json=select | {"box_id": other})).status_code == 409
    async with case.start() as client:
        state = (await client.get(path)).json()
        assert state["box_id"] == other and state["blockers"] == [{"draft_id": second, "status": "draft"}]
        assert (await client.get(url)).json()["packing"]["box_id"] == box
        events = progress_store.snapshots("a")
        assert progress_store.state(events[box]) == progress_store.state(events[other]) == "needs_review"
        assert not progress_store.snapshots("another")
        assert (await client.post(path, json=change_box(box, 2))).json()["session_id"] == selected["session_id"]
        finish = change_box(box, 3, "finish")
        blocked = await client.post(path, json=finish)
        assert blocked.status_code == 409 and blocked.json()["detail"]["blockers"][0]["draft_id"] == draft
        item = case.body["items"][0]
        item["parent_id"] = other
        assert (await client.post(url + "/save", json=case.body)).status_code == 409
        case.gateway.create_item.assert_not_awaited()
        item.pop("parent_id")
        case.gateway.get_item.side_effect = lambda key: {"id": key}
        partial = (await client.post(url + "/save", json=case.body)).json()
        assert not partial["complete"]
        blocked = await client.post(path, json=finish)
        blocker = blocked.json()["detail"]["blockers"][0]
        assert blocker["status"] == "incomplete" and blocker["operation_id"] == case.body["operation_id"]
        area = area_store.inspect_area("a", "office", {box: "Box 2"})
        assert area["blockers"] == [{"box_id": box, "name": "Box 2", **blocker}]
        case.gateway.get_item.side_effect = lambda key: case.entity if key == case.entity["id"] else {"id": key}
        assert (await client.post(url + "/save", json=case.body)).json()["complete"]
        assert case.gateway.create_item.await_count == 1
        assert case.gateway.create_item.await_args.args[0].parent_id == box
        assert (await client.delete(url)).status_code == 204
        case.entity["parent"]["id"] = other
        assert (await client.post(path, json=finish)).status_code == 409
        case.entity["parent"]["id"] = box
        closed = (await client.post(path, json=finish)).json()
        assert closed["closed"] and closed["confirmed_ids"] == [case.entity["id"]]
        assert not area_store.inspect_area("a", "office", {box: "Box 2"})["blockers"]
        assert (await client.post(path, json=finish)).json() == closed
        previous = case.gateway.get_item.side_effect
        case.gateway.get_item.side_effect = lambda key: {"id": key, "archived": True}
        snapshot = await client.get(path)
        assert snapshot.status_code == 200 and snapshot.json()["closed"]
        assert (await client.post(path, json=change_box(box, 4, "reopen"))).status_code == 409
        case.gateway.get_item.side_effect = previous
        assert (await client.post(path, json=change_box(box, 4))).status_code == 409
        reopened = (await client.post(path, json=change_box(box, 4, "reopen"))).json()
        assert reopened["revision"] == 5 and not reopened["closed"]
        assert progress_store.state(progress_store.snapshots("a")[box]) == "recount_required"
        assert (await client.post(path, json=finish)).json() == closed
        assert (await client.get(path)).json() == reopened
        assert packing_store.state("another")["revision"] == 0
        with draft_store.connection() as db:
            assert db.execute("SELECT COUNT(*) FROM packing_events WHERE action='finish'").fetchone()[0] == 1


def test_new_draft_during_finish_prevents_completion(case):
    from server.services import packing_store

    box = str(uuid4())
    packing_store.commit("a", change_box(box, 0), [])
    finish = change_box(box, 1, "finish")
    _, verified = packing_store.prepare("a", finish)
    draft = str(uuid4())
    draft_store.create(draft, "a", "owner", "dev", "installation", "collection")
    with pytest.raises(packing_store.Conflict):
        packing_store.commit("a", finish, verified)
    assert packing_store.state("a")["blockers"][0]["draft_id"] == draft


@pytest.mark.asyncio
async def test_simultaneous_confirmation_and_replay(case):
    entered, finish = asyncio.Event(), asyncio.Event()

    async def delay(payload):
        entered.set()
        await finish.wait()
        return {"id": case.entity["id"]}

    case.gateway.create_item.side_effect = delay
    async with case.start() as client:
        ongoing = asyncio.create_task(client.post(case.url, json=case.body))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            other = await client.post(case.url, json=case.body)
            assert other.json()["operation_id"] == case.body["operation_id"]
            assert not other.json()["complete"]
            assert (await client.delete(case.url.removesuffix("/save"))).status_code == 409
            conflict = {**case.body, "items": [{"name": "A different confirmation"}]}
            assert (await client.post(case.url, json=conflict)).status_code == 409
        finally:
            finish.set()
        done = (await ongoing).json()
        assert done["complete"]
        assert (await client.get(case.url)).json() == done
        assert (await client.post(case.url, json=case.body)).json() == done
        case.gateway.create_item.assert_awaited_once()


@pytest.mark.asyncio
async def test_restart_requires_current_decision_and_verified_scope(case):
    case.gateway.create_item.side_effect = HomeboxTimeoutError("Lost response")
    async with case.start() as client:
        first = (await client.post(case.url, json=case.body)).json()
        assert first["rows"][0]["status"] == "uncertain"
    decision = {
        "operation_id": case.body["operation_id"],
        "revision": 0,
        "attempt": first["rows"][0]["attempt"],
        "action": "create_new",
    }
    url = case.url + "/0/resolve"
    async with case.start() as client:
        assert (await client.post(case.url, json=case.body)).json() == first
        assert (await client.post(url, json={**decision, "action": "defer"})).json() == first
        assert (await client.post(url, json={**decision, "revision": 1})).status_code == 409
        candidate = (await client.get(case.url + "/0/candidates")).json()[0]
        case.entity["quantity"] = 2
        assert (await client.get(case.url + "/0/candidates")).json() == []
        link = {**decision, "action": "link", "entity_id": candidate["id"], "fingerprint": candidate["fingerprint"]}
        assert (await client.post(url, json=link)).status_code == 409
        case.entity.update(quantity=1, notes="Changed after selection")
        assert (await client.post(url, json=link)).status_code == 409
        case.gateway.create_item.assert_awaited_once()
        again = (await client.post(url, json=decision)).json()
        assert again["rows"][0]["attempt"] != decision["attempt"]
        assert (await client.post(url, json=decision)).status_code == 409
        case.active[0] = DraftScope("peer", "other", "dev", "installation", "collection")
        assert (await client.get(case.url)).status_code == 404
        assert (await client.post(case.url, json=case.body)).status_code == 404
        assert (await client.get(case.url + "/0/candidates")).status_code == 404
        assert (await client.post(url, json=decision)).status_code == 404
        assert case.gateway.create_item.await_count == 2


@pytest.mark.asyncio
async def test_lost_update_response_preserves_fields_and_skips_another_put(case):
    case.body["items"][0].update(manufacturer="Factory", custom_fields={"new": "kept"})

    async def updated(entity_id, payload):
        assert entity_id == case.entity["id"]
        assert payload["parentId"] == case.entity["parent"]["id"]
        assert payload["locationId"] == case.entity["locationId"]
        assert payload["tagIds"] == [case.entity["tags"][0]["id"]]
        assert payload["warrantyDetails"] == "Keep warranty"
        assert payload["fields"][0] == case.entity["fields"][0]
        assert payload["fields"][1]["textValue"] == "kept"
        case.entity.update(manufacturer=payload["manufacturer"], fields=payload["fields"])
        raise HomeboxTimeoutError("Lost PUT response")

    case.gateway.update_item.side_effect = updated
    async with case.start() as client:
        first = (await client.post(case.url, json=case.body)).json()
        assert first["rows"][0]["status"] == "incomplete"
        assert first["rows"][0]["entity_id"] == case.entity["id"]
        assert (await client.post(case.url, json=case.body)).json()["complete"]
    case.gateway.create_item.assert_awaited_once()
    case.gateway.update_item.assert_awaited_once()
    case.gateway.delete_item.assert_not_called()


@pytest.mark.asyncio
async def test_second_language_survives_replay_without_another_item(case):
    values = {
        "domovoy.text.v1": "ru",
        "domovoy.name.ru": "Содержимое коробки",
        "domovoy.description.ru": "Ключи",
        "owner": "keep",
    }
    case.body["items"][0]["custom_fields"] = values

    async def updated(entity_id, payload):
        assert entity_id == case.entity["id"]
        assert payload["fields"][0] == case.entity["fields"][0]
        case.entity.update(fields=payload["fields"])

    case.gateway.update_item.side_effect = updated
    async with case.start() as client:
        response = await client.post(case.url, json=case.body)
        assert response.status_code == 200 and response.json()["complete"]
        assert (await client.post(case.url, json=case.body)).json() == response.json()
        assert {field["name"]: field["textValue"] for field in case.entity["fields"][1:]} == values
    case.gateway.create_item.assert_awaited_once()
    case.gateway.update_item.assert_awaited_once()


@pytest.mark.asyncio
async def test_translation_does_not_replace_an_existing_field(case):
    case.body["items"][0]["custom_fields"] = {"domovoy.text.v1": "ru", "domovoy.name.ru": "Новое"}
    case.entity["fields"].append(
        {"name": "domovoy.name.ru", "id": str(uuid4()), "type": "text", "textValue": "Исходное"}
    )
    async with case.start() as client:
        assert (await client.post(case.url, json=case.body)).status_code == 409
        assert (await client.post(case.url, json=case.body)).status_code == 409
    case.gateway.create_item.assert_awaited_once()
    case.gateway.update_item.assert_not_awaited()
    case.gateway.delete_item.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        {"domovoy.text.v1": "fr", "domovoy.name.en": "Shoes"},
        {"domovoy.text.v1": "en"},
        {"domovoy.text.v1": "ru", "domovoy.name.ru": " "},
        {"domovoy.text.v1": "ru", "domovoy.name.ru": "Я" * 256},
        {"domovoy.text.v1": "en", "domovoy.description.en": "a" * 501},
        {"domovoy.text.v1": "ru", "domovoy.description.ru": "Ключ", "domovoy.name.en": "Tool"},
        {"domovoy.text.v1": "en", "domovoy.name.en": "Tape", "Domovoy.Name.En": "Other"},
    ],
)
async def test_invalid_language_fields_stop_before_creation(case, value):
    case.body["items"][0]["custom_fields"] = value
    async with case.start() as client:
        assert (await client.post(case.url, json=case.body)).status_code == 422
    case.gateway.create_item.assert_not_awaited()


@pytest.mark.asyncio
async def test_photo_recovery_can_distinguish_a_confirmed_draft(case):
    async with case.start() as client:
        assert (await client.get("/api/drafts")).json()[0]["confirmed"] is False
        assert (await client.post(case.url, json=case.body)).json()["complete"]
        assert (await client.get("/api/drafts")).json()[0]["confirmed"] is True


@pytest.mark.asyncio
async def test_validation_precedes_mutation(case):
    async with case.start() as client:
        assert (await client.post(case.url, json={**case.body, "revision": 2})).status_code == 409
        assert (await client.post(case.url, json={**case.body, "items": case.body["items"] * 51})).status_code == 422
        case.body["items"][0]["parent_id"] = "../groups"
        assert (await client.post(case.url, json=case.body)).status_code == 422
        assert (await client.get(case.url)).status_code == 404
        case.gateway.create_item.assert_not_awaited()


@pytest.mark.asyncio
async def test_concurrent_confirmation_before_first_commit(case, monkeypatch):
    entered, finish = asyncio.Event(), asyncio.Event()

    async def preflight(*args):
        entered.set()
        await finish.wait()

    monkeypatch.setattr("server.api.saves.check_submission", preflight)
    async with case.start() as client:
        ongoing = asyncio.create_task(client.post(case.url, json=case.body))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            other = await client.post(case.url, json=case.body)
            assert other.status_code == 202
            assert other.json()["status"] == "confirming"
            case.gateway.create_item.assert_not_awaited()
        finally:
            finish.set()
        assert (await ongoing).json()["complete"]
        case.gateway.create_item.assert_awaited_once()


@pytest.mark.asyncio
async def test_missing_identity_is_never_an_automatic_retry(case):
    case.gateway.create_item.return_value = {"id": "../entities"}
    async with case.start() as client:
        failed = (await client.post(case.url, json=case.body)).json()
        assert failed["rows"][0]["status"] == "uncertain"
        assert (await client.post(case.url, json=case.body)).json() == failed
        case.gateway.get_item.assert_not_awaited()
        case.gateway.create_item.assert_awaited_once()


async def _select_photos(case, client, count):
    from pathlib import Path

    original = Path(__file__).with_name("assets").joinpath("multi_item_single_image.jpg").read_bytes()
    photos = [{"photo_id": str(uuid4())} for _ in range(count)]
    for index, selection in enumerate(photos):
        url = case.url.removesuffix("/save") + "/photos/" + selection["photo_id"]
        data = (
            original
            if index == 0
            else Path(__file__).with_name("assets").joinpath("single_item_multi_image_2.jpg").read_bytes()
        )
        response = await client.put(url, files={"file": ("sample.jpg", data, "image/jpeg")})
        assert response.status_code == 200
    case.body["photos"] = [photos]
    case.entity["attachments"] = []
    case.gateway.attachment_matches = AsyncMock(return_value=True)
    return original


def _attach(case):
    entry = {"id": str(uuid4()), "title": "sample.jpg", "type": "photo", "primary": not case.entity["attachments"]}
    case.entity["attachments"].append(entry)
    return entry["id"]


@pytest.mark.asyncio
async def test_concurrent_photo_save_retries_only_the_rejected_upload(case):
    from homebox_companion.core.exceptions import HomeboxAPIError

    entered, finish = asyncio.Event(), asyncio.Event()
    calls = []

    async def upload(**kwargs):
        calls.append(kwargs["item_id"])
        if len(calls) == 1:
            entered.set()
            await finish.wait()
        if len(calls) == 2:
            raise HomeboxAPIError("Upload failed", context={"status_code": 500, "upload_rejected": True})
        _attach(case)

    case.gateway.upload_attachment = AsyncMock(side_effect=upload)
    async with case.start() as client:
        original = await _select_photos(case, client, 2)
        task = asyncio.create_task(client.post(case.url, json=case.body))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            other = (await client.post(case.url, json=case.body)).json()
            assert other["rows"][0]["photos"][0]["status"] == "uncertain"
            assert len(calls) == 1
        finally:
            finish.set()
        result = (await task).json()
        assert not result["complete"]
        assert [p["status"] for p in result["rows"][0]["photos"]] == ["verified", "rejected"]
        assert (await client.post(case.url, json={**case.body, "photos": [[]]})).status_code == 409
        assert (await client.post(case.url, json={**case.body, "photos": None})).status_code == 409
    async with case.start() as client:
        done = (await client.post(case.url, json=case.body)).json()
        assert done["complete"] and done["rows"][0]["primary"] == "verified"
        assert (await client.post(case.url, json=case.body)).json() == done
        assert calls == [case.entity["id"]] * 3
        assert len(case.entity["attachments"]) == 2
        for index, photo in enumerate(done["rows"][0]["photos"]):
            url = case.url.removesuffix("/save") + "/photos/" + photo["photo_id"] + "/original"
            content = (await client.get(url)).content
            assert (
                content == case.gateway.upload_attachment.await_args_list[0 if index == 0 else 2].kwargs["file_bytes"]
            )
            assert (content == original) == (index == 0)
        case.gateway.create_item.assert_awaited_once()


@pytest.mark.asyncio
async def test_ambiguous_photo_needs_fresh_explicit_decision(case):
    async def upload(**kwargs):
        _attach(case)
        _attach(case)
        raise HomeboxTimeoutError("Lost upload response")

    case.gateway.upload_attachment = AsyncMock(side_effect=upload)
    async with case.start() as client:
        await _select_photos(case, client, 1)
        assert not (await client.post(case.url, json=case.body)).json()["complete"]
    async with case.start() as client:
        second = (await client.post(case.url, json=case.body)).json()
        photo = second["rows"][0]["photos"][0]
        assert photo["status"] == "uncertain"
        assert len(photo["candidates"]) == 2
        decision = {
            "operation_id": case.body["operation_id"],
            "revision": 0,
            "attempt": photo["attempt"],
            "action": "retry",
        }
        url = case.url + "/0/photos/" + photo["photo_id"] + "/resolve"
        assert (await client.post(url, json=decision)).status_code == 409
        decision.update(action="link", attachment_id=case.entity["attachments"][0]["id"])
        assert (await client.post(url, json={**decision, "attempt": str(uuid4())})).status_code == 409
        case.gateway.attachment_matches.return_value = False
        assert (await client.post(url, json=decision)).status_code == 409
        case.gateway.attachment_matches.return_value = True
        assert (await client.post(url, json=decision)).status_code == 200
        assert (await client.post(url, json=decision)).status_code == 409
        assert (await client.post(case.url, json=case.body)).json()["complete"]
        case.gateway.upload_attachment.assert_awaited_once()
        case.gateway.create_item.assert_awaited_once()


@pytest.mark.asyncio
async def test_same_bytes_under_different_ids_cannot_duplicate_one_attachment(case):
    async with case.start() as client:
        original = await _select_photos(case, client, 1)
        other = str(uuid4())
        url = case.url.removesuffix("/save") + "/photos/" + other
        assert (await client.put(url, files={"file": ("again.jpg", original, "image/jpeg")})).status_code == 200
        case.body["photos"][0].append({"photo_id": other})
        response = await client.post(case.url, json=case.body)
        assert response.status_code == 422 and "repeated photo" in response.text
        case.gateway.create_item.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_draft_photo_and_duplicate_ids_precede_creation(case):
    async with case.start() as client:
        await _select_photos(case, client, 1)
        for selection, status in (
            ([[{"photo_id": str(uuid4())}]], 404),
            ([case.body["photos"][0] * 2], 422),
            ([], 422),
        ):
            assert (await client.post(case.url, json={**case.body, "photos": selection})).status_code == status
        case.gateway.create_item.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("late", [True, False])
async def test_no_match_after_interruption_never_repeats_without_a_decision(case, late):
    case.gateway.upload_attachment = AsyncMock(side_effect=HomeboxTimeoutError("Lost response"))
    async with case.start() as client:
        await _select_photos(case, client, 1)
        await client.post(case.url, json=case.body)
        result = (await client.post(case.url, json=case.body)).json()
        photo = result["rows"][0]["photos"][0]
        assert photo["status"] == "uncertain" and photo["candidates"] == []
        case.gateway.upload_attachment.assert_awaited_once()
        url = case.url + "/0/photos/" + photo["photo_id"] + "/resolve"
        decision = {
            "operation_id": case.body["operation_id"],
            "revision": 0,
            "attempt": photo["attempt"],
            "action": "retry",
        }
        assert (await client.post(url, json=decision)).status_code == 200
        assert (await client.post(url, json=decision)).status_code == 409
        if late:
            _attach(case)
        result = (await client.post(case.url, json=case.body)).json()
        assert result["complete"] is late
        assert case.gateway.upload_attachment.await_count == (1 if late else 2)
        case.gateway.create_item.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancel_between_upload_and_receipt_reuses_the_matching_derived_photo(case):
    import hashlib
    from pathlib import Path

    uploaded = asyncio.Event()
    sent = []

    async def upload(**kwargs):
        sent.append(kwargs["file_bytes"])
        _attach(case)
        uploaded.set()
        await asyncio.Event().wait()

    case.gateway.upload_attachment = AsyncMock(side_effect=upload)
    async with case.start() as client:
        original = await _select_photos(case, client, 1)
        derived = Path(__file__).with_name("assets").joinpath("single_item_single_image.jpg").read_bytes()
        base = case.url.removesuffix("/save")
        result = await client.post(base + "/derived", files={"file": ("thumbnail.jpg", derived, "image/jpeg")})
        assert result.status_code == 200
        selection = case.body["photos"][0][0]
        selection["derived"] = result.json()["checksum"]
        task = asyncio.create_task(client.post(case.url, json=case.body))
        try:
            await asyncio.wait_for(uploaded.wait(), 5)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    async with case.start() as client:
        first = (await client.get(case.url)).json()
        assert first["rows"][0]["photos"][0]["status"] == "uncertain"
        done = (await client.post(case.url, json=case.body)).json()
        assert done["complete"]
        photo = done["rows"][0]["photos"][0]
        assert photo["source_checksum"] == hashlib.sha256(derived).hexdigest()
        assert photo["checksum"] == hashlib.sha256(sent[0]).hexdigest()
        assert sent[0] != original
        assert (await client.get(base + "/photos/" + selection["photo_id"] + "/original")).content == original
        case.gateway.upload_attachment.assert_awaited_once()
        case.gateway.create_item.assert_awaited_once()


@pytest.mark.asyncio
async def test_asset_id_validation_and_replay(case):
    async def updated(entity_id, payload):
        assert entity_id == case.entity["id"]
        assert payload["assetId"] == "032-303"
        case.entity["assetId"] = payload["assetId"]

    case.gateway.update_item.side_effect = updated
    item = case.body["items"][0]
    async with case.start() as client:
        item["asset_id"] = "invalid"
        assert (await client.post(case.url, json=case.body)).status_code == 422
        case.gateway.create_item.assert_not_awaited()
        item["asset_id"] = "32303"
        receipt = (await client.post(case.url, json=case.body)).json()
        assert receipt["complete"] and receipt["items"][0]["asset_id"] == "032-303"
        item["asset_id"] = "032-303"
        assert (await client.post(case.url, json=case.body)).json() == receipt
        case.gateway.create_item.assert_awaited_once()
        case.gateway.update_item.assert_awaited_once()


@pytest.mark.asyncio
async def test_whole_card_review_needs_current_revision_and_replays_once(case):
    from datetime import datetime

    fields = {"quantity_unit": "pcs", "source_note": "manual", "color": "red"}
    item = case.body["items"][0]
    item.update(reviewed=True, custom_fields=fields)
    updates = []

    async def save(_id, payload):
        updates.append(payload)
        case.entity.update(payload)

    case.gateway.update_item.side_effect = save
    async with case.start() as client:
        for missing in ("quantity_unit", "source_note"):
            item["custom_fields"] = {k: v for k, v in fields.items() if k != missing}
            assert (await client.post(case.url, json=case.body)).status_code == 422
        for key in ("reviewed_at", " Reviewed_At "):
            item["custom_fields"] = {**fields, key: "forged"}
            assert (await client.post(case.url, json=case.body)).status_code == 422
            legacy = {"items": [{"name": "Unverified", "quantity": 1, "custom_fields": {key: "forged"}}]}
            assert (await client.post("/api/items", json=legacy)).status_code == 422
        item["custom_fields"] = fields
        draft = case.url.split("/")[-2]
        draft_store.update(draft, "a", 0, {"color": "blue"})
        assert (await client.post(case.url, json=case.body)).status_code == 409
        case.gateway.create_item.assert_not_awaited()
        fields["color"] = "blue"
        case.body["revision"] = 1
        result = await client.post(case.url, json=case.body)
        assert result.status_code == 200 and result.json()["complete"]
        assert (await client.post(case.url, json=case.body)).json() == result.json()
        assert len(updates) == 1
        actual = {field["name"]: field.get("textValue") for field in updates[0]["fields"]}
        assert all(actual[k] == v for k, v in fields.items())
        assert datetime.fromisoformat(actual["reviewed_at"]).tzinfo
        case.gateway.create_item.assert_awaited_once()


@pytest.mark.asyncio
async def test_unchecked_card_has_no_review_time(case):
    async with case.start() as client:
        assert (await client.post(case.url, json=case.body)).json()["complete"]
    case.gateway.update_item.assert_not_awaited()


@pytest.mark.asyncio
async def test_manual_area_resumes_the_same_photo_after_a_lost_reply(case, monkeypatch):
    from pathlib import Path

    from server.api import areas

    area, box, draft, attachment = (str(uuid4()) for _ in range(4))
    url = f"/api/packing/areas/{area}"
    original = Path(__file__).with_name("assets").joinpath("multi_item_single_image.jpg").read_bytes()
    photos = []

    async def upload(**kwargs):
        assert kwargs["item_id"] == area and kwargs["file_bytes"] == original
        photos.append({"id": attachment, "type": "photo"})
        raise HomeboxTimeoutError("Lost upload reply")

    monkeypatch.setattr(areas, "children", AsyncMock(return_value={box: "Box 2"}))
    case.gateway.upload_attachment = AsyncMock(side_effect=upload)
    case.gateway.attachment_matches = AsyncMock(return_value=True)
    case.gateway.get_item.side_effect = lambda key: {"id": key, "attachments": photos} if key == area else {"id": key}
    async with case.start() as client:
        begin = (await client.post(url + "/start", json={"previous": None})).raise_for_status().json()
        assert (await client.post(url + "/start", json={"previous": None})).json() == begin
        session = begin["history"][0]["session_id"]
        finish = url + "/" + session + "/finish"
        await client.post("/api/packing", json=change_box(box, 0))
        assert (await client.post("/api/drafts", json={"id": draft})).status_code == 201
        rejected = await client.post(finish)
        assert rejected.status_code == 409 and rejected.json()["detail"]["blockers"][0]["draft_id"] == draft
        assert (await client.delete("/api/drafts/" + draft)).status_code == 204
        assert (await client.post("/api/packing", json=change_box(box, 1, "finish"))).status_code == 200
        assert (await client.post(finish, files={"file": ("bad.jpg", original[:20], "image/jpeg")})).status_code == 415
        case.gateway.upload_attachment.assert_not_awaited()
        try:
            result = await client.post(finish, files={"file": ("photo.jpg", original, "image/jpeg")})
            assert result.status_code in {502, 503, 504}
        except HomeboxTimeoutError:
            pass
    async with case.start() as client:
        pending = (await client.get(url)).json()["history"][0]
        assert pending["has_photo"] and pending["finished_at"] is None
        saved = (await client.post(finish)).raise_for_status().json()
        assert saved["attachment_id"] == attachment and saved["entity_id"] == area
        other = await client.post(finish, files={"file": ("other.jpg", b"different", "image/jpeg")})
        assert other.status_code == 409
        assert (await client.post(finish)).json() == saved
        assert (await client.post(url + "/start", json={"previous": None})).status_code == 409
        more = (await client.post(url + "/start", json={"previous": session})).json()["history"]
        assert len(more) == 2 and more[0]["session_id"] != session
        assert more[0]["finished_at"] is None and more[1]["finished_at"] == saved["finished_at"]
        assert (await client.post(finish)).json() == saved
        assert (await client.post(finish.replace(area, str(uuid4())))).status_code == 409
        case.active[0] = DraftScope("other", "owner", "dev", "installation", "other")
        assert (await client.post(finish)).status_code == 409
        assert not (await client.get(url)).json()["history"]
        case.gateway.upload_attachment.assert_awaited_once()


@pytest.mark.asyncio
async def test_gallery_keeps_label_first_and_recovers_cover_changes(case):
    from server.services import gallery

    def update(_entity, payload):
        case.entity["fields"] = payload["fields"]

    def select(_entity, selected, _title):
        for entry in case.entity["attachments"]:
            entry["primary"] = entry["id"] == selected

    case.gateway.upload_attachment = AsyncMock(side_effect=lambda **_: _attach(case))
    case.gateway.update_item.side_effect = update
    case.gateway.set_primary_photo = AsyncMock(side_effect=select)
    url = "/api/inventory/gallery/" + case.entity["id"]
    async with case.start() as client:
        await _select_photos(case, client, 2)
        label, shoe = case.body["photos"][0]
        label.update(role="label", cover=True)
        shoe.update(role="overview", cover=True)
        assert (await client.post(case.url, json=case.body)).status_code == 422
        case.gateway.create_item.assert_not_awaited()
        label["cover"] = False
        shoe["cover"] = False
        receipt = (await client.post(case.url, json=case.body)).json()
        assert receipt["complete"] and receipt["rows"][0]["cover_id"] == shoe["photo_id"]
        a, b = [photo["id"] for photo in case.entity["attachments"]]
        assert case.entity["fields"][0]["numberValue"] == 123
        assert case.entity["fields"][1]["name"] == gallery.FIELD
        assert (await client.post(case.url, json=case.body)).json() == receipt
    async with case.start() as client:
        expected = [{"id": a, "role": "label"}, {"id": b, "role": "overview"}]
        assert (await client.get(url)).json() == {"primary": b, "photos": expected}
        case.gateway.read_photo = AsyncMock(return_value=b"invalid")
        assert (await client.get(f"{url}/{uuid4()}/preview")).status_code == 404
        case.gateway.read_photo.assert_not_awaited()
        assert (await client.get(f"{url}/{a}/preview")).status_code == 415
        change = {"attachment_id": a, "previous": b}
        for _ in range(2):
            assert (await client.put(url + "/cover", json=change)).json() == {"primary": a}
        assert case.gateway.set_primary_photo.await_count == 2
        change.update(attachment_id=str(uuid4()))
        assert (await client.put(url + "/cover", json=change)).status_code == 404
        change.update(attachment_id=b)
        assert (await client.put(url + "/cover", json=change)).status_code == 409
        change.update(previous=a)
        assert (await client.put(url + "/cover", json=change)).json() == {"primary": b}
        assert (await client.get(url)).json() == {"primary": b, "photos": expected}
        assert case.gateway.set_primary_photo.await_count == 3
        assert case.gateway.upload_attachment.await_count == 2
        case.gateway.update_item.assert_awaited_once()
        case.gateway.create_item.assert_awaited_once()


@pytest.mark.asyncio
async def test_stock_reconciles_uncertain_changes_and_rejects_stale_revisions(case):
    from homebox_companion.core.exceptions import HomeboxTimeoutError

    entity = case.entity
    entity["quantity"] = 7
    path = "/api/inventory/stock/" + entity["id"]

    def apply(_key, payload):
        assert payload["warrantyDetails"] == "Keep warranty"
        assert payload["fields"] == entity["fields"]
        entity["quantity"] = payload["quantity"]

    def drop(key, payload):
        apply(key, payload)
        raise HomeboxTimeoutError("Lost acknowledgement")

    case.gateway.update_item.side_effect = drop
    async with case.start() as client:

        async def change():
            status = (await client.get(path)).raise_for_status().json()
            return dict(
                action="consume",
                amount=1,
                revision=status["revision"],
                fingerprint=status["fingerprint"],
                operation_id=str(uuid4()),
            )

        body = await change()
        for value in (8, 0, -1, True, "2", 0.5):
            assert (await client.post(path, json={**body, "amount": value})).status_code == 422
        first = (await client.post(path, json=body)).raise_for_status().json()
        assert first["status"] == "uncertain" and entity["quantity"] == 6
        assert (await client.post(path, json=body)).json() == first
        assert (await client.post(path, json={**body, "amount": 2})).status_code == 409
        fresh = await change()
        assert (await client.post(path, json=fresh)).status_code == 409
        check = dict(operation_id=body["operation_id"], revision=1, fingerprint=fresh["fingerprint"])
        assert (
            await client.post(path + "/reconcile", json={**check, "fingerprint": body["fingerprint"]})
        ).status_code == 409
        actual = (await client.post(path + "/reconcile", json=check)).json()
        assert actual["status"] == "reconciled" and actual["observed"]["quantity"] == 6
        assert (await client.post(path, json={**fresh, "revision": 0})).status_code == 409
        case.gateway.update_item.assert_awaited_once()
        case.gateway.update_item.side_effect = apply
        correction = {**fresh, "action": "recount", "amount": 7}
        assert (await client.post(path, json=correction)).json()["status"] == "confirmed"
        assert (await client.post(path, json=body)).json() == actual
        assert entity["quantity"] == 7 and case.gateway.update_item.await_count == 2
        status = (await client.get(path)).json()
        assert [(e["before"]["quantity"], e["after"]["quantity"]) for e in status["history"]] == [(6, 7), (7, 6)]
        pending = await change()
        entity["name"] = "Different"
        assert (await client.post(path, json=pending)).status_code == 409
        case.active[0] = DraftScope("b", "peer", "dev", "installation", "collection")
        assert (await client.get(path)).json()["history"] == []
        assert (await client.post(path + "/reconcile", json=check)).status_code == 409


@pytest.mark.asyncio
async def test_partial_split_requires_reconciliation_and_does_not_repeat_a_debit(case):
    from homebox_companion.core.exceptions import HomeboxTimeoutError
    from server.services import availability

    item = case.entity
    item["quantity"] = 7
    path = "/api/inventory/stock/" + item["id"]
    target, box = str(uuid4()), str(uuid4())
    items: dict[str, dict] = {item["id"]: item, box: {"id": box}}

    def create(body):
        items[target] = {"id": target, "name": body.name, "parent": {"id": box}, "quantity": body.quantity}
        return {"id": target}

    def update(key, payload):
        if key == item["id"]:
            item["quantity"] = payload["quantity"]
            raise HomeboxTimeoutError("Lost first response")
        items[key].update(payload)
        items[key]["tags"] = [{"id": key_id} for key_id in payload["tagIds"]]

    case.gateway.get_item.side_effect = items.__getitem__
    case.gateway.create_item.side_effect = create
    case.gateway.update_item.side_effect = update
    case.gateway.get_item_path = AsyncMock(return_value=[{"id": box}])
    async with case.start() as client:
        status = (await client.get(path)).json()
        operation = str(uuid4())
        body = dict(
            operation_id=operation,
            revision=0,
            fingerprint=status["fingerprint"],
            action="split",
            amount=5,
            parent_id=box,
        )
        for amount in (0, -1, 7, 8):
            assert (await client.post(path, json={**body, "amount": amount})).status_code == 422
        case.gateway.get_item_path.return_value = [{"id": item["id"]}, {"id": box}]
        assert (await client.post(path, json=body)).status_code == 409
        case.gateway.get_item_path.return_value = [{"id": box}]
        receipt = (await client.post(path, json=body)).raise_for_status().json()
        assert receipt["status"] == "uncertain" and item["quantity"] == 2
        from server.services import stock_store

        assert stock_store.pending_split(case.active[0].key)
        assert not stock_store.pending_split("unrelated")
        assert (await client.post(path, json=body)).json() == receipt
        status = (await client.get(path)).json()
        check = dict(operation_id=operation, revision=1, fingerprint=status["fingerprint"])
        done = (await client.post(path + "/reconcile", json=check)).raise_for_status().json()
        assert done["status"] == "confirmed"
        assert (await client.post(path + "/reconcile", json=check)).json() == done
        assert items[target]["quantity"] == 5 and item["quantity"] == 2
        assert case.gateway.update_item.await_count == 2
        case.gateway.create_item.assert_awaited_once()
        assert availability.read(items[target]["fields"]) is None
        assert not stock_store.pending_split(case.active[0].key)
