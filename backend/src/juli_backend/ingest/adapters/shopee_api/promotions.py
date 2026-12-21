"""The promotion lists -> the gateway's promotion datasets (spec v3 §6.5 row 4).

- ``discount.get_discount_list`` (Chương Trình Khuyến Mãi) and ``add_on_deal`` (Mua Kèm Deal
  Sốc) -> ``promotions``: the programme snapshot the Connector posts (name, type, start, end,
  ``ordinal`` among programmes sharing all three; no numbers, no order type), keyed like it;
- ``voucher.get_voucher_list`` -> ``voucher_settings``: id, name, code, run times, the fixed
  amount or the percent off, the usage limit and the current usage.

Not posted (Q205): combo (``bundle_deal``: its name key is refused by the allowlist rule), flash
sale (no programme name) and follow prize (no promotion type of the gateway). A coin-cashback
voucher's percentage is cashback, not a discount, so it is not posted as ``discount_percent``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from juli_backend.ingest.adapters.shopee_api.fields import amount, count, id_text, put, text
from juli_backend.ingest.adapters.shopee_api.windows import wall_clock

#: the gateway's promotion types (``SHOPEE_PROMO_TYPES``), the labels the Connector posts
PROMO_DISCOUNT = "Chương Trình Khuyến Mãi"
PROMO_ADD_ON = "Mua Kèm Deal Sốc"
MAX_ORDINAL = 999
#: ``reward_type`` (API reference): 1 fixed amount, 2 discount percentage, 3 coin cashback
REWARD_FIXED = 1
REWARD_PERCENT = 2


def map_programmes(
    discounts: Iterable[Mapping[str, Any]], add_ons: Iterable[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    ordinals: dict[tuple[str, str, str], int] = {}
    seen_ids: set[tuple[str, str]] = set()
    lists = (
        (PROMO_DISCOUNT, discounts, "discount_id", "discount_name"),
        (PROMO_ADD_ON, add_ons, "add_on_deal_id", "add_on_deal_name"),
    )
    for promo_type, programmes, id_key, name_key in lists:
        for programme in programmes:
            programme_id = id_text(programme.get(id_key))
            name = text(programme.get(name_key), 255)
            starts_at = wall_clock(programme.get("start_time"))
            if programme_id is None or name is None or starts_at is None:
                continue
            if (promo_type, programme_id) in seen_ids:
                continue
            seen_ids.add((promo_type, programme_id))
            base = (promo_type, name, starts_at)
            ordinal = ordinals.get(base, 0)
            ordinals[base] = ordinal + 1
            if ordinal > MAX_ORDINAL:
                continue
            row: dict[str, Any] = {
                "program_name": name,
                "promo_type": promo_type,
                "starts_at": starts_at,
                "ordinal": ordinal,
            }
            put(row, "ends_at", wall_clock(programme.get("end_time")))
            put(row, "status", text(programme.get("status"), 64))
            rows.append(row)
    return rows


def map_vouchers(vouchers: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for voucher in vouchers:
        voucher_id = id_text(voucher.get("voucher_id"))
        name = text(voucher.get("voucher_name"), 255)
        starts_at = wall_clock(voucher.get("start_time"))
        if voucher_id is None or name is None or starts_at is None or voucher_id in seen:
            continue
        seen.add(voucher_id)
        row: dict[str, Any] = {
            "voucher_id": voucher_id,
            "program_name": name,
            "starts_at": starts_at,
        }
        put(row, "voucher_code", text(voucher.get("voucher_code"), 64))
        put(row, "ends_at", wall_clock(voucher.get("end_time")))
        reward = voucher.get("reward_type")
        if reward == REWARD_FIXED:
            put(row, "discount_amount", amount(voucher.get("discount_amount")))
        elif reward == REWARD_PERCENT:
            percent = amount(voucher.get("percentage"))
            if percent is not None and float(percent) <= 100:
                row["discount_percent"] = percent
        put(row, "usage_limit", count(voucher.get("usage_quantity")))
        put(row, "current_usage", count(voucher.get("current_usage")))
        rows.append(row)
    return rows
