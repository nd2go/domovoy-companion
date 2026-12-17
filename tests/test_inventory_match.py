"""Check the evidence on both sides of the inventory comparison."""

from uuid import UUID, uuid4

import httpx
import pytest
from test_auth_http_contracts import _contract_client, _settings
from test_inventory_search import HEADERS, Catalog

from homebox_companion.core import persistent_settings
from homebox_companion.core.inventory_client import InventoryClient
from homebox_companion.core.inventory_compatibility import MatchQuery

URL = "/api/inventory/find_compatible"


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(persistent_settings, "DATA_DIR", tmp_path)
    return Catalog()


def add(catalog, **fields):
    return catalog.add(1, name="Identical name", inventory_category="drill", **fields)


@pytest.mark.asyncio
async def test_declared_shank_and_inclusive_range(catalog):
    source = add(catalog, chuck_type="round", chuck_min_mm="1.5", chuck_max_mm="10")
    keys = [
        add(catalog, shank_type="round", shank_diameter_mm=value, diameter_mm="6")
        for value in ("1.5", "10", "1.49", "10.01", "", "0", "bad")
    ]
    keys.append(add(catalog, shank_type="hex", shank_diameter_mm="6"))
    keys.append(add(catalog, shank_diameter_mm="6"))
    keys.append(add(catalog, checked=False, shank_type="round", shank_diameter_mm="6"))
    catalog.add(1, inventory_category="clothing", shank_type="round", shank_diameter_mm="6")
    async with _contract_client(_settings(_env_file=None), catalog) as client:
        client.headers.update(HEADERS)
        local = InventoryClient(client)
        result = await local.find_compatible(MatchQuery(item_id=UUID(source)))
        assert result.complete and result.reference and result.reference.link == "/item/" + source
        assert result.matched_records == 10 and result.reference.fields["chuck_type"] == "round"
        assert [str(x.item.id) for x in result.comparisons] == keys
        assert [x.status for x in result.comparisons] == [
            "candidate",
            "candidate",
            "mismatch",
            "mismatch",
            "unknown",
            "unknown",
            "unknown",
            "mismatch",
            "unknown",
            "unknown",
        ]
        for record in result.comparisons:
            assert record.item.source_note == "counted" and record.item.path[0].name == "Box 2"
            assert record.item.link == "/item/" + str(record.item.id)
            assert record.reasons and "material" in record.remaining_checks
            assert bool(record.missing) == (record.status == "unknown")
        q = {"item_id": source}
        assert (await client.get(URL, params=q | {"candidate_id": source})).status_code == 422
        assert (await client.get(URL, params=q | {"candidate_id": str(uuid4())})).status_code == 404
        assert (await client.get(URL, params=q | {"collection": "other"})).status_code == 422
        assert (await client.post(URL, json=q)).status_code == 405
        catalog.fault = "path"
        partial = await local.find_compatible(MatchQuery(item_id=UUID(source)))
        assert not partial.complete and partial.matched_records is None and not partial.comparisons
        catalog.fault = "auth"
        with pytest.raises(httpx.HTTPStatusError) as err:
            await local.find_compatible(MatchQuery(item_id=UUID(source)))
        assert err.value.response.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key,value",
    [("chuck_type", ""), ("chuck_type", "unknown"), ("chuck_min_mm", ""), ("chuck_max_mm", ""), ("chuck_min_mm", "11")],
)
async def test_require_the_actual_range_and_chuck(catalog, key, value):
    fields = dict(chuck_type="sds_plus", chuck_min_mm="1", chuck_max_mm="10")
    source = add(catalog, **(fields | {key: value}))
    other = add(catalog, shank_type="SDS-Plus", shank_diameter_mm="6")
    async with _contract_client(_settings(_env_file=None), catalog) as client:
        r = await client.get(URL, params={"item_id": source, "candidate_id": other}, headers=HEADERS)
        item = r.raise_for_status().json()["comparisons"][0]
        assert item["status"] == "unknown" and "reference." + key in item["missing"]
