"""Net size TEXT parser: the size one sold unit contains, read from a name (D600).

Kernel code (no database, no business rules, nothing imported above core). It is the ONE size
reader: ``services/shop_keywords/decompose.py`` reads its size facets through :func:`size_at`
and :func:`is_size_key`, and Market Search grouping (ETL-I3, D597: each size is its own product)
reads a listing's size with :func:`net_size_from_name`. :func:`fold` is the one matching key
(lower case, diacritics stripped, ``đ`` -> ``d``); ``decompose.fold`` is this function.

- a metric size is a number with a unit written against it or after a space: ``500ml``,
  ``500 ml``, ``1,5l``, ``1kg``, ``250gr``;
- a count size is a number then a count word: ``30 viên``, ``2 cuộn``;
- :func:`net_size_from_name` gives one canonical value: the first metric size, volume in ``ml``
  and mass in ``g`` (``1,5l`` and ``1500 ml`` are both ``1500ml``), else the first count size
  that is not a pack ("Combo 2 chai" is a pack of 2, ``core.pack_text``), else ``None``.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation

#: Metric units are written against the number ("500ml"), count units after a space.
METRIC_UNITS: dict[str, str] = {
    "ml": "ml",
    "l": "l",
    "lit": "l",
    "g": "g",
    "gr": "g",
    "gram": "g",
    "kg": "kg",
    "mg": "mg",
    "cm": "cm",
    "mm": "mm",
    "m": "m",
    "oz": "oz",
}
COUNT_UNITS: dict[str, str] = {
    "vien": "viên",
    "goi": "gói",
    "hop": "hộp",
    "chai": "chai",
    "tui": "túi",
    "mieng": "miếng",
    "cai": "cái",
    "ong": "ống",
    "tuyp": "tuýp",
    "cuon": "cuộn",
    "doi": "đôi",
    "set": "set",
    "chiec": "chiếc",
}
#: A canonical metric unit and the factor to the base unit a group compares on.
_CANONICAL: dict[str, tuple[str, Decimal]] = {
    "l": ("ml", Decimal(1000)),
    "kg": ("g", Decimal(1000)),
}
#: Pack words (``core.pack_text``): a count right after one is a pack, not a net size.
PACK_WORDS = frozenset({"combo", "set", "bo"})

NUMBER = re.compile(r"^\d+(?:[.,]\d+)?$")
NUMBER_UNIT = re.compile(r"^(\d+(?:[.,]\d+)?)([a-z]+)$")
#: A word, or a number that keeps its decimal part and a unit written against it ("1,5l").
WORD = re.compile(r"\d+(?:[.,]\d+)*[^\W\d_]*|[^\W_]+", re.UNICODE)


def fold(text: str) -> str:
    """Matching key: lower case, diacritics stripped, ``đ`` → ``d``."""
    decomposed = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def name_keys(text: str) -> list[str]:
    """The folded words of a name, in order (NFC, lower case, :data:`WORD`)."""
    return [fold(w) for w in WORD.findall(unicodedata.normalize("NFC", text.lower()))]


def _is_unit(unit: str) -> bool:
    return unit in METRIC_UNITS or unit in COUNT_UNITS


def size_at(keys: Sequence[str], at: int) -> tuple[int, str, str] | None:
    """A size at word ``at`` of folded words: ``(words used, number text, unit key)``.

    "500ml" is one word, "500" "ml" two; ``None`` when no size starts there."""
    key = keys[at]
    joined = NUMBER_UNIT.match(key)
    if joined and _is_unit(joined.group(2)):
        return 1, joined.group(1), joined.group(2)
    if NUMBER.match(key) and at + 1 < len(keys) and _is_unit(keys[at + 1]):
        return 2, key, keys[at + 1]
    return None


def size_display(number: str, unit: str) -> str:
    """The size as a keyword shows it: "500ml", "1,5l", "30 viên" (the number as written)."""
    if unit in METRIC_UNITS:
        return f"{number}{METRIC_UNITS[unit]}"
    return f"{number} {COUNT_UNITS[unit]}"


def is_size_key(key: str) -> bool:
    """True for a folded word that is one size ("500ml", "30 vien" with its space removed)."""
    joined = NUMBER_UNIT.match(key.replace(" ", ""))
    return joined is not None and _is_unit(joined.group(2))


def _canonical(number: str, unit: str) -> str | None:
    try:
        value = Decimal(number.replace(",", "."))
    except InvalidOperation:
        return None
    if unit in METRIC_UNITS:
        base = METRIC_UNITS[unit]
        base, factor = _CANONICAL.get(base, (base, Decimal(1)))
        text = format((value * factor).normalize(), "f")
        return f"{text}{base}"
    return f"{format(value.normalize(), 'f')} {COUNT_UNITS[unit]}"


def net_size_from_name(name: str | None) -> str | None:
    """The canonical net size a name states ("1,5l" -> "1500ml"), else ``None``."""
    if not name:
        return None
    keys = name_keys(name)
    count: str | None = None
    i = 0
    while i < len(keys):
        found = size_at(keys, i)
        if found is None:
            i += 1
            continue
        length, number, unit = found
        if unit in METRIC_UNITS:
            return _canonical(number, unit)
        after_pack = i > 0 and keys[i - 1] in PACK_WORDS
        if count is None and not after_pack:
            count = _canonical(number, unit)
        i += length
    return count


__all__ = [
    "COUNT_UNITS",
    "METRIC_UNITS",
    "NUMBER",
    "NUMBER_UNIT",
    "PACK_WORDS",
    "WORD",
    "fold",
    "is_size_key",
    "name_keys",
    "net_size_from_name",
    "size_at",
    "size_display",
]
