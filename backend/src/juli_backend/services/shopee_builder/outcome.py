"""P92 B-3: the same outcome for every version.

``shape`` turns one built card (``cards.build_card`` through ``manual.build_variant``) into the
block the compare table and the builder panel show:

- ``driver`` -- the metric(s) the strategy moves, CTOR naming (orders / clicks);
- ``result`` -- ``OptionResult.json()`` (P98 / ADR-122), the one estimate; ``delta``,
  ``before_after``, ``driver`` and ``basis`` are laid out from it;
- ``delta`` -- Δ GMV, Δ orders, Δ profit over the result's days as ``{low, p50, high}`` (the
  result's low / likely / high columns);
- ``margin_after_pct`` -- the margin after the change;
- ``cost`` -- the cost of the change (combo: the discount given to buyers x expected combos);
- ``break_even`` -- extra orders AND the CTOR they take ("≥ 18 đơn, CTOR ≥ 2,71 %");
- ``basis`` -- where the estimate comes from: ``product_history`` | ``shop`` | ``prior`` |
  ``insufficient``;
- ``warnings`` -- a floor or spend-cap breach, an unknown giá vốn ...: they warn, never block.

A listing without a giá vốn can be built: profit and margin are ``None`` with
``profit_status = "chua_tinh"`` (B-7.1), GMV and orders are still shown. Pure.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from juli_backend.services.shopee_builder import before_after
from juli_backend.services.shopee_builder.context import BuilderContext
from juli_backend.services.shopee_builder.cost_known import lines_costed
from juli_backend.services.shopee_builder.engine import wire
from juli_backend.services.shopee_builder.reasons import profit_reason, reason_fields, text_for
from juli_backend.services.shopee_builder.traffic import break_even_ctor, scope_traffic
from juli_backend.services.shopee_builder.translate import Translation
from juli_backend.services.shopee_profit import shop_profit
from juli_backend.services.shopee_recommendations import config
from juli_backend.services.stock_alert.cards import stock_warnings

METRIC_LABELS: dict[str, str] = {
    "aov": "AOV",
    "ctor": "CTOR",
    "orders": "Số đơn",
    "spend": "Chi quảng cáo",
    "gmv": "GMV",
    "roas": "ROAS",
    "views": "Lượt xem",
    "ctr": "CTR",
    "affiliate_orders": "Đơn liên kết",
}
#: P92 B-3: the driver metric(s) per strategy.
DRIVERS: dict[str, tuple[str, ...]] = {
    "min_spend_voucher": ("aov", "ctor"),
    "combo_multi": ("aov", "ctor"),
    "bundle_deal": ("aov", "ctor"),
    "listing_combo": ("aov",),
    "add_on": ("aov",),
    "gift": ("ctor", "orders"),
    "product_discount": ("ctor", "orders"),
    "price": ("ctor", "orders"),
    "flash_sale": ("ctor", "orders"),
    "ads_budget": ("spend", "gmv", "roas"),
    "ads_roas_target": ("spend", "gmv", "roas"),
    "ads_add_product": ("spend", "gmv", "roas"),
    "ads_remove_product": ("spend", "gmv", "roas"),
    "ads_keywords": ("spend", "gmv", "roas"),
    "title": ("views", "ctr"),
    "cover_image": ("ctr",),
    "description_first_line": ("ctor",),
    "variation_restructure": ("aov", "ctor"),
    "variation_set": ("aov", "ctor"),
    "affiliate_commission": ("affiliate_orders",),
    "affiliate_target_campaign": ("affiliate_orders",),
    "price_display": ("ctr", "ctor"),
    "listing_hide": ("views",),
    "listing_relist": ("views",),
}
BASIS_LABELS: dict[str, str] = {
    "product_history": "từ lịch sử sản phẩm",
    "shop": "của shop",
    "prior": "mức chung",
    "insufficient": "không đủ dữ liệu",
}
#: Lift source (``Lift.source``) -> estimate basis.
_SOURCE_BASIS = {
    "product_history": "product_history",
    "shop_products": "shop",
    "shop": "shop",
    "prior": "prior",
}


#: P96: every reason code the outcome carries, as the sentence a person reads. The codes stay in
#: the JSON; clients print ``*_text`` and never a code.
REASON_TEXT: dict[str, str] = {
    "not_applicable": "Thay đổi này không có chi phí trực tiếp để hoà vốn; đo sau khi chạy.",
    "no_flow_data": "Chưa có lưu lượng theo nguồn để tính CTOR cần đạt.",
    "no_clicks": "Chưa có lượt nhấp để tính CTOR cần đạt.",
    "no_extra_cost": "Không tốn thêm chi phí nên không cần thêm đơn.",
    "profit_per_order_unknown": "Chưa biết lợi nhuận mỗi đơn nên chưa tính được hoà vốn.",
    "profit_unknown": "Chưa biết lợi nhuận mỗi đơn của sản phẩm.",
    "profit_per_order_non_positive": (
        "Mỗi đơn đang lỗ hoặc hoà vốn, thêm đơn không bù được chi phí."
    ),
    "no_qualifying_orders": "Chưa có đơn nào đạt đơn tối thiểu.",
    "no_margin": "Đơn dùng voucher không có lãi nên giỏ hàng lớn hơn không bù được chi phí.",
    "no_result_for_days": "Chưa tính được cho đúng các ngày đã đặt của phương án này.",
}
GENERIC_REASON_TEXT = "Chưa tính được điểm hoà vốn cho thay đổi này."


def reason_text(code: str | None) -> str | None:
    """The sentence for a reason code; an unknown code gets a general sentence, never itself."""
    if code is None:
        return None
    return REASON_TEXT.get(code.split(":", 1)[0], GENERIC_REASON_TEXT)


def _sorted_band(lo: Any, mid: Any, hi: Any) -> dict[str, float | None]:
    """Low .. high in order: profit falls as GMV rises when the extra GMV loses money (P96e)."""
    if all(isinstance(v, int | float) for v in (lo, mid, hi)):
        lo, mid, hi = sorted((lo, mid, hi))
    return {"low": lo, "p50": mid, "high": hi}


def _band_of(block: Mapping[str, Any], key: str) -> dict[str, float | None]:
    return _sorted_band(block["p10"][key], block["p50"][key], block["p90"][key])


def _per_order(card: Mapping[str, Any], cost_known: bool) -> dict[str, Any] | None:
    block = card["predicted"]["money_per_month"].get("per_order")
    if not block:
        return None
    return {
        "basis": block["basis"],
        "orders": block["orders_in_period"],
        "cost": block["certain"]["cost"],
        "profit": _band_of(block["total"], "dprofit")
        if cost_known
        else {"low": None, "p50": None, "high": None},
    }


def basis_of(card: Mapping[str, Any]) -> dict[str, Any]:
    """Where the card's estimate comes from. ``insufficient`` when no volume could be predicted
    (no traffic base, or a kind without a prior) and the certain layer is empty too."""
    lift = card["predicted"]["lift"]
    money = card["predicted"]["money_per_month"]
    total = money["total"]
    flat = all(total[q]["dgmv"] == 0 for q in ("p10", "p50", "p90"))
    has_certain = money["certain"]["dprofit"] != 0 or money["certain"]["dgmv"] != 0
    source = str(lift.get("source") or "prior")
    if flat and not has_certain:
        return {
            "key": "insufficient",
            "label": BASIS_LABELS["insufficient"],
            "detail": "Chưa có căn cứ để dự kiến lượt xem, đơn hay doanh thu cho thay đổi này.",
            "volume_estimate": False,
        }
    key = _SOURCE_BASIS.get(source, "prior")
    detail = {
        "product_history": "Đơn của chính sản phẩm khi từng giảm giá trước đây.",
        "shop": "Kết quả đã đo của các sản phẩm khác trong shop.",
        "prior": "Mức chung, chưa có đủ lịch sử của shop.",
    }[key]
    return {
        "key": key,
        "label": BASIS_LABELS[key],
        "detail": detail,
        "volume_estimate": not flat,
    }


def items_cost_known(ctx: BuilderContext, items: Sequence[str]) -> tuple[bool, list[str]]:
    """Every listing the version touches has a real giá vốn (per its SKUs' cost source)."""
    env = ctx.env
    missing = []
    for item in dict.fromkeys(items):
        skus = env.skus_of(item)
        lines = [ln for ln, _ in env.view.pairs if ln.product_id == item]
        if lines_costed(env.view.costs, lines) is True:
            continue
        if not skus and all(r["has_cost"] for r in ctx.rows(item)) and ctx.rows(item):
            continue
        missing.append(item)
    return not missing, missing


def _period_days(card: Mapping[str, Any]) -> int:
    return int(card["predicted"]["money_per_month"].get("days") or config.DAYS_PER_MONTH)


def _cost(card: Mapping[str, Any], tr: Translation, p50_orders: float | None) -> dict[str, Any]:
    kind = card["change_kind"]
    certain = card["certain"]
    out: dict[str, Any] = {"amount": None, "period_days": None, "label": None, "per_unit": None}
    if kind == "min_spend_voucher":
        out.update(
            amount=certain.get("voucher_cost_scenario"),
            period_days=certain.get("days"),
            label="Voucher ở mức dùng dự kiến",
        )
    elif kind == "combo_multi":
        per = (certain.get("combo_discount") or 0) + (certain.get("voucher_discount") or 0)
        baskets = certain.get("existing_combo_baskets") or 0
        extra = max(round(p50_orders or 0), 0)
        units = baskets + extra
        out.update(
            amount=per * max(units, 1),
            per_unit=per,
            period_days=config.DAYS_PER_MONTH,
            label="Mức giảm cho khách × số combo dự kiến trong tháng",
            expected_units=max(units, 1),
            expected_units_basis="history" if units else "minimum_one",
        )
    elif kind == "listing_combo":
        out.update(
            amount=0,
            period_days=config.DAYS_PER_MONTH,
            label="Không có chi phí cố định; phần giảm cho khách nằm trong Δ lợi nhuận",
        )
    elif kind == "bundle_deal":
        # P97 D85.15: what the tiers give on the orders that already qualify, plus the same
        # discount rate on the extra GMV the lift is expected to bring
        existing = certain.get("extra_cost_on_existing_orders") or 0
        gained = (card["predicted"]["money_per_month"]["total"]["p50"]["dgmv"]) or 0
        rate = (certain.get("tiers") or [{}])[0].get("discount_pct") or 0
        out.update(
            amount=round(existing + max(gained, 0) * rate / 100),
            period_days=config.DAYS_PER_MONTH,
            label="Giảm cho khách trên các đơn đủ điều kiện hiện có và dự kiến",
            existing=existing,
        )
    elif kind == "add_on":
        # P96: the discount on today's attaches and on the attaches the deal is expected to bring
        period = card["predicted"]["money_per_month"].get("period") or {}
        days = period.get("days") or config.DAYS_PER_MONTH
        existing = -((period.get("certain") or {}).get("dprofit") or 0)
        gained = ((period.get("total") or {}).get("p50") or {}).get("dgmv") or 0
        rate = certain.get("discount_per_attach_gmv") or 0
        out.update(
            amount=round(existing + max(gained, 0) * rate),
            period_days=days,
            label="Giảm cho khách trên các lần mua kèm hiện có và dự kiến",
            existing=certain.get("discount_cost_on_existing"),
        )
    elif kind == "gift":
        gift = certain.get("gift") or {}
        out.update(
            amount=gift.get("gift_cost_window"),
            per_unit=gift.get("cost_per_gift"),
            period_days=config.DAYS_PER_MONTH,
            label="Giá vốn + đóng gói của quà × số đơn đủ điều kiện",
        )
    elif kind in ("product_discount", "price", "flash_sale"):
        delta = certain.get("profit_delta_same_volume")
        period = card["predicted"]["money_per_month"].get("period")
        if delta is not None and period:  # P96: over the change's own days (a flash: its slot)
            out.update(amount=max(-period["certain"]["dprofit"], 0), period_days=period["days"])
        else:
            out.update(
                amount=None if delta is None else max(-delta, 0), period_days=_period_days(card)
            )
        out["label"] = "Lợi nhuận mất đi nếu số đơn không đổi"
    elif kind == "ads_new_campaign":
        # F2 (owner #283): the cost is the result's extra ad money over the version's own days
        # (``cost_on_days``), "—" without a result; never the whole budget of the certain layer
        out["label"] = "Chênh lệch chi quảng cáo trong tháng"
    elif kind.startswith("ads_"):
        spend = card.get("spend") or {}
        out.update(
            amount=None
            if spend.get("card_dchi_per_day") is None
            else spend["card_dchi_per_day"] * config.DAYS_PER_MONTH,
            period_days=config.DAYS_PER_MONTH,
            label="Chênh lệch chi quảng cáo trong tháng",
        )
    elif kind.startswith("affiliate_"):
        before = certain.get("commission_cost_before")
        after = certain.get("commission_cost_after")
        sample = (tr.details.get("sample") or {}).get("total")
        commission = None if before is None or after is None else after - before
        total = None
        if commission is not None or sample is not None:
            total = (commission or 0) + (sample or 0)
        out.update(
            amount=total,
            period_days=config.DAYS_PER_MONTH,
            label="Hoa hồng tăng thêm + mẫu gửi KOL (giá vốn + đóng gói + ship)",
        )
        if tr.details.get("sample"):
            out["sample"] = tr.details["sample"]
    return out


#: the money layer's month-scaled parts that do not hold for other days
_MONTH_PARTS = ("expected_units", "expected_units_basis", "existing")


NO_EXTRA_COST_TEXT = "Không có chi phí thêm"


def with_discount_given(
    result: Mapping[str, Any] | None, card: Mapping[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """G8: a Flash Sale slot has no fixed cost, but it hands buyers a discount. Returns the result
    with its cost line reading "Tiền giảm cho khách ~X đ" instead of "Không có chi phí thêm"
    (the break-even part is kept), and ``{"amount", "text"}`` for the card; ``(result, None)``
    for any other kind or when the slot's discount is unknown."""
    out = None if result is None else dict(result)
    if card.get("change_kind") != "flash_sale":
        return out, None
    # owner #98 (F2): the engine's own cost of the slot (``result.cost.offers``); the
    # evaluator's ``discount_given`` only for a result stored before it carried offers
    offers = (_result_cost(result).get("offers") or []) if result else []
    from_result = sum(float(o.get("total") or 0) for o in offers) if offers else None
    given = (
        from_result
        if from_result is not None
        else (card.get("certain") or {}).get("discount_given")
    )
    if given is None:
        return out, None
    text = "Tiền giảm cho khách ~" + wire.vnd(given)
    info = {"amount": given, "text": text}
    if out is not None and isinstance(out.get("cost"), Mapping):
        cost = dict(out["cost"])
        shown = str(cost.get("text") or "")
        if shown.startswith(NO_EXTRA_COST_TEXT):
            cost["text"] = text + shown[len(NO_EXTRA_COST_TEXT) :]
        elif from_result is not None and shown.startswith("Chi phí "):
            head, sep, rest = shown.partition(" · ")
            cost["text"] = text + sep + rest
        cost["discount_given"] = given
        out["cost"] = cost
    return out, info


def _result_cost(result: Mapping[str, Any] | None) -> Mapping[str, Any]:
    return (result or {}).get("cost") or {}


VOUCHER_KINDS = ("min_spend_voucher", "review_voucher")
VOUCHER_OFFER_LABEL = "voucher"
FLASH_OFFER_LABEL = "giảm giá Flash Sale"
#: the card kinds whose cost line is one offer of ``result.cost.offers`` (#78 / #87, owner #98)
_OFFER_OF_KIND = {
    **dict.fromkeys(VOUCHER_KINDS, VOUCHER_OFFER_LABEL),
    "flash_sale": FLASH_OFFER_LABEL,
}


def _offer(result: Mapping[str, Any] | None, label: str) -> Mapping[str, Any] | None:
    """One line of ``result.cost.offers`` (the engine's own expected uses x cost per use)."""
    for o in _result_cost(result).get("offers") or ():
        if o.get("label") == label:
            return o
    return None


def _voucher_offer(result: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    return _offer(result, VOUCHER_OFFER_LABEL)


def voucher_cost_from_result(
    kind: str, cost: Mapping[str, Any], result: Mapping[str, Any] | None
) -> dict[str, Any]:
    """#78 / #87 (F2): a voucher's (or a Flash Sale's, owner #98) cost line = the result's offer
    (expected uses x cost per use = its total), not the evaluator's own usage / money-layer
    formula. Unchanged without one (a result stored before ``cost.offers``)."""
    out = dict(cost)
    label = _OFFER_OF_KIND.get(kind)
    offer = None if label is None else _offer(result, label)
    if offer is None:
        return out
    out.update(
        amount=offer["total"],
        per_unit=offer["per_use"],
        expected_units=offer["expected_uses"],
        period_days=(result or {}).get("days") or out.get("period_days"),
        source="result",
    )
    return out


def voucher_detail_from_result(
    detail: Mapping[str, Any] | None, result: Mapping[str, Any] | None
) -> dict[str, Any] | None:
    """#78 / #87: the voucher panel's "Dùng x / y lượt" and cost per use from the result's voucher
    offer; the rest of the evaluator's detail (min spend, max discount, per-buyer) is kept."""
    if detail is None:
        return None
    out = dict(detail)
    offer = _voucher_offer(result)
    if offer is None:
        return out
    usage = dict(out.get("usage") or {})
    used = float(offer["expected_uses"])
    limit = usage.get("limit")
    usage.update(
        used=used,
        capped=limit is not None and used >= float(limit) - 1e-9,
        headroom=None if limit is None else max(float(limit) - used, 0.0),
        source_cost="result",
    )
    if offer.get("takeup") is not None:  # owner #116: the take-up the uses stand on
        usage["takeup"] = dict(offer["takeup"])
    out.update(usage=usage, cost_per_used_order=offer["per_use"], cost=offer["total"])
    return out


def cost_on_days(
    cost: Mapping[str, Any], result: Mapping[str, Any] | None, days: int
) -> dict[str, Any]:
    """P99c: the cost covers the version's own days (``result.days`` / ``versions[].dates``). A
    money-layer figure for another period (a combo / Ads / gift month) is replaced by the result's
    cost over those days; without a result it is null with a reason -- never a 30-day figure
    beside the set dates."""
    out = dict(cost)
    if out.get("period_days") == days or (out.get("amount") is None and not result):
        out.update(period_days=days, source="money_layer", reason=None, reason_text=None)
        return out
    for part in _MONTH_PARTS:
        out.pop(part, None)
    label = str(out.get("label") or "").replace("trong tháng", f"trong {days} ngày")
    total = _result_cost(result).get("total")
    if result is not None and total is not None:
        out.update(amount=total, period_days=days, label=label or None, source="result")
        out.update(reason=None, reason_text=None)
        return out
    out.update(
        amount=None,
        period_days=days,
        label=label or None,
        source=None,
        reason="no_result_for_days",
        reason_text=reason_text("no_result_for_days"),
    )
    return out


def _break_even_on_days(
    result: Mapping[str, Any] | None, days: int
) -> tuple[int | None, str | None]:
    """Extra orders over the version's own days from its result; ``None`` with the reason."""
    if result is None:
        return None, "no_result_for_days"
    rc = _result_cost(result)
    extra = rc.get("break_even_orders")
    if extra is not None:
        return int(extra), None
    if not rc.get("total"):
        return None, "no_extra_cost"
    return None, "profit_per_order_unknown"


def _break_even(
    card: Mapping[str, Any],
    ctx: BuilderContext,
    items: Sequence[str],
    *,
    days: int = config.DAYS_PER_MONTH,
    result: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Break-even over the version's own ``days`` (P99c): a money-layer figure for another period
    gives way to the result's (or is null with a reason)."""
    kind = card["change_kind"]
    certain = card["certain"]
    extra: int | None = None
    period = config.DAYS_PER_MONTH
    reason: str | None = None
    source = "money_layer"
    if kind == "min_spend_voucher" and certain.get("break_even_aov") is not None:
        # P96: a basket-size lever pays back through the basket, not through extra orders
        aov = certain["break_even_aov"]
        needed, why = aov["aov_needed"], aov["reason"]
        if int(certain.get("days") or config.VOUCHER_DAYS) != days:
            needed = _result_cost(result).get("break_even_aov")
            why = None if needed is not None else "no_result_for_days"
            source = "result" if needed is not None else "none"
        return {
            "applies": True,
            "basis": "aov",
            "extra_orders": None,
            "aov_now": aov["aov_now"],
            "aov_needed": needed,
            "period_days": days,
            "source": source,
            "reason": why,
            "reason_text": reason_text(why),
        }
    if kind == "min_spend_voucher":
        extra, reason = certain.get("break_even_extra_orders"), certain.get("break_even_reason")
        period = int(certain.get("days") or config.VOUCHER_DAYS)
    elif kind in (
        "combo_multi",
        "bundle_deal",
        "add_on",
        "product_discount",
        "price",
        "flash_sale",
    ):
        extra = certain.get("break_even_extra_orders")
        reason = certain.get("break_even_reason")
        period = _period_days(card) if kind == "product_discount" else config.DAYS_PER_MONTH
    elif kind == "gift":
        extra = (certain.get("gift") or {}).get("break_even_extra_orders")
    else:
        return {
            "extra_orders": None,
            "applies": False,
            "reason": "not_applicable",
            "reason_text": reason_text("not_applicable"),
        }
    if period != days:  # P99c: never a 30-day break-even beside the set dates
        extra, reason = _break_even_on_days(result, days)
        source = "result" if result is not None else "none"
        period = days
    scope = [] if kind == "min_spend_voucher" and not items else list(items)
    if (
        kind == "gift"
        and ((certain.get("gift") or {}).get("trigger") or {}).get("type") != "buy_item"
    ):
        scope = list(items)
    traffic = scope_traffic(ctx.env, scope)
    ctor = break_even_ctor(traffic, extra, period)
    out: dict[str, Any] = {
        "applies": True,
        "extra_orders": extra,
        "period_days": period,
        "source": source,
        "reason": reason,
        "reason_text": reason_text(reason),
        **{k: v for k, v in ctor.items() if k != "reason"},
        "ctor_reason": ctor["reason"],
        "ctor_reason_text": reason_text(ctor["reason"]),
    }
    if kind == "add_on":
        out["attach"] = [
            {
                "item_id": a["item_id"],
                "attach_rate_now": a["attach_rate_now"],
                "attach_rate_break_even": a["attach_rate_break_even"],
                "extra_attaches": a["break_even_extra_attaches"],
            }
            for a in certain.get("addons") or []
        ]
    return out


def _margin(card: Mapping[str, Any]) -> tuple[float | None, float | None]:
    """``(before, after)`` margin percent of the scope, from the five numbers or the kind's own
    figures."""
    five = card.get("five_numbers")
    certain = card["certain"]
    if five:
        m = five["margin"]
        return m["pct_before"], m["pct_after"]
    kind = card["change_kind"]
    if kind == "combo_multi":
        value, base = certain.get("value_now"), certain.get("contribution_without_offer")
        before = round(base / value * 100, 1) if value and base is not None else None
        return before, certain.get("margin_pct")
    if kind == "add_on":
        return None, (certain.get("addon") or {}).get("margin_pct")
    if kind == "gift":
        gift = certain.get("gift") or {}
        return gift.get("margin_before_pct"), gift.get("margin_after_pct")
    return None, None


def one_margin(
    ctx: BuilderContext,
    items: Sequence[str],
    before: float | None,
    after: float | None,
) -> tuple[float | None, float | None]:
    """ADR-122 d.12 (P99): "hôm nay" is the scope's Luồng sản phẩm margin
    (``shop_profit.scope_margin_pct``) and "sau" moves it by the change the evaluators measure on
    the same orders (their after - before, in points). Unknown stays unknown; an add-on's own
    margin (no before) is left as it is."""
    if before is None:
        return before, after
    one = shop_profit.scope_margin_pct(ctx.env.view.profit, items)
    if one is None:
        return before, after
    moved = None if after is None else round(float(one) + after - before, 1)
    return float(one), moved


def _driver(
    card: Mapping[str, Any],
    ctx: BuilderContext,
    items: Sequence[str],
    dorders_p50: float | None,
) -> dict[str, Any]:
    kind = card["change_kind"]
    certain = card["certain"]
    five = card.get("five_numbers") or {}
    lift = card["predicted"]["lift"]
    metric = lift["metric"]
    # P96d: the same size scaling the money carries, so a bigger voucher shows a bigger AOV after
    scale = float(card["predicted"].get("lift_scale") or 1.0)
    p50 = lift["lift"]["p50"] * scale if metric != "none" else 0.0
    traffic = scope_traffic(ctx.env, [] if kind == "min_spend_voucher" and not items else items)
    window = ctx.env.window_days
    rows: list[dict[str, Any]] = []
    for key in DRIVERS.get(kind, ()):
        before = after = None
        unit = "vnd"
        if key == "aov":
            aov = five.get("aov") or {}
            before = aov.get("before")
            if kind == "combo_multi":
                before = certain.get("aov_shop_now")
            elif kind == "listing_combo":
                before = certain.get("aov_now")
            elif kind == "add_on":
                before = certain.get("aov_now")
            if before is not None:
                after = round(before * (1 + p50), 2) if metric == "aov" else before
        elif key == "ctor":
            unit = "pct"
            if traffic is not None and traffic.ctor is not None:
                before = round(traffic.ctor * 100, 3)
                if metric == "ctor":
                    after = round(before * (1 + p50), 3)
                elif metric in ("orders", "views", "ctr") and dorders_p50 is not None:
                    gain = dorders_p50 * window / config.DAYS_PER_MONTH
                    after = round((traffic.orders + gain) / traffic.clicks * 100, 3)
                elif metric == "aov":
                    after = before  # a basket lever does not add orders
        elif key == "orders":
            unit = "count"
            orders = (five.get("orders") or {}).get("before")
            if orders is None and kind == "gift":  # P96: the gift's own order lines
                orders = (certain.get("gift") or {}).get("total_orders")
            if orders is None and traffic is not None:
                orders = traffic.orders
            before = orders
            if orders is not None and dorders_p50 is not None:
                after = round(orders + dorders_p50 * window / config.DAYS_PER_MONTH, 1)
        elif key == "views":
            unit = "count"
            if traffic is not None and traffic.views:
                before = traffic.views
                after = round(before * (1 + p50)) if metric == "views" else before
        elif key == "ctr":
            unit = "pct"
            if traffic is not None and traffic.ctr is not None:
                before = round(traffic.ctr * 100, 3)
                after = round(before * (1 + p50), 3) if metric == "ctr" else before
        elif key == "affiliate_orders":
            unit = "count"
            before = certain.get("affiliate_orders")
        elif key == "spend":
            before, after = certain.get("spend_per_day_now"), certain.get("spend_per_day_after")
            unit = "vnd_per_day"
        elif key == "roas":
            unit = "ratio"
            before = certain.get("roas_direct")
            target = certain.get("target_roas_vs_break_even") or {}
            after = target.get("target")
        rows.append(
            {
                "key": key,
                "label": METRIC_LABELS[key],
                "unit": unit,
                "before": before,
                "after_p50": after,
            }
        )
    return {
        "metrics": rows,
        "target_metric": metric,
        "relative_lift": lift["lift"] if metric != "none" else None,
    }


def _base(
    card: Mapping[str, Any],
    tr: Translation,
    items: Sequence[str],
    driver: Mapping[str, Any],
    margin_before: float | None,
) -> dict[str, Any]:
    """P96d: the orders a version's "hôm nay" figures stand on. A shop-wide voucher reads the whole
    shop; anything else reads its products. Same scope -> same figures, so two columns that differ
    here say so instead of looking like the same baseline."""
    shop_wide = card["change_kind"] == "min_spend_voucher" and not tr.items
    scope_items = [] if shop_wide or not items else [i for i in items if i]
    aov = next((m["before"] for m in driver["metrics"] if m["key"] == "aov"), None)
    if aov is None:
        aov = ((card.get("five_numbers") or {}).get("aov") or {}).get("before")
    return {
        "scope": "product" if scope_items else "shop",
        "items": scope_items,
        "aov": aov,
        "margin_pct": margin_before,
    }


def _warnings(
    card: Mapping[str, Any],
    tr: Translation,
    cost_known: bool,
    missing_cost: list[str],
    delta_profit: Mapping[str, Any],
    result: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    # a not-estimable result (description, price display, affiliate...) carries cost and break-even
    # only, by design: no profit there is not a missing cost or fee
    by_design = result is not None and not result.get("estimable")
    if (
        cost_known
        and not by_design
        and delta_profit["p50"] is None
        and card["predicted"]["lift"]["metric"] != "none"
    ):
        # G5: the real reason (costs may exist: then the window's orders lack them, or the
        # profit after the change cannot be computed), never a canned "thiếu phí hoặc giá vốn"
        code = profit_reason(result, cost_known=cost_known)
        out.append(
            {
                "type": "profit_unknown",
                "reason_code": code,
                "reason_text": text_for(code),
                "message": text_for(code),
            }
        )
    for b in card["floor"]["breaches"]:
        out.append({"type": "floor", **b})
    spend = card.get("spend") or {}
    if spend.get("over_cap"):
        out.append(
            {
                "type": "spend_cap",
                "spend_per_day_after": spend.get("shop_chi_per_day_after"),
                "cap": spend.get("cap"),
                "cap_rule": "daily_marketing_cap",
            }
        )
    if not cost_known:
        out.append(
            {
                "type": "cost_unknown",
                "items": missing_cost,
                **reason_fields("profit_cost_missing"),
                "message": "Chưa có giá vốn trong Thông số shop: lợi nhuận và biên là “chưa tính”.",
            }
        )
    if card["floor"].get("unknown_skus"):
        out.append({"type": "floor_unknown", "skus": card["floor"]["unknown_skus"]})
    for note in [*tr.notes, *card.get("notes", [])]:
        out.append({"type": "note", "message": note})
    out.extend(dict(w) for w in tr.warnings)
    return out


NULL_BAND: dict[str, float | None] = {"low": None, "p50": None, "high": None}
#: OptionResult basis -> the builder's basis block (P98: one estimate path)
RESULT_BASIS: dict[str, tuple[str, str, str]] = {
    "measured": ("measured", "đo từ số liệu của shop", "Đo từ đơn và phễu của chính shop."),
    "product_history": (
        "product_history",
        BASIS_LABELS["product_history"],
        "Đơn của chính sản phẩm khi từng giảm giá trước đây.",
    ),
    "shop": ("shop", BASIS_LABELS["shop"], "Kết quả đã đo của các sản phẩm khác trong shop."),
    "prior": ("prior", BASIS_LABELS["prior"], "Mức chung, chưa có đủ lịch sử của shop."),
    "not_estimable": (
        "insufficient",
        BASIS_LABELS["insufficient"],
        "Chỉ có chi phí và điểm hoà vốn.",
    ),
}
_DRIVER_UNITS = {"views": "count", "ctr": "pct", "ctor": "pct", "aov": "vnd", "orders": "count"}


def _col_delta(result: Mapping[str, Any], key: str) -> dict[str, float | None]:
    """Δ of one metric in the low / likely / high columns of ``result`` (the same numbers as
    ``before_after`` and ``result.delta``: GMV / profit whole đồng as the wire rounds them)."""
    detail = result.get("detail") or {}
    before = (detail.get("before") or {}).get(key)
    out: dict[str, float | None] = {}
    for q, col in (("low", "low"), ("p50", "likely"), ("high", "high")):
        c = detail.get(col) or {}
        a = c.get(key)
        if a is None or before is None:
            out[q] = None
            continue
        d = float(a) - float(before)
        out[q] = float(round(d)) if key in ("gmv", "profit") else d
    return out


def result_delta(result: Mapping[str, Any] | None) -> dict[str, Any]:
    """The outcome's ``delta`` from ONE result (P98: the money layer no longer produces it)."""
    if result is None or not result.get("estimable"):
        days = None if result is None else result.get("days")
        return {
            "gmv": dict(NULL_BAND),
            "orders": dict(NULL_BAND),
            "profit": dict(NULL_BAND),
            "orders_note": None
            if result is None
            else ((result.get("delta") or {}).get("orders") or {}).get("note"),
            "per": "period",
            "days": days,
            "per_day": None,
            "period": None,
        }
    days = int(result["days"])
    gmv, orders, profit = (_col_delta(result, k) for k in ("gmv", "orders", "profit"))
    # P99: Δ Đơn at the card's precision (``wire.round_count``), the same as ``result.delta``
    orders = {k: wire.round_count(v) for k, v in orders.items()}
    note = ((result.get("delta") or {}).get("orders") or {}).get("note")

    def per_day(b: Mapping[str, float | None]) -> dict[str, float | None]:
        return {k: None if v is None else v / days for k, v in b.items()}

    cost = (result.get("cost") or {}).get("total")
    return {
        "gmv": gmv,
        "orders": orders,
        "profit": profit,
        "orders_note": note,
        "per": "period",
        "days": days,
        "per_day": {
            "gmv": per_day(gmv),
            "orders": per_day(orders),
            "profit": per_day(profit),
            "cost": None if cost is None else cost / days,
        },
        "period": {"days": days, "gmv": gmv, "orders": orders, "profit": profit, "cost": cost},
    }


def result_driver(result: Mapping[str, Any] | None, old: Mapping[str, Any]) -> dict[str, Any]:
    """The driver block from the result's own columns (before -> likely) for its drivers + đơn."""
    if result is None:
        return dict(old)
    detail = result.get("detail") or {}
    before, likely = detail.get("before") or {}, detail.get("likely")
    rows = []
    for key in [*result.get("drivers", []), "orders"]:
        rows.append(
            {
                "key": key,
                "label": METRIC_LABELS[key],
                "unit": _DRIVER_UNITS[key],
                "before": before.get(key),
                "after_p50": None if likely is None else likely.get(key),
            }
        )
    return {
        "metrics": rows,
        "target_metric": (result.get("drivers") or [old.get("target_metric")])[0],
        "relative_lift": old.get("relative_lift"),
        "drivers_pct": result.get("drivers_pct") or [],
    }


def result_basis(result: Mapping[str, Any] | None, old: Mapping[str, Any]) -> dict[str, Any]:
    if result is None:
        return {
            "key": "insufficient",
            "label": BASIS_LABELS["insufficient"],
            "detail": "Chưa đủ số liệu cho phương án này.",
            "volume_estimate": False,
            **reason_fields("no_estimate"),
        }
    key, label, detail = RESULT_BASIS[str(result.get("basis"))]
    if not result.get("estimable"):
        key, label, detail = RESULT_BASIS["not_estimable"]
    return {
        "key": key,
        "label": label,
        "detail": detail,
        "volume_estimate": bool(result.get("estimable")),
        "weak": bool(result.get("basis_weak")),
        "previous": old.get("key"),
        # the result's own sentence: a dated code ("Đơn hàng đến dd/mm") has none in the table
        **(
            reason_fields(None)
            if result.get("estimable")
            else {
                "reason_code": result.get("reason_code"),
                "reason_text": result.get("reason_text"),
            }
        ),
    }


def shape(
    card: Mapping[str, Any],
    tr: Translation,
    ctx: BuilderContext,
    *,
    index: int,
    kind: str,
    label: str,
    estimate_card: Mapping[str, Any] | None = None,
    result: Mapping[str, Any] | None = None,
    result_refusal: Mapping[str, str] | None = None,
    scope: str | None = None,
    days: int | None = None,
) -> dict[str, Any]:
    """The outcome block of one version. ``estimate_card`` carries the evaluators' certain layer
    (costs, profit per order, floor) when the saved card has none of its own (a variation set).
    P98 / ADR-122: ``result`` (``OptionResult.json()``) is the one estimate -- ``before_after``,
    ``delta``, ``driver`` and ``basis`` are laid out from it; the card's money layer no longer
    produces numbers. P99c: ``cost`` / ``break_even`` cover the version's own days -- the
    result's ``days``, else ``days`` (the set dates), else 30 (a version without dates)."""
    numbers = estimate_card or card
    own_days = int((result or {}).get("days") or days or config.DAYS_PER_MONTH)
    pm = numbers["predicted"]["money_per_month"]
    items = list(dict.fromkeys([*tr.items, *card["scope"]["product_ids"]]))
    cost_known, missing = items_cost_known(ctx, [i for i in items if i])
    p50_orders = pm["total"]["p50"]["dorders"]  # per month: the driver and combo cost read it
    margin_before, margin_after = _margin(numbers)
    basis = basis_of(numbers)
    if not cost_known:
        margin_before = margin_after = None
    old_scope = "shop" if card["change_kind"] == "min_spend_voucher" and not tr.items else "product"
    margin_before, margin_after = one_margin(
        ctx, () if (scope or old_scope) == "shop" else items, margin_before, margin_after
    )
    certain_profit = None if not cost_known else (pm.get("period") or pm)["certain"]["dprofit"]
    driver = _driver(numbers, ctx, items, p50_orders)
    rd = result_delta(result)
    if not cost_known:
        rd["profit"] = dict(NULL_BAND)
    delta_profit = rd["profit"]
    result_out, discount_given = with_discount_given(result, numbers)
    return {
        "index": index,
        "kind": kind,
        "change_kind": card["change_kind"],
        "card_kind": tr.card_kind,
        "label": label,
        "ok": True,
        "refusal": None,
        "title": card["title"],
        "driver": result_driver(result, driver),
        "result": result_out,
        "discount_given": discount_given,
        "result_refusal": None if result_refusal is None else dict(result_refusal),
        "before_after": before_after.from_result(
            result,
            scope=scope or old_scope,
            reason=None if result_refusal is None else result_refusal.get("message"),
        ),
        "base": _base(numbers, tr, items, driver, margin_before),
        "delta": {
            **rd,
            "certain_profit": certain_profit,
            "per_order": _per_order(numbers, cost_known),
        },
        "voucher": voucher_detail_from_result(
            (numbers.get("certain") or {}).get("voucher_detail"), result
        ),
        "margin_before_pct": margin_before,
        "margin_after_pct": margin_after,
        "profit_status": "ok" if cost_known else "chua_tinh",
        "cost_known": cost_known,
        "cost": voucher_cost_from_result(
            card["change_kind"],
            cost_on_days(_cost(numbers, tr, p50_orders), result, own_days),
            result,
        ),
        "break_even": _break_even(numbers, ctx, items, days=own_days, result=result),
        "basis": result_basis(result, basis),
        "warnings": [
            *_warnings(numbers, tr, cost_known, missing, delta_profit, result),
            *stock_warnings(ctx.env.stock_stopped, items),
        ],
        "breach": bool(card["floor"]["breaches"])
        or bool((card.get("spend") or {}).get("over_cap")),
        "details": {**card["certain"], **tr.details},
    }


def refused(index: int, kind: str, label: str, refusal: Mapping[str, str]) -> dict[str, Any]:
    return {
        "index": index,
        "kind": kind,
        "label": label,
        "ok": False,
        "refusal": dict(refusal),
        "warnings": [{"type": "refused", **refusal}],
    }


__all__ = [
    "BASIS_LABELS",
    "DRIVERS",
    "METRIC_LABELS",
    "REASON_TEXT",
    "basis_of",
    "cost_on_days",
    "one_margin",
    "reason_text",
    "refused",
    "shape",
]
