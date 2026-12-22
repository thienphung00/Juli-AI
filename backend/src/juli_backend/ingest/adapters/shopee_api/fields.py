"""Reading Shopee answer fields as the gateway's row values (fields only, no formula)."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any


def records(value: Any) -> list[Mapping[str, Any]]:
    """The objects of a list field (anything else: none)."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def response_of(body: Mapping[str, Any]) -> Any:
    return body.get("response")


def text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    out = value.strip()[:limit]
    return out or None


def id_text(value: Any) -> str | None:
    """A Shopee id (int or digit string) as the digit string the row models take; 0 is none."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return str(value)
    if isinstance(value, str) and value.strip().isdigit() and int(value) > 0:
        return value.strip()
    return None


def count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        return None
    return int(value)


def amount(value: Any, *, signed: bool = False) -> int | str | None:
    """A money amount as stated (JSON-safe: an int when whole, else a decimal string)."""
    if isinstance(value, bool) or not isinstance(value, int | float | str | Decimal):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    if not number.is_finite() or (number < 0 and not signed):
        return None
    if number == number.to_integral_value():
        return int(number)
    return str(number.normalize())


def put(row: dict[str, Any], key: str, value: Any) -> None:
    """Set ``key`` only when the answer stated a value (unknown stays absent, never 0)."""
    if value is not None:
        row[key] = value
