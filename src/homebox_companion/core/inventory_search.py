"""Shared input and result types for read-only inventory clients."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .inventory_schema import ID

MAX_ITEMS = 10_000


class Search(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: str = Field(default="", max_length=200)
    item_id: UUID | None = None
    category: str | None = Field(default=None, max_length=64)
    location_id: UUID | None = None
    tag: list[UUID] = Field(default_factory=list, max_length=16)
    field: list[str] = Field(default_factory=list, max_length=16)
    unknown: list[str] = Field(default_factory=list, max_length=16)
    filters: str | None = Field(default=None, max_length=4096)
    reviewed: bool | None = None
    pageSize: int = Field(default=100, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=MAX_ITEMS)
    limit: int = Field(default=20, ge=1, le=50)

    def criteria(self) -> dict[str, str]:
        if self.category is not None and not ID.fullmatch(self.category):
            raise ValueError("Check the category key.")
        result = {}
        for expression in self.field:
            name, _, value = expression.partition("=")
            if not ID.fullmatch(name) or not value.strip() or len(value) > 500 or name in result:
                raise ValueError("Specify one key=value per field.")
            result[name] = value.strip()
        if any(not ID.fullmatch(name) or name in result for name in self.unknown):
            raise ValueError("Check the unknown property names.")
        return result


class PathEntry(BaseModel):
    progress: str | None = None
    id: UUID
    name: str


class SearchItem(BaseModel):
    id: UUID
    name: str
    description: str | None
    quantity: int | float
    unit: str | None
    reviewed: bool
    source_note: str | None
    reviewed_at: str | None
    fields: dict[str, str]
    photo_ids: list[UUID]
    primary_photo_id: UUID | None
    link: str
    path: list[PathEntry]


class SearchResult(BaseModel):
    collection_id: str
    coverage: str
    absence_confirmed: bool
    items: list[SearchItem]
    complete: bool
    observed_records: int
    matched_records: int | None
    total_quantity: int | None
    by_unit: dict[str, int] | None
    known_contents: dict[str, str] | None
    unreviewed_records: int | None
    unknown_count_records: int | None
    has_more: bool | None
    available_by_unit: dict[str, int] | None = None
    unknown_availability_records: int | None = None
