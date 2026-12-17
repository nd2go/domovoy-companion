"""Match stored words and common measurements without a translation request."""

import json
import re
import unicodedata

from .inventory_filters import compile_filters

GROUPS = (
    "sneaker sneakers trainer trainers кроссовки кроссовка кроссовок кроссовках кроссовками кроссовкам",
    "shirt shirts tshirt tshirts футболка футболки футболок футболку футболке футболками",
    "shoe shoes footwear обувь обуви обувью",
    "clothing clothes apparel одежда одежды одежду одежде",
    "red красный красная красное красные красных красную красного",
    "blue синий синяя синие синего синих",
    "black черный черная черные черных",
    "white белый белая белые белых",
    "bit bits сверло сверла сверл сверлом сверлу",
    "drill drills дрель дрели дрелей",
    "tool tools инструмент инструменты инструментов",
    "screw screws винт винты винтов шуруп шурупы шурупов",
    "bolt bolts болт болты болтов",
    "fastener fasteners крепеж крепежа",
    "cable cables кабель кабели кабелей",
    "book books книга книги книг книгу",
    "box boxes бокс боксы боксе бокса боксов коробка коробки коробке коробок",
    "cabinet cabinets cupboard шкаф шкафы шкафу шкафа шкафов",
    "shelf shelves полка полки полке полок",
    "office кабинет кабинете кабинета офис офисе офиса",
    "garage гараж гараже гаража",
    "fan fans вентилятор вентиляторы вентиляторов",
    "appliance appliances техника техники",
    "electrical электрика",
    "electronics электроника электроники",
    "container containers контейнер контейнеры контейнеров",
)
WORDS = {word: group.split()[0] for group in GROUPS for word in group.split()}
UNITS = {
    "мм": "mm",
    "mm": "mm",
    "см": "cm",
    "cm": "cm",
    "г": "g",
    "g": "g",
    "кг": "kg",
    "kg": "kg",
    "вт": "w",
    "w": "w",
    "v": "v",
    "в": "v",
    "мл": "ml",
    "ml": "ml",
    "л": "l",
    "l": "l",
}
MEASUREMENTS = {
    "mm": "diameter_mm",
    "cm": "diameter_mm",
    "g": "mass_g",
    "kg": "mass_g",
    "w": "power_w",
    "v": "voltage_v",
    "l": "volume_ml",
    "ml": "volume_ml",
}
SCREW = re.compile(r"(?<!\w)[mм](\d+(?:[.,]\d+)?)\s*[xх×]\s*(\d+(?:[.,]\d+)?)(?:\s*(?:mm|мм))?(?![\w.,])")
MEASURE = re.compile(r"(?<![\w.,+\-])(\d+(?:[.,]\d+)?)\s*(mm|мм|cm|см|w|вт|v|в|g|г|кг|kg|ml|мл|л|l)(?!\w)")
WORD = re.compile(r"[^\W_]+(?:[./-][^\W_]+)*")


def normalize(value: str) -> str:
    text = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    text = re.sub(r"\bt[-‑‐ ]shirts?\b", "tshirt", text)
    return re.sub(r"\bdrill\s+bits?\b", "bit", text)


def words(text):
    tokens = [WORDS.get(w, w) for w in WORD.findall(text)]
    result = set(tokens)
    for left, right in zip(tokens, tokens[1:], strict=False):
        if left in {"box", "cabinet", "shelf"} and right.isdecimal():
            result.add(left + "#" + right)
    return result


def prepare(text, schema):
    text = normalize(text.strip())
    if not text:
        return set(), []
    filters = []

    def thread(match):
        size, length = (s.replace(",", ".") for s in match.groups())
        filters.extend([dict(key="thread", values=["M" + size]), dict(key="length_mm", values=[length], unit="mm")])
        return " "

    def measure(match):
        value, raw_unit = match.groups()
        unit = UNITS[raw_unit]
        field = MEASUREMENTS[unit]
        filters.append(dict(key=field, values=[value.replace(",", ".")], unit=unit))
        return " "

    remaining = MEASURE.sub(measure, SCREW.sub(thread, text))
    wanted = words(remaining)
    if len(wanted) > 1:
        wanted -= {"в", "из", "на", "in", "the", "on"}
    if not wanted and not filters:
        raise ValueError("Enter words or a measurement.")
    return wanted, compile_filters(schema, json.dumps(filters), set()) if filters else []


def matches(wanted, item, fields, path, schema):
    if not wanted:
        return True
    parts = [item["name"], item.get("description") or "", *(p["name"] for p in path[:-1])]
    for key, value in fields.items():
        if key not in {"source_note", "reviewed_at", "domovoy.text.v1", "quantity_unit"}:
            parts.append(value)
    key = fields.get("inventory_category")
    seen = set()
    while key and key not in seen:
        seen.add(key)
        category = schema["categories"].get(key)
        if not category:
            break
        parts.append(key)
        label = words(normalize(category["label"]))
        if wanted == label:
            return True
        key = category["parent"]
    tokens = set()
    partial = next(iter(wanted)) if len(wanted) == 1 else ""
    allow_partial = len(partial) >= 3 and partial.isalpha() and partial not in WORDS
    for part in parts:
        text = normalize(part)
        if allow_partial and partial in text:
            return True
        tokens.update(words(text))
        if wanted.issubset(tokens):
            return True
    return False
