"""The promotion lists -> the gateway's promotion datasets (spec v3 §6.5 row 4).

- ``discount.get_discount_list`` (Chương Trình Khuyến Mãi) and ``add_on_deal`` (Mua Kèm Deal
  Sốc) -> ``promotions``: the programme snapshot the Connector posts (name, type, start, end,
  ``ordinal`` among programmes sharing all three; no numbers, no order type), keyed like it;
- ``voucher.get_voucher_list`` -> ``voucher_settings``: id, name, code, run times, the fixed
  amount or the percent off, the usage limit and the current usage.

- ``bundle_deal.get_bundle_deal_list`` (Combo Khuyến Mãi; SAPI-R1-unhoused, D666) ->
  ``combo_settings``: id, title, run times, the tiers with their one kind (rule 1 fixed price ->
  ``special_price``, 2 percent -> ``pct``, 3 amount off -> ``amount``) and the per-buyer limit.
  No status: the API's ``time_status`` numbers (2 upcoming, 3 ongoing) are not the Connector's
  (2 running, 3 ended), and a status left out never clears the stored one.

- ``shop_flash_sale.get_shop_flash_sale_list`` (Q268) -> ``promotions`` as ``Flash Sale`` named
  "Flash Sale" (the list has no name); twins on one start get an ``ordinal`` in flash sale id
  order; ``extra`` keeps the slot's ids and item counts; the status is the state the list was
  read for (the answer's own ``status`` codes are undocumented).
- ``follow_prize.get_follow_prize_list`` (Q268) -> ``voucher_settings`` with ``voucher_id`` = the
  campaign id and ``purpose`` = 3, Shopee's own ``voucher_purpose`` code for shop_follow, so the
  follow prize stays apart from the shop's other vouchers (no new column). Its discount values
  need ``get_follow_prize_detail`` (one call per campaign) and are not read.

A coin-cashback voucher's percentage is cashback, not a discount, so it is not posted as
``discount_percent``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from juli_backend.ingest.adapters.shopee_api.fields import (
    amount,
    count,
    id_text,
    put,
    records,
    text,
)
from juli_backend.ingest.adapters.shopee_api.windows import wall_clock

#: the gateway's promotion types (``SHOPEE_PROMO_TYPES``), the labels the Connector posts
PROMO_DISCOUNT = "Chương Trình Khuyến Mãi"
PROMO_ADD_ON = "Mua Kèm Deal Sốc"
PROMO_FLASH_SALE = "Flash Sale"
#: Shopee ``voucher_purpose`` (API reference, ``voucher.get_voucher``): 3 = shop_follow
FOLLOW_PRIZE_PURPOSE = 3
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


#: ``bundle_deal_rule.rule_type`` (API reference) -> the combo row's ``discount_type`` and the tier
#: field holding its value
COMBO_RULES: dict[int, tuple[str, str]] = {
    1: ("special_price", "fix_price"),
    2: ("pct", "discount_percentage"),
    3: ("amount", "discount_value"),
}
MAX_COMBO_QTY = 9999


def _combo_tiers(rule: Any) -> tuple[str, list[dict[str, Any]]] | None:
    """``(discount_type, [{qty, value}])`` of a combo rule; ``None`` when any tier is unclear."""
    if not isinstance(rule, Mapping) or rule.get("rule_type") not in COMBO_RULES:
        return None
    kind, field = COMBO_RULES[rule["rule_type"]]
    tiers: list[dict[str, Any]] = []
    for tier in [rule, *records(rule.get("additional_tiers"))]:
        qty, value = count(tier.get("min_amount")), amount(tier.get(field))
        if qty is None or not 1 <= qty <= MAX_COMBO_QTY or value is None:
            return None
        if kind == "pct" and float(value) > 100:
            return None
        tiers.append({"qty": qty, "value": value})
    return kind, tiers


def map_combos(bundles: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for bundle in bundles:
        combo_id = id_text(bundle.get("bundle_deal_id"))
        name = text(bundle.get("name"), 255)
        starts_at = wall_clock(bundle.get("start_time"))
        if combo_id is None or name is None or starts_at is None or combo_id in seen:
            continue
        seen.add(combo_id)
        row: dict[str, Any] = {"combo_id": combo_id, "program_name": name, "starts_at": starts_at}
        put(row, "ends_at", wall_clock(bundle.get("end_time")))
        tiers = _combo_tiers(bundle.get("bundle_deal_rule"))
        if tiers is not None:
            row["discount_type"], row["tiers"] = tiers
        put(row, "usage_limit", count(bundle.get("purchase_limit")))
        rows.append(row)
    return rows


def map_flash_sales(flash_sales: Iterable[Mapping[str, Any]], state: str) -> list[dict[str, Any]]:
    """The flash sales listed for ``state`` (``upcoming`` / ``ongoing``) -> ``promotions`` rows."""
    rows: list[dict[str, Any]] = []
    ordinals: dict[str, int] = {}
    entries = [(id_text(f.get("flash_sale_id")), f) for f in flash_sales]
    seen: set[str] = set()
    for flash_id, flash in sorted(
        ((i, f) for i, f in entries if i is not None), key=lambda pair: int(pair[0])
    ):
        starts_at = wall_clock(flash.get("start_time"))
        if starts_at is None or flash_id in seen:
            continue
        seen.add(flash_id)
        ordinal = ordinals.get(starts_at, 0)
        ordinals[starts_at] = ordinal + 1
        if ordinal > MAX_ORDINAL:
            continue
        row: dict[str, Any] = {
            "program_name": PROMO_FLASH_SALE,
            "promo_type": PROMO_FLASH_SALE,
            "starts_at": starts_at,
        }
        put(row, "ends_at", wall_clock(flash.get("end_time")))
        row["ordinal"] = ordinal
        row["status"] = state
        extra: dict[str, Any] = {"flash_sale_id": int(flash_id)}
        timeslot = id_text(flash.get("timeslot_id"))
        if timeslot is not None:
            extra["timeslot_id"] = int(timeslot)
        put(extra, "item_count", count(flash.get("item_count")))
        put(extra, "enabled_item_count", count(flash.get("enabled_item_count")))
        row["extra"] = extra
        rows.append(row)
    return rows


def map_follow_prizes(prizes: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The follow prize list -> ``voucher_settings`` rows (``purpose`` shop_follow)."""
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for prize in prizes:
        campaign_id = id_text(prize.get("campaign_id"))
        name = text(prize.get("follow_prize_name"), 255)
        starts_at = wall_clock(prize.get("start_time"))
        if campaign_id is None or name is None or starts_at is None or campaign_id in seen:
            continue
        seen.add(campaign_id)
        row: dict[str, Any] = {
            "voucher_id": campaign_id,
            "program_name": name,
            "starts_at": starts_at,
        }
        put(row, "ends_at", wall_clock(prize.get("end_time")))
        put(row, "status", text(prize.get("campaign_status"), 64))
        put(row, "usage_limit", count(prize.get("usage_quantity")))
        put(row, "current_usage", count(prize.get("claimed")))
        row["purpose"] = FOLLOW_PRIZE_PURPOSE
        rows.append(row)
    return rows
