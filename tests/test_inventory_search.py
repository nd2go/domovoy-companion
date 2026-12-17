"""Exercise inventory reads with the normal Companion request dependencies."""

import json
from uuid import uuid4

import httpx
import pytest
from test_auth_http_contracts import _contract_client, _settings

from homebox_companion.core import persistent_settings

URL = "/api/inventory/search"
HEADERS = {"Authorization": "Bearer test-session", "X-Companion-Request": "1"}


class Catalog:
    def __init__(self):
        self.items = {}
        self.box = str(uuid4())
        self.tag = str(uuid4())
        self.fault = ""
        self.reads = 0

    def add(self, qty, unit="pcs", *, name="T-shirt", checked=True, **values):
        key = str(uuid4())
        values.update(quantity_unit=unit, source_note="counted")
        if checked:
            values.update(reviewed_at="2026-12-17T14:00:00+00:00")
        self.items[key] = dict(
            id=key,
            name=name,
            quantity=qty,
            archived=False,
            tags=[{"id": self.tag}],
            fields=[dict(name=k, type="text", textValue=v) for k, v in values.items()],
        )
        return key

    def __call__(self, req):
        assert req.method == "GET"
        path = req.url.path
        if path.endswith("/users/self"):
            return httpx.Response(200, json={"id": "user-1", "defaultGroupId": "group-1"})
        if req.headers.get("X-Tenant") != "group-1":
            return httpx.Response(403)
        if path.endswith("/groups"):
            return httpx.Response(200, json={"id": "group-1"})
        self.reads += 1
        if path.endswith("/entities"):
            page, size = int(req.url.params["page"]), int(req.url.params["pageSize"])
            assert set(req.url.params) == {"page", "pageSize"}
            if page == 2 and self.fault == "offline":
                raise httpx.ReadError("offline")
            start = (page - 1) * size
            data = list(self.items.values())[start : start + size]
            if page == 2 and self.fault == "repeat":
                data = list(self.items.values())[:size]
            if page == 2 and self.fault == "missing":
                data = []
            return httpx.Response(
                200,
                json=dict(
                    total=len(self.items),
                    page=page,
                    pageSize=size,
                    items=[{"id": row["id"], "quantity": row["quantity"]} for row in data],
                ),
            )
        if path.endswith("/path"):
            key = path.split("/")[-2]
            chain = [{"id": self.box, "name": "Box 2"}, {"id": key, "name": self.items[key]["name"]}]
            return httpx.Response(200, json=chain[:-1] if self.fault == "path" else chain)
        item = self.items[path.split("/")[-1]]
        if self.fault == "auth":
            return httpx.Response(403)
        if self.fault == "quantity":
            return httpx.Response(200, json={**item, "quantity": 99})
        return httpx.Response(200, json=item)


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(persistent_settings, "DATA_DIR", tmp_path)
    return Catalog()


async def read(client, **params):
    response = await client.get(URL, params=params, headers=HEADERS)
    assert response.status_code == 200, response.text[:150]
    return response.json()


@pytest.mark.asyncio
async def test_all_filters_apply_to_each_record(catalog):
    first = catalog.add(2, color="red", size="L", inventory_category="clothing")
    catalog.add(3, color="blue", size="L", inventory_category="clothing")
    catalog.add(9, color="red", size="L", inventory_category="tool")
    second = catalog.add(5, color="red", size="M", inventory_category="clothing")
    filters = ["color=red", "inventory_category=clothing"]
    async with _contract_client(_settings(_env_file=None), catalog) as client:
        for page_size in (1, 100):
            result = await read(
                client, field=filters, q="T-SHIRT", pageSize=page_size, location_id=catalog.box, tag=catalog.tag
            )
            assert result["complete"] and result["matched_records"] == 2 and result["total_quantity"] == 7
            assert [r["id"] for r in result["items"]] == [first, second]
            assert result["items"][0]["link"] == "/item/" + first
            assert result["items"][0]["path"][0]["name"] == "Box 2"
        result = await read(client, field=filters + ["size=L"])
        assert result["total_quantity"] == 2
        result = await read(client, field=filters, offset=1, limit=1)
        assert result["total_quantity"] == 7 and [r["id"] for r in result["items"]] == [second]
        assert (await read(client, location_id=str(uuid4())))["matched_records"] == 0
        assert (await read(client, tag=[catalog.tag, str(uuid4())]))["matched_records"] == 0


@pytest.mark.asyncio
async def test_units_and_unknown_values_are_separate(catalog):
    catalog.add(3, "pair", size="42")
    catalog.add(1, "set", pieces_per_unit="24")
    catalog.add(2, "bottle", volume_per_unit_ml="1000")
    catalog.add(1, "package")
    catalog.add(4, "unrecognized")
    catalog.add(10, checked=False)
    bad = catalog.add(6, checked=False)
    catalog.items[bad]["fields"].append({"name": "reviewed_at", "type": "text", "textValue": "invalid"})
    async with _contract_client(_settings(_env_file=None), catalog) as client:
        result = await read(client)
        assert result["matched_records"] == 7 and result["total_quantity"] == 0
        assert result["by_unit"] == {"pair": 3, "set": 1, "bottle": 2, "package": 1}
        assert result["known_contents"] == {"pcs": "24", "ml": "2000"}
        assert result["unknown_count_records"] == 1 and result["unreviewed_records"] == 2
        assert (await read(client, unknown="size"))["matched_records"] == 6
        assert (await read(client, reviewed=False))["matched_records"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["offline", "missing", "repeat", "path", "quantity"])
async def test_partial_results_never_have_final_totals(catalog, fault):
    catalog.add(2)
    catalog.add(5)
    catalog.fault = fault
    async with _contract_client(_settings(_env_file=None), catalog) as client:
        result = await read(client, pageSize=1)
        assert not result["complete"]
        assert result["matched_records"] is result["total_quantity"] is result["by_unit"] is None
        if fault in ("offline", "repeat", "missing"):
            assert result["observed_records"] == 1


@pytest.mark.asyncio
async def test_scope_read_only_and_validation(catalog):
    catalog.add(1)
    async with _contract_client(_settings(_env_file=None), catalog) as client:
        assert (await client.get(URL)).status_code == 401
        assert (await client.get(URL, headers={**HEADERS, "X-Group-Id": "other"})).status_code == 403
        assert (await client.post(URL, headers=HEADERS, json={})).status_code == 405
        for invalid in [
            {"pageSize": 0},
            {"limit": 51},
            {"collection": "other"},
            {"field": "color="},
            {"unknown": "../groups"},
            {"field": ["size=S", "size=L"]},
            {"field": "size=L", "unknown": "size"},
        ]:
            assert (await client.get(URL, headers=HEADERS, params=invalid)).status_code == 422
        assert catalog.reads == 0
        catalog.fault = "auth"
        assert (await client.get(URL, headers=HEADERS)).status_code == 403


def filters(**conditions):
    return json.dumps([dict(key=k, **values) for k, values in conditions.items()])


@pytest.mark.asyncio
async def test_typed_filters_use_decimal_units_and_keep_unknowns_separate(catalog):
    for value in ("2", "2.5", "25", "5", "6", "", "0"):
        catalog.add(1, diameter_mm=value, material="HSS", inventory_category="drill")
    catalog.add(1, diameter_mm="6", material="wood", inventory_category="drill")
    catalog.add(1, diameter_mm="5", material="HSS", inventory_category="fastener")
    catalog.add(3, checked=False, diameter_mm="2.50", material="HSS", inventory_category="drill")
    screw = catalog.add(2, name="M5×20", thread="M5", length_mm="20", inventory_category="fastener")
    catalog.add(5, name="Spare 5", thread="M5", length_mm="25", inventory_category="fastener")
    photo = str(uuid4())
    catalog.items[screw]["attachments"] = [dict(type="photo", id=photo, primary=True)]
    async with _contract_client(_settings(_env_file=None), catalog) as client:

        async def drills(**comparison):
            return await read(
                client,
                field=["inventory_category=drill", "material=HSS"],
                pageSize=1,
                location_id=catalog.box,
                filters=filters(diameter_mm=comparison),
            )

        assert (await drills(values=["5", "6"]))["matched_records"] == 2
        mm = await drills(values=["2,50"])
        assert mm["total_quantity"] == 1 and mm["unreviewed_records"] == 1 and mm["matched_records"] == 2
        assert (await drills(values=["0.25"], unit="cm")) == mm
        assert (await drills(minimum="0.5", maximum="0.6", unit="cm"))["matched_records"] == 2
        assert (await drills(minimum="0", maximum="0"))["matched_records"] == 1
        fastener = await read(client, filters=filters(thread=dict(values=["M5"]), length_mm=dict(values=["20"])))
        assert [x["id"] for x in fastener["items"]] == [screw]
        assert fastener["items"][0]["photo_ids"] == [photo]
        assert fastener["items"][0]["primary_photo_id"] == photo
        catalog.fault = "offline"
        failed = await drills(minimum="1")
        assert failed["complete"] is False and failed["total_quantity"] is None


@pytest.mark.asyncio
async def test_invalid_typed_queries_stop_before_inventory_reads(catalog):
    invalid = [
        "no json",
        filters(nonexistent={"values": ["1"]}),
        filters(material={"minimum": "5"}),
        filters(length_mm={"minimum": "1", "values": ["1"]}),
        filters(length_mm={"minimum": "2", "maximum": "1"}),
        filters(length_mm={"values": ["NaN"]}),
        filters(length_mm={"values": ["5"], "unit": "w"}),
        filters(length_mm={"values": [5]}),
        filters(length_mm={"minimum": ""}),
        filters(length_mm={"values": ["1"] * 33}),
        filters(length_mm={"values": ["1"], "write": True}),
        filters(thread={"values": ["M5"]}, length_mm={"values": []}),
    ]
    async with _contract_client(_settings(_env_file=None), catalog) as client:
        for value in invalid:
            r = await client.get(URL, headers=HEADERS, params={"filters": value})
            assert r.status_code == 422
        assert catalog.reads == 0


@pytest.mark.asyncio
async def test_local_client_and_browser_contract(catalog):
    from uuid import UUID

    from homebox_companion.core.inventory_client import InventoryClient
    from homebox_companion.core.inventory_search import Search

    wanted = catalog.add(2, name="Cable", power_w="65", connector_a="USB-C", connector_b="USB-C", size="L", color="red")
    catalog.items[wanted]["serialNumber"] = "00B-8172"
    for power, a, b in [
        ("64.9", "USB-C", "USB-C"),
        ("100", "USB-A", "USB-C"),
        ("70", "USB-C", "USB-A"),
        ("", "USB-C", "USB-C"),
    ]:
        key = catalog.add(1, name="Cable", power_w=power, connector_a=a, connector_b=b, color="red", size="L")
        catalog.items[key]["serialNumber"] = "00B-81720"
    screw = catalog.add(3, inventory_category="screw")
    catalog.add(3, inventory_category="tool")
    args = filters(
        power_w=dict(minimum="65", unit="w"), connector_a=dict(values=["USB-C"]), connector_b=dict(values=["USB-C"])
    )
    async with _contract_client(_settings(_env_file=None), catalog) as client:
        client.headers.update(HEADERS)
        local = InventoryClient(client)
        query = Search(filters=args, pageSize=1)
        result = await local.search_items(query)
        assert [str(i.id) for i in result.items] == [wanted]
        assert result.model_dump(mode="json") == await read(client, filters=args, pageSize=1)
        assert (await local.get_item(UUID(wanted))).items[0].fields["serial_number"] == "00B-8172"
        exact = Search(field=["color=red", "size=L", "serial_number=00B-8172"])
        assert [str(i.id) for i in (await local.search_items(exact)).items] == [wanted]
        nested = await local.list_container(UUID(catalog.box), exact)
        assert nested.total_quantity == 2 and nested.coverage == "not_started" and not nested.absence_confirmed
        counts = await local.count_items(exact)
        assert not counts.items and counts.by_unit == {"pcs": 2}
        assert [str(i.id) for i in (await local.search_items(Search(category="fastener"))).items] == [screw]
        assert not (await local.search_items(Search(category="screw", q="missing"))).absence_confirmed
        for command in (
            "search_items",
            "list_locations",
            "list_container",
            "count_items",
            "get_item",
            "get_inventory_status",
        ):
            assert (await client.post("/api/inventory/" + command)).status_code == 405
        for command in ("get_item", "list_container"):
            assert (await client.get("/api/inventory/" + command)).status_code == 422
        catalog.fault = "missing"
        partial = await local.count_items(query)
        assert not partial.complete and partial.by_unit is None and not partial.absence_confirmed
        catalog.fault = "auth"
        with pytest.raises(httpx.HTTPStatusError) as error:
            await local.search_items(query)
        assert error.value.response.status_code == 403


@pytest.mark.asyncio
async def test_two_names_one_pair_and_two_pairs_with_identical_names(catalog):
    other = {"domovoy.text.v1": "ru", "domovoy.name.ru": "Кроссовки", "domovoy.description.ru": "Для бега"}
    first = catalog.add(1, "pair", name="Sneakers", inventory_category="footwear", model_number="3", **other)
    second = catalog.add(1, "pair", name="Sneakers", inventory_category="footwear")
    legacy = catalog.add(1, name="Legacy camera", checked=False, inventory_category="clothing")
    photo = str(uuid4())
    catalog.items[first].update(
        description="Running shoes", attachments=[{"type": "photo", "id": photo, "primary": True}]
    )
    async with _contract_client(_settings(_env_file=None), catalog) as client:
        for text in (
            "Кроссовки",
            "кроссовок",
            "sneakers",
            "trainers",
            "кроссовках",
            "обувь",
            "Box 2 sneakers",
            "кроссовки бокс 2",
        ):
            result = await read(client, q=text, pageSize=1, unknown=["size"])
            assert [i["id"] for i in result["items"]] == [first, second], text
            assert result["by_unit"] == {"pair": 2}
            assert result["items"][0]["primary_photo_id"] == photo
            assert result["items"][0]["description"] == "Running shoes"
            assert result["items"][0]["fields"]["domovoy.name.ru"] == "Кроссовки"
        assert (await read(client, q="для бега"))["by_unit"] == {"pair": 1}
        assert not (await read(client, q="кроссовки в коробке 3"))["items"]
        assert (await read(client, q="обувь в коробке 2"))["by_unit"] == {"pair": 2}
        assert (await read(client, q="обувь"))["matched_records"] == 2
        page = await read(client, q="trainers", pageSize=1, offset=1, limit=1)
        assert page["items"][0]["id"] == second and page["by_unit"] == {"pair": 2}
        old = await read(client, q="legacy")
        assert old["items"][0]["id"] == legacy and old["unreviewed_records"] == 1
        for fault in ("missing", "repeat", "offline"):
            catalog.fault = fault
            result = await read(client, q="trainers", pageSize=1)
            assert not result["complete"] and result["by_unit"] is None and not result["absence_confirmed"]
        catalog.fault = "auth"
        assert (await client.get(URL, headers=HEADERS, params={"q": "кроссовки"})).status_code == 403


@pytest.mark.asyncio
async def test_bilingual_terms_use_stored_dimensions(catalog):
    bit = catalog.add(1, name="Drill bit", diameter_mm="6")
    catalog.add(1, name="Сверло 6 мм", diameter_mm="16")
    catalog.add(1, name="Bit 6 mm", length_mm="6")
    screw = catalog.add(2, name="Винт", thread="M5", length_mm="20")
    catalog.add(8, name="M5×20", thread="M5", length_mm="200")
    catalog.add(7, name="M5×20", thread="M6", length_mm="20")
    catalog.items[bit]["serialNumber"] = "00B-8172"
    catalog.items[screw]["serialNumber"] = "00B-81720"
    async with _contract_client(_settings(_env_file=None), catalog) as client:
        for text in ("6 mm drill bit", "сверло 6 мм", "свёрла 0,6 см", "6mm", "00B-8172"):
            assert [i["id"] for i in (await read(client, q=text))["items"]] == [bit], text
        for text in ("M5×20", "М5х20", "M5 x 20 mm", "винт М5 × 20"):
            assert [i["id"] for i in (await read(client, q=text))["items"]] == [screw], text
        for text in ("сверло 6 см", "6 W drill bit", "M5x2", "сверло 6 кг", "M5x20 cm"):
            assert not (await read(client, q=text))["items"], text


@pytest.mark.asyncio
async def test_possible_matches_are_separate_and_read_only(catalog):
    other = catalog.add(1, name="Drill", size="M")
    catalog.items[other].update(modelNumber="X-1", serialNumber="AB2", manufacturer="ACME")
    title = catalog.add(1, name="Drill")
    same = catalog.add(1, name="Red drill", size="L")
    catalog.items[same].update(assetId="032-001", serialNumber="AB1", manufacturer="Acme", modelNumber="X-1")
    url = "/api/inventory/possible_matches"
    probe = {
        "name": "Drill",
        "manufacturer": "Acme",
        "serial_number": "ab1",
        "asset_id": "32001",
        "model_number": "x-1",
        "properties": {"size": "L"},
    }
    async with _contract_client(_settings(_env_file=None), catalog) as client:
        for _ in range(2):
            result = (await client.post(url, headers=HEADERS, json=probe)).raise_for_status().json()
            a, b, c = result["items"]
            assert [v["id"] for v in (a, b, c)] == [same, other, title]
            assert {"manufacturer", "serial_number", "asset_id", "model_number", "property:size"} <= set(a["matches"])
            assert a["path"] and a["allow_quantity"]
            assert "serial_number" in b["conflicts"] and not b["allow_quantity"]
            assert c["matches"] == ["name"] and not c["allow_quantity"]
        for invalid in ({"photo_id": "a"}, {"group": "other"}, {"properties": {"foo": "x" * 513}}):
            assert (await client.post(url, headers=HEADERS, json={**probe, **invalid})).status_code == 422
        catalog.fault = "missing"
        for _ in range(101):
            catalog.add(1)
        assert (await client.post(url, headers=HEADERS, json=probe)).status_code == 503
