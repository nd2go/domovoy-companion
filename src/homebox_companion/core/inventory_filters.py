"""Compile typed inventory filters once for a selected collection."""

import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from .inventory_schema import ID, SchemaError, check, encode_value


class PropertyFilter(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    key: str = Field(max_length=64)
    values: list[str] | None = Field(default=None, min_length=1, max_length=32)
    minimum: str | None = None
    maximum: str | None = None
    unit: str | None = Field(default=None, max_length=64)


FILTERS = TypeAdapter(Annotated[list[PropertyFilter], Field(min_length=1, max_length=16)])


@dataclass(frozen=True)
class Condition:
    key: str
    values: frozenset[str]
    low: Decimal | None
    high: Decimal | None

    def accepts(self, schema: dict, fields: dict[str, str]) -> bool:
        raw = fields.get(self.key)
        if not raw:
            return False
        try:
            stored = encode_value(schema, self.key, raw)
        except SchemaError:
            return False
        if self.values:
            if schema["fields"][self.key]["kind"] == "choices":
                return not self.values.isdisjoint(json.loads(stored))
            return stored in self.values
        measured = Decimal(stored)
        return (self.low is None or measured >= self.low) and (self.high is None or measured <= self.high)


def compile_filters(schema: dict, raw: str, reserved: set[str]) -> list[Condition]:
    conditions = []
    used = set(reserved)
    for spec in FILTERS.validate_json(raw):
        key = spec.key
        field = schema["fields"].get(key)
        check(ID.fullmatch(key) and field and not field.get("archived"), "Unknown or archived field")
        check(key not in used, "Use one condition per field")
        used.add(key)
        bounds = spec.minimum is not None or spec.maximum is not None
        check(bounds != (spec.values is not None), "Use either a set or an inclusive range")
        values = set()
        low = high = None
        if bounds:
            check(field["kind"] in {"integer", "decimal"}, "Ranges require numeric properties")
            if spec.minimum is not None:
                check(spec.minimum, "Missing lower bound")
                low = Decimal(encode_value(schema, key, spec.minimum, spec.unit))
            if spec.maximum is not None:
                check(spec.maximum, "Missing upper bound")
                high = Decimal(encode_value(schema, key, spec.maximum, spec.unit))
            check(low is None or high is None or low <= high, "Reversed bounds")
        else:
            for value in spec.values or []:
                check(value.strip(), "Use the unknown filter for empty values")
                if field["kind"] == "choices":
                    check(spec.unit is None and value in field.get("options", []), "Invalid choice")
                    values.add(value)
                else:
                    values.add(encode_value(schema, key, value, spec.unit))
        conditions.append(Condition(key, frozenset(values), low, high))
    return conditions
