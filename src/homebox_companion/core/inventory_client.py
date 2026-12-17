"""Read the selected collection through an existing Companion session."""

from uuid import UUID

import httpx

from .inventory_compatibility import MatchQuery, MatchResult
from .inventory_search import Search, SearchResult


class InventoryClient:
    def __init__(self, client: httpx.AsyncClient):
        self._client = client

    async def _read(self, path: str, query: Search) -> SearchResult:
        result = await self._client.get(
            "/api/inventory/" + path,
            params=query.model_dump(mode="json", exclude_none=True),
            timeout=65,
            follow_redirects=False,
        )
        return SearchResult.model_validate(result.raise_for_status().json())

    async def search_items(self, query: Search) -> SearchResult:
        return await self._read("search_items", query)

    async def list_container(self, location_id: UUID, query: Search) -> SearchResult:
        return await self._read("list_container", query.model_copy(update={"location_id": location_id}))

    async def count_items(self, query: Search) -> SearchResult:
        return await self._read("count_items", query)

    async def get_item(self, item_id: UUID) -> SearchResult:
        return await self._read("get_item", Search(item_id=item_id))

    async def list_locations(self) -> dict:
        response = await self._client.get("/api/inventory/list_locations", timeout=65, follow_redirects=False)
        return response.raise_for_status().json()

    async def get_inventory_status(self) -> dict:
        response = await self._client.get("/api/inventory/get_inventory_status", timeout=65, follow_redirects=False)
        return response.raise_for_status().json()

    async def find_compatible(self, query: MatchQuery) -> MatchResult:
        result = await self._client.get(
            "/api/inventory/find_compatible",
            params=query.model_dump(mode="json", exclude_none=True),
            timeout=65,
            follow_redirects=False,
        )
        return MatchResult.model_validate(result.raise_for_status().json())
