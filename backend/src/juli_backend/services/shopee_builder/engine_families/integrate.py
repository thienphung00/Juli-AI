"""P98 W3-H: one builder version -> its stored funnel base -> its family's ``OptionInput`` ->
``engine.run`` -> ``OptionResult`` (ADR-122 d.1-d.5). The one calculation behind every builder
number: ``before_after`` and the outcome's ``delta`` are laid out from this result, never computed
again.

- **Base** = the stored funnel of the version's scope (the shop for a shop-wide option, else its
  products) over the request's window (the env's 30 days ending at the Tổng quan anchor; the env is
  loaded with ``funnel=True``, so this is ``funnel.load_funnel_base`` without a second read).
- **Seed** = a hash of the version's JSON: the same version gives the same numbers.
- **Several targets** (``multi.SUM``: one giảm giá % over several products): one result per
  expanded single-target version (``multi.expand``) and the version's result is their column-wise
  sum (P10 + P10, P50 + P50, P90 + P90 -- the existing aggregation of the target rows). A voucher
  over a product list (``multi.JOINT``) is one offer: one result on the union of the products.
- **Facts the context lacks** (``FamilyExtras``): the contribution rate and profit per order of the
  base, the Ads history (campaigns + the product's days with / without ads from the stored
  funnel), the KOL rates and sample costs, a combo row's pack evidence (E3).

Pure apart from reading the already-loaded env.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal, cast

from juli_backend.core.money import ZERO
from juli_backend.services.metrics.compute import ratio_value, required_ratio
from juli_backend.services.shopee_analytics import forecast_base, funnel, loaders
from juli_backend.services.shopee_analytics.compute import campaign_of
from juli_backend.services.shopee_analytics.product_ads import (
    ProductAdRule,
    ProductAdsInput,
    ReportRow,
)
from juli_backend.services.shopee_builder import multi
from juli_backend.services.shopee_builder import specs as sp
from juli_backend.services.shopee_builder.context import BuilderContext, SpecRefused
from juli_backend.services.shopee_builder.engine import engine
from juli_backend.services.shopee_builder.engine.contract import (
    RESIDUAL,
    AdsEvaluation,
    Band,
    Basis,
    BuildUpPart,
    Driver,
    FunnelBase,
    MarginBasis,
    OptionInput,
    OptionResult,
    Scenario,
)
from juli_backend.services.shopee_builder.engine.vn import signed_orders, vnd
from juli_backend.services.shopee_builder.engine_families import (
    FamilyExtras,
    FamilyRefused,
    common,
    option_for,
)
from juli_backend.services.shopee_builder.engine_families.facts import (
    AdsEditFacts,
    AdsFacts,
    AdsNewCampaign,
    AffiliatePlan,
    KolFacts,
    NewComboListing,
    OwnProduct,
    PackEvidence,
    ProductAdRow,
)
from juli_backend.services.shopee_builder.engine_families.measure import (
    AdCampaignHist,
    CampaignDay,
    KolRates,
)
from juli_backend.services.shopee_builder.reasons import stale_reason
from juli_backend.services.shopee_profit import registry_ratios as ratios
from juli_backend.services.shopee_profit import shop_profit
from juli_backend.services.shopee_profit.order_profit import counts_in_sales
from juli_backend.services.shopee_recommendations import current
from juli_backend.services.shopee_recommendations.env import RecoEnv
from juli_backend.services.shopee_recommendations.evaluate import campaign_profile
from juli_backend.services.shopee_recommendations.forecast import coverage

#: Ad type of a Dịch vụ Hiển thị Sản phẩm campaign, past or new (``measure.ad_rates``).
AD_TYPE = "product_search"
_BASIS_ORDER: tuple[Basis, ...] = (
    "measured",
    "product_history",
    "shop",
    "pooled",
    "prior",
    "not_estimable",
)


# -- base ----------------------------------------------------------------------------------------


def scope_items(spec: sp.VersionSpec) -> tuple[str, ...]:
    """The products whose funnel is the option's "before"; () = the shop (a shop-wide voucher, a
    gift on a minimum spend)."""
    if isinstance(spec, sp.VoucherSpec):
        return tuple(spec.item_ids) if spec.scope == "product" else ()
    if isinstance(spec, sp.AddOnSpec):
        return (spec.main_item_id,)
    if isinstance(spec, sp.GiftSpec):
        t = spec.trigger
        return (t.item_id,) if t.type == "buy_item" and t.item_id else ()
    return tuple(sp.items_of(spec))


def base_for(env: RecoEnv, item_ids: Sequence[str], shop_id: str = "") -> FunnelBase:
    """The F2 base on the env's stored rows: the adaptive window per metric (14 / 30 / 60 days,
    ``env.funnel_history`` when loaded), missing days not zero, a stale marker (read once).

    Decision #42: the card basis is Lợi nhuận đóng góp -- before ads AND affiliate -- so the
    base's profit is the scope's contribution rate x its GMV (``funnel.on_contribution``), never
    the stored day profit (after ads). A scope with no line in the window (a product that did not
    sell) takes the shop's rate."""
    rows = current.rows_of(env) or funnel.FunnelRows(env.view.window)
    items = tuple(dict.fromkeys(i for i in item_ids if i))
    rate = scope_rate(env, items)
    base = forecast_base.adaptive_base(
        rows,
        shop_id,
        item_ids=items,
        contribution_rate=rate,
        today=env.today,
        days=env.window_days,
    )
    base = funnel.on_contribution(base, rate)
    return replace(base, margin_basis=margin_basis(env.view.profit, items))


def scope_rate(env: RecoEnv, items: Sequence[str]) -> Decimal | None:
    """The scope's contribution rate (``funnel.contribution_rate``); the shop's when the scope
    has no line in the window at all (a line without a cost keeps it unknown)."""
    rate = funnel.contribution_rate(env.view, items)
    if rate is None and items and not any(ln.product_id in set(items) for ln, _ in env.view.pairs):
        return funnel.contribution_rate(env.view, ())
    return rate


def margin_basis(profit: shop_profit.ShopProfit, item_ids: Sequence[str]) -> MarginBasis | None:
    """T1 (A1.1) / #42: the scope's Biên đóng góp inputs -- the covered lines' Lợi nhuận đóng góp
    (before ads and affiliate) and covered ``buyer_paid`` (doanh thu thực) -- plus
    ``gmv_covered``, the GMV of the same sale lines (no cancelled, undelivered or refund order),
    so net / GMV compares like with like. None when the scope has no covered revenue."""
    items = tuple(dict.fromkeys(i for i in item_ids if i))
    num: Decimal | None
    if not items:
        net, num = profit.buyer_paid_covered, profit.organic_contribution
        gmv = profit.gmv_covered
    else:
        rows = [profit.products[i] for i in items if i in profit.products]
        net = sum((p.buyer_paid_covered for p in rows), ZERO)
        contribs = [p.organic_contribution for p in rows]
        num = sum((c for c in contribs if c is not None), ZERO) if rows else None
        if any(c is None for c in contribs):
            num = None
        gmv = sum((p.gmv_covered for p in rows), ZERO)
    if net <= 0 or gmv <= 0:
        return None
    return MarginBasis(profit=num, net_revenue=net, gmv=gmv)


def _base_total(base: FunnelBase, name: str) -> Decimal | None:
    """``base.total(name)`` for the totals the metrics side adds (``profit_orders``,
    ``profit_days``, ``days``); ``None`` while the base does not carry them yet."""
    total = cast(Callable[[str], Decimal | None], base.total)
    try:
        return total(name)
    except (AttributeError, KeyError, TypeError):
        return None


def profit_per_order(base: FunnelBase) -> Decimal | None:
    """Profit ÷ the orders of the days whose profit is known (P99: ``profit_orders``; the funnel
    sums profit over the days with costs, so a day without giá vốn no longer makes it unknown).
    A base built from the stored rows (it counts its days) with no order on a day with costs has
    no profit per order (``None``); only a base that carries no day counts at all divides by
    every order."""
    profit = base.total("profit")
    orders = _base_total(base, "profit_orders")
    if not orders and _days_total(base, "days"):
        # P99b: the base carries its days, so 0 orders on days with costs means the profit per
        # order is unknown -- never silently every order of the window
        return None
    if not orders:  # a base that does not carry the metrics side's totals at all
        orders = base.total("orders")
    if orders is None or profit is None or orders <= 0:
        return None
    return ratio_value("profit_per_order", profit=profit, orders=orders)


def _days_total(base: FunnelBase, name: str) -> int | None:
    """A day count of the scope (``profit_days`` / ``days``): every source covers the same days,
    so it is the largest source's count, not their sum."""
    counts: list[int] = []
    for s in base.sources:
        v = getattr(s, name, None)
        if v is not None:
            counts.append(int(v))
    if counts:
        return max(counts)
    v = getattr(base, name, None)
    if v is None:
        v = _base_total(base, name)
    return None if v is None else int(v)


def profit_coverage_note(base: FunnelBase) -> str | None:
    """ "Lợi nhuận mỗi đơn trên N ngày có dữ liệu chi phí" when some days of the window had no
    cost data (P99); ``None`` when every day had it or the base does not say."""
    known, days = _days_total(base, "profit_days"), _days_total(base, "days")
    if known is None or days is None or known >= days or base.total("profit") is None:
        return None
    window = getattr(base, "window_days", None)
    if isinstance(window, int) and window > 0:  # P100-A (A.7): on the window's coverage
        return (
            f"Lợi nhuận mỗi đơn tính trên {known} ngày có dữ liệu chi phí "
            f"(trong {days}/{window} ngày có dữ liệu)."
        )
    return f"Lợi nhuận mỗi đơn tính trên {known} ngày có dữ liệu chi phí (trong {days} ngày)."


def scope_today(env: RecoEnv, base: FunnelBase) -> dict[str, Any]:
    """ "Hôm nay" of an option's own scope (P99, like with like): the stored funnel ``base`` the
    option's result was computed on (đơn, GMV, lợi nhuận, lượt xem / nhấp of the window) and the
    scope's one margin (``shop_profit.scope_margin_pct``, Luồng sản phẩm's math). The builder's
    So sánh, the saved card and Kế hoạch read the same block for the same scope."""
    orders, gmv = base.total("orders"), base.total("gmv")
    views, clicks = funnel.known_total(base, "views"), funnel.known_total(base, "clicks")
    margin = shop_profit.scope_margin_pct(env.view.profit, base.item_ids)
    return {
        "scope": base.scope if base.scope == "shop" else "product",
        "items": list(base.item_ids),
        "as_of": env.as_of.isoformat(),
        "window": {
            "from": base.window_start.isoformat(),
            "to": base.window_end.isoformat(),
            "days": base.window_days,
        },
        "gmv_30d": None if gmv is None else float(gmv),
        "orders_30d": None if orders is None else float(orders),
        "aov": _float(ratios.aov(gmv, orders)) if orders else None,
        "margin_pct": None if margin is None else float(margin),
        "profit_30d": _float(base.total("profit")),
        "views_30d": _float(views),
        "clicks_30d": _float(clicks),
        "ctr": _float(ratios.ctr(clicks, views)) if views else None,
        "ctor": _float(ratios.ctor(orders, clicks)) if clicks else None,
        "coverage": coverage(base.days, base.window_days),
    }


def _float(x: Decimal | None) -> float | None:
    return None if x is None else float(x)


def seed_of(payload: Any) -> int:
    """A stable seed from a JSON-able payload (the version spec): same version, same numbers.
    The combo's optional minutes are left out while unset, so a spec that never carried them keeps
    the seed (and the numbers) it had before the fields existed."""
    if isinstance(payload, dict):
        payload = {
            k: v
            for k, v in payload.items()
            if not (k in ("start_minute", "end_minute") and v is None)
        }
    text = json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False)
    return int(hashlib.sha256(text.encode()).hexdigest()[:12], 16)


def _flat(b: Band | None) -> bool:
    return b is None or b.p10 == b.p50 == b.p90


def deterministic(option: OptionInput) -> bool:
    """Every band is a point: all scenarios are the same, one draw is enough."""
    for d in option.drivers:
        if d.basis == "not_estimable":
            continue
        if not _flat(d.lift):
            return False
        if d.added is not None and not (_flat(d.added.views) and _flat(d.added.extra_share)):
            return False
    return all(_flat(o.use_share) for o in option.offers)


def run(base: FunnelBase, option: OptionInput, seed: int) -> OptionResult:
    option = common.floor_prior_drivers(option)
    result = engine.run(base, option, seed=seed, n=1 if deterministic(option) else 4000)
    note = profit_coverage_note(base)
    if note is None or note in result.notes:
        return result
    return replace(result, notes=(*result.notes, note))


# -- one evaluation -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Evaluated:
    """The base, and the result or why the family refused (``refusal.code``)."""

    base: FunnelBase
    result: OptionResult | None
    refusal: FamilyRefused | None = None

    def result_json(self) -> dict[str, Any] | None:
        return None if self.result is None else self.result.json()

    def refusal_json(self) -> dict[str, str] | None:
        if self.refusal is None:
            return None
        return {"code": self.refusal.code, "message": self.refusal.text or self.refusal.code}


def base_aov(base: FunnelBase) -> Decimal | None:
    """The base's GMV ÷ orders (what an AOV lift multiplies); without an order in the 30 days the
    adaptive window's AOV (a rate, F1); None without any."""
    orders, gmv = base.total("orders"), base.total("gmv")
    aov = ratios.aov(gmv, orders) if orders else None
    return base.aov_rate if aov is None else aov


def extras_for(base: FunnelBase) -> FamilyExtras:
    return FamilyExtras(
        contribution_rate=base.contribution_rate,
        profit_per_order=profit_per_order(base),
        aov=base_aov(base),
    )


def evaluate(
    ctx: BuilderContext, spec: sp.VersionSpec, shop_id: str = ""
) -> tuple[Evaluated, list[tuple[str, Evaluated]]]:
    """One version: ``(its evaluation, one evaluation per target)``. The per-target list is
    empty for a single-target version. Raises nothing: a refusal is carried."""
    base = base_for(ctx.env, scope_items(spec), shop_id)
    mode = multi.mode(spec)
    targets: list[tuple[str, Evaluated]] = []
    if mode is not None:
        for target, single in multi.expand(spec, ctx):
            targets.append((target, _one(ctx, single, shop_id)))
    if mode == multi.SUM:
        done = [e.result for _, e in targets if e.result is not None]
        if not done:
            first = next((e.refusal for _, e in targets if e.refusal is not None), None)
            return Evaluated(base, None, first or FamilyRefused("multi_target")), targets
        label = spec.label or done[0].label
        return Evaluated(base, sum_results(done, label)), targets
    return _one(ctx, spec, shop_id, base), targets


def _one(
    ctx: BuilderContext, spec: sp.VersionSpec, shop_id: str, base: FunnelBase | None = None
) -> Evaluated:
    base = base or base_for(ctx.env, scope_items(spec), shop_id)
    if isinstance(spec, sp.AdsNewSpec):  # P99: the Ads tab's new campaign, saved as a version
        return ads_result(
            ctx.env, ads_campaign(spec), shop_id=shop_id, seed_payload=spec.model_dump(mode="json")
        )
    if isinstance(spec, sp.AdsSpec):  # P100 B.15: an edit of a running campaign
        return ads_edit_result(ctx, spec, shop_id)
    deal_soc = isinstance(spec, sp.AddOnSpec | sp.GiftSpec)
    few = False
    if deal_soc:
        base = deal_soc_base(ctx, spec, base)
        few = isinstance(spec, sp.AddOnSpec) and "aov" in base.low_data
        if few:  # P10 (#43 Q7): Mua Kèm on too few main orders runs on the kind's prior
            base = replace(base, low_data=tuple(m for m in base.low_data if m not in ("aov",)))
    try:
        option = option_for(spec, ctx, extras_for(base))
    except FamilyRefused as exc:
        return Evaluated(base, None, exc)
    except SpecRefused as exc:  # F4: a target without a price (no_price) is refused, not raised
        return Evaluated(base, None, FamilyRefused(exc.code))
    if few:
        option = replace(
            option, drivers=tuple(replace(d, basis=on_prior(d.basis)) for d in option.drivers)
        )
    elif deal_soc and "aov" in base.low_data:
        # fewer than MIN_ATTACH_ORDERS main orders: say exactly that, not the generic "ít dữ liệu"
        note = common.NOTE_ATTACH_FEW_ORDERS
        option = replace(
            option,
            note=f"{note} {option.note}" if option.note else note,
            blocking_note=note,
        )
    return Evaluated(base, run(base, option, seed_of(spec.model_dump(mode="json"))))


def on_prior(basis: Basis) -> Basis:
    """P10: a driver measured on too few orders falls back to the kind's prior (a not-estimable
    driver stays not estimable)."""
    return basis if basis == "not_estimable" else "prior"


def deal_soc_base(ctx: BuilderContext, spec: sp.VersionSpec, base: FunnelBase) -> FunnelBase:
    """Deal Sốc (add_on, gift): today's attach rate comes from the main product's own order lines,
    not from a funnel window, so the funnel's "ít dữ liệu" flag on AOV / CTOR does not block it.
    With fewer than ``MIN_ATTACH_ORDERS`` orders the flag stays and the result says why."""
    items = scope_items(spec)
    orders = {
        ln.order_id
        for ln in ctx.env.lines_for(list(items) or None)
        if counts_in_sales(ln)  # a returned order is no sale (owner D2)
    }
    if len(orders) < common.MIN_ATTACH_ORDERS:
        return replace(
            base, low_data=(*base.low_data, "aov") if "aov" not in base.low_data else base.low_data
        )
    return replace(base, low_data=tuple(m for m in base.low_data if m not in ("aov", "ctor")))


# -- several targets: the column-wise sum ---------------------------------------------------------


def _add(a: Decimal | None, b: Decimal | None) -> Decimal | None:
    return None if a is None or b is None else a + b


def _sum_scenarios(cols: Sequence[Scenario]) -> Scenario:
    def total(name: str) -> Decimal | None:
        out: Decimal | None = ZERO
        for c in cols:
            out = _add(out, getattr(c, name))
        return out

    by_source: dict[str, dict[str, Decimal | None]] = {}
    for c in cols:
        for key, row in c.by_source.items():
            acc = by_source.setdefault(
                key, {"views": ZERO, "clicks": ZERO, "orders": ZERO, "gmv": ZERO, "profit": ZERO}
            )
            for f in ("views", "clicks", "orders", "gmv", "profit"):
                acc[f] = _add(acc[f], row.get(f))
    for row in by_source.values():
        v, k, o, g = row["views"], row["clicks"], row["orders"] or ZERO, row["gmv"] or ZERO
        row["ctr"] = k / v if v and k is not None else None
        row["ctor"] = o / k if k else None
        row["aov"] = g / o if o > 0 else None
    return Scenario(
        total("views"),
        total("clicks"),
        total("orders") or ZERO,
        total("gmv") or ZERO,
        total("profit"),
        total("offer_cost") or ZERO,
        by_source,
        total("revenue_offer_cost") or ZERO,
    )


def _sum_build_up(results: Sequence[OptionResult]) -> tuple[BuildUpPart, ...]:
    amounts: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for r in results:
        for p in r.build_up:
            amounts[p.key] += p.amount
    d_orders = sum(
        (r.likely.orders - r.before.orders for r in results if r.likely is not None), ZERO
    )
    out: list[BuildUpPart] = []
    keys: tuple[Literal["extra_orders", "price", "aov", "offer", "fixed"], ...] = (
        "extra_orders",
        "price",
        "aov",
        "offer",
        "fixed",
    )
    for key in keys:
        if key not in amounts:
            continue
        amt = amounts[key]
        if key == "extra_orders" and d_orders:
            text = f"{signed_orders(d_orders)} × {vnd(amt / d_orders)}"
        elif key == "price":
            text = f"Lợi nhuận mỗi đơn {'cao' if amt > 0 else 'thấp'} hơn {vnd(abs(amt))}"
        elif key == "aov":
            text = f"AOV {'cao' if amt > 0 else 'thấp'} hơn {vnd(abs(amt))}"
        else:
            text = f"− chi phí {vnd(-amt)}"
        out.append(BuildUpPart(key, amt, text))
    while len(out) > 3:  # at most three parts: the last two become one cost line
        b, a = out.pop(), out.pop()
        out.append(
            BuildUpPart("offer", a.amount + b.amount, f"− chi phí {vnd(-(a.amount + b.amount))}")
        )
    return tuple(out)


def sum_results(results: Sequence[OptionResult], label: str) -> OptionResult:
    """Several single-target results as one: the columns added up (the funnel identity holds on
    sums), costs added, the weakest basis. One result is returned as it is."""
    if len(results) == 1:
        return results[0]
    first = results[0]
    estimable = all(r.estimable for r in results)
    drivers: list[Driver] = []
    for r in results:
        drivers += [d for d in r.drivers if d not in drivers]

    def col(name: str) -> Scenario | None:
        cols = [getattr(r, name) for r in results]
        return None if any(c is None for c in cols) else _sum_scenarios(cols)

    be = [r.break_even_orders for r in results]
    notes: list[str] = []
    # F6: a target without an estimate first, so ``notes[0]`` stays the blocking note
    for r in sorted(results, key=lambda r: r.estimable):
        notes += [n for n in r.notes if n not in notes]
    return OptionResult(
        kind=first.kind,
        label=label,
        days=max(r.days for r in results),
        horizon=first.horizon,
        drivers=tuple(drivers),
        estimable=estimable,
        basis=max((r.basis for r in results), key=_BASIS_ORDER.index),
        before=_sum_scenarios([r.before for r in results]),
        low=col("low") if estimable else None,
        likely=col("likely") if estimable else None,
        high=col("high") if estimable else None,
        build_up=_sum_build_up(results) if estimable else (),
        cost_total=sum((r.cost_total for r in results), ZERO),
        break_even_orders=None
        if any(b is None for b in be)
        else sum((b or ZERO for b in be), ZERO),
        break_even_aov=None,
        notes=tuple(notes),
        ads=_sum_ads([r.ads for r in results]),
        margin_basis=_sum_basis([r.margin_basis for r in results]),
        data_through=first.data_through,
        days_with_data=min(r.days_with_data for r in results),
        window_days=first.window_days,
        evidence=tuple(e for r in results for e in r.evidence),
    )


def _sum_basis(bases: Sequence[MarginBasis | None]) -> MarginBasis | None:
    """Several targets: the scope is their union, so profit, net revenue and GMV add up."""
    if not bases or any(b is None for b in bases):
        return None
    done = [b for b in bases if b is not None]
    profit: Decimal | None = ZERO
    for b in done:
        profit = None if profit is None or b.profit is None else profit + b.profit
    return MarginBasis(
        profit, sum((b.net_revenue for b in done), ZERO), sum((b.gmv for b in done), ZERO)
    )


def _sum_ads(evals: Sequence[AdsEvaluation | None]) -> AdsEvaluation | None:
    """Several campaigns under one budget / ROAS edit (P100 B.15): spend / orders / GMV added;
    break-even CPA and ROAS hoà vốn weighted by today's ad orders."""
    done = [a for a in evals if a is not None]
    if not done or len(done) != len(evals):
        return None
    if len(done) == 1:
        return done[0]

    def total(name: str) -> Decimal | None:
        vals = [getattr(a, name) for a in done]
        return None if any(v is None for v in vals) else sum(vals, ZERO)

    weight = sum((a.orders_now for a in done), ZERO)

    def weighted(vals: Sequence[Decimal | None]) -> Decimal | None:
        if weight <= 0 or any(v is None for v in vals):
            return None
        return sum(((v or ZERO) * a.orders_now for v, a in zip(vals, done, strict=True)), ZERO) / (
            weight
        )

    bases = {a.spend_basis for a in done}
    texts = list(dict.fromkeys(f"{a.campaign}: {a.spend_text}" for a in done))
    return AdsEvaluation(
        lever=done[0].lever,
        campaign=", ".join(a.campaign for a in done),
        days=max(a.days for a in done),
        spend_basis=done[0].spend_basis if len(bases) == 1 else "mixed",
        spend_text=" ".join(texts),
        spend_now=sum((a.spend_now for a in done), ZERO),
        spend_after=total("spend_after"),
        orders_now=weight,
        orders_after=total("orders_after"),
        gmv_now=sum((a.gmv_now for a in done), ZERO),
        gmv_after=total("gmv_after"),
        break_even_cpa=weighted([a.break_even_cpa for a in done]),
        cancel_rate=done[0].cancel_rate,
        break_even_roas=weighted([a.break_even_roas for a in done]),
        target_basis=_weakest_target([a.target_basis for a in done]),
        targets_used=tuple(sorted({t for a in done for t in a.targets_used})),
        spend_low=total("spend_low"),
        spend_high=total("spend_high"),
        gmv_all_now=total("gmv_all_now"),
        orders_all_now=total("orders_all_now"),
    )


_TARGET_ORDER = ("measured", "interpolated", "extrapolated")


def _weakest_target(bases: Sequence[str | None]) -> str | None:
    known = [b for b in bases if b in _TARGET_ORDER]
    return max(known, key=_TARGET_ORDER.index) if known else None


# -- the P98 builders' facts ----------------------------------------------------------------------


def _source_views(base: FunnelBase) -> tuple[Decimal | None, Decimal | None]:
    return funnel.known_total(base, "views"), funnel.known_total(base, "clicks")


def pack_evidence(
    base: FunnelBase,
    *,
    variation_orders: int,
    product_orders: int,
    price: Decimal,
    profit_per_order: Decimal | None,
) -> PackEvidence | None:
    """E3: a new pack size of one product takes its matching variation's measured rates -- the
    product's CTR / CTOR (the stored funnel), views = the product's views × the variation's share
    of the product's orders, AOV = the pack's price. ``None`` without traffic or orders."""
    views, clicks = _source_views(base)
    orders = base.total("orders")
    if not views or not clicks or not orders or product_orders <= 0 or variation_orders <= 0:
        return None
    share = Decimal(variation_orders) / Decimal(product_orders)
    return PackEvidence(
        views=views * share,
        window_days=base.window_days,
        ctr=required_ratio(
            "ctr", "pack_evidence returns None without views", clicks=clicks, views=views
        ),
        ctor=required_ratio(
            "ctor", "pack_evidence returns None without clicks", orders=orders, clicks=clicks
        ),
        aov=price,
        profit_per_order=profit_per_order,
    )


def combo_listing_result(
    env: RecoEnv,
    row: NewComboListing,
    *,
    pack_rows: Mapping[str, Sequence[Mapping[str, Any]]],
    shop_id: str = "",
) -> Evaluated:
    """A combo builder row -> the listing combo family (d.7, E3) -> the engine."""
    base = base_for(env, row.item_ids, shop_id)
    pack = None
    if len(row.item_ids) == 1 and not row.pack_sold_today:
        item = row.item_ids[0]
        rows = pack_rows.get(item, ())
        product_orders = env.orders_of(item)
        sku = row.members[0][1]
        v_orders = next((int(r.get("orders_30d") or 0) for r in rows if r.get("sku_key") == sku), 0)
        pack = pack_evidence(
            base,
            variation_orders=v_orders,
            product_orders=product_orders,
            price=row.price,
            profit_per_order=row.profit_per_order,
        )
    extras = replace(extras_for(base), pack=pack)
    ctx = BuilderContext(env=env)
    try:
        option = option_for(row, ctx, extras)
    except FamilyRefused as exc:
        return Evaluated(base, None, exc)
    return Evaluated(base, run(base, option, seed_of({"combo_row": row.key, "price": row.price})))


def pack_sold_today(rows: Iterable[Mapping[str, Any]], member_pack: int, quantity: int) -> bool:
    """E3: the product already has a variation holding ``quantity`` × the member's pack count."""
    want = member_pack * quantity
    return any(int(r.get("pack_count") or 1) == want for r in rows)


def ads_history(env: RecoEnv) -> tuple[AdCampaignHist, ...]:
    """The window's campaigns (spend, impressions, clicks, direct orders / GMV) with their live
    settings (daily budget, ROAS target) -- ``ads_campaign_daily`` / settings via the env."""
    days = env.window_days
    out: list[AdCampaignHist] = []
    for c in env.view.ads.campaigns:
        # C2: an unknown count is never 0: the campaign is not measured. Its direct
        # revenue may come from its products, as ``campaign_profile`` reads it for the card
        direct = c.direct_gmv
        if direct is None:
            prof = campaign_profile(env, c.key)
            if prof is not None and prof["direct_known"]:
                direct = prof["direct_per_day"] * days
        if (
            c.gmv is None
            or direct is None
            or c.orders is None
            or c.clicks is None
            or c.impressions is None
        ):
            continue
        setting = env.setting_for(c.key)
        direct_orders = shopee_direct_orders(env, c)
        if direct_orders is None:  # no Connector count: the all-credited orders at the GMV split
            direct_orders = c.orders * direct / c.gmv if c.gmv > 0 else ZERO
        out.append(
            AdCampaignHist(
                key=c.key,
                item_ids=frozenset(c.products),
                ad_type=AD_TYPE,
                spend=c.spend,
                impressions=c.impressions,
                clicks=c.clicks,
                direct_orders=direct_orders,
                direct_gmv=direct,
                days=days,
                daily_budget=None if setting is None else setting.daily_budget,
                roas_target=None if setting is None else setting.roas_target,
                gmv=c.gmv,
                orders_all=c.orders,
            )
        )
    return tuple(out)


def shopee_direct_orders(env: RecoEnv, c: Any) -> Decimal | None:
    """One number (owner #121, T1): the campaign's own orders = Shopee's ``direct_order`` of its
    Connector days in the window -- the rows ``measure.load_campaign_days`` reads (× the shop's
    cancel rate there, as the ads card's ``keep`` here), so the card, Chat and Đo lường show one
    figure. None when the campaign is not all Connector days or a day lacks the count."""
    pa = getattr(env.view.data, "product_ads", None)
    if pa is None or getattr(c, "source", None) != "daily":
        return None
    keys = {c.key, *getattr(c, "report_keys", ())}
    w = env.view.window
    rows = [r for (k, d), r in pa.day_rows.items() if k in keys and w.start <= d <= w.end]
    if not rows or any(r.direct_orders is None for r in rows):
        return None
    return sum((r.direct_orders for r in rows), ZERO)


def ads_campaign(spec: sp.AdsNewSpec) -> AdsNewCampaign:
    """A saved new-campaign version as the ads family's input (the same as ``ads_builder``'s
    setups: no end date = a 30-day horizon from the start)."""
    end = spec.end or spec.start + timedelta(days=engine.DEFAULT_DAYS - 1)
    return AdsNewCampaign(
        item_ids=tuple(spec.item_ids),
        daily_budget=Decimal(spec.daily_budget),
        start=spec.start,
        end=end,
        roas_target=None if spec.roas_target is None else Decimal(str(spec.roas_target)),
        ad_type=AD_TYPE,
        label=spec.name or spec.label,
    )


def ads_result(
    env: RecoEnv, setup: AdsNewCampaign, *, shop_id: str = "", seed_payload: Any = None
) -> Evaluated:
    base = base_for(env, setup.item_ids, shop_id)
    facts = AdsFacts(
        campaigns=ads_history(env),
        own=own_products(env, setup.item_ids),
        campaign_days=tuple(
            d for st in dict.fromkeys(env.campaigns.values()) for d in campaign_days(st)
        ),
        current_spend=current_ad_spend(env, setup.item_ids, setup.days),
    )
    ctx = BuilderContext(env=env)
    try:
        option = option_for(setup, ctx, FamilyExtras(ads=facts))
    except FamilyRefused as exc:  # F2: the current spend is unknown: no figure, no extra cost
        return Evaluated(base, None, _stale_first(base, exc))
    return Evaluated(base, run(base, option, seed_of(seed_payload or repr(setup))))


def _stale_first(base: FunnelBase, refusal: FamilyRefused) -> FamilyRefused:
    """Old data comes before every other reason (owner #288)."""
    if base.stale is None:
        return refusal
    old = stale_reason(base.stale)
    return FamilyRefused(old["reason_code"], old["reason_text"])


def own_products(env: RecoEnv, item_ids: Sequence[str]) -> dict[str, OwnProduct]:
    """F1: per chosen product its own conversion on the stored funnel rows (source-row clicks,
    ``forecast_base.own_conversion``) and its own contribution rate (never the shop's)."""
    rows = current.rows_of(env) or funnel.FunnelRows(env.view.window)
    return {
        item: OwnProduct(
            forecast_base.own_conversion(rows, item),
            funnel.contribution_rate(env.view, (item,)),
        )
        for item in dict.fromkeys(item_ids)
    }


#: F2: the newest read ads days the current spend is averaged over
CURRENT_SPEND_DAYS = 30


def current_ad_spend(env: RecoEnv, item_ids: Sequence[str], days: int) -> Decimal | None:
    """F2 (owner #283): what ``item_ids`` spend on ads today over ``days`` days: each product's
    mean daily ad cost (the one product ad cost rule, ``product_ads``) over the newest
    ``min(days, CURRENT_SPEND_DAYS)`` read ads days of the window, summed, x ``days``. Read days
    are the Connector's; a window it never read takes the days an ads report by product covers.
    0 = not advertised.
    ``None`` = unknown: no read day, or on one of them a product without an ad cost while a
    product campaign spent money the report by product does not attribute."""
    inp = getattr(env.view.data, "product_ads", None)
    if inp is None:
        return None
    window = env.view.window
    days_of = [window.start + timedelta(days=n) for n in range(window.days)]
    read = [d for d in days_of if d in inp.covered_days] or [
        d for d in days_of if any(r.start <= d <= r.end for r in inp.report_rows)
    ]
    newest = read[-min(days, CURRENT_SPEND_DAYS) :] if days > 0 else []
    if not newest:
        return None
    rule = ProductAdRule(inp)
    unattributed = _unattributed_days(inp)
    total = ZERO
    for item in dict.fromkeys(item_ids):
        for day in newest:
            value = rule.product_day(item, day)
            if value is None and day in unattributed:
                return None
            total += value or ZERO
    return total / len(newest) * days


def _unattributed_days(inp: ProductAdsInput) -> set[date]:
    """The Connector's days on which a product campaign spent money that no report by product
    splits (a Shop+ / Live campaign has no product report: it is not a product campaign)."""
    reports: dict[str, list[ReportRow]] = defaultdict(list)
    for r in inp.report_rows:
        reports[r.key].append(r)
    out: set[date] = set()
    for (key, day), spent in inp.campaign_days.items():
        if spent <= 0 or day not in inp.covered_days:
            continue
        row = inp.day_row(key, day)
        kind = loaders.ad_type_class(None if row is None else row.ad_type)
        if key not in reports and kind in (loaders.AD_SHOP_PLUS, loaders.AD_LIVESTREAM):
            continue
        alone = ProductAdsInput({(key, day): spent}, frozenset({day}), reports.get(key, []))
        if not ProductAdRule(alone).day_values(day):
            out.add(day)
    return out


def profit_per_order_before_ads(base: FunnelBase) -> Decimal | None:
    """P100 B.15: the break-even CPA -- profit per order of the scope BEFORE ads. Since #42 the
    base is Lợi nhuận đóng góp (before ads and affiliate), so this is the base's own profit per
    order: the card's extra orders and "Lợi nhuận sau quảng cáo" stand on the same figure."""
    return profit_per_order(base)


def product_ad_rows(env: RecoEnv) -> tuple[ProductAdRow, ...]:
    """The per-product lines of the window's ads reports (campaign × product, placed orders)."""
    out: list[ProductAdRow] = []
    joined = {k: c.key for c in env.view.ads.campaigns for k in c.report_keys}
    for r in env.view.data.ads_reports.campaign_rows:
        if not r.item_id:
            continue
        start, end = r.period
        out.append(
            ProductAdRow(
                campaign_key=joined.get(r.key, r.key),
                item_id=r.item_id,
                spend=r.spend,
                impressions=r.impressions,
                clicks=r.clicks,
                orders=r.orders,
                gmv=r.gmv,
                direct_gmv=r.direct_gmv,
                days=(end - start).days + 1,
            )
        )
    return tuple(out)


def ads_edit_facts(
    ctx: BuilderContext, spec: sp.AdsSpec, shop_id: str = ""
) -> tuple[AdsEditFacts, FunnelBase]:
    """P100 B.15: the edited campaign's own history and the base its result stands on (the
    campaign's products, + the product being added; the shop when the products are unknown)."""
    env = ctx.env
    key = spec.campaign_key or ""
    setting = env.setting_for(key)
    allocs = env.view.ads.campaigns
    alloc = campaign_of(allocs, key)
    if alloc is None and setting is not None:
        alloc = next((a for a in allocs if a.key == setting.key or a.name == setting.name), None)
    campaigns = ads_history(env)
    camp = None if alloc is None else next((c for c in campaigns if c.key == alloc.key), None)
    rows = product_ad_rows(env)
    own_key = alloc.key if alloc is not None else key
    items = list(alloc.products) if alloc is not None else []
    items += [r.item_id for r in rows if r.campaign_key == own_key]
    if spec.lever == "add_product" and spec.item_id:
        items.append(spec.item_id)
    item_ids = tuple(dict.fromkeys(i for i in items if i))
    base = base_for(env, item_ids, shop_id)
    name = alloc.name if alloc is not None else (setting.name if setting is not None else key)
    facts = AdsEditFacts(
        campaign=camp,
        name=name,
        daily_budget=None if setting is None else setting.daily_budget,
        daily=() if setting is None else campaign_days(setting),
        product_rows=rows,
        campaigns=campaigns,
        profit_per_order_before_ads=campaign_profit_per_order(env, own_key, camp)
        or profit_per_order_before_ads(base),
        cancel_rate=env.cancel_rate,
        break_even_roas=campaign_break_even_roas(env, own_key, item_ids),
    )
    return facts, base


def campaign_break_even_roas(env: RecoEnv, key: str, item_ids: Sequence[str]) -> Decimal | None:
    """ROAS hoà vốn of the campaign's products from the registry (``roas_break_even`` =
    doanh thu thực ÷ Lợi nhuận đóng góp), the one figure the screens show; the scope's own
    products stand in when the campaign has no profile."""
    prof = campaign_profile(env, key)
    if prof is not None and prof.get("break_even_roas") is not None:
        value = prof["break_even_roas"]
        return value if isinstance(value, Decimal) else None
    basis = margin_basis(env.view.profit, item_ids)
    if basis is None or basis.profit is None:
        return None
    return ratios.break_even_roas(basis.net_revenue, basis.profit)


def campaign_days(setting: Any) -> tuple[CampaignDay, ...]:
    """F6: the campaign's days with that day's ROAS target and GMV (``CampaignSetting.history``;
    fault 3: ``target_reliable`` False for a day read later than the day after). A setting
    without the history keeps its (spend, budget) days."""
    hist = getattr(setting, "history", ()) or ()
    if hist:
        return tuple(
            CampaignDay(spend, budget, roas_target=t, gmv=g, target_reliable=ok)
            for spend, budget, t, g, ok in hist
        )
    return tuple(CampaignDay(spend, budget) for spend, budget in setting.days)


def campaign_profit_per_order(
    env: RecoEnv, key: str, camp: AdCampaignHist | None
) -> Decimal | None:
    """Owner #121: profit per order of the campaign's OWN products before ads = their direct AOV
    ÷ the registry ROAS hoà vốn (``campaign_profile``: doanh thu thực ÷ Lợi nhuận đóng góp, before
    ads, affiliate and other marketing) -- the break-even CPA. The registry has no per-order
    metric, so it is derived from the one ROAS hoà vốn the card shows: BE CPA ÷ AOV = 1 ÷ BE ROAS.
    None = no break-even or no direct order (the base's profit per order stands in)."""
    prof = campaign_profile(env, key)
    be = None if prof is None else prof.get("break_even_roas")
    if not isinstance(be, Decimal) or be <= 0 or camp is None or camp.direct_orders <= 0:
        return None
    return camp.direct_gmv / camp.direct_orders / be


def ads_edit_result(ctx: BuilderContext, spec: sp.AdsSpec, shop_id: str = "") -> Evaluated:
    facts, base = ads_edit_facts(ctx, spec, shop_id)
    extras = replace(extras_for(base), ads_edit=facts)
    try:
        option = option_for(spec, ctx, extras)
    except FamilyRefused as exc:
        return Evaluated(base, None, exc)
    return Evaluated(base, run(base, option, seed_of(spec.model_dump(mode="json"))))


def kol_rates(
    kol_key: str,
    handle: str,
    rows: Iterable[Any],
    item_ids: Sequence[str],
    *,
    partner_clicks: Decimal | None,
    partner_orders: Decimal | None,
    days: int,
) -> KolRates | None:
    """A KOL's own measured row for the chosen products: orders and GMV from the KOL report rows,
    clicks = the KOL's clicks × the products' share of the KOL's orders; views are not reported
    by Shopee (``None``: the affiliate family then gives cost and break-even only)."""
    wanted = set(item_ids)
    mine = [r for r in rows if r.kol_key == kol_key and r.item_id in wanted]
    if not mine or days <= 0:
        return None
    orders = Decimal(sum(r.orders for r in mine))
    gmv = sum((r.gmv for r in mine), ZERO)
    clicks = ZERO
    if partner_clicks and partner_orders:
        clicks = partner_clicks * min(Decimal(1), orders / partner_orders)
    return KolRates(kol_key, handle, days, None, clicks, orders, gmv)


def kol_result(
    env: RecoEnv,
    plan: AffiliatePlan,
    facts: KolFacts,
    *,
    shop_id: str = "",
    seed_payload: Any = None,
) -> Evaluated:
    items = tuple(dict.fromkeys(i for k in plan.kols for i in k.item_ids))
    base = base_for(env, items, shop_id)
    facts = KolFacts(
        rates=facts.rates,
        before_after=facts.before_after,
        sample_unit_cost=facts.sample_unit_cost,
        profit_per_order=profit_per_order(base),
        extra_cashback_names=facts.extra_cashback_names,
    )
    ctx = BuilderContext(env=env)
    option = option_for(plan, ctx, FamilyExtras(kol=facts))
    return Evaluated(base, run(base, option, seed_of(seed_payload or repr(plan))))


def compare_keys(results: Sequence[tuple[str, OptionResult | None]]) -> list[str]:
    """The keys in the comparison order (per-30-day Δ profit, best first; unknown last)."""
    done = [(k, r) for k, r in results if r is not None]
    order = engine.compare([r for _, r in done])
    keyed: list[str] = []
    used: set[int] = set()
    for r in order:
        for i, (k, rr) in enumerate(done):
            if rr is r and i not in used:
                keyed.append(k)
                used.add(i)
                break
    return keyed + [k for k, r in results if r is None]


__all__ = [
    "AD_TYPE",
    "RESIDUAL",
    "Evaluated",
    "ads_edit_facts",
    "ads_edit_result",
    "ads_campaign",
    "ads_history",
    "ads_result",
    "base_for",
    "combo_listing_result",
    "compare_keys",
    "deterministic",
    "evaluate",
    "extras_for",
    "kol_rates",
    "kol_result",
    "pack_evidence",
    "pack_sold_today",
    "product_ad_rows",
    "profit_per_order",
    "profit_per_order_before_ads",
    "run",
    "profit_coverage_note",
    "scope_items",
    "scope_today",
    "seed_of",
    "sum_results",
]
