"""Keep inventory counts and amounts per unit independent."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from homebox_companion.core.counts import page_counts
from homebox_companion.mcp.tools import SearchItemsTool
from server.schemas.items import ItemInput


def item(quantity, unit, **contents):
    fields = {"quantity_unit": unit, **contents}
    card = ItemInput(name="Example", quantity=quantity, custom_fields=fields)
    assert card.custom_fields == fields
    return {
        "quantity": card.quantity,
        "id": unit,
        "name": unit,
        "fields": [{"name": k, "textValue": v} for k, v in fields.items()],
    }


@pytest.mark.asyncio
async def test_mixed_search_units():
    rows = [
        item(3, "pair"),
        item(1, "set", pieces_per_unit="24"),
        item(2, "bottle", volume_per_unit_ml="1000"),
        item(2, "roll", length_per_unit_mm="10,25"),
        item(3, "package"),
        item(1, "kit"),
        item(2, "box"),
        item(4, "pcs", owner_note="keep"),
        item(1, "piece"),
        {"name": "old", "quantity": 20, "id": "old"},
    ]
    client = MagicMock()
    client.list_items = AsyncMock(return_value={"items": rows, "total": 110})
    client.list_locations = AsyncMock(return_value=[])
    tool = SearchItemsTool()
    result = await tool.execute(client, "test", tool.Params(query="items"))
    assert result.success and result.data["pagination"]["total"] == 110
    assert result.data["page_counts"] == {
        "by_unit": {"pair": 3, "set": 1, "bottle": 2, "roll": 2, "package": 3, "kit": 1, "box": 2, "pcs": 5},
        "known_contents": {"pcs": "24", "ml": "2000", "mm": "20.50"},
        "rows_without_unit": 1,
    }
    pair = next(row for row in result.data["items"] if row["id"] == "pair")
    assert pair["quantity_unit"] == "pair" and pair["quantity"] == 3


def test_unknown_contents_do_not_become_zero():
    assert page_counts([item(8, "package")])["known_contents"] == {}
    assert page_counts([item(3, "package", pieces_per_unit="0")])["known_contents"] == {"pcs": "0"}
    assert page_counts([item(9, "old-unit")])["rows_without_unit"] == 1
    assert page_counts([item(1, "roll", length_per_unit_mm="0.000001")])["known_contents"] == {"mm": "0.000001"}


@pytest.mark.parametrize(
    "fields",
    [
        {"quantity_unit": "pcs", "pieces_per_unit": "1.5"},
        {"quantity_unit": "set", "pieces_per_unit": "-1"},
        {"quantity_unit": "box", "volume_per_unit_ml": "1e9"},
        {"length_per_unit_mm": "123"},
        {"quantity_unit": "box", "pieces_per_unit": "0" * 13},
    ],
)
def test_bad_contents(fields):
    with pytest.raises(ValidationError):
        ItemInput(name="Invalid", custom_fields=fields)


@pytest.mark.live
@pytest.mark.asyncio
async def test_real_count_units(homebox_test_account, tmp_path, monkeypatch):
    import httpx

    from homebox_companion.core import persistent_settings
    from homebox_companion.core.config import Settings
    from server.app import create_app

    account = homebox_test_account
    monkeypatch.setattr(persistent_settings, "DATA_DIR", tmp_path)
    app = create_app(
        Settings(homebox_url=account.server.base_url, disable_update_check=True, llm_api_key="test-no-model")
    )
    headers = {"X-Companion-Request": "1", "Authorization": "Bearer " + account.control_token}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://companion.test", headers=headers
        ) as client,
    ):
        room = (await client.post("/api/locations", json={"name": "Test shelf"})).json()["id"]
        cards = [
            ("Shoes", 3, {"quantity_unit": "pair"}),
            ("Sockets", 1, {"quantity_unit": "set", "pieces_per_unit": "24"}),
            ("Water", 2, {"quantity_unit": "bottle", "volume_per_unit_ml": "1000"}),
            ("Screws", 2, {"quantity_unit": "package"}),
            ("Old lamp", 4, {"quantity_unit": "pcs", "owner_note": "Keep"}),
        ]
        for name, quantity, fields in cards:
            payload = dict(name="CountTest " + name, quantity=quantity, parent_id=room, custom_fields=fields)
            response = await client.post("/api/items", json={"items": [payload]})
            assert response.status_code == 200
            entity = response.json()["created"][0]["id"]
            stored = await app.state.homebox_client.get_item(account.control_token, entity)
            assert stored["quantity"] == quantity
            assert fields.items() <= {f["name"]: f["textValue"] for f in stored["fields"]}.items()
        search = SearchItemsTool()
        result = await search.execute(app.state.homebox_client, account.control_token, search.Params(query="CountTest"))
        assert result.success
        assert result.data["page_counts"] == {
            "by_unit": {"pair": 3, "set": 1, "bottle": 2, "package": 2, "pcs": 4},
            "known_contents": {"pcs": "24", "ml": "2000"},
            "rows_without_unit": 0,
        }


@pytest.mark.asyncio
async def test_page_lookup_is_bounded_and_rejects_changed_results():
    from uuid import uuid4

    from homebox_companion.mcp.tools import _load_count_fields

    client = MagicMock()
    rows = [dict(id=str(uuid4()), quantity=2) for _ in range(52)]

    async def detail(token, key):
        row = item(3 if key == rows[0]["id"] else 2, "pair")
        return row | {"id": key}

    client.get_item = AsyncMock(side_effect=detail)
    await _load_count_fields(client, "test", rows)
    assert client.get_item.await_count == 50
    assert page_counts(rows) == {"by_unit": {"pair": 98}, "known_contents": {}, "rows_without_unit": 3}
