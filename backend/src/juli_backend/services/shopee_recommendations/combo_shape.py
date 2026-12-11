"""The one reader of a combo card's tiers (D10-combo-spec-engine-tiers-x).

A combo (``bundle_deal``) card comes in two shapes:

- manual (P97 D85.15): ``tiers`` ``[{qty, value}]`` plus ``discount_type`` (pct, amount,
  special_price);
- engine: ``tier2_pct`` / ``tier3_pct`` -- tiers 2 and 3, type percent.

The fill queue and the plan's spec both read it here, so an engine combo is never ``no_spec``.
A leaf module on purpose: ``bundle_tiers`` already imports ``fill_queue``.
"""

from __future__ import annotations

from typing import Any

MAX_COMBO_TIERS = 5
MAX_COMBO_QTY = 9999
COMBO_TYPES = ("pct", "amount", "special_price")


def _num(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return int(value) if float(value) == int(value) else float(value)


def combo_tiers(inputs: dict[str, Any]) -> tuple[str, list[dict[str, int]]] | None:
    """``(discount_type, tiers)`` of a combo card, or None when it is not fillable: quantities
    ascending and different (2..9999), a percent in 1..99, an amount or a special price above 0
    (whole dong). Cards the engine generated carry ``tier2_pct`` / ``tier3_pct`` (type percent)."""
    dtype = str(inputs.get("discount_type") or "pct")
    raw = inputs.get("tiers")
    if raw is None:
        raw = [
            {"qty": q, "value": inputs[k]}
            for q, k in ((2, "tier2_pct"), (3, "tier3_pct"))
            if inputs.get(k) is not None
        ]
    if dtype not in COMBO_TYPES or not isinstance(raw, list):
        return None
    tiers: list[dict[str, int]] = []
    for row in raw:
        qty = _num(row.get("qty")) if isinstance(row, dict) else None
        value = _num(row.get("value")) if isinstance(row, dict) else None
        if qty is None or value is None or qty != int(qty) or value != int(value):
            return None
        tiers.append({"qty": int(qty), "value": int(value)})
    if not 1 <= len(tiers) <= MAX_COMBO_TIERS:
        return None
    if any(not 2 <= t["qty"] <= MAX_COMBO_QTY or t["value"] <= 0 for t in tiers):
        return None
    if dtype == "pct" and any(t["value"] > 99 for t in tiers):
        return None
    qtys = [t["qty"] for t in tiers]
    return (dtype, tiers) if qtys == sorted(set(qtys)) else None
