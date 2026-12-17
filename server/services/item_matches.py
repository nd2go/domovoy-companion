"""Compare declared inventory facts without making a write or using photos."""

from typing import Annotated

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from homebox_companion.homebox.asset_id import normalize_asset_id

Value = Annotated[str, Field(max_length=512)]


class Probe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Value
    manufacturer: Value | None = None
    model_number: Value | None = None
    serial_number: Value | None = None
    asset_id: Value | None = None
    properties: dict[Annotated[str, Field(min_length=1, max_length=96)], Value] = Field(
        default_factory=dict, max_length=64
    )


def normalize(value) -> str:
    return " ".join(value.split()).casefold() if isinstance(value, str) else ""


def compare(probe: Probe):
    try:
        asset = normalize_asset_id(probe.asset_id)
    except ValueError as exc:
        raise HTTPException(422, "Check the asset ID.") from exc
    names = {
        "serial_number": "serialNumber",
        "model_number": "modelNumber",
        "manufacturer": "manufacturer",
        "name": "name",
    }
    expected = {key: normalize(getattr(probe, key)) for key in names}
    ignore = {"source_note", "quantity_unit", "reviewed_at", "inventory_category", "asset_id", *names}
    props = {
        key: normalize(value)
        for key, value in probe.properties.items()
        if key not in ignore and not key.startswith("domovoy") and normalize(value)
    }
    candidates = []

    def visit(record, item):
        matches = []
        conflicts = []
        if asset and asset != "0" and item.get("assetId"):
            (matches if normalize_asset_id(item["assetId"]) == asset else conflicts).append("asset_id")
        other_names = {normalize(record["fields"].get("domovoy.name." + lang)) for lang in ("ru", "en")}
        for key, native in names.items():
            if key == "name" and expected[key] and expected[key] in other_names:
                matches.append(key)
                continue
            value = normalize(item.get(native))
            if value and expected[key]:
                (matches if value == expected[key] else conflicts).append(key)
        supplied = record["fields"]
        for key, value in props.items():
            if actual := normalize(supplied.get(key)):
                (matches if actual == value else conflicts).append("property:" + key)
        identity = any(k in matches for k in ("asset_id", "serial_number"))
        model = "model_number" in matches
        if not (identity or model or "name" in matches or len(matches) >= 2):
            return
        weak = not identity and not model and len(matches) < 2
        score = 100 * int(identity) + 10 * int(model) + min(9, len(matches))
        candidates.append(
            dict(
                id=record["id"],
                name=record["name"],
                quantity=record["quantity"],
                unit=record["unit"],
                path=[step["name"] for step in record["path"][:-1]],
                matches=matches,
                conflicts=conflicts,
                score=score,
                allow_quantity=not weak and all(k == "name" for k in conflicts),
            )
        )
        candidates.sort(key=lambda c: (-c["score"], c["id"]))
        del candidates[11:]

    return visit, candidates
