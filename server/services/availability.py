"""Store explicit availability on the Homebox entity."""

from typing import Literal, get_args

from fastapi import HTTPException

from homebox_companion.tools.vision.models import HomeboxItemField

FIELD = "domovoy.stock.v1"
Status = Literal["available", "in_use", "stored", "lent", "repair", "lost", "sold", "discarded", "exhausted"]


def read(fields: list | None) -> str | None:
    entries = [f for f in fields or [] if f.get("name") == FIELD]
    if not entries:
        return None
    status = entries[0].get("textValue")
    if len(entries) != 1 or entries[0].get("type") != "text" or status not in get_args(Status):
        raise HTTPException(409, "Check the availability field in Homebox.")
    return status


def set_status(payload: dict, status: Status):
    fields = payload["fields"]
    if read(fields) is None:
        fields.append(HomeboxItemField(name=FIELD, textValue=status).model_dump(by_alias=True))
    else:
        for field in fields:
            if field["name"] == FIELD:
                field["textValue"] = status
