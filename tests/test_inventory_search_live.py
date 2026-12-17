"""Compare the Companion count with a separate Homebox client."""

import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from homebox_companion.core import persistent_settings
from homebox_companion.core.config import Settings
from homebox_companion.core.inventory_client import InventoryClient
from homebox_companion.core.inventory_compatibility import MatchQuery
from homebox_companion.core.inventory_search import Search
from server.app import create_app

pytestmark = pytest.mark.live


def seed(control, parent, name, qty=1, category=None, color=None, archived=False, unit="pcs", **properties):
    data = {"parentId": parent, "name": name, "quantity": qty}
    key = control.post("entities", json=data).raise_for_status().json()["id"]
    if category:
        fields = dict(
            **properties,
            inventory_category=category,
            color=color,
            source_note="Counted",
            quantity_unit=unit,
            reviewed_at=datetime.now(UTC).isoformat(),
        )
        current = control.get("entities/" + key).raise_for_status().json()
        update = {
            **data,
            "id": key,
            "entityTypeId": current["entityType"]["id"],
            "archived": archived,
            "tagIds": [],
            "fields": [{"type": "text", "name": k, "textValue": v} for k, v in fields.items()],
        }
        control.put("entities/" + key, json=update).raise_for_status()
    return key


@pytest.mark.asyncio
async def test_real_active_items_across_pages(homebox_test_account, homebox_key_factory, tmp_path, monkeypatch):
    monkeypatch.setattr(persistent_settings, "DATA_DIR", tmp_path)
    account = homebox_test_account
    key = SecretStr(homebox_key_factory().token)
    app = create_app(
        Settings(
            homebox_url=account.server.base_url,
            homebox_api_key=key,
            disable_update_check=True,
            llm_api_key="test-no-model",
        )
    )
    headers = {"Authorization": "Bearer " + account.control_token}
    with httpx.Client(base_url=account.api_url + "/", headers=headers, trust_env=False) as control:
        loc = next(x["id"] for x in control.get("entity-types").raise_for_status().json() if x["isLocation"])
        office = control.post("entities", json={"name": "Office", "entityTypeId": loc}).raise_for_status().json()["id"]
        boxes = [seed(control, office, f"Box {i}") for i in [2, 3]]
        first = seed(control, boxes[0], "A T-shirt", 2, "clothing", "red")
        for i in range(201):
            seed(control, boxes[i % 2], f"Nut {i:03d}")
        seed(control, boxes[0], "Blue T-shirt", 3, "clothing", "blue")
        seed(control, boxes[1], "Drill", 1, "tool", "red")
        old = seed(control, boxes[1], "Former T-shirt", 9, "clothing", "red", True)
        second = seed(control, boxes[1], "Z T-shirt", 5, "clothing", "red")
        active = control.get("entities").raise_for_status().json()
        assert active["total"] == 207 and old not in {row["id"] for row in active["items"]}
        archived = control.get("entities", params={"includeArchived": "true"}).raise_for_status().json()
        assert [row["id"] for row in archived["items"] if row["archived"]] == [old]
        expected = {}
        for row in active["items"]:
            item = control.get("entities/" + row["id"]).raise_for_status().json()
            fields = {v["name"]: v["textValue"] for v in item["fields"]}
            if fields.get("inventory_category") == "clothing" and fields.get("color") == "red":
                expected[row["id"]] = item["quantity"]
        assert expected == {first: 2, second: 5}

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://companion.test",
            headers={"X-Companion-Request": "1"},
        ) as client,
    ):
        url = "/api/inventory/search"
        params = {"field": ["inventory_category=clothing", "color=red"]}
        for size in (1, 100):
            response = await client.get(url, params={**params, "pageSize": size})
            assert response.status_code == 200, response.text[:150]
            result = response.json()
            assert result["complete"] and result["matched_records"] == 2
            assert result["total_quantity"] == 7
            assert {row["id"]: row["quantity"] for row in result["items"]} == expected
            for row in result["items"]:
                assert [v["id"] for v in row["path"]] == [office, boxes[int(row["id"] == second)], row["id"]]
        local = InventoryClient(client)
        query = Search(category="clothing", field=["color=red"], location_id=UUID(office))
        found = await local.search_items(query)
        assert {str(i.id): i.quantity for i in found.items} == expected
        assert (await local.count_items(query)).by_unit == {"pcs": 7}
        assert (await local.list_container(UUID(boxes[0]), query)).total_quantity == 2
        assert (await local.get_item(UUID(second))).items[0].quantity == 5
        locations = await local.list_locations()
        assert locations["complete"] and locations == await local.get_inventory_status()
        assert next(row for row in locations["rows"] if row["id"] == office)["state"] == "not_started"
        assert not found.absence_confirmed
        foreign = await client.get(url, headers={"X-Group-Id": str(uuid4())})
        assert foreign.status_code in (401, 403, 404)


@pytest.mark.asyncio
async def test_numeric_properties_against_homebox(homebox_test_account, homebox_key_factory, tmp_path, monkeypatch):
    monkeypatch.setattr(persistent_settings, "DATA_DIR", tmp_path)
    account = homebox_test_account
    key = SecretStr(homebox_key_factory().token)
    app = create_app(
        Settings(
            homebox_url=account.server.base_url,
            homebox_api_key=key,
            disable_update_check=True,
            llm_api_key="test-no-model",
        )
    )
    headers = {"Authorization": "Bearer " + account.control_token}
    with httpx.Client(base_url=account.api_url + "/", headers=headers, trust_env=False) as control:
        loc = next(x["id"] for x in control.get("entity-types").raise_for_status().json() if x["isLocation"])
        office = control.post("entities", json={"name": "Office", "entityTypeId": loc}).raise_for_status().json()["id"]
        drill = seed(
            control, office, "Drill", 1, "drill", "black", chuck_type="round", chuck_min_mm="2", chuck_max_mm="8"
        )
        cases = {}
        for shank, size, expected_status in (
            ("round", "8", "candidate"),
            ("hex", "8", "mismatch"),
            ("round", "8.01", "mismatch"),
            ("round", "", "unknown"),
        ):
            item_id = seed(control, office, "Same bit", 1, "drill", "black", shank_type=shank, shank_diameter_mm=size)
            direct = control.get("entities/" + item_id).raise_for_status().json()
            assert direct["parent"]["id"] == office
            cases[item_id] = (expected_status, shank, size)
        requirement = seed(control, office, "Tool", 1, "tool", "black", drive_size_mm="12.7", socket_size_mm="10")
        sockets = {}
        for drive, outcome in [("12.70", "candidate"), ("9.525", "mismatch"), ("", "unknown")]:
            key_id = seed(
                control,
                office,
                "Socket",
                1,
                "tool",
                "black",
                drive_size_mm=drive,
                socket_size_mm="10",
                accessory_role="socket",
            )
            direct = control.get("entities/" + key_id).raise_for_status().json()
            assert direct["parent"]["id"] == office
            sockets[direct["id"]] = outcome
        pairs = set()
        for fields in ({"domovoy.text.v1": "ru", "domovoy.name.ru": "Кроссовки"}, {}):
            pair = seed(control, office, "Sneakers", 1, "footwear", "red", unit="pair", **fields)
            fetched = control.get("entities/" + pair).raise_for_status().json()
            assert fetched["quantity"] == 1 and fetched["name"] == "Sneakers"
            pairs.add(fetched["id"])
        assert len(pairs) == 2
        expected = set()
        for diameter in ("2", "2.5", "25", "5", "6", ""):
            record = seed(control, office, "Bit " + diameter, 1, "drill", "black", diameter_mm=diameter, material="HSS")
            row = control.get("entities/" + record).raise_for_status().json()
            fields = {v["name"]: v.get("textValue") for v in row["fields"]}
            if fields.get("diameter_mm") in {"5", "6"}:
                expected.add(row["id"])
        seed(control, office, "Wood", 1, "drill", "black", diameter_mm="6", material="wood")
        assert len(expected) == 2
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://companion.test",
            headers={"X-Companion-Request": "1"},
        ) as client,
    ):
        local = InventoryClient(client)
        options = await local.find_compatible(MatchQuery(item_id=UUID(requirement), kind="socket"))
        assert options.complete and {str(e.item.id): e.status for e in options.comparisons} == sockets
        assert all(e.item.path[0].name == "Office" and e.item.source_note == "Counted" for e in options.comparisons)
        comparison = await local.find_compatible(MatchQuery(item_id=UUID(drill)))
        assert comparison.complete and comparison.reference and str(comparison.reference.id) == drill
        for other in comparison.comparisons:
            if str(other.item.id) in cases:
                status, shank, size = cases.pop(str(other.item.id))
                assert other.status == status and other.item.fields["shank_type"] == shank
                assert other.item.fields.get("shank_diameter_mm", "") == size
                assert other.item.path[0].name == "Office" and other.item.source_note == "Counted"
        assert not cases
        for text in ("кроссовок", "Кроссовки", "sneakers", "trainers", "кроссовки в офисе"):
            answer = await local.search_items(Search(q=text, unknown=["size"], pageSize=1))
            assert answer.complete and answer.by_unit == {"pair": 2}
            assert {str(i.id) for i in answer.items} == pairs
        params = {
            "field": ["inventory_category=drill", "material=HSS"],
            "location_id": office,
            "pageSize": 1,
            "filters": json.dumps([dict(key="diameter_mm", minimum="0.5", maximum="0.6", unit="cm")]),
        }
        data = (await client.get("/api/inventory/search", params=params)).raise_for_status().json()
        assert data["complete"] and data["total_quantity"] == 2
        assert {x["id"] for x in data["items"]} == expected


@pytest.mark.asyncio
async def test_real_stock_and_moves(homebox_test_account, homebox_key_factory, tmp_path, monkeypatch):
    from server.services import draft_store

    for name in ("ROOT", "PHOTOS", "DERIVED", "DB"):
        monkeypatch.setattr(draft_store, name, tmp_path / name)
    account = homebox_test_account
    key = SecretStr(homebox_key_factory().token)
    app = create_app(
        Settings(
            homebox_url=account.server.base_url,
            homebox_api_key=key,
            disable_update_check=True,
            llm_api_key="test-no-model",
        )
    )
    headers = {"Authorization": "Bearer " + account.control_token}
    with httpx.Client(base_url=account.api_url + "/", headers=headers, trust_env=False) as control:
        loc = next(x["id"] for x in control.get("entity-types").raise_for_status().json() if x["isLocation"])
        office = (
            control.post("entities", json={"name": "Stock room", "entityTypeId": loc}).raise_for_status().json()["id"]
        )
        a, b = [seed(control, office, f"Bin {i}") for i in [2, 3]]
        key_id = seed(control, a, "T-shirt", 7, "clothing", "red", size="M")
        original = control.get("entities/" + key_id).raise_for_status().json()
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://companion.test",
                headers={"X-Companion-Request": "1"},
            ) as client,
        ):
            url = "/api/inventory/stock/" + key_id

            async def submit(action, **values):
                check = (await client.get(url)).raise_for_status().json()
                body = dict(
                    action=action,
                    revision=check["revision"],
                    fingerprint=check["fingerprint"],
                    operation_id=str(uuid4()),
                    **values,
                )
                response = await client.post(url, json=body)
                assert response.status_code == 200, response.text[:250]
                event = response.json()
                assert event["status"] == "confirmed", event
                assert (await client.post(url, json=body)).json() == event
                return event

            async def search(box):
                result = (
                    (await client.get("/api/inventory/list_container", params={"location_id": box}))
                    .raise_for_status()
                    .json()
                )
                assert result["complete"]
                return {row["id"]: row["quantity"] for row in result["items"]}

            first = await submit("consume", amount=1)
            assert first["before"]["quantity"] == 7 and (await search(a)) == {key_id: 6}
            await submit("move", parent_id=b)
            assert (await search(a)) == {} and (await search(b)) == {key_id: 6}
            await submit("recount", amount=1)
            await submit("consume", amount=1)
            assert (await search(b)) == {key_id: 0}
            current = control.get("entities/" + key_id).raise_for_status().json()
            assert current["parent"]["id"] == b and current["quantity"] == 0
            assert {f["name"]: f["textValue"] for f in original["fields"]} == {
                f["name"]: f["textValue"] for f in current["fields"]
            }
            assert (await client.get(url)).json()["revision"] == 4

            async def submit_on(key, action, **values):
                route = "/api/inventory/stock/" + key
                check = (await client.get(route)).raise_for_status().json()
                body = dict(
                    action=action,
                    operation_id=str(uuid4()),
                    revision=check["revision"],
                    fingerprint=check["fingerprint"],
                    **values,
                )
                event = (await client.post(route, json=body)).raise_for_status().json()
                assert event["status"] == "confirmed"
                assert (await client.post(route, json=body)).json() == event
                return event

            await submit("availability", availability_state="stored")
            await submit("recount", amount=7)
            split = await submit("split", amount=5, parent_id=a, comment="Share the group")
            target = split["split"]["target_id"]
            assert await search(a) == {target: 5} and await search(b) == {key_id: 2}

            async def available():
                result = (await client.get("/api/inventory/search", params={"q": "T-shirt"})).raise_for_status().json()
                assert result["total_quantity"] == 7 and result["matched_records"] == 2
                return result["available_by_unit"].get("pcs", 0)

            assert await available() == 7
            await submit_on(target, "availability", availability_state="lent")
            assert await available() == 2 and await search(a) == {target: 5}
            await submit_on(target, "availability", availability_state="available")
            assert await available() == 7
            await submit_on(a, "move", parent_id=b)
            assert await search(a) == {target: 5}
            inside = await search(b)
            assert inside[target] == 5 and inside[key_id] == 2
            assert control.get("entities/" + target).raise_for_status().json()["parent"]["id"] == a

            from homebox_companion.core.exceptions import HomeboxTimeoutError
            from homebox_companion.homebox.client import HomeboxClient

            create = HomeboxClient.create_item
            created = []

            async def drop_reply(self, token, item):
                created.append((await create(self, token, item))["id"])
                raise HomeboxTimeoutError("Lost the new ID")

            monkeypatch.setattr(HomeboxClient, "create_item", drop_reply)
            prior = (await client.get(url)).raise_for_status().json()
            body = dict(
                operation_id=str(uuid4()),
                revision=prior["revision"],
                fingerprint=prior["fingerprint"],
                action="split",
                parent_id=a,
                amount=1,
            )
            pending = (await client.post(url, json=body)).raise_for_status().json()
            assert pending["status"] == "uncertain" and pending["split"]["target_id"] is None
            assert (await client.post(url, json=body)).json() == pending
            totals = (await client.get("/api/inventory/count_items")).raise_for_status().json()
            assert not totals["complete"] and totals["by_unit"] is None and totals["available_by_unit"] is None
            check = dict(
                operation_id=body["operation_id"], revision=pending["revision"], fingerprint=prior["fingerprint"]
            )
            resolved = (await client.post(url + "/reconcile", json=check)).raise_for_status().json()
            assert resolved["status"] == "confirmed" and created == [resolved["split"]["target_id"]]
            result = (await client.get("/api/inventory/search", params={"q": "T-shirt"})).raise_for_status().json()
            assert result["total_quantity"] == 7 and result["available_by_unit"] == {"pcs": 7}
            assert result["matched_records"] == 3
