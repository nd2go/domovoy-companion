"""Read the count and optional contents without changing native quantity."""

import re
from collections import Counter
from decimal import Decimal, localcontext

UNITS = {"pcs", "piece", "pair", "kit", "set", "package", "box", "roll", "bottle"}
CONTENTS = {"pieces_per_unit": "pcs", "length_per_unit_mm": "mm", "volume_per_unit_ml": "ml"}
COUNT_FIELDS = {"quantity_unit", *CONTENTS}


def validate_count(fields: dict[str, str]):
    for key in CONTENTS:
        value = fields.get(key, "")
        if not value:
            continue
        if fields.get("quantity_unit") not in UNITS:
            raise ValueError("Select the count unit before adding contents")
        pattern = r"[0-9]{1,12}" if key == "pieces_per_unit" else r"[0-9]{1,12}(?:[.,][0-9]{1,6})?"
        if not re.fullmatch(pattern, value):
            raise ValueError("Enter a nonnegative amount per unit")


def count_fields(item: dict) -> dict[str, str]:
    source = item.get("fields")
    if not isinstance(source, list):
        return {}
    values = {}
    for field in source:
        if not isinstance(field, dict):
            continue
        name = field.get("name")
        if not isinstance(name, str) or name not in COUNT_FIELDS:
            continue
        value = field.get("textValue")
        if name in values or not isinstance(value, str) or len(value) > 500:
            return {}
        values[name] = value
    try:
        validate_count(values)
    except ValueError:
        return {}
    return values


def page_counts(items: list[dict]) -> dict:
    """Group only known units on this page. Never infer contents from a package name."""
    counts = Counter()
    amounts: dict[str, Decimal] = {}
    unknown = 0
    with localcontext() as ctx:
        ctx.prec = 50
        for item in items:
            value = item.get("quantity")
            fields = count_fields(item)
            unit = fields.get("quantity_unit")
            if type(value) is not int or value < 0 or value > 2**63 - 1 or unit not in UNITS:
                unknown += 1
                continue
            counts["pcs" if unit == "piece" else unit] += value
            for key, measure in CONTENTS.items():
                if raw := fields.get(key):
                    amount = Decimal(raw.replace(",", "."))
                    amounts[measure] = amounts.get(measure, Decimal(0)) + value * amount
    return {
        "by_unit": dict(counts),
        "known_contents": {k: format(v, "f") for k, v in amounts.items()},
        "rows_without_unit": unknown,
    }
