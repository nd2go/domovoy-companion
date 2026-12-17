"""Check changed Companion code against a disposable native Homebox."""

import httpx
import pytest
from conftest import HomeboxTestAccount
from pydantic import SecretStr

from homebox_companion.core import persistent_settings
from homebox_companion.core.config import Settings
from server.app import create_app

pytestmark = pytest.mark.live


@pytest.mark.asyncio
@pytest.mark.parametrize("configured_key", [False, True])
async def test_schema_templates_values_and_existing_save(
    homebox_test_account: HomeboxTestAccount, tmp_path, monkeypatch, homebox_key_factory, configured_key
):
    monkeypatch.setattr(persistent_settings, "DATA_DIR", tmp_path)
    account = homebox_test_account
    api_key = SecretStr(homebox_key_factory().token) if configured_key else None
    app = create_app(
        Settings(
            homebox_url=account.server.base_url,
            homebox_api_key=api_key,
            disable_update_check=True,
            llm_api_key="test-no-model",
        )
    )
    headers = {"X-Companion-Request": "1"}
    if not configured_key:
        headers["Authorization"] = "Bearer " + account.control_token
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://companion.test", headers=headers
        ) as client:
            initial = await client.get("/api/settings/inventory-schema")
            assert initial.status_code == 200
            state = initial.json()
            applied = await client.put(
                "/api/settings/inventory-schema", json={"expected_revision": 0, "schema": state["schema"]}
            )
            assert applied.status_code == 200, applied.text
            assert applied.json()["revision"] == 1
            room = await client.post("/api/locations", json={"name": "DATA03 test location"})
            assert room.status_code == 200
            parent = room.json()["id"]
            values = {
                "diameter_mm": "2,5",
                "thread": "M5",
                "waterproof": "false",
                "expiry_date": "2028-02-29",
                "applications": '["wood","metal"]',
                "owner_note": "Keep me",
                "source_note": "manual: synthetic control",
            }
            bad = await client.post(
                "/api/items",
                json={
                    "items": [
                        {
                            "name": "Invalid DATA03 item",
                            "parent_id": parent,
                            "schema_revision": 0,
                            "category_id": "screw",
                            "custom_fields": values,
                        }
                    ]
                },
            )
            assert bad.status_code == 409
            created = await client.post(
                "/api/items",
                json={
                    "items": [
                        {
                            "name": "DATA03 item",
                            "parent_id": parent,
                            "schema_revision": 1,
                            "category_id": "screw",
                            "custom_fields": values,
                        }
                    ]
                },
            )
            assert created.status_code == 200, created.text
            item_id = created.json()["created"][0]["id"]
            async with httpx.AsyncClient(
                base_url=account.api_url, headers={"Authorization": "Bearer " + account.control_token}, timeout=15
            ) as direct:
                templates = (await direct.get("/templates")).json()
                assert len([x for x in templates if x["description"].startswith("domovoy:schema:v1:")]) == len(
                    state["schema"]["categories"]
                )
                stored = (await direct.get("/entities/" + item_id)).json()
                saved = {x["name"]: x["textValue"] for x in stored["fields"]}
                assert saved["diameter_mm"] == "2.5"
                assert saved["thread"] == "M5"
                assert saved["waterproof"] == "false"
                assert saved["expiry_date"] == "2028-02-29"
                assert saved["applications"] == '["wood","metal"]'
                assert saved["owner_note"] == "Keep me"
                assert saved["inventory_category"] == "screw"
                assert stored["parent"]["id"] == parent
                schema = applied.json()["schema"]
                schema["fields"]["diameter_mm"]["label"] = "Renamed diameter"
                again = await client.put(
                    "/api/settings/inventory-schema", json={"expected_revision": 1, "schema": schema}
                )
                assert again.status_code == 200, again.text
                after = (await direct.get("/entities/" + item_id)).json()
                assert after == stored


@pytest.mark.asyncio
async def test_confirmed_batch_survives_lost_create_and_failed_update(
    homebox_test_account: HomeboxTestAccount, tmp_path, monkeypatch
):
    """Drop one real POST response and interrupt a different row before its PUT."""
    from uuid import uuid4

    from homebox_companion.core.exceptions import HomeboxTimeoutError
    from homebox_companion.homebox.client import HomeboxClient
    from server.services import draft_store

    monkeypatch.setattr(persistent_settings, "DATA_DIR", tmp_path)
    for name, path in (("ROOT", "drafts"), ("DB", "drafts/data.db"), ("PHOTOS", "originals"), ("DERIVED", "derived")):
        monkeypatch.setattr(draft_store, name, tmp_path / path)
    account = homebox_test_account
    settings = Settings(homebox_url=account.server.base_url, disable_update_check=True, llm_api_key="test-no-model")
    app = create_app(settings)
    headers = {"Authorization": "Bearer " + account.control_token, "X-Companion-Request": "1"}
    draft_id = str(uuid4())
    url = f"/api/drafts/{draft_id}/save"
    created = []
    updated = []
    create = HomeboxClient.create_item
    update = HomeboxClient.update_item

    async def lose_second_response(self, token, item):
        result = await create(self, token, item)
        created.append(result["id"])
        if len(created) == 2:
            raise HomeboxTimeoutError("Lost POST response")
        return result

    async def interrupt_last_update(self, token, item_id, item_data):
        updated.append(item_id)
        if len(created) == 3 and item_id == created[-1] and updated.count(item_id) == 1:
            raise HomeboxTimeoutError("Interrupted PUT")
        return await update(self, token, item_id, item_data)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://companion.test", headers=headers
        ) as client,
    ):
        room = (await client.post("/api/locations", json={"name": "Recovery room"})).json()["id"]
        box = (await client.post("/api/items", json={"items": [{"name": "Box", "parent_id": room}]})).json()
        parent = box["created"][0]["id"]
        schema = (await client.get("/api/settings/inventory-schema")).json()
        monkeypatch.setattr(HomeboxClient, "create_item", lose_second_response)
        monkeypatch.setattr(HomeboxClient, "update_item", interrupt_last_update)
        assert (await client.post("/api/drafts", json={"id": draft_id})).status_code == 201
        body = {
            "operation_id": str(uuid4()),
            "revision": 0,
            "items": [
                {
                    "name": f"Recovery {i}",
                    "parent_id": parent,
                    "location_id": room,
                    "manufacturer": "Factory",
                    "schema_revision": schema["revision"],
                    "category_id": "screw",
                    "custom_fields": {"diameter_mm": "2,5", "test_field": str(i)},
                }
                for i in range(3)
            ],
        }
        first = await client.post(url, json=body)
        assert first.status_code == 200, first.text
        assert [row["status"] for row in first.json()["rows"]] == ["saved", "uncertain", "incomplete"]
        retry = (await client.post(url, json=body)).json()
        assert [row["status"] for row in retry["rows"]] == ["saved", "uncertain", "saved"]
        assert updated == [created[0], created[2], created[2]]
        candidates = (await client.get(url + "/1/candidates")).json()
        assert [item["id"] for item in candidates] == [created[1]]
        link = {
            "action": "link",
            "revision": 0,
            "operation_id": body["operation_id"],
            "attempt": retry["rows"][1]["attempt"],
            "entity_id": created[1],
            "fingerprint": candidates[0]["fingerprint"],
        }
        result = await client.post(url + "/1/resolve", json=link)
        assert result.status_code == 200, result.text
        assert result.json()["complete"]
        assert (await client.post(url, json=body)).json() == result.json()
        assert len(created) == 3
        assert updated == [created[0], created[2], created[2], created[1]]
        async with httpx.AsyncClient(base_url=account.api_url, headers=headers, timeout=15) as direct:
            for index, entity_id in enumerate(created):
                actual = (await direct.get("/entities/" + entity_id)).json()
                assert actual["parent"]["id"] == parent
                assert actual["manufacturer"] == "Factory"
                assert actual["name"] == f"Recovery {index}"
                fields = {field["name"]: field["textValue"] for field in actual["fields"]}
                assert fields["diameter_mm"] == "2.5"
                assert fields["test_field"] == str(index)


@pytest.mark.asyncio
async def test_confirmed_photos_resume_after_lost_post_and_failed_primary(
    homebox_test_account: HomeboxTestAccount, tmp_path, monkeypatch
):
    """Read both sent images and an unrelated attachment from a real item."""
    import hashlib
    from pathlib import Path
    from uuid import uuid4

    from homebox_companion.core.exceptions import HomeboxTimeoutError
    from homebox_companion.homebox.client import HomeboxClient
    from server.services import draft_store

    monkeypatch.setattr(persistent_settings, "DATA_DIR", tmp_path)
    for name, path in (("ROOT", "drafts"), ("DB", "drafts/data.db"), ("PHOTOS", "originals"), ("DERIVED", "derived")):
        monkeypatch.setattr(draft_store, name, tmp_path / path)
    account = homebox_test_account
    settings = Settings(
        homebox_url=account.server.base_url, disable_update_check=True, llm_api_key="test-no-model", image_quality="raw"
    )
    headers = {"Authorization": "Bearer " + account.control_token, "X-Companion-Request": "1"}
    draft_id = str(uuid4())
    url = f"/api/drafts/{draft_id}/save"
    original = Path(__file__).with_name("assets").joinpath("multi_item_single_image.jpg").read_bytes()
    unrelated = Path(__file__).with_name("assets").joinpath("single_item_single_image.jpg").read_bytes()
    originals = [original, Path(__file__).with_name("assets").joinpath("single_item_multi_image_2.jpg").read_bytes()]
    photos = [{"photo_id": str(uuid4())} for _ in range(2)]
    uploads = []
    selections = []
    upload = HomeboxClient.upload_attachment
    select = HomeboxClient.set_primary_photo

    async def interrupted(self, token, **kwargs):
        uploads.append(kwargs["item_id"])
        if len(uploads) == 1:
            await upload(self, token, kwargs["item_id"], unrelated, "unrelated.jpg")
            await upload(self, token, **kwargs)
            raise HomeboxTimeoutError("Lost upload response")
        return await upload(self, token, **kwargs)

    async def primary(self, token, item_id, attachment_id, title):
        selections.append(attachment_id)
        if len(selections) == 1:
            raise HomeboxTimeoutError("Interrupted primary selection")
        return await select(self, token, item_id, attachment_id, title)

    monkeypatch.setattr(HomeboxClient, "upload_attachment", interrupted)
    monkeypatch.setattr(HomeboxClient, "set_primary_photo", primary)

    async def submit(initialize=False):
        app = create_app(settings)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://companion.test", headers=headers
            ) as client,
        ):
            if initialize:
                room = (await client.post("/api/locations", json={"name": "Photo recovery"})).json()["id"]
                body["items"][0]["parent_id"] = room
                assert (await client.post("/api/drafts", json={"id": draft_id})).status_code == 201
                for index, selection in enumerate(photos):
                    path = f"/api/drafts/{draft_id}/photos/{selection['photo_id']}"
                    response = await client.put(
                        path, files={"file": (f"item-{index}.jpg", originals[index], "image/jpeg")}
                    )
                    assert response.status_code == 200
            response = await client.post(url, json=body)
            assert response.status_code == 200, response.text
            return response.json()

    body: dict = {"operation_id": str(uuid4()), "revision": 0, "items": [{"name": "Photo test"}], "photos": [photos]}
    first = await submit(True)
    assert first["rows"][0]["photos"][0]["status"] == "uncertain"
    second = await submit()
    assert not second["complete"] and second["rows"][0]["primary"] == "checking", second
    final = await submit()
    assert final["complete"]
    row = final["rows"][0]
    entity = row["entity_id"]
    assert uploads == [entity, entity]
    assert selections == [row["photos"][0]["attachment_id"]] * 2
    assert (await submit()) == final
    async with httpx.AsyncClient(base_url=account.api_url, headers=headers, timeout=15) as direct:
        actual = (await direct.get("/entities/" + entity)).json()
        attachments = {entry["id"]: entry for entry in actual["attachments"]}
        assert len(attachments) == 3
        assert any(entry["title"] == "unrelated.jpg" for entry in attachments.values())
        for index, photo in enumerate(row["photos"]):
            aid = photo["attachment_id"]
            assert attachments[aid]["primary"] == (index == 0)
            content = (await direct.get(f"/entities/{entity}/attachments/{aid}")).content
            assert content == originals[index]
            assert hashlib.sha256(content).hexdigest() == photo["checksum"]
