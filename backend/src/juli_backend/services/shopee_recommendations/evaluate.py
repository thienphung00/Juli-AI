"""The certain layer of a candidate: one evaluator per family, all arithmetic from
``services/shopee_profit`` over the shop's real order lines (contract 7, 12).

``evaluate(env, candidate, predicted=None)`` is the single entry the generators and the
what-if endpoint call. It returns an :class:`~.model.Evaluation`: the certain numbers, the five
numbers before -> after, the floor breaches and a :class:`~.model.ProfitModel` for the
predicted-range conversion. ``predicted`` is an optional :class:`PredictedRange` of extra orders
over the effect period; when given, the shopee_profit what-if functions fill their own
``predicted`` net profit (the card shows it as "dự kiến").

Nothing here forecasts: lifts come from ``prediction``; this module only multiplies them
through the shop's own per-order numbers.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from juli_backend.services.shopee_analytics.compute import SOURCE_REPORT, campaign_of
from juli_backend.services.shopee_analytics.fmt import num, pct, ratio
from juli_backend.services.shopee_analytics.shared import five_json
from juli_backend.services.shopee_profit import registry_ratios as rr
from juli_backend.services.shopee_profit.five_numbers import (
    FiveNumbers,
    Snapshot,
    five_numbers,
    snapshot_from,
)
from juli_backend.services.shopee_profit.floor import FloorResult
from juli_backend.services.shopee_profit.money import (
    ONE,
    ZERO,
    pct_points,
    round_down_to,
    safe_div,
    to_dong,
)
from juli_backend.services.shopee_profit.order_profit import (
    OrderLine,
    ProfitBreakdown,
    PromoKind,
    counts_in_sales,
    profit_lines,
)
from juli_backend.services.shopee_profit.whatif import (
    FloorBreach,
    PredictedRange,
    VoucherRule,
    max_discount_binding,
    price_change_whatif,
    voucher_whatif,
)
from juli_backend.services.shopee_recommendations import config, current
from juli_backend.services.shopee_recommendations.ads_cost import budget_raise_extra_per_day
from juli_backend.services.shopee_recommendations.discount_base import discount_base
from juli_backend.services.shopee_recommendations.env import RecoEnv
from juli_backend.services.shopee_recommendations.kinds import spec
from juli_backend.services.shopee_recommendations.model import Candidate, Evaluation, ProfitModel


def D(value: Any) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _opt(value: Any) -> Decimal | None:
    return None if value is None else D(value)


# ----------------------------------------------------------------------------- helpers


def breach_json(breaches: Sequence[FloorBreach]) -> list[dict[str, Any]]:
    return [
        {
            "sku": b.sku,
            "kind": b.kind,
            "floor": num(b.floor),
            "min_unit_price": num(b.min_unit_price),
            "lines": b.lines,
        }
        for b in breaches
    ]


def _floors_for(env: RecoEnv, item_ids: Sequence[str]) -> dict[str, FloorResult]:
    out: dict[str, FloorResult] = {}
    for item in item_ids:
        out.update(env.floors(item))
    return out


def _lines_items(lines: Sequence[OrderLine]) -> list[str]:
    seen: dict[str, None] = {}
    for ln in lines:
        seen.setdefault(ln.product_id, None)
    return list(seen)


def _item_gmv(lines: Sequence[OrderLine], item: str) -> Decimal:
    """GMV of ``item`` on ``lines``: a returned order is no sale (owner D2)."""
    return sum(
        (ln.order_value for ln in lines if ln.product_id == item and counts_in_sales(ln)), ZERO
    )


def _scope_gmv_per_day(env: RecoEnv, items: Sequence[str] | None) -> Decimal:
    now = current.current_30d(env, items)
    if now is not None and now.total("orders"):  # F1; a listing with no sale keeps its reference
        return (now.total("gmv") or ZERO) / current.known_days(now)
    wanted = None if not items else set(items)
    gmv = sum(
        (ln.order_value for ln, _ in env.sales_pairs if wanted is None or ln.product_id in wanted),
        ZERO,
    )
    return gmv / Decimal(env.window_days)


def _scope_orders_per_day(env: RecoEnv, items: Sequence[str] | None) -> Decimal:
    """Đơn per day beside ``_scope_gmv_per_day`` (F1); ``_scope_orders`` stays the order lines'
    count, the denominator of figures summed over those lines."""
    now = current.current_30d(env, items)
    if now is not None and now.total("orders"):
        return (now.total("orders") or ZERO) / current.known_days(now)
    return Decimal(_scope_orders(env, items)) / Decimal(env.window_days)


def _scope_orders(env: RecoEnv, items: Sequence[str] | None) -> int:
    wanted = None if not items else set(items)
    return len(
        {ln.order_id for ln, _ in env.sales_pairs if wanted is None or ln.product_id in wanted}
    )


def _scope_ad_spend(env: RecoEnv, items: Sequence[str] | None) -> Decimal:
    if not items:
        return env.view.ads.total_spend
    return sum((env.view.ads.product_spend.get(i, ZERO) for i in items), ZERO)


def scope_snapshot(
    env: RecoEnv,
    items: Sequence[str] | None,
    pairs: Sequence[tuple[OrderLine, ProfitBreakdown]],
    ad_spend: Decimal,
) -> Snapshot:
    wanted = None if not items else set(items)
    mine = [(ln, pb) for ln, pb in pairs if wanted is None or ln.product_id in wanted]
    return snapshot_from(mine, ad_spend, days=Decimal(env.window_days))


def _five(
    env: RecoEnv, before: Snapshot, after: Snapshot, *, needs_volume: bool = False
) -> tuple[FiveNumbers, dict[str, Any]]:
    five = five_numbers(before, after, spend_cap=env.daily_cap)
    if needs_volume:  # contract 9: number 2 only from the predicted range
        five = replace(
            five,
            extra_revenue_per_extra_spend=None,
            extra_revenue_pct=None,
            chi_status="needs_volume",
            below_one=False,
        )
    return five, five_json(five)


def _spend_check(env: RecoEnv, dchi_per_day: Decimal) -> dict[str, Any]:
    now = env.shop_chi_per_day()  # None: no gold commission day, the chi is unknown ("—")
    after = None if now is None else now + dchi_per_day
    cap = env.daily_cap
    return {
        "shop_chi_per_day_now": num(now),
        "card_dchi_per_day": num(dchi_per_day),
        "shop_chi_per_day_after": num(after),
        "cap": num(cap),
        "over_cap": None if cap is None or after is None else after > cap,
        "basis": "chi = quảng cáo + voucher + khuyến mãi + combo + hoa hồng",
    }


def _month_factor(effect_days: int) -> Decimal:
    return Decimal(min(effect_days, config.DAYS_PER_MONTH))


# ----------------------------------------------------------------------------- voucher


def voucher_rule_from(inputs: Mapping[str, Any]) -> VoucherRule:
    value, pct_in = inputs.get("value"), inputs.get("pct")
    return VoucherRule(
        min_spend=D(inputs.get("min_spend") or 0),
        amount=D(value) if value is not None and pct_in is None else None,
        pct=D(pct_in) / 100 if pct_in is not None else None,
        max_discount=_opt(inputs.get("max_value")),
        usage_limit=int(inputs["quantity"]) if inputs.get("quantity") is not None else None,
        per_user_limit=int(inputs["per_user_limit"]) if inputs.get("per_user_limit") else None,
    )


def _voucher_lift_scale(
    lines: Sequence[OrderLine], rule: VoucherRule, c: Any, expected_uses: Decimal
) -> tuple[Decimal, Decimal | None, Decimal | None]:
    """P96 (owner decision 2026-11-05): ``(lift_scale, discount per use, AOV of the qualifying
    orders)``. The prior is for a voucher worth ``VOUCHER_REF_SHARE`` of the basket, reaching
    every order: the lift scales with value / AOV (0-2x), with the share of orders that meet the
    minimum spend (none = no gain), and with limit / expected uses when the limit binds."""
    from juli_backend.services.shopee_recommendations.prediction import size_scale

    by_order: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for ln in lines:
        if counts_in_sales(ln):  # a returned order is no sale (owner D2)
            by_order[ln.order_id] += ln.order_value
    if not by_order:
        return ZERO, None, None
    qualifying = [v for v in by_order.values() if v >= rule.min_spend]
    # the orders the voucher moves up: within VOUCHER_REACH_WINDOW below the minimum (the ones
    # already over it gain no basket, they only cost the discount). None near = no reach.
    floor = rule.min_spend * (ONE - Decimal(str(config.VOUCHER_REACH_WINDOW)))
    near = [v for v in by_order.values() if floor <= v < rule.min_spend]
    n = Decimal(len(by_order))
    basis_aov = (
        sum(qualifying, ZERO) / Decimal(len(qualifying))
        if qualifying
        else sum(by_order.values(), ZERO) / n
    )
    qual_aov = basis_aov if qualifying else None
    per_use = safe_div(c.voucher_cost_scenario, c.used_scenario) if c.used_scenario else None
    if per_use is None:
        per_use = rule.amount if rule.amount is not None else basis_aov * (rule.pct or ZERO)
    if not near:
        return ZERO, per_use if qualifying else None, qual_aov
    size = size_scale(float(per_use / basis_aov), config.VOUCHER_REF_SHARE) if basis_aov else ONE
    reach = Decimal(len(near)) / n
    cap = ONE
    if c.usage_limit is not None and expected_uses > 0:
        cap = min(ONE, Decimal(c.usage_limit) / expected_uses)
    return size * reach * cap, per_use, qual_aov


def _voucher_break_even_aov(
    aov_now: Decimal | None, per_use: Decimal | None, contribution_rate: Decimal | None
) -> dict[str, Any]:
    if aov_now is None or per_use is None:
        return {"aov_now": num(aov_now), "aov_needed": None, "reason": "no_qualifying_orders"}
    if contribution_rate is None or contribution_rate <= 0:
        return {"aov_now": num(aov_now), "aov_needed": None, "reason": "no_margin"}
    return {
        "aov_now": num(aov_now),
        "aov_needed": num(aov_now + per_use / contribution_rate),
        "reason": None,
    }


def eval_voucher(
    env: RecoEnv, cand: Candidate, inputs: Mapping[str, Any], predicted: PredictedRange | None
) -> Evaluation:
    items = list(cand.items) or None
    lines = env.lines_for(items)
    if not lines:
        return _refuse("no_order_lines")
    days = int(inputs.get("days") or config.VOUCHER_DAYS)
    rule = voucher_rule_from(inputs)
    base_inputs = inputs.get("baseline")
    baseline = voucher_rule_from(base_inputs) if base_inputs else None
    present = _lines_items(lines)
    main = (cand.items or tuple(present))[0]
    # owner #116: ONE take-up per shop, the engine's own (never a per-minimum measure or 1); a
    # local import: the engine's adapters import this module
    from juli_backend.services.shopee_builder.engine_families.adapters import shop_voucher_takeup

    takeup, takeup_basis = shop_voucher_takeup(env)
    wi = voucher_whatif(
        lines,
        env.costs,
        scenario=rule,
        baseline=baseline,
        schedule=env.schedule(main),
        floors=_floors_for(env, present),
        target_margin_rate=env.margin_target_rate,
        predicted_extra_orders=predicted,
        usage_rate=takeup,
        voucher_days=days,
        window_days=env.window_days,
        ad_spend=_scope_ad_spend(env, items),
        spend_cap_per_day=env.daily_cap,
    )
    c = wi.certain
    aov = c.five_numbers.aov.vnd_after
    cpo = c.organic.contribution_per_order
    dchi = c.extra_cost / Decimal(days)
    headroom = (
        None if c.usage_limit is None else max(Decimal(c.usage_limit) - c.used_scenario, ZERO)
    )
    expected_uses = c.expected_qualifying_orders * c.usage_rate
    lift_scale, per_use, qual_aov = _voucher_lift_scale(lines, rule, c, expected_uses)
    profit = ProfitModel(
        effect_days=days,
        base_gmv_per_day=_scope_gmv_per_day(env, items),
        base_orders_per_day=_scope_orders_per_day(env, items),
        aov=aov,
        profit_per_gmv=rr.margin_contribution(cpo, aov) if cpo is not None and aov else None,
        extra_cost_per_day=dchi,
        dchi_per_day=dchi,
        orders_basis_per_day=c.used_scenario / Decimal(days),
        orders_basis="voucher_use",
        lift_scale=lift_scale,
    )
    binding, n_qualifying = (
        max_discount_binding(lines, rule) if rule.max_discount is not None else (0, 0)
    )
    used_per_order_cost = safe_div(c.voucher_cost_scenario, c.used_scenario)
    shown_qualifying, shown_total = current.of_orders(
        env, items, c.qualifying_orders, c.total_orders
    )
    voucher_detail = {
        "days": days,
        "usage": {
            "expected_uses": num(expected_uses),
            "used": num(c.used_scenario),
            "limit": c.usage_limit,
            "capped": c.usage_capped,
            "headroom": None if headroom is None else num(headroom),
            "source": c.usage_rate_source,
            "takeup": {"rate": float(takeup), "basis": takeup_basis},
        },
        "per_user": {
            "limit": c.per_user_limit,
            "status": c.per_user_limit_status,
            "enforced": False,
        },
        "max_discount": {
            "value": None if rule.max_discount is None else num(rule.max_discount),
            "applies": rule.max_discount is not None,
            "pct_voucher": rule.pct is not None,
            "binding_orders": binding,
            "qualifying_orders": n_qualifying,
            "binding_share": None if n_qualifying == 0 else binding / n_qualifying,
        },
        "min_spend": {
            "value": num(rule.min_spend),
            "qualifying_orders": shown_qualifying,
            "total_orders": shown_total,
        },
        "cost_per_used_order": num(used_per_order_cost),
        "profit_per_order_after": num(cpo),
    }
    certain = {
        "kind": "voucher",
        "qualifying_orders": shown_qualifying,
        "total_orders": shown_total,
        "discount_pct_of_qualifying": pct(c.discount_pct_of_qualifying),
        "days": c.days,
        "window_days": c.window_days,
        "usage_rate": ratio(c.usage_rate, 4),
        "usage_rate_source": c.usage_rate_source,
        "usage_limit": c.usage_limit,
        "usage_capped": c.usage_capped,
        "per_user_limit": c.per_user_limit,
        "per_user_limit_status": c.per_user_limit_status,
        "expected_qualifying_orders": num(c.expected_qualifying_orders),
        "used_scenario": num(c.used_scenario),
        "used_baseline": num(c.used_baseline),
        "voucher_cost_scenario": num(c.voucher_cost_scenario),
        "voucher_cost_baseline": num(c.voucher_cost_baseline),
        "extra_cost": num(c.extra_cost),
        "voucher_spend_per_day": num(c.voucher_spend_per_day),
        "voucher_spend_check": None
        if c.voucher_spend_check is None
        else {
            "per_day": num(c.voucher_spend_check.spend),
            "cap": num(c.voucher_spend_check.cap),
            "over_cap": c.voucher_spend_check.over_cap,
        },
        "organic": _group_json(c.organic),
        "ad_attributed": _group_json(c.ad_attributed),
        "ad_margin_below_target": c.ad_margin_below_target,
        "orders_missing_cost": c.orders_missing_cost,
        "break_even_extra_orders": c.break_even_extra_orders,
        "break_even_reason": c.break_even_reason,
        "extra_orders_label": "Đơn thêm cần để hoà vốn",
        "voucher_detail": voucher_detail,
        "lift_scale": ratio(lift_scale, 4),
        # P96: a voucher is a basket-size lever, so it pays back through a bigger basket on the
        # orders that use it: AOV needed = AOV now + cost per use / contribution per đồng
        "break_even_aov": _voucher_break_even_aov(
            qual_aov, per_use, safe_div(cpo, aov) if cpo is not None and aov else None
        ),
    }
    if wi.predicted is not None:
        certain["predicted_net"] = {
            "net_profit_low": num(wi.predicted.net_profit_low),
            "net_profit_high": num(wi.predicted.net_profit_high),
            "extra_revenue_per_extra_spend_low": ratio(
                wi.predicted.extra_revenue_per_extra_spend_low, 2
            ),
            "extra_revenue_per_extra_spend_high": ratio(
                wi.predicted.extra_revenue_per_extra_spend_high, 2
            ),
            "source": wi.predicted.source,
        }
    five_dict = five_json(c.five_numbers)
    base = base_inputs or {}
    return Evaluation(
        certain=certain,
        five=five_dict,
        breaches=breach_json(c.floor_breaches),
        profit=profit,
        before={
            "value": base.get("value"),
            "pct": base.get("pct"),
            "min_spend": base.get("min_spend"),
            "max_value": base.get("max_value"),
            "quantity": base.get("quantity"),
            "label": "chưa có voucher này" if not base_inputs else "voucher hiện tại",
        },
        after={
            "value": inputs.get("value"),
            "pct": inputs.get("pct"),
            "min_spend": inputs.get("min_spend"),
            "max_value": inputs.get("max_value"),
            "quantity": inputs.get("quantity"),
            "days": days,
        },
        target={"voucher_id": (base_inputs or {}).get("voucher_id")},
        spend_check=_spend_check(env, dchi),
        floor_unknown_skus=_unknown_floors(env, present),
    )


def _group_json(g: Any) -> dict[str, Any]:
    return {
        "orders": g.orders,
        "profit_per_order": num(g.profit_per_order),
        "contribution_per_order": num(g.contribution_per_order),
        "margin_pct": pct(g.margin_pct),
    }


def _unknown_floors(env: RecoEnv, items: Sequence[str]) -> list[str]:
    out = []
    for item in items:
        for sku in env.skus_of(item):
            f = env.floors(item).get(sku)
            if f is None or (f.operating_floor is None and f.absolute_floor is None):
                out.append(sku)
    return out


def hide_lost_profit(pp: Any, window: Decimal) -> Decimal | None:
    """The profit per day hiding a listing gives up: its own contribution over the window. 0 when
    the product has no stored profit row at all (no sale), ``None`` when its contribution is
    unknown (never 0)."""
    if pp is None:
        return ZERO
    return None if pp.contribution is None else pp.contribution / window


def _refuse(reason: str) -> Evaluation:
    return Evaluation(
        certain={},
        five=None,
        breaches=[],
        profit=ProfitModel(),
        before={},
        after={},
        target={},
        refusal=reason,
    )


# ------------------------------------------------------------------------ price / sale


def new_price(env: RecoEnv, kind: str, sku: str, inputs: Mapping[str, Any]) -> Decimal | None:
    """The price a SKU gets: a %GIẢM off its discount base (today's price for Flash Sale /
    Chương Trình Của Shop, Q97 / TD-07; Giá gốc for Shopee's own programmes), a percent of
    today's price, or (P92 B-4) the final price the seller typed."""
    current = env.current_price(sku)
    listed = env.list_price(sku)
    if inputs.get("final_price") is not None:
        return D(inputs["final_price"])
    if kind in ("product_discount", "flash_sale", "program_registration"):
        base = discount_base(kind, current, listed)
        if base is None:
            return None
        return round_down_to(base * (ONE - D(inputs.get("discount_pct", 0)) / 100), Decimal(100))
    if current is None:
        return None
    # P96: a percent change rounds to the nearest 100 đ (a typed price never rounds)
    raw = current * D(inputs.get("new_price_pct", 100)) / 100
    return (raw / 100).to_integral_value(rounding=ROUND_HALF_UP) * 100


def price_factor(env: RecoEnv, sku: str, sku_in: Mapping[str, Any]) -> Decimal:
    """P96: today's price x this = the new price. A typed final price gives the exact ratio (a
    float percent turned 115.000 đ into 114.900 đ); a percent change gives its rounded price."""
    current = env.current_price(sku)
    if sku_in.get("final_price") is not None and current:
        return D(sku_in["final_price"]) / current
    new = new_price(env, "price", sku, sku_in)
    if new is not None and current:
        return new / current
    return D(sku_in.get("new_price_pct", 100)) / 100


def sku_inputs(
    env: RecoEnv, kind: str, sku: str, inputs: Mapping[str, Any], per_sku: Mapping[str, Any]
) -> dict[str, Any]:
    """The inputs of one SKU: the product-wide ones, over-ridden by the variation's own row
    (P92 B-4: ``variations`` = [{sku, discount_pct | final_price | new_price_pct}])."""
    return {**inputs, **{k: v for k, v in (per_sku.get(sku) or {}).items() if k != "sku"}}


def _sku_margin(
    pairs: Sequence[tuple[OrderLine, ProfitBreakdown]], sku: str, item: str
) -> int | float | None:
    """Contribution margin (percent of what the buyer paid) of one SKU's carrying lines."""
    mine = [
        pb
        for ln, pb in pairs
        if ln.sku == sku and ln.product_id == item and pb.excluded_reason is None
    ]
    revenue = sum((pb.revenue for pb in mine), ZERO)
    if revenue <= 0 or any(pb.contribution is None for pb in mine):
        return None
    return pct(
        pct_points(
            rr.margin_contribution(sum((pb.contribution or ZERO for pb in mine), ZERO), revenue)
        )
    )


def _slot_share(inputs: Mapping[str, Any], orders_per_day: Decimal, slot_days: int) -> Decimal:
    """P96: the part of ``slot_days`` days of orders a flash slot reaches -- its hours of a day,
    capped at its units (orders/day x hours/24, at most ``units``)."""
    if orders_per_day <= 0 or slot_days <= 0:
        return ONE
    hours = D(inputs.get("slot_hours") or slot_days * 24)
    slot_orders = orders_per_day * hours / 24
    units = _opt(inputs.get("units"))
    if units is not None:
        slot_orders = min(slot_orders, units)
    return min(slot_orders / (orders_per_day * slot_days), ONE)


def eval_price(
    env: RecoEnv, cand: Candidate, inputs: Mapping[str, Any], predicted: PredictedRange | None
) -> Evaluation:
    item = cand.item
    if item is None:
        return _refuse("no_item")
    lines = env.lines_for([item])
    per_sku = {str(v["sku"]): v for v in inputs.get("variations") or [] if v.get("sku")}
    skus = [s for s in env.skus_of(item) if env.current_price(s) is not None]
    if per_sku:  # P92 B-4: only the variations the seller chose
        skus = [s for s in skus if s in per_sku]
    if not lines or not skus:
        return _refuse("no_order_lines")
    floors = _floors_for(env, [item])
    schedule = env.schedule(item)
    window = Decimal(env.window_days)
    orders_by_sku = {
        s: len(
            {
                ln.order_id
                for ln in lines
                if ln.sku == s and ln.product_id == item and counts_in_sales(ln)
            }
        )
        for s in skus
    }
    total_orders = sum(orders_by_sku.values()) or 1
    results: dict[str, Any] = {}
    repriced: dict[int, OrderLine] = {}
    new_prices: dict[str, Decimal] = {}
    for sku in skus:
        sku_in = sku_inputs(env, cand.kind, sku, inputs, per_sku)
        new = new_price(env, cand.kind, sku, sku_in)
        if new is None:
            continue
        new_prices[sku] = new
        sku_range = None
        if predicted is not None:
            share = Decimal(orders_by_sku[sku]) / Decimal(total_orders)
            sku_range = PredictedRange(
                predicted.low * share, predicted.high * share, predicted.source
            )
        if cand.kind == "price":  # each line keeps its own price level: x factor
            factor = price_factor(env, sku, sku_in)
            kw: dict[str, Any] = {"price_factor": factor}
        else:  # a discount to a price: lines already cheaper keep theirs
            kw = {"new_deal_price": new, "ceiling": True}
        results[sku] = price_change_whatif(
            lines,
            env.costs,
            sku=sku,
            schedule=schedule,
            floors=floors,
            predicted_extra_orders=sku_range,
            **kw,
        )
        for ln in lines:
            if ln.sku == sku and ln.product_id == item:
                # owner #119: before a Connector combo, the combo on top
                before = ln.price_before_combo
                if cand.kind == "price":
                    repriced[id(ln)] = ln.at_price(to_dong(before * factor))
                else:
                    repriced[id(ln)] = ln.at_price(min(before, new))
    if not results:
        return _refuse("no_price")
    after_lines = [repriced.get(id(ln), ln) for ln in lines]
    before_pairs = profit_lines(lines, env.costs, schedule=schedule)
    after_pairs = profit_lines(after_lines, env.costs, schedule=schedule)
    spend = _scope_ad_spend(env, [item])
    five, five_dict = _five(
        env,
        scope_snapshot(env, [item], before_pairs, spend),
        scope_snapshot(env, [item], after_pairs, spend),
    )
    n = sum(r.certain.orders for r in results.values())
    delta = sum((r.certain.profit_delta_same_volume or ZERO for r in results.values()), ZERO)
    delta_known = all(r.certain.profit_delta_same_volume is not None for r in results.values())
    pb_after = [
        (r.certain.orders, r.certain.profit_per_order_after)
        for r in results.values()
        if r.certain.profit_per_order_after is not None
    ]
    pi = (
        sum((Decimal(o) * p for o, p in pb_after), ZERO) / Decimal(sum(o for o, _ in pb_after))
        if pb_after and sum(o for o, _ in pb_after)
        else None
    )
    gmv_before = _item_gmv(lines, item)
    gmv_after = _item_gmv(after_lines, item)
    orders_item = _scope_orders(env, [item])
    aov = safe_div(gmv_after, Decimal(orders_item)) if orders_item else None
    effect_days = (
        int(inputs.get("slot_days") or 1)
        if cand.kind in ("flash_sale", "program_registration")
        else min(int(inputs["days"]), config.MAX_EFFECT_DAYS)
        if inputs.get("days") and cand.kind == "product_discount"
        else config.DAYS_PER_MONTH
    )
    # P96: a flash slot sells for its hours only, and at most its units: the share of the slot
    # days' orders it reaches scales the cost, the certain layer and the predicted gain alike
    slot = (
        _slot_share(inputs, _scope_orders_per_day(env, [item]), effect_days)
        if cand.kind == "flash_sale"
        else ONE
    )
    profit = ProfitModel(
        effect_days=effect_days,
        base_gmv_per_day=_scope_gmv_per_day(env, [item]),
        base_orders_per_day=_scope_orders_per_day(env, [item]),
        aov=aov,
        profit_per_gmv=rr.margin_contribution(pi, aov) if pi is not None and aov else None,
        extra_cost_per_day=((-delta / window) if delta_known else ZERO) * slot,
        certain_dgmv_per_day=(gmv_after - gmv_before) / window * slot,
        dchi_per_day=(
            safe_div(
                sum(
                    (pb.promo_discount for _, pb in after_pairs if pb.excluded_reason is None),
                    ZERO,
                )
                - sum(
                    (pb.promo_discount for _, pb in before_pairs if pb.excluded_reason is None),
                    ZERO,
                ),
                window,
            )
            or ZERO
        )
        * slot,
        max_extra_units=_opt(inputs.get("units"))
        if cand.kind in ("flash_sale", "program_registration")
        else None,
        lift_scale=slot,
    )
    skus_json = []
    for sku, r in results.items():
        c = r.certain
        fl = floors.get(sku)
        skus_json.append(
            {
                "sku": sku,
                "list_price": num(env.list_price(sku)),
                "price_before": num(env.current_price(sku)),
                "price_after": num(new_prices[sku]),
                "margin_pct_before": _sku_margin(before_pairs, sku, item),
                "margin_pct_after": _sku_margin(after_pairs, sku, item),
                "orders": c.orders,
                "profit_per_order_before": num(c.profit_per_order_before),
                "profit_per_order_after": num(c.profit_per_order_after),
                "profit_delta_same_volume": num(c.profit_delta_same_volume),
                "break_even_extra_orders": c.break_even_extra_orders,
                "break_even_reason": c.break_even_reason,
                "floor_absolute": num(fl.absolute_floor) if fl else None,
                "floor_operating": num(fl.operating_floor) if fl else None,
            }
        )
    breaches = []
    for sku, new in new_prices.items():
        # forward-looking: the proposed price against the SKU's floor (lines the history sold
        # below it for other reasons are not this change's doing)
        fl = floors.get(sku)
        floor_px = (
            None
            if fl is None
            else (fl.operating_floor if fl.operating_floor is not None else fl.absolute_floor)
        )
        if floor_px is not None and new < floor_px:
            breaches.append(
                {
                    "sku": sku,
                    "kind": "operating" if fl and fl.operating_floor is not None else "absolute",
                    "floor": num(floor_px),
                    "min_unit_price": num(new),
                    "lines": results[sku].certain.orders,
                }
            )
    certain = {
        "kind": "price",
        "skus": skus_json,
        "orders": n,
        "profit_delta_same_volume": num(delta) if delta_known else None,
        "gmv_delta_same_volume": num(gmv_after - gmv_before),
        "discount_pct_of_list": pct(
            pct_points(
                safe_div(
                    sum(
                        (ln.original_price * ln.qty for ln in after_lines if ln.product_id == item),
                        ZERO,
                    )
                    - gmv_after,
                    sum(
                        (ln.original_price * ln.qty for ln in after_lines if ln.product_id == item),
                        ZERO,
                    ),
                )
            )
        ),
        "break_even_extra_orders": max(
            (
                r.certain.break_even_extra_orders
                for r in results.values()
                if r.certain.break_even_extra_orders is not None
            ),
            default=None,
        ),
    }
    if cand.kind == "flash_sale":
        # G8: what the slot hands buyers = (today's price - flash price) x the units the slot
        # reaches; the same slot share (its hours, capped at its units) the estimate uses
        given = ZERO
        for sku, new in new_prices.items():
            paid = env.current_price(sku)
            if paid is None or sku not in results:
                continue
            units = sum(
                (
                    ln.qty
                    for ln in lines
                    if ln.sku == sku and ln.product_id == item and counts_in_sales(ln)
                ),
                ZERO,
            )
            given += max(paid - new, ZERO) * units
        certain["discount_given"] = num(given / window * effect_days * slot)
    if predicted is not None:
        nets = [r.predicted for r in results.values() if r.predicted is not None]
        if nets:
            certain["predicted_net"] = {
                "net_profit_low": num(sum((x.net_profit_low for x in nets), ZERO)),
                "net_profit_high": num(sum((x.net_profit_high for x in nets), ZERO)),
                "source": nets[0].source,
            }
    skus_json.sort(key=lambda row: -row["orders"])  # the best seller leads (it sets the size)
    first = skus_json[0]
    return Evaluation(
        certain=certain,
        five=five_dict,
        breaches=breaches,
        profit=profit,
        before={
            "price": first["price_before"],
            "list_price": first["list_price"],
            "skus": [{"sku": s["sku"], "price": s["price_before"]} for s in skus_json],
        },
        after={
            "price": first["price_after"],
            "skus": [{"sku": s["sku"], "price": s["price_after"]} for s in skus_json],
            "discount_pct": inputs.get("discount_pct"),
            "units": inputs.get("units"),
            "slot_days": inputs.get("slot_days"),
        },
        target={"item_id": item},
        spend_check=_spend_check(env, profit.dchi_per_day),
        floor_unknown_skus=_unknown_floors(env, [item]),
    )


# --------------------------------------------------------------------------------- ads


def products_break_even_roas(env: RecoEnv, items: Sequence[str]) -> Decimal | None:
    """ROAS hoà vốn of a set of products: the registry ``roas_break_even`` over their summed
    doanh thu thực and Lợi nhuận đóng góp (ratio of sums). A running campaign and a new campaign
    with the same products read this one function."""
    net_known = ZERO
    contribution = ZERO
    for item in items:
        pp = env.product(item)
        if pp is None:
            continue
        if pp.organic_contribution is None:
            return None  # unknown is NULL (#327)
        net_known += pp.buyer_paid_covered
        contribution += pp.organic_contribution
    return rr.break_even_roas(net_known, contribution)


def campaign_profile(env: RecoEnv, campaign_key: str) -> dict[str, Any] | None:
    """Spend, direct revenue and break-even of one campaign from the ads report (placed
    orders): direct revenue x each product's contribution rate = profit before ads."""
    alloc = campaign_of(env.view.ads.campaigns, campaign_key)
    if alloc is None or alloc.spend <= 0:
        return None
    days = Decimal(env.window_days)
    figs = env.view.ads.product_figures
    weight = ZERO  # the products' direct revenue: only stands in for the campaign's own direct GMV
    net_known = ZERO  # the campaign's products' doanh thu thực / Lợi nhuận đóng góp (registry)
    contribution = ZERO
    for item, spend in alloc.products.items():
        fig = figs.get(item)
        pp = env.product(item)
        if pp is None:
            continue
        if pp.organic_contribution is None:
            return None  # unknown is NULL (#327)
        net_known += pp.buyer_paid_covered
        contribution += pp.organic_contribution
        if fig is None or fig.direct_gmv is None:
            continue
        share = safe_div(spend, env.view.ads.product_spend.get(item, spend)) or ONE
        weight += fig.direct_gmv * min(share, ONE)
    # C2: ROAS is read from the campaign's own figures and a measured 0 stays 0. The products'
    # direct revenue stands in when the campaign's is not known (a Connector day without the
    # count, a report that gives it per product only).
    direct = alloc.direct_gmv
    if direct is None or (direct == 0 and alloc.source == SOURCE_REPORT):
        direct = weight if weight > 0 else direct
    known = direct is not None
    direct = direct or ZERO
    # b1203 slice 2b: ONE rate for the card -- the registry's Biên đóng góp of the campaign's
    # products summed (contribution before ads, affiliate and other marketing / doanh thu thực),
    # the reciprocal of the ROAS hoà vốn below, so BE CPA / AOV = 1 / BE ROAS exactly.
    rate = rr.margin_contribution(contribution, net_known)
    if rate is not None and rate < 0:
        rate = ZERO
    before_ads = direct * rate if rate is not None else ZERO
    return {
        "alloc": alloc,
        "spend_per_day": alloc.spend / days,
        "direct_per_day": direct / days,
        "profit_before_ads_per_day": before_ads / days,
        "direct_known": known,
        "roas_direct": rr.roas_direct(direct, alloc.spend) if known else None,
        # registry roas_break_even over the campaign's products (net_revenue_known /
        # contribution), so a campaign that sold nothing still has one and the card agrees with
        # Tổng quan and Phân tích
        "break_even_roas": rr.break_even_roas(net_known, contribution),
        "rate": rate,
    }


def _eval_ads_keywords(env: RecoEnv, cand: Candidate, inputs: Mapping[str, Any]) -> Evaluation:
    """P92 B-4: keywords + bids. There is no certain layer and no lift: the evaluation lists each
    keyword with the facts the caller found (volume, CPC range, the shop's own ads report row) and
    warns when a bid is under the lowest CPC seen. Spend, GMV and ROAS are not predicted."""
    rows = []
    for k in inputs.get("keywords") or []:
        bid = k.get("bid")
        cpc_min = k.get("cpc_min")
        own = k.get("ads") or None
        rows.append(
            {
                "keyword": k["keyword"],
                "bid": bid,
                "match": k.get("match"),
                "volume": k.get("volume"),
                "difficulty": k.get("difficulty"),
                "cpc_min": cpc_min,
                "cpc_max": k.get("cpc_max"),
                "bid_below_cpc_min": None
                if bid is None or cpc_min is None
                else bool(bid < cpc_min),
                "own_report": own,
            }
        )
    if not rows:
        return _refuse("no_keywords")
    item = cand.item
    pp = env.product(item) if item else None
    certain = {
        "kind": "ads",
        "basis": {"key": "placed", "label": "đơn đã đặt"},
        "keywords": rows,
        "break_even_roas": ratio(pp.break_even_roas, 2) if pp else None,
        "note": "Không dự đoán chi, doanh thu hay ROAS cho từ khoá chưa có trong báo cáo quảng cáo "
        "của shop.",
    }
    return Evaluation(
        certain=certain,
        five=None,
        breaches=[],
        profit=ProfitModel(),
        before={"keywords": []},
        after={"keywords": [{"keyword": r["keyword"], "bid": r["bid"]} for r in rows]},
        target={"campaign_key": cand.campaign_key, "item_id": item},
        spend_check=_spend_check(env, ZERO),
        notes=["Từ khoá và giá thầu: chưa đo được lượt bấm và doanh thu."],
    )


def _eval_ads_new(env: RecoEnv, cand: Candidate, inputs: Mapping[str, Any]) -> Evaluation:
    """P99: a new Hiển thị Sản phẩm campaign. The certain layer is its spend (the daily budget
    every day of the run) against the shop's daily cap; GMV and orders are not predicted here --
    the builder's OptionResult (ADR-122 d.8) carries them, measured or "chưa ước tính được".

    One product, one ad campaign (owner 03/12, #302): the new campaign REPLACES the products' ads
    running today, so its cost is the new budget minus what the products spend on ads now over the
    same days (the builder's ``current_ad_spend``: the one product ad cost rule). Nothing running,
    or the current spend unknown, subtracts nothing."""
    from juli_backend.services.shopee_builder.engine_families.integrate import current_ad_spend

    budget = D(inputs.get("daily_budget") or 0)
    if budget <= 0 or not cand.items:
        return _refuse("invalid_inputs")
    days = int(inputs.get("days") or config.DAYS_PER_MONTH)
    items = list(cand.items)
    replaced_total = current_ad_spend(env, items, days) or ZERO
    # A replaced campaign that spends more than the new budget is a saving, not a negative cost
    # of ads: the card's extra cost is floored at 0 (the saving is not credited as profit here).
    net_per_day = max(budget - replaced_total / days, ZERO)
    be = products_break_even_roas(env, items)
    certain = {
        "kind": "ads",
        "basis": {"key": "placed", "label": "đơn đã đặt"},
        "campaign": inputs.get("name") or "Chiến dịch mới",
        "new_campaign": True,
        "spend_per_day_now": num(replaced_total / days),
        "spend_per_day_after": num(budget),
        "days": days,
        "total_budget": num(budget * days),
        "replaced_spend_total": num(replaced_total),
        "roas_target": None if inputs.get("roas_target") is None else num(D(inputs["roas_target"])),
        "break_even_roas": ratio(be, 2),
        "items": items,
    }
    profit = ProfitModel(
        effect_days=min(days, config.DAYS_PER_MONTH),
        extra_cost_per_day=net_per_day,
        dchi_per_day=net_per_day,
        base_label="gmv_quang_cao_don_da_dat",
    )
    return Evaluation(
        certain=certain,
        five=None,
        breaches=[],
        profit=profit,
        before={"campaign": None},
        after={"campaign": "new", "daily_budget": num(budget), "items": items},
        target={"item_ids": items},
        spend_check=_spend_check(env, net_per_day),
        notes=[
            "Chiến dịch mới: chi phí = ngân sách ngày × số ngày; "
            "đơn tăng thêm chỉ tính khi đo được."
        ],
    )


def eval_ads(
    env: RecoEnv, cand: Candidate, inputs: Mapping[str, Any], predicted: PredictedRange | None
) -> Evaluation:
    if cand.kind == "ads_keywords":
        return _eval_ads_keywords(env, cand, inputs)
    if cand.kind == "ads_new_campaign":
        return _eval_ads_new(env, cand, inputs)
    key = cand.campaign_key
    prof = campaign_profile(env, key) if key else None
    if prof is None:
        return _refuse("no_campaign_report")
    alloc = prof["alloc"]
    setting = env.setting_for(key)
    spend_now: Decimal = prof["spend_per_day"]
    items = list(alloc.products) if alloc.products else list(cand.items)
    kind = cand.kind
    budget_before = setting.daily_budget if setting and setting.daily_budget is not None else None
    roas_before = setting.roas_target if setting else None
    roas_after = roas_before
    spend_after = spend_now
    item_share = ONE
    before_view: dict[str, Any] = {}
    after_view: dict[str, Any] = {}
    target: dict[str, Any] = {
        "campaign_id": (setting.campaign_id if setting else None) or cand.extra.get("campaign_id"),
        "campaign_key": key,
    }
    if not target["campaign_id"] and cand.extra.get("campaign_id_missing"):
        target["campaign_id_missing"] = True
    ads_notes: list[str] = []
    if kind == "ads_budget" and inputs.get("unlimited"):
        # P97 D85.17: no daily cap -- spend follows the ROAS target; Juli does not invent a rise
        before_view = {"daily_budget": num(budget_before), "spend_per_day": num(spend_now)}
        after_view = {"daily_budget": None, "unlimited": True}
        ads_notes.append(
            "Ngân sách không giới hạn: chi thực tế do ROAS mục tiêu quyết định; "
            "theo dõi sau khi chạy."
        )
    elif kind == "ads_budget":
        b1 = D(inputs["daily_budget"])
        ref = budget_before if budget_before is not None else spend_now
        spend_after = min(b1, spend_now) if b1 < ref else b1
        before_view = {"daily_budget": num(budget_before), "spend_per_day": num(spend_now)}
        after_view = {"daily_budget": num(b1)}
    elif kind == "ads_roas_target" and inputs.get("roas_mode") == "system":
        roas_after = None
        before_view = {"roas_target": num(roas_before)}
        after_view = {"roas_target": None, "roas_mode": "system"}
        ads_notes.append("ROAS tối ưu bởi hệ thống: Shopee tự đặt mục tiêu.")
    elif kind == "ads_roas_target":
        roas_after = D(inputs["roas_target"])
        before_view = {"roas_target": num(roas_before)}
        after_view = {"roas_target": num(roas_after)}
    elif kind == "ads_pause":
        spend_after = ZERO
        before_view = {"state": "đang chạy", "spend_per_day": num(spend_now)}
        after_view = {"state": "tạm dừng"}
    elif kind in ("ads_remove_product", "ads_add_product"):
        item = cand.item or ""
        part = alloc.products.get(item, ZERO)
        item_share = safe_div(part, alloc.spend) or ZERO
        if kind == "ads_remove_product":
            spend_after = spend_now * (ONE - item_share)
            before_view = {"products": len(alloc.products)}
            after_view = {"products": max(len(alloc.products) - 1, 0), "removed_item_id": item}
        else:
            before_view = {"products": len(alloc.products)}
            after_view = {"products": len(alloc.products) + 1, "added_item_id": item}
        target["item_id"] = item
    else:  # ads_purpose
        before_view = {"purpose": setting.purpose if setting else None}
        after_view = {"purpose": inputs.get("purpose")}
    dspend = spend_after - spend_now
    # U1 (owner 2026-11-17): a budget change costs (new budget - current budget) per day, not the
    # drift of the actual spend (100k -> 150k is +50k a day); unknown current budget keeps dspend
    dcost = dspend
    if kind == "ads_budget" and not inputs.get("unlimited"):
        raise_cost = budget_raise_extra_per_day(D(inputs["daily_budget"]), budget_before)
        if raise_cost is not None:
            dcost = raise_cost
    be = prof["break_even_roas"]
    roas = prof["roas_direct"]
    target_roas = roas_after if roas_after is not None else roas
    profit_before_ads = prof["profit_before_ads_per_day"]
    certain = {
        "kind": "ads",
        "basis": {"key": "placed", "label": "đơn đã đặt"},
        "campaign": alloc.name,
        "spend_per_day_now": num(spend_now),
        "spend_per_day_after": num(spend_after),
        "roas_direct": ratio(roas, 2),
        "roas_broad": ratio(alloc.roas, 2),
        "break_even_roas": ratio(be, 2),
        "below_break_even": None if be is None or roas is None else roas < be,
        "profit_before_ads_per_day": num(profit_before_ads),
        "profit_after_ads_at_current_revenue_per_day": num(profit_before_ads - spend_after),
        "max_budget_per_day_for_target_roas": None
        if not target_roas or target_roas <= 0
        else num(prof["direct_per_day"] / target_roas),
        "target_roas_vs_break_even": None
        if be is None or roas_after is None
        else {"target": ratio(roas_after, 2), "break_even": ratio(be, 2), "ok": roas_after >= be},
        "budget_binding": None
        if budget_before is None
        else spend_now >= budget_before * Decimal("0.95"),
    }
    certain["items"] = items
    pairs = env.view.pairs
    spend_window = alloc.spend
    before_snap = scope_snapshot(env, items or None, pairs, spend_window)
    after_snap = scope_snapshot(env, items or None, pairs, spend_window + dspend * env.window_days)
    _, five_dict = _five(env, before_snap, after_snap, needs_volume=dspend > 0)
    base_gmv_per_day = prof["direct_per_day"] * (
        item_share if kind in ("ads_remove_product", "ads_add_product") else ONE
    )
    if kind == "ads_add_product":
        pp = env.product(cand.item or "")
        rate = (
            rr.margin_contribution(pp.organic_contribution, pp.buyer_paid_covered)
            if pp and pp.buyer_paid_covered > 0
            else None
        )
        base_gmv_per_day = prof["direct_per_day"]
        ppg = rate
    else:
        ppg = prof["rate"]
    profit = ProfitModel(
        effect_days=config.DAYS_PER_MONTH,
        base_gmv_per_day=base_gmv_per_day,
        aov=None,
        profit_per_gmv=ppg,
        extra_cost_per_day=dcost,
        dchi_per_day=dcost,
        base_label="gmv_quang_cao_don_da_dat",
    )
    return Evaluation(
        certain=certain,
        five=five_dict,
        breaches=[],
        profit=profit,
        before=before_view,
        after=after_view,
        target=target,
        spend_check=_spend_check(env, dcost),
        notes=["Quảng cáo tính theo đơn đã đặt; không cộng vào tổng đơn đã xác nhận.", *ads_notes],
    )


# ------------------------------------------------------------------------------ combo


def _bundle_line(line: OrderLine, qty: int, pct_off: Decimal) -> OrderLine:
    gross = line.deal_price * qty
    return replace(
        line,
        qty=qty,
        bundle_discount=to_dong(gross * pct_off / 100),
        combo_in_price=False,
        shop_voucher_share=ZERO,
        voucher_proven=None,
        order_id=f"bundle:{line.sku}:{qty}",
        promo_kind=PromoKind.NONE,
    )


def eval_bundle(
    env: RecoEnv, cand: Candidate, inputs: Mapping[str, Any], predicted: PredictedRange | None
) -> Evaluation:
    """Combo tiers / set size: per tier the bundle's margin and floor check, AOV and units per
    order; certain cost = the discount on today's orders that already carry that many units.
    A combo in Shopee's shape (``tiers`` over a product list, P97 D85.15) has its own module."""
    if inputs.get("tiers"):
        from juli_backend.services.shopee_recommendations.bundle_tiers import eval_bundle_tiers

        return eval_bundle_tiers(env, cand, inputs, predicted)
    item = cand.item
    if item is None:
        return _refuse("no_item")
    lines = env.lines_for([item])
    skus = env.skus_of(item)
    if not lines or not skus:
        return _refuse("no_order_lines")
    tiers: dict[int, Decimal]
    if cand.kind == "variation_set":
        tiers = {int(inputs.get("set_size", 2)): D(inputs.get("set_discount_pct", 5))}
    else:
        tiers = {2: D(inputs.get("tier2_pct", 0)), 3: D(inputs.get("tier3_pct", 0))}
        tiers = {q: p for q, p in tiers.items() if p > 0}
    if not tiers:
        return _refuse("no_tier")
    schedule = env.schedule(item)
    window = Decimal(env.window_days)
    sales = [ln for ln in lines if counts_in_sales(ln)]
    sku = max(skus, key=lambda s: sum((ln.order_value for ln in sales if ln.sku == s), ZERO))
    ref = max(
        (ln for ln in lines if ln.sku == sku and ln.product_id == item),
        key=lambda ln: ln.order_date,
    )
    floor = env.floors(item).get(sku)
    floor_px = env.floor_price(item, sku)
    single = profit_lines([_bundle_line(ref, 1, ZERO)], env.costs, schedule=schedule)[0][1]
    tier_rows: list[dict[str, Any]] = []
    breaches: list[dict[str, Any]] = []
    extra_cost = ZERO
    for qty, off in sorted(tiers.items()):
        bl = _bundle_line(ref, qty, off)
        pb = profit_lines([bl], env.costs, schedule=schedule)[0][1]
        unit_paid = pb.buyer_paid / qty
        breach = floor_px is not None and unit_paid < floor_px
        if breach and floor is not None:
            breaches.append(
                {
                    "sku": sku,
                    "kind": "operating" if floor.operating_floor is not None else "absolute",
                    "floor": num(floor_px),
                    "min_unit_price": num(unit_paid),
                    "lines": 1,
                    "tier": qty,
                }
            )
        history = [ln for ln in lines if ln.sku == sku and ln.product_id == item and ln.qty >= qty]
        cost = sum((to_dong(ln.deal_price * ln.qty * off / 100) for ln in history), ZERO)
        extra_cost += cost if qty == max(tiers) or not tier_rows else ZERO
        tier_rows.append(
            {
                "units": qty,
                "discount_pct": num(off),
                "unit_price_after": num(unit_paid),
                "bundle_net_revenue": num(pb.buyer_paid),
                "bundle_profit": num(pb.contribution),
                "margin_pct": pct(
                    pct_points(rr.margin_contribution(pb.organic_contribution, pb.buyer_paid))
                )
                if pb.contribution is not None
                else None,
                "profit_per_unit": num(pb.contribution / qty)
                if pb.contribution is not None
                else None,
                "floor_operating": num(floor.operating_floor) if floor else None,
                "below_floor": bool(breach),
                "existing_orders_with_tier": len(history),
                "discount_cost_on_existing": num(cost),
                "aov_of_bundle": num(bl.order_value),
            }
        )
    extra_cost = sum((D(r["discount_cost_on_existing"] or 0) for r in tier_rows), ZERO)
    biggest = tier_rows[-1]
    gmv_item = _item_gmv(lines, item)
    orders_item = _scope_orders(env, [item])
    aov = safe_div(gmv_item, Decimal(orders_item)) if orders_item else None
    contrib = D(biggest["bundle_profit"]) if biggest["bundle_profit"] is not None else None
    ppg = (
        rr.margin_contribution(contrib, D(biggest["bundle_net_revenue"]))
        if contrib is not None
        else None
    )
    from juli_backend.services.shopee_recommendations.prediction import size_scale

    profit = ProfitModel(
        effect_days=config.DAYS_PER_MONTH,
        base_gmv_per_day=_scope_gmv_per_day(env, [item]),
        base_orders_per_day=_scope_orders_per_day(env, [item]),
        aov=aov,
        profit_per_gmv=ppg,
        extra_cost_per_day=extra_cost / window,
        dchi_per_day=extra_cost / window,
        # P96: a set priced deeper below the single unit earns more (prior = SET_REF_PCT off)
        lift_scale=size_scale(float(max(tiers.values())), config.SET_REF_PCT)
        if cand.kind == "variation_set"
        else ONE,
    )
    pairs_before = profit_lines(lines, env.costs, schedule=schedule)
    sp = _scope_ad_spend(env, [item])
    snap = scope_snapshot(env, [item], pairs_before, sp)
    after_lines = [
        replace(
            ln,
            bundle_discount=to_dong(
                ln.deal_price * ln.qty * tiers[max(q for q in tiers if q <= ln.qty)] / 100
            ),
            combo_in_price=False,
        )
        if ln.product_id == item and ln.qty >= min(tiers)
        else ln
        for ln in lines
    ]
    snap_after = scope_snapshot(
        env, [item], profit_lines(after_lines, env.costs, schedule=schedule), sp
    )
    _, five_dict = _five(env, snap, snap_after, needs_volume=True)
    certain = {
        "kind": "combo",
        "tiers": tier_rows,
        "single_unit_profit": num(single.contribution),
        "single_unit_margin_pct": pct(
            pct_points(rr.margin_contribution(single.organic_contribution, single.buyer_paid))
        )
        if single.contribution is not None
        else None,
        "units_per_order_now": num(
            safe_div(
                Decimal(sum(ln.qty for ln in sales if ln.product_id == item)), Decimal(orders_item)
            )
        ),
        "aov_now": num(aov),
        "extra_cost_on_existing_orders": num(extra_cost),
    }
    return Evaluation(
        certain=certain,
        five=five_dict,
        breaches=breaches,
        profit=profit,
        before={"tiers": []},
        after={"tiers": [{"units": q, "discount_pct": num(p)} for q, p in sorted(tiers.items())]},
        target={"item_id": item},
        spend_check=_spend_check(env, profit.dchi_per_day),
        floor_unknown_skus=_unknown_floors(env, [item]),
    )


MAX_ADDONS = 5
MAX_GIFT_QTY = 49  # P100 wave 2: Shopee allows N below 50 gifts (was 20)


def _addon_specs(cand: Candidate, inputs: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The add-ons of the deal: P92 ``addons`` [{item_id, sku?, price | pct, limit?}] (1-5), or the
    P91 single add-on (``extra.addon_item`` + ``addon_discount_pct``)."""
    raw = inputs.get("addons")
    if raw:
        return [dict(a) for a in raw]
    addon = cand.extra.get("addon_item")
    return [] if addon is None else [{"item_id": addon, "pct": inputs.get("addon_discount_pct", 0)}]


def eval_add_on(
    env: RecoEnv, cand: Candidate, inputs: Mapping[str, Any], predicted: PredictedRange | None
) -> Evaluation:
    """Mua kèm deal sốc: main product A + 1-5 add-ons at a price (or a % off). Per add-on: its
    margin at the add-on price, the floor check, the discount given on the orders that already
    hold both, and the attach rate that pays that discount back."""
    main = cand.item
    specs = _addon_specs(cand, inputs)
    if main is None or not specs:
        return _refuse("no_addon")
    if len(specs) > MAX_ADDONS:
        return _refuse("too_many_addons")
    if len({str(a["item_id"]) for a in specs}) != len(specs) or any(
        str(a["item_id"]) == main for a in specs
    ):
        return _refuse("addon_duplicate")
    window = Decimal(env.window_days)
    main_orders = {
        ln.order_id for ln in env.lines_for([main]) if ln.product_id == main and counts_in_sales(ln)
    }
    n_main = len(main_orders)
    rows: list[dict[str, Any]] = []
    breaches: list[dict[str, Any]] = []
    cost_total, contrib_total, paid_total = ZERO, ZERO, ZERO
    # P96: the gain is the add-ons the deal attaches to the main product's orders -- per add-on,
    # the GMV if every main order took it (units per order capped by its limit) -- and the cost
    # is the discount on every attach, today's and the predicted ones
    attach_gmv_per_day, discount_per_day_if_all, off_sum = ZERO, ZERO, ZERO
    for spec_in in specs:
        addon = str(spec_in["item_id"])
        a_lines = env.lines_for([addon])
        if not a_lines:
            return _refuse(f"no_order_lines:{addon}")
        skus = env.skus_of(addon)
        sku = spec_in.get("sku")
        if sku is None:
            sku = max(
                skus,
                key=lambda x: sum(
                    (ln.order_value for ln in a_lines if ln.sku == x and counts_in_sales(ln)),
                    ZERO,
                ),
            )
        elif sku not in skus:
            return _refuse(f"sku_unknown:{sku}")
        ref = max(
            (ln for ln in a_lines if ln.product_id == addon and ln.sku == sku),
            key=lambda ln: ln.order_date,
        )
        if spec_in.get("price") is not None:
            price_after = D(spec_in["price"])
            off = (ref.deal_price - price_after) / ref.deal_price * 100 if ref.deal_price else ZERO
        else:
            off = D(spec_in.get("pct", 0))
            price_after = ref.deal_price - to_dong(ref.deal_price * off / 100)
        if price_after <= 0 or price_after > ref.deal_price:
            return _refuse("addon_price_invalid")
        sched = env.schedule(addon)
        line = replace(
            ref,
            qty=1,
            deal_price=price_after,
            shop_voucher_share=ZERO,
            voucher_proven=None,
            bundle_discount=ZERO,
            order_id=f"addon:{sku}",
            promo_kind=PromoKind.NONE,
        )
        pb = profit_lines([line], env.costs, schedule=sched)[0][1]
        floor_px = env.floor_price(addon, sku)
        floor = env.floors(addon).get(sku)
        paid = pb.buyer_paid
        below = floor_px is not None and paid < floor_px
        if below:
            breaches.append(
                {
                    "sku": sku,
                    "item_id": addon,
                    "kind": "operating"
                    if floor and floor.operating_floor is not None
                    else "absolute",
                    "floor": num(floor_px),
                    "min_unit_price": num(paid),
                    "lines": 1,
                }
            )
        both = main_orders & {
            ln.order_id for ln in a_lines if ln.product_id == addon and counts_in_sales(ln)
        }
        discount_each = ref.deal_price - price_after
        limit = int(spec_in.get("limit") or 1)
        units_in: dict[str, int] = defaultdict(int)
        for ln in a_lines:
            if ln.product_id == addon and ln.order_id in both:
                units_in[ln.order_id] += ln.qty
        units_existing = sum(min(units, limit) for units in units_in.values())
        units_per_attach = (
            Decimal(units_existing) / Decimal(len(both)) if both else Decimal(min(1, limit))
        )
        cost_existing = discount_each * units_existing
        attach_gmv_per_day += Decimal(n_main) / window * price_after * units_per_attach
        discount_per_day_if_all += Decimal(n_main) / window * discount_each * units_per_attach
        off_sum += off
        c = pb.contribution
        extra_needed = None if not c or c <= 0 else math.ceil(cost_existing / c)
        rows.append(
            {
                "item_id": addon,
                "sku": sku,
                "price_before": num(ref.deal_price),
                "price_after": num(paid),
                "discount_pct": num(round(off, 2)),
                "limit_per_order": spec_in.get("limit"),
                "profit_per_unit": num(c),
                "margin_pct": pct(pct_points(rr.margin_contribution(pb.organic_contribution, paid)))
                if c is not None
                else None,
                "floor": num(floor_px),
                "below_floor": bool(below),
                "orders_with_both_today": len(both),
                "attach_rate_now": ratio(safe_div(Decimal(len(both)), Decimal(n_main)), 4)
                if n_main
                else None,
                "discount_cost_on_existing": num(cost_existing),
                "break_even_extra_attaches": extra_needed,
                "attach_rate_break_even": ratio(
                    safe_div(Decimal(len(both) + extra_needed), Decimal(n_main)), 4
                )
                if extra_needed is not None and n_main
                else None,
                "aov_lift_at_break_even": num(
                    safe_div(Decimal(extra_needed) * paid, Decimal(n_main))
                )
                if extra_needed is not None and n_main
                else None,
            }
        )
        cost_total += cost_existing
        if c is not None:
            contrib_total += c
        paid_total += paid
    from juli_backend.services.shopee_recommendations.prediction import size_scale

    base_gmv = _scope_gmv_per_day(env, [main])
    aov = safe_div(base_gmv * window, Decimal(n_main)) if n_main else None
    profit = ProfitModel(
        effect_days=config.DAYS_PER_MONTH,
        base_gmv_per_day=attach_gmv_per_day,
        base_orders_per_day=Decimal(n_main) / window,
        aov=aov,
        # the add-on's own margin at the add-on price: the extra GMV is add-on revenue
        profit_per_gmv=rr.margin_contribution(contrib_total, paid_total)
        if paid_total > 0
        else None,
        extra_cost_per_day=cost_total / window,
        dchi_per_day=cost_total / window,
        lift_scale=size_scale(float(off_sum / len(specs)), config.ADDON_REF_PCT),
    )
    first = rows[0]
    certain = {
        "kind": "combo",
        "addon": {
            "item_id": first["item_id"],
            "price_before": first["price_before"],
            "price_after": first["price_after"],
            "discount_pct": first["discount_pct"],
            "profit_per_unit": first["profit_per_unit"],
            "margin_pct": first["margin_pct"],
            "floor": first["floor"],
            "below_floor": first["below_floor"],
            "orders_with_both_today": first["orders_with_both_today"],
            "discount_cost_on_existing": first["discount_cost_on_existing"],
        },
        "addons": rows,
        "main_orders": n_main,
        "aov_now": num(aov),
        "discount_cost_on_existing": num(cost_total),
        # P100-C: the add-on GMV of one main order taking every add-on (at the add-on price)
        "attach_value_per_order": num(safe_div(attach_gmv_per_day * window, Decimal(n_main)))
        if n_main
        else None,
        # discount per đồng of add-on GMV: the cost of the predicted attaches
        "discount_per_attach_gmv": ratio(safe_div(discount_per_day_if_all, attach_gmv_per_day), 6),
        "break_even_extra_orders": max(
            (
                r["break_even_extra_attaches"]
                for r in rows
                if r["break_even_extra_attaches"] is not None
            ),
            default=None,
        ),
    }
    return Evaluation(
        certain=certain,
        five=None,
        breaches=breaches,
        profit=profit,
        before={"addon_price": first["price_before"]},
        after={
            "addon_item_id": first["item_id"],
            "addon_price": first["price_after"],
            "discount_pct": first["discount_pct"],
            "addons": [
                {
                    "item_id": r["item_id"],
                    "price": r["price_after"],
                    "limit_per_order": r["limit_per_order"],
                }
                for r in rows
            ],
        },
        target={"item_id": main, "addon_item_id": first["item_id"]},
        spend_check=_spend_check(env, profit.dchi_per_day),
    )


def eval_gift(
    env: RecoEnv, cand: Candidate, inputs: Mapping[str, Any], predicted: PredictedRange | None
) -> Evaluation:
    """Quà tặng kèm. The gift is a listing (cost = its giá vốn + đóng gói) or "quà không bán" with a
    typed unit cost (``gift = {unit_cost, label, qty}``); the trigger is "buy product X" or "order
    of at least N đ" (``trigger``; the P91 ``min_spend`` input still works). A gift that is not a
    listing never touches the stock figure."""
    main = cand.item
    gift_in = dict(inputs.get("gift") or {})
    gift = cand.extra.get("gift_item") or gift_in.get("item_id")
    typed = gift_in.get("unit_cost")
    trigger = dict(inputs.get("trigger") or {})
    if not trigger:
        trigger = {"type": "min_spend", "amount": inputs.get("min_spend", 0)}
    if trigger.get("type") == "buy_item" and trigger.get("item_id"):
        main = str(trigger["item_id"])
    lines = env.lines_for([main] if main else None)
    if not lines:
        return _refuse("no_order_lines")
    if gift is None and typed is None:
        return _refuse("gift_cost_unknown")
    qty = int(gift_in.get("qty", inputs.get("gift_qty", 1)))
    if not 1 <= qty <= MAX_GIFT_QTY:
        return _refuse("gift_qty_invalid")
    packaging_known = True
    if typed is not None:
        unit_cost = D(typed)
        packaging = D(gift_in.get("packaging") or 0)
        gift_cost = unit_cost + packaging
        label = str(gift_in.get("label") or "Quà không bán")
    else:
        gift_sku = env.skus_of(str(gift))[0] if env.skus_of(str(gift)) else None
        cost = env.proposed_item_cost(gift_sku) if gift_sku else None  # Q213 A: the key cost
        typed_packaging = _opt(gift_in.get("packaging"))  # P96: the packaging typed for this gift
        if cost is not None and cost.cogs is not None:
            gift_cost = cost.cogs + (
                typed_packaging if typed_packaging is not None else (cost.packaging or ZERO)
            )
            packaging_known = typed_packaging is not None or cost.packaging is not None
        else:  # the seller's own giá vốn, when the gift has not sold lately
            from juli_backend.services.shopee_recommendations.unit_cost import (
                gift_cost_of,
            )
            from juli_backend.services.shopee_recommendations.unit_cost import (
                unit_cost as rules_unit_cost,
            )

            known = gift_cost_of(rules_unit_cost(env.rules, str(gift)))
            if known is None:
                return _refuse("gift_cost_unknown")
            gift_cost = known
        label = env.name(str(gift))
    gift_cost *= qty
    by_order: dict[str, Decimal] = defaultdict(lambda: ZERO)
    after_offers: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for ln in lines:
        if not counts_in_sales(ln):
            continue  # a returned order is no sale and gets no gift (owner D2)
        by_order[ln.order_id] += ln.order_value
        # P100 (B.11): the minimum spend is met on the basket after the programme price
        # (``deal_price``) and the combo discount; Shopee's own rule for a gift is not
        # confirmed in Seller Centre yet (brief J verified the combo, not the gift)
        after_offers[ln.order_id] += ln.order_value - ln.combo_off
    if trigger.get("type") == "buy_item":
        item_orders = {ln.order_id for ln in lines if ln.product_id == main and counts_in_sales(ln)}
        qualifying = [o for o in by_order if o in item_orders]
    else:
        min_spend = D(trigger.get("amount", 0))
        qualifying = [o for o, v in after_offers.items() if v >= min_spend]
    total_cost = gift_cost * len(qualifying)
    pairs = profit_lines(lines, env.costs, schedule=env.schedule(main or ""))
    contrib = [
        pb.contribution
        for _, pb in pairs
        if pb.excluded_reason is None and pb.contribution is not None
    ]
    # registry net_revenue_known: what the buyers paid on the lines whose contribution is known
    paid_per_order = (
        sum(
            (
                pb.buyer_paid
                for _, pb in pairs
                if pb.excluded_reason is None and pb.contribution is not None
            ),
            ZERO,
        )
        / Decimal(len(by_order))
        if by_order
        else None
    )
    n_orders = len(by_order)
    cpo = sum(contrib, ZERO) / Decimal(n_orders) if contrib and n_orders else None
    window = Decimal(env.window_days)
    be = None if not cpo or cpo <= 0 else math.ceil(total_cost / cpo)
    gmv_per_order = safe_div(sum(by_order.values(), ZERO), Decimal(n_orders))
    # P96: the prior is for a gift worth GIFT_REF_SHARE of the basket on every order -- the lift
    # scales with gift cost / AOV (0-2x) and with the share of orders that qualify (none = none)
    from juli_backend.services.shopee_recommendations.prediction import size_scale

    size = (
        size_scale(float(gift_cost / gmv_per_order), config.GIFT_REF_SHARE)
        if gmv_per_order
        else ONE
    )
    share = Decimal(len(qualifying)) / Decimal(n_orders) if n_orders else ZERO
    profit = ProfitModel(
        effect_days=config.DAYS_PER_MONTH,
        base_gmv_per_day=_scope_gmv_per_day(env, [main] if main else None),
        base_orders_per_day=_scope_orders_per_day(env, [main] if main else None),
        aov=gmv_per_order,
        profit_per_gmv=rr.margin_contribution(cpo, gmv_per_order)
        if cpo is not None and gmv_per_order
        else None,
        extra_cost_per_day=total_cost / window,
        dchi_per_day=total_cost / window,
        lift_scale=size * share,
    )
    stock = env.stock(str(gift)) if typed is None and gift is not None else None
    units_used = len(qualifying) * qty
    certain = {
        "kind": "combo",
        "gift": {
            "item_id": gift if typed is None else None,
            "label": label,
            "typed_cost": typed is not None,
            "qty": qty,
            "cost_per_gift": num(gift_cost),
            "qualifying_orders": len(qualifying),
            "total_orders": n_orders,
            "gift_cost_window": num(total_cost),
            "gift_cost_per_order": num(gift_cost),
            "trigger": trigger,
            "stock": stock,
            "units_used_in_window": units_used,
            "stock_covers_window": None if stock is None else stock >= units_used,
            "stock_note": "Quà không bán: không tính vào tồn kho của Juli."
            if typed is not None
            else None,
            "profit_per_order_now": num(cpo),
            "margin_before_pct": pct(pct_points(rr.margin_contribution(cpo, paid_per_order)))
            if cpo is not None and paid_per_order
            else None,
            "margin_after_pct": pct(
                pct_points(
                    rr.margin_contribution(cpo - total_cost / Decimal(n_orders), paid_per_order)
                )
            )
            if cpo is not None and paid_per_order and n_orders
            else None,
            "break_even_extra_orders": be,
        },
    }
    notes = []
    if typed is None and not packaging_known:
        notes.append("Chưa có chi phí đóng gói của quà tặng: tính 0 đ.")
    return Evaluation(
        certain=certain,
        five=None,
        breaches=[],
        profit=profit,
        before={},
        after={
            "gift_item_id": gift if typed is None else None,
            "gift_label": label,
            "gift_qty": qty,
            "min_spend": num(D(trigger.get("amount", 0)))
            if trigger.get("type") != "buy_item"
            else None,
            "trigger": trigger,
        },
        target={"item_id": main, "gift_item_id": gift if typed is None else None},
        spend_check=_spend_check(env, profit.dchi_per_day),
        notes=notes,
    )


def eval_combo_multi(
    env: RecoEnv, cand: Candidate, inputs: Mapping[str, Any], predicted: PredictedRange | None
) -> Evaluation:
    """p91 D-3: a combo of 2-3 different products; the calculator lives in ``combo``."""
    from juli_backend.services.shopee_recommendations.combo import eval_combo

    return eval_combo(env, cand, inputs, predicted)


# -------------------------------------------------------------------------- affiliate


def current_commission_pct(env: RecoEnv, item: str) -> Decimal | None:
    est = env.view.data.affiliate.product_commission.get(item)
    gmv = ZERO
    if env.view.flows is not None:
        table = env.view.flows.products.get(item)
        if table is not None:
            gmv = sum((r.gmv for r in table.rows if r.key == "lien_ket"), ZERO)
    if est is None or gmv <= 0:
        return None
    return est / gmv * 100


def eval_affiliate(
    env: RecoEnv, cand: Candidate, inputs: Mapping[str, Any], predicted: PredictedRange | None
) -> Evaluation:
    item = cand.item
    if item is None:
        return _refuse("no_item")
    lines = env.lines_for([item])
    if not lines:
        return _affiliate_without_orders(env, cand, inputs)
    new_rate = D(inputs["commission_pct"]) / 100
    cur = current_commission_pct(env, item)
    if cand.extra.get("current_commission_pct") is not None:  # E50: the page's own rate wins
        cur = D(cand.extra["current_commission_pct"])
    schedule = env.schedule(item)
    window = Decimal(env.window_days)
    aff_lines = [ln for ln in lines if ln.product_id == item and ln.affiliate]
    reprice = [replace(ln, commission=None, affiliate=True) if ln.affiliate else ln for ln in lines]
    before_pairs = profit_lines(lines, env.costs, schedule=schedule)
    after_pairs = profit_lines(reprice, env.costs, schedule=schedule, affiliate_rate=new_rate)
    comm_before = sum(
        (pb.commission or ZERO for ln, pb in before_pairs if ln.product_id == item), ZERO
    )
    comm_after = sum(
        (pb.commission or ZERO for ln, pb in after_pairs if ln.product_id == item), ZERO
    )
    sp = _scope_ad_spend(env, [item])
    before_snap = scope_snapshot(env, [item], before_pairs, sp)
    after_snap = scope_snapshot(env, [item], after_pairs, sp)
    _, five_dict = _five(env, before_snap, after_snap, needs_volume=True)
    floors_raw = env.floors(item)
    breaches: list[dict[str, Any]] = []
    unit_rows = []
    for sku, fl in floors_raw.items():
        mine = [
            (ln, pb)
            for ln, pb in after_pairs
            if ln.sku == sku and pb.excluded_reason is None and counts_in_sales(ln)
        ]
        units = sum(ln.qty for ln, _ in mine)
        if not units:
            continue
        unit_paid = sum((pb.revenue for _, pb in mine), ZERO) / units
        # operating floor with the new commission rate (contract 6)
        floor_px = _floor_with_commission(env, item, sku, new_rate)
        if floor_px is not None and unit_paid < floor_px:
            breaches.append(
                {
                    "sku": sku,
                    "kind": "operating",
                    "floor": num(floor_px),
                    "min_unit_price": num(unit_paid),
                    "lines": len(mine),
                }
            )
        unit_rows.append(
            {"sku": sku, "unit_net_revenue": num(unit_paid), "floor_with_commission": num(floor_px)}
        )
    aff_orders = len({ln.order_id for ln in aff_lines if counts_in_sales(ln)})
    lien_ket_gmv = _flow_gmv(env, item, "lien_ket")
    gmv_item = _item_gmv(lines, item)
    n_orders = _scope_orders(env, [item])
    aov = safe_div(gmv_item, Decimal(n_orders)) if n_orders else None
    contrib_after = sum(
        (
            pb.contribution or ZERO
            for ln, pb in after_pairs
            if ln.product_id == item and pb.excluded_reason is None
        ),
        ZERO,
    )
    paid_after = sum(
        (
            pb.revenue
            for ln, pb in after_pairs
            if ln.product_id == item and pb.excluded_reason is None
        ),
        ZERO,
    )
    aff_paid = sum(
        (
            pb.revenue
            for ln, pb in after_pairs
            if ln.product_id == item and ln.affiliate and pb.excluded_reason is None
        ),
        ZERO,
    )
    aff_contrib = sum(
        (
            pb.contribution or ZERO
            for ln, pb in after_pairs
            if ln.product_id == item and ln.affiliate and pb.excluded_reason is None
        ),
        ZERO,
    )
    ppg = (
        rr.margin_contribution(aff_contrib, aff_paid)
        if aff_paid > 0
        else rr.margin_contribution(contrib_after, paid_after)
        if paid_after > 0
        else None
    )
    from juli_backend.services.shopee_recommendations.prediction import size_scale

    # P96: the prior is for a commission COMMISSION_REF_POINTS above today's (unknown today =
    # from 0); samples sent to KOLs are a one-off cost over the month
    change = new_rate * 100 - (cur if cur is not None else ZERO)
    sample = D(inputs.get("sample_cost") or 0)
    days = Decimal(config.DAYS_PER_MONTH)
    profit = ProfitModel(
        effect_days=config.DAYS_PER_MONTH,
        base_gmv_per_day=lien_ket_gmv / window,
        base_orders_per_day=Decimal(aff_orders) / window,
        aov=aov,
        profit_per_gmv=ppg,
        extra_cost_per_day=(comm_after - comm_before) / window + sample / days,
        dchi_per_day=(comm_after - comm_before) / window + sample / days,
        base_label="gmv_lien_ket",
        lift_scale=size_scale(float(change), config.COMMISSION_REF_POINTS),
    )
    certain = {
        "kind": "affiliate",
        "commission_pct_before": None if cur is None else num(round(cur, 2)),
        "commission_pct_after": num(new_rate * 100),
        "commission_cost_before": num(comm_before),
        "commission_cost_after": num(comm_after),
        "commission_per_affiliate_order_after": num(safe_div(comm_after, Decimal(aff_orders)))
        if aff_orders
        else None,
        "affiliate_orders": aff_orders,
        "skus": unit_rows,
        "margin_after_pct": pct(pct_points(rr.margin_contribution(contrib_after, paid_after))),
    }
    return Evaluation(
        certain=certain,
        five=five_dict,
        breaches=breaches,
        profit=profit,
        before={"commission_pct": None if cur is None else num(round(cur, 2))},
        after={"commission_pct": num(new_rate * 100)},
        target={"item_id": item},
        spend_check=_spend_check(env, profit.dchi_per_day),
        floor_unknown_skus=_unknown_floors(env, [item]),
        notes=[] if cur is not None else ["Chưa biết hoa hồng hiện tại của sản phẩm này."],
    )


def _affiliate_without_orders(
    env: RecoEnv, cand: Candidate, inputs: Mapping[str, Any]
) -> Evaluation:
    """S5 (Q8): a commission change on a product with no orders in the window, on the prior of
    ``no_order_prior`` (5 % of the shop's median orders, over a base of 0).
    Nothing is measured on the product yet, so
    there is no floor check and no five numbers; the figures are the prior's."""
    from juli_backend.services.shopee_recommendations.no_order_prior import order_prior
    from juli_backend.services.shopee_recommendations.prediction import size_scale

    item = cand.item
    assert item is not None
    prior = order_prior(env, item)
    if prior is None:
        return _refuse("no_order_lines")
    new_rate = D(inputs["commission_pct"]) / 100
    cur = current_commission_pct(env, item)
    if cand.extra.get("current_commission_pct") is not None:
        cur = D(cand.extra["current_commission_pct"])
    window = Decimal(env.window_days)
    gmv = prior.orders * prior.aov  # the GAIN in GMV over the window (the base is 0 orders)
    comm_before = ZERO  # no order today, so no commission today
    comm_after = gmv * new_rate
    gain_profit = gmv * prior.profit_per_gmv if prior.profit_per_gmv is not None else ZERO
    sample = D(inputs.get("sample_cost") or 0)
    days = Decimal(config.DAYS_PER_MONTH)
    change = new_rate * 100 - (cur if cur is not None else ZERO)
    profit = ProfitModel(
        effect_days=config.DAYS_PER_MONTH,
        base_gmv_per_day=ZERO,
        base_orders_per_day=ZERO,
        certain_dgmv_per_day=gmv / window,
        aov=prior.aov,
        profit_per_gmv=prior.profit_per_gmv,
        extra_cost_per_day=(comm_after - gain_profit) / window + sample / days,
        dchi_per_day=(comm_after - comm_before) / window + sample / days,
        base_label="gmv_lien_ket",
        lift_scale=size_scale(float(change), config.COMMISSION_REF_POINTS),
    )
    certain: dict[str, Any] = {
        "kind": "affiliate",
        "commission_pct_before": None if cur is None else num(round(cur, 2)),
        "commission_pct_after": num(new_rate * 100),
        "commission_cost_before": num(comm_before),
        "commission_cost_after": num(comm_after),
        "commission_per_affiliate_order_after": num(prior.aov * new_rate),
        "affiliate_orders": 0,
        "skus": [],
        "margin_after_pct": None,
        "order_prior": prior.json(),
    }
    return Evaluation(
        certain=certain,
        five=None,
        breaches=[],
        profit=profit,
        before={"commission_pct": None if cur is None else num(round(cur, 2))},
        after={"commission_pct": num(new_rate * 100)},
        target={"item_id": item},
        spend_check=_spend_check(env, profit.dchi_per_day),
        floor_unknown_skus=_unknown_floors(env, [item]),
        notes=[],
    )


def _floor_with_commission(env: RecoEnv, item: str, sku: str, rate: Decimal) -> Decimal | None:
    """Operating floor of the SKU with ``rate`` as its affiliate commission rate."""
    from juli_backend.services.shopee_profit.floor import FloorInputs, compute_floor

    view = env.view
    formula = view.fees.schedule(item).formula_on(env.as_of)
    pairs = [
        (ln, pb)
        for ln, pb in view.pairs
        if ln.product_id == item and ln.sku == sku and pb.excluded_reason is None
    ]
    cost = env.sku_cost(sku, [ln for ln, _ in pairs])  # the per-line cost, as env.floors reads it
    if formula is None or cost is None:
        return None
    items = [pb for _, pb in pairs]
    paid = sum((pb.revenue for pb in items), ZERO)
    product = env.product(item)
    paid_total = product.buyer_paid if product else ZERO
    spend = view.ads.product_spend.get(item, ZERO)
    ad_rate = safe_div(spend * paid / paid_total, paid) if paid > 0 and paid_total > 0 else ZERO
    margin = env.margin_target_rate
    res = compute_floor(
        FloorInputs(
            list_price=view.costs.list_price.get(sku),
            cogs=cost.cogs,
            packaging=cost.packaging,
            fixed_fee_per_order=formula.fixed_per_order,
            platform_fee_rate=formula.pct_rate_on_buyer_paid,
            ads_rate=ad_rate or ZERO,
            affiliate_rate=rate,
            target_margin_rate=margin,
        )
    )
    return res.operating_floor if res.operating_floor is not None else res.absolute_floor


def _flow_gmv(env: RecoEnv, item: str, flow_key: str) -> Decimal:
    if env.view.flows is None:
        return ZERO
    table = env.view.flows.products.get(item)
    if table is None:
        return ZERO
    return sum((r.gmv for r in table.rows if r.key == flow_key), ZERO)


# ---------------------------------------------------------------------------- listing


#: p91 D-13 listing kinds whose inputs ``listing.check_planned`` validates.
D13_KINDS = ("description_first_line", "variation_restructure", "listing_hide", "listing_relist")


def listing_base(env: RecoEnv, item: str, kind: str) -> tuple[Decimal, str]:
    """GMV per day the lever can move, and which GMV it is: a title / keyword moves search
    views (the Thẻ sản phẩm "search" child when the daily per-source rows exist), a cover or
    price display moves the click rate on the product card (Thẻ sản phẩm outside Trang shop).
    No flow data for the product = 0: nothing is predicted from a base that is not known."""
    window = Decimal(env.window_days)
    if kind in ("title", "keyword"):
        kids = env.view.data.product_flows.children.get(item)
        search = None if not kids else kids.get("search")
        if search is not None and search.views:
            return search.gmv / window, "gmv_tim_kiem"
    return _flow_gmv(env, item, "the_san_pham_khac") / window, "gmv_the_san_pham"


def _listing_before_after(
    kind: str, cand: Candidate, inputs: Mapping[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    x = cand.extra
    if kind == "title":
        old, new = x["current_title"], str(inputs["title"])
        return {"title": old, "chars": len(old)}, {"title": new, "chars": len(new)}
    if kind == "keyword":
        promote, demote = inputs["promote"], inputs.get("demote")
        before = list(x["core_before"])
        after = [k for k in before if k != demote] + ([promote] if promote not in before else [])
        return {"core": before}, {"core": after, "promote": promote, "demote": demote}
    if kind == "description_first_line":
        return {"first_line": x.get("current_first_line")}, {"first_line": inputs["first_line"]}
    if kind == "variation_restructure":
        return (
            {"variations": list(x.get("current_variations") or [])},
            {
                "variations": list(inputs["variations"]),
                "hide_items": [str(i) for i in inputs.get("hide_items") or []],
            },
        )
    if kind == "listing_hide":
        return {"status": "listed"}, {"status": "unlisted"}
    if kind == "listing_relist":
        relisted: dict[str, Any] = {"status": "listed"}
        if inputs.get("stock") is not None:
            relisted["stock"] = int(inputs["stock"])
        return {"status": "unlisted", "stock": x.get("current_stock")}, relisted
    cover_after: dict[str, Any] = {"text": x.get("after_text"), "line": x.get("line")}
    if x.get("banner"):
        cover_after["banner"] = x["banner"]  # P100 S2-E: the banner editor's design
    return {"cover_url": x.get("cover_url"), "text": x.get("before_text")}, cover_after


def eval_listing(
    env: RecoEnv, cand: Candidate, inputs: Mapping[str, Any], predicted: PredictedRange | None
) -> Evaluation:
    """Title / keyword / cover / price display: a traffic lever, so no certain layer (the card
    says so); the predicted range comes from the lift model on views (title, keyword) or CTR
    (cover, price display), over the GMV the lever can reach."""
    from juli_backend.services.shopee_recommendations import listing as lst

    item = cand.item
    if item is None or item not in env.listings:
        return _refuse("no_listing")
    kind = cand.kind
    certain: dict[str, Any] = {
        "kind": "listing",
        "traffic_lever": True,
        "note": "Đổi hiển thị chỉ tác động lượt xem / tỉ lệ bấm nên không có phần chắc chắn về "
        "doanh thu hay lợi nhuận; chỉ có phần dự kiến.",
    }
    notes: list[str] = []
    if kind == "title":
        new_title = str(inputs.get("title") or "").strip()
        if not new_title or len(new_title) > config.MAX_TITLE_CHARS:
            return _refuse("title_length")
        if not lst.is_clean(new_title, env.banned_terms):
            return _refuse("banned_term")
        core = cand.extra.get("core", [])
        certain["audit_before"] = lst.audit_title(cand.extra["current_title"], core).json()
        certain["audit_after"] = lst.audit_title(new_title, core).json()
        certain["banned_terms_in_title"] = 0
        notes += cand.extra.get("notes", [])
        inputs = {**inputs, "title": new_title}
    elif kind == "keyword":
        if inputs.get("promote") is None:
            return _refuse("no_keyword")
        certain["core_slots"] = {
            "used": len(cand.extra["core_before"]),
            "max": config.MAX_CORE_KEYWORDS,
        }
    elif kind in D13_KINDS:
        reason = lst.check_planned(kind, inputs, env.banned_terms)
        if reason:
            return _refuse(reason)
        if spec(kind).target_metric == "none" and kind != "listing_hide":
            notes.append("Thay đổi này chưa có căn cứ để dự kiến lượt xem hay đơn.")
    before, after = _listing_before_after(kind, cand, inputs)
    gmv_day, base_label = listing_base(env, item, kind)
    pp = env.product(item)
    ppg = rr.margin_contribution(pp.contribution, pp.buyer_paid_covered) if pp else None
    n_orders = _scope_orders(env, [item])
    gmv_item = sum((ln.order_value for ln, _ in env.sales_pairs if ln.product_id == item), ZERO)
    window = Decimal(env.window_days)
    lost_gmv = lost_profit = ZERO
    if kind == "listing_hide":
        # P96 (owner decision): hiding a listing that sells loses its GMV and its profit -- a
        # certain figure from its own orders, not a prediction
        lost_gmv = gmv_item / window
        lost = hide_lost_profit(pp, window)
        if lost is None:
            # batch 7 C2: a product whose contribution is unknown (a TikTok shop with no fee
            # rate yet) has no lost profit to state; 0 would claim hiding it costs nothing
            return _refuse("profit_unknown")
        lost_profit = lost
    profit = ProfitModel(
        effect_days=config.DAYS_PER_MONTH,
        base_gmv_per_day=gmv_day,
        base_orders_per_day=Decimal(n_orders) / window,
        aov=safe_div(gmv_item, Decimal(n_orders)) if n_orders else None,
        profit_per_gmv=ppg,
        base_label=base_label,
        certain_dgmv_per_day=-lost_gmv,
        extra_cost_per_day=lost_profit,
    )
    if gmv_day <= 0 and kind != "listing_hide":
        notes.append("Chưa có lưu lượng theo nguồn của sản phẩm này: chưa dự kiến được.")
    return Evaluation(
        certain=certain,
        five=None,
        breaches=[],
        profit=profit,
        before=before,
        after=after,
        target={"item_id": item},
        spend_check=_spend_check(env, ZERO),
        notes=notes,
    )


# ------------------------------------------------------------------------------ entry


def eval_kol(
    env: RecoEnv, cand: Candidate, inputs: Mapping[str, Any], predicted: PredictedRange | None
) -> Evaluation:
    """P91 D-9: "Gửi mẫu cho KOL" / "Mời KOL"; the model is ``kol_cards``."""
    from juli_backend.services.shopee_recommendations.kol_cards import evaluation_of

    del predicted
    return evaluation_of(env, cand, dict(inputs))


def eval_listing_combo(
    env: RecoEnv, cand: Candidate, inputs: Mapping[str, Any], predicted: PredictedRange | None
) -> Evaluation:
    """P97 D85.16: a new listing that sells existing products together; see ``listing_combo``."""
    from juli_backend.services.shopee_recommendations.listing_combo import (
        eval_listing_combo as evaluate_listing_combo,
    )

    return evaluate_listing_combo(env, cand, inputs, predicted)


_EVALUATORS = {
    "kol": eval_kol,
    "voucher": eval_voucher,
    "price": eval_price,
    "ads": eval_ads,
    "bundle": eval_bundle,
    "add_on": eval_add_on,
    "gift": eval_gift,
    "combo_multi": eval_combo_multi,
    "listing_combo": eval_listing_combo,
    "affiliate": eval_affiliate,
    "listing": eval_listing,
}


def evaluator_key(kind: str) -> str:
    s = spec(kind)
    if s.family == "voucher":
        return "voucher"
    if s.family in ("promotion", "sale"):
        return "price"
    if s.family == "ads":
        return "ads"
    if s.family == "affiliate":
        return "kol" if kind in ("affiliate_sample", "affiliate_invite") else "affiliate"
    if s.family == "listing":
        return "listing"
    return {
        "add_on": "add_on",
        "gift": "gift",
        "combo_multi": "combo_multi",
        "listing_combo": "listing_combo",
    }.get(kind, "bundle")


def evaluate(
    env: RecoEnv,
    cand: Candidate,
    *,
    inputs: Mapping[str, Any] | None = None,
    predicted: PredictedRange | None = None,
) -> Evaluation:
    """The certain layer of ``cand`` (optionally with other ``inputs`` -- the what-if)."""
    use = dict(cand.inputs if inputs is None else inputs)
    if spec(cand.kind).family == "mega_sale":
        raise ValueError("mega_sale is evaluated by mega.evaluate_mega")
    return _EVALUATORS[evaluator_key(cand.kind)](env, cand, use, predicted)
