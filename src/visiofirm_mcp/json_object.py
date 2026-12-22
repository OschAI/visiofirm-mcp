"""JSON objects from outside, checked before they are used."""

from __future__ import annotations

JsonObject = dict[str, object]


def json_object(value: object, what: str) -> JsonObject:
    if not isinstance(value, dict):
        raise ValueError(f"{what} is not a JSON object")
    return value
