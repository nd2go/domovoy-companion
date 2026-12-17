"""Item-related request/response schemas."""

from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, field_validator

from homebox_companion.core.counts import validate_count

TEXT_MARKER = "domovoy.text.v1"
TEXT_FIELDS = {TEXT_MARKER, *(f"domovoy.{key}.{lang}" for lang in ("ru", "en") for key in ("name", "description"))}


def validate_translation(fields: dict[str, str]) -> None:
    """The marker identifies the second language. The native fields keep the original text."""
    if TEXT_MARKER not in fields:
        return
    lang = fields[TEXT_MARKER]
    if lang not in ("ru", "en"):
        raise ValueError("Unsupported translation language")
    limits = {f"domovoy.name.{lang}": 255, f"domovoy.description.{lang}": 500}
    if not fields.keys() & limits.keys():
        raise ValueError("A translation needs a name or description")
    for key, value in fields.items():
        if key == TEXT_MARKER or key.strip().casefold() not in TEXT_FIELDS:
            continue
        if key not in limits or len(value) > limits[key] or not value.strip() or "\x00" in value:
            raise ValueError("Invalid or conflicting translation")


class ItemInput(BaseModel):
    """Item data for creation with all Homebox fields.

    Note: In Homebox 0.26+, both ``location_id`` and ``parent_id`` map to the
    API's ``parentId`` field. ``parent_id`` (a parent item picked in the UI)
    takes precedence over ``location_id``. The new item inherits its location
    from that parent, except on Homebox 0.27 when the parent has its own
    location override: Homebox does not pass that on, so the selected location
    is sent as the new item's ``locationId``.
    """

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    quantity: int = Field(default=1, strict=True, gt=0)
    description: str | None = None
    location_id: str | None = None  # Location to place the item in
    tag_ids: list[str] | None = None
    parent_id: str | None = None  # Parent item to nest under; takes precedence (both map to parentId)
    # Advanced fields
    serial_number: str | None = None
    model_number: str | None = None
    manufacturer: str | None = None
    purchase_price: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    purchase_from: str | None = None
    notes: str | None = None
    insured: bool = False
    schema_revision: int | None = Field(default=None, ge=0, strict=True)
    category_id: str | None = Field(default=None, max_length=64)
    # Custom fields: map of display name → text value
    custom_fields: dict[str, str] | None = None

    @field_validator("custom_fields")
    @classmethod
    def validate_contents(cls, value: dict[str, str] | None):
        if value:
            if any(name.strip().casefold() == "reviewed_at" for name in value):
                raise ValueError("Only the server can set the review time.")
            validate_count(value)
            validate_translation(value)
        return value

    def translation_conflicts(self, existing: list[dict]) -> bool:
        fields = self.custom_fields or {}
        if TEXT_MARKER not in fields:
            return False
        for field in existing:
            key = field["name"]
            if key.strip().casefold() not in TEXT_FIELDS:
                continue
            if key not in fields or field.get("type") != "text" or field.get("textValue") != fields[key]:
                return True
        return False


class BatchCreateRequest(BaseModel):
    """Batch item creation request."""

    items: list[ItemInput]
    location_id: str | None = None
