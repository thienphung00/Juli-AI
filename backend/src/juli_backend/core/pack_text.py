"""Pack TEXT parser: how many single items one sold unit contains, read from a name.

Kernel code (no database, no business rules): ``pack_count_from_name`` is the reading the seller
template and the builder show ("Combo 3 hộp" 3, "combo 10 hộp size L" 10, "Combo 2 30cm x5m" 2,
"Set 3 ..." 3, "Bộ 3 hộp" 3 (Q167, owner 2026-12-17); any other name ``None``). Only the words
"combo", "set" and "bộ" count: a size such as "30cm" or "1040ml" is not a pack.
``pack_count_of_line_name`` (R0.B12) is the order-line profit
reading: the same, then a bare "xN". Bill of materials and cost stay in
``services.shopee_profit.pack``.
"""

from __future__ import annotations

import re
import unicodedata

#: A pack larger than this is not a pack count (a typo in a name, a size).
MAX_PACK_COUNT = 100
_PACK = re.compile(r"(?<!\w)(?:combo|set|bộ)\s*(\d{1,3})(?!\d)")


def pack_count_from_name(name: str | None) -> int | None:
    """The pack count a variation name states ("Combo 3 hộp" -> 3), else ``None``."""
    if not name:
        return None
    text = unicodedata.normalize("NFC", name).casefold()
    match = _PACK.search(text)
    if match is None:
        return None
    count = int(match.group(1))
    return count if 1 <= count <= MAX_PACK_COUNT else None


#: R0.B12: a bare multiplier ("x3", "Hộp X2", "×4"): the x stands alone (not inside a word) and
#: the number ends the token. ``NxN`` dimensions ("30x40", "30 x 40cm") and sizes ("x5m") are not
#: packs: a digit right before the x, or a letter right after the number, rules it out.
_BARE_X = re.compile(r"(?<![\w.,])[x×]\s?(\d{1,3})(?![\d\w.,])")
_DIGIT_BEFORE = re.compile(r"\d\s*$")


def _bare_pack(text: str) -> int | None:
    for match in _BARE_X.finditer(text):
        if _DIGIT_BEFORE.search(text[: match.start()]):
            continue  # "30 x 40": a dimension
        count = int(match.group(1))
        return count if 2 <= count <= MAX_PACK_COUNT else None
    return None


def pack_count_of_line_name(name: str | None) -> int | None:
    """R0.B12, the order-line profit reading of a variation name: "combo N" / "set N" first
    (:func:`pack_count_from_name`, unchanged), then a bare "xN" as pack N; ``None`` otherwise."""
    named = pack_count_from_name(name)
    if named is not None or not name:
        return named
    return _bare_pack(unicodedata.normalize("NFC", name).casefold())
