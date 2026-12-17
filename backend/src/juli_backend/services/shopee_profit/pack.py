"""Pack multiplier and bill of materials: how many single items one sold unit contains (P91 D-12).

Combo variations reuse the base SKU ("Combo 3 hộp", "Combo 5 hộp", "Combo 10 hộp" all carry
G500001), so a SKU's giá vốn is the cost of ONE item and a sold unit costs ``pack_count`` of
them. A listing with no SKU of its own (a multi-product combo) has a bill of materials instead:
component SKU x quantity. Packaging is per ORDER LINE and is never multiplied here.

``pack_count_from_name`` (parser in ``core.pack_text``, re-exported here) is the default the
seller template shows and the profit reads until the seller says otherwise: "Combo 3 hộp" 3,
"combo 10 hộp size L" 10, "Combo 2 30cm x5m" 2, "Set 3 ..." 3; any other name 1. Only the words
"combo" and "set" count - a "Bộ 2 màu" or a size such as "30cm" is not a pack.

``line_pack_count`` (R0.B12) is the order-line profit reading only: it adds a bare "xN" and fills
an empty variation name from the catalogue names of the line's variation SKU. The builder and
the seller template keep ``pack_count_from_name``; the unit-cost readers use
``pack_count_of_line_name``.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from juli_backend.core.money import ZERO
from juli_backend.core.pack_text import (
    MAX_PACK_COUNT,
    pack_count_from_name,
    pack_count_of_line_name,
)

__all__ = [
    "MAX_PACK_COUNT",
    "SOURCE_NAME",
    "SOURCE_SET",
    "SOURCE_SINGLE",
    "SOURCE_UNKNOWN",
    "Component",
    "components_cost",
    "line_pack_count",
    "line_pack_unknown",
    "measure_from_text",
    "pack_count_from_name",
    "pack_count_of_line_name",
    "parse_components",
    "price_per_measure",
]

SOURCE_SET = "set"
SOURCE_NAME = "name"
SOURCE_SINGLE = "single"
#: D487: a line whose variant cannot be resolved (shown as unknown, costed as one item).
SOURCE_UNKNOWN = "unknown"


def line_pack_count(variation_name: str | None, sku_names: Sequence[str | None] = ()) -> int | None:
    """R0.B12 (D473 Q5, read time only; stored lines are never rewritten): the pack count of one
    order line. A line with a variation name reads it (:func:`pack_count_of_line_name`). A line
    stored with an EMPTY name reads the catalogue names of its variation SKU (``sku_names``) when
    they agree on one count (combo variations sharing a base SKU disagree: no count)."""
    if variation_name and variation_name.strip():
        return pack_count_of_line_name(variation_name)
    counts = {pack_count_of_line_name(n) for n in sku_names if n and n.strip()}
    return counts.pop() if len(counts) == 1 else None


def line_pack_unknown(variation_name: str | None, sibling_names: Sequence[str | None] = ()) -> bool:
    """D488: a variant is pack-unknown only when its own name states no pack while at least one
    sibling variant of the same product does. A product no variant of which states a pack is a
    genuine single ("Màu đỏ" next to "Màu xanh"), never unknown. Call it only after the variant's
    own name (and any seller rule) failed to give a count."""
    if variation_name and pack_count_of_line_name(variation_name) is not None:
        return False
    return any(pack_count_of_line_name(n) is not None for n in sibling_names if n and n.strip())


_MEASURE = re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*(ml|l|lít|lit|g|gr|kg)(?![a-z])")
_MEASURE_BASE = {
    "ml": ("ml", Decimal(1)),
    "l": ("ml", Decimal(1000)),
    "lít": ("ml", Decimal(1000)),
    "lit": ("ml", Decimal(1000)),
    "g": ("g", Decimal(1)),
    "gr": ("g", Decimal(1)),
    "kg": ("g", Decimal(1000)),
}


def measure_from_text(*texts: str | None) -> tuple[Decimal, str] | None:
    """The first content a name states, in ml or g ("Dầu gội 500ml" -> (500, "ml"), "1,5 kg" ->
    (1500, "g")); ``None`` when no text has one (units such as "hộp" are counted, not measured)."""
    for text in texts:
        if not text:
            continue
        match = _MEASURE.search(unicodedata.normalize("NFC", text).casefold())
        if match is None:
            continue
        base, factor = _MEASURE_BASE[match.group(2)]
        amount = Decimal(match.group(1).replace(",", ".")) * factor
        if amount > 0:
            return amount, base
    return None


def price_per_measure(
    price: Decimal | None, pack_count: int, *texts: str | None
) -> tuple[Decimal, str] | None:
    """``(price per 100 ml / 100 g, "100 ml" / "100 g")`` of one sold unit holding ``pack_count``
    packs of the stated content; ``None`` when there is no price or no stated content."""
    found = measure_from_text(*texts)
    if price is None or found is None:
        return None
    amount, base = found
    return price * 100 / (amount * max(pack_count, 1)), f"100 {base}"


@dataclass(frozen=True)
class Component:
    """One line of a bill of materials: ``qty`` of the component SKU ``sku``."""

    sku: str
    qty: int


def parse_components(value: object) -> tuple[Component, ...]:
    """A stored ``pack_components`` rule value (``[{"sku": "...", "qty": 2}, ...]``) as
    components; an unreadable entry is dropped."""
    if not isinstance(value, Sequence) or isinstance(value, str | bytes):
        return ()
    out: list[Component] = []
    for entry in value:
        if not isinstance(entry, Mapping):
            continue
        sku, qty = entry.get("sku"), entry.get("qty")
        if isinstance(sku, str) and sku.strip() and isinstance(qty, int) and qty >= 1:
            out.append(Component(sku.strip(), qty))
    return tuple(out)


def components_cost(
    components: Sequence[Component], unit_costs: Mapping[str, Decimal]
) -> Decimal | None:
    """Σ component unit cost x qty per sold unit; ``None`` when any component has no cost."""
    total = ZERO
    for component in components:
        unit = unit_costs.get(component.sku)
        if unit is None:
            return None
        total += unit * component.qty
    return total
