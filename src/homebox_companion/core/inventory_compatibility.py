"""Compare declared inventory properties. A candidate still needs a manual check."""

import json
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .inventory_filters import compile_filters
from .inventory_schema import encode_value
from .inventory_search import MAX_ITEMS, SearchItem


class MatchQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: UUID
    kind: Literal["drill", "battery", "supply", "cable", "socket"] = "drill"
    candidate_id: UUID | None = None
    offset: int = Field(default=0, ge=0, le=MAX_ITEMS)
    limit: int = Field(default=20, ge=1, le=50)


class Comparison(BaseModel):
    item: SearchItem
    status: Literal["candidate", "mismatch", "unknown"]
    reasons: list[str]
    missing: list[str]
    remaining_checks: list[str]


class MatchResult(BaseModel):
    collection_id: str
    kind: str
    reference: SearchItem | None
    comparisons: list[Comparison]
    complete: bool
    matched_records: int | None
    has_more: bool | None
    absence_confirmed: Literal[False] = False


def measurement(schema, fields, key, unit):
    field = schema["fields"].get(key)
    if (
        not field
        or field.get("archived")
        or field.get("unit") != unit
        or field.get("kind") not in {"decimal", "integer"}
    ):
        return None
    raw = fields.get(key)
    if not raw:
        return None
    try:
        return Decimal(encode_value(schema, key, raw))
    except ValueError:
        return None


def drill_interface(value):
    name = value.strip().casefold().replace("_", "-")
    return name if name in {"round", "hex", "sds-plus", "sds-max"} else None


def compare_drill(schema, source, other):
    a = source["fields"]
    b = other["fields"]
    chuck = drill_interface(a.get("chuck_type", ""))
    shank = drill_interface(b.get("shank_type", ""))
    low = measurement(schema, a, "chuck_min_mm", "mm")
    high = measurement(schema, a, "chuck_max_mm", "mm")
    size = measurement(schema, b, "shank_diameter_mm", "mm")
    missing = []
    if not source["reviewed"]:
        missing.append("reference.reviewed_at")
    if not other["reviewed"]:
        missing.append("item.reviewed_at")
    if not chuck:
        missing.append("reference.chuck_type")
    if not shank:
        missing.append("item.shank_type")
    if low is None or low < 0:
        missing.append("reference.chuck_min_mm")
    if high is None or high <= 0:
        missing.append("reference.chuck_max_mm")
    if size is None or size <= 0:
        missing.append("item.shank_diameter_mm")
    if not missing and low > high:
        missing.extend(["reference.chuck_min_mm", "reference.chuck_max_mm"])
    reasons = []
    if missing:
        status = "unknown"
        reasons.append("Check the markings or measure the missing fields.")
    else:
        if chuck != shank:
            reasons.append("The declared shank types differ.")
        bounds = json.dumps(
            [dict(key="shank_diameter_mm", minimum=str(a["chuck_min_mm"]), maximum=str(a["chuck_max_mm"]), unit="mm")]
        )
        try:
            condition = compile_filters(schema, bounds, set())[0]
        except ValueError:
            missing.append("item.shank_diameter_mm")
            reasons.append("Check the collection units and field limits.")
        else:
            if not condition.accepts(schema, b):
                reasons.append("The shank diameter is outside the declared range.")
        status = "unknown" if missing else "mismatch" if reasons else "candidate"
        if not reasons:
            reasons.append("The declared shank type matches and its diameter is within the inclusive range.")
    return dict(
        item=other,
        status=status,
        missing=missing,
        reasons=reasons,
        remaining_checks=["material", "operating mode", "tool and accessory condition"],
    )


# Each rule compares the requirement on the reference with the rating on the accessory.
RULES = {
    "battery": (("battery_platform", None), ("voltage_v", "v")),
    "supply": (("voltage_v", "v"), ("power_w", "w"), ("connection_type", None), ("standard", None)),
    "cable": (("connector_a", None), ("connector_b", None), ("standard", None)),
    "socket": (("drive_size_mm", "mm"), ("socket_size_mm", "mm")),
}
CHECKS = {
    "battery": ["model approval", "battery chemistry", "condition"],
    "supply": ["polarity", "current limits", "manufacturer approval"],
    "cable": ["direction", "current rating", "manufacturer approval"],
    "socket": ["profile", "torque rating", "condition"],
}


def rating(schema, record, key, unit):
    if unit:
        value = measurement(schema, record["fields"], key, unit)
        return value if value is not None and value > 0 else None
    field = schema["fields"].get(key)
    if not field or field.get("archived") or field["kind"] != "text":
        return None
    text = record["fields"].get(key, "").strip().casefold()
    if text in {"", "unknown", "n/a", "none", "?", "-", "неизвестно", "нет данных"}:
        return None
    return text


def compare_accessory(schema, kind, source, other):
    if kind == "drill":
        return compare_drill(schema, source, other)
    missing = []
    reasons = []
    if other["fields"].get("accessory_role") != kind:
        missing.append("item.accessory_role")
    for prefix, record in (("reference", source), ("item", other)):
        if not record["reviewed"]:
            missing.append(prefix + ".reviewed_at")
    for key, unit in RULES[kind]:
        required = rating(schema, source, key, unit)
        available = rating(schema, other, key, unit)
        if required is None:
            missing.append("reference." + key)
        if available is None:
            missing.append("item." + key)
        if required is None or available is None:
            continue
        if key == "power_w":
            if available < required:
                reasons.append("power_w is below the stated requirement.")
        elif required != available:
            reasons.append(key + " differs.")
    if missing:
        status = "unknown"
        reasons.append("Check the listed specifications on both items.")
    elif reasons:
        status = "mismatch"
    else:
        status = "candidate"
        reasons.append("The recorded requirements match the declared ratings.")
    return dict(item=other, status=status, missing=missing, reasons=reasons, remaining_checks=CHECKS[kind])
