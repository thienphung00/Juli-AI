"""P100 B.15: an edit of a running Dịch vụ hiển thị campaign (``specs.AdsSpec``) -> ``OptionInput``.

Everything comes from the campaign's own measured history (never a prior):

- **Today** = the campaign's spend, direct ad orders and direct (own-product) ad GMV per running
  day, over the option's days. Ad orders are placed orders × (1 − the shop's cancel rate).
  Owner #121: the card reads the campaign's OWN products (direct GMV / direct orders); Shopee's
  all-credited ad GMV stays a reference (Tổng quan keeps it).
- **After**, per lever: ``budget`` -- the new daily budget is the input; spend follows it only up
  to what the campaign spends when its budget does not hold it back (``measure.budget_state``);
  ``roas`` -- spend share and own ROAS at the asked target between the targets the campaign
  actually used on reliable days (``measure.fit_target``; outside them ``extrapolated`` with a
  wider band, never "no forecast"); ``remove_product`` -- the campaign loses that product's share
  of its spend / orders / GMV (the per-product lines of the ads report); ``add_product`` -- the
  product's own ad spend and CPA where it was advertised before.
- **Profit** (owner #121): profit after ads = orders × (profit per order − CPA); profit per
  order = the products' contribution after giá vốn, Shopee fees and vouchers (tag 1
  ``campaign_profile``) = the break-even CPA; ROAS hoà vốn = the registry's ``roas_break_even``
  (doanh thu thực ÷ Lợi nhuận đóng góp, ``AdsEditFacts.break_even_roas``). Δ profit =
  Δ orders × profit per order − Δ spend: every own-product ad order counts, no incrementality
  share.
- **Range**: only the campaign's own history -- the used targets' neighbours (a ROAS-target
  edit) or the day-to-day spread of its own ROAS (``measure.own_roas_spread``); the engine's
  columns are these ends (``OptionInput.ends``), no draws.
- Anything unmeasured (no spend / CPA history) -> the driver is ``not_estimable`` with the exact
  cost (or the maximum the edit can spend), and the evaluation says why.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from juli_backend.core.money import ONE, ZERO
from juli_backend.services.metrics.compute import required_ratio
from juli_backend.services.shopee_builder import specs as sp
from juli_backend.services.shopee_builder.engine.contract import (
    CARD_SOURCES,
    AddedTraffic,
    AdsEvaluation,
    BoundEnd,
    DriverEffect,
    OptionInput,
)
from juli_backend.services.shopee_builder.engine.vn import vnd
from juli_backend.services.shopee_builder.engine_families import common, measure
from juli_backend.services.shopee_builder.engine_families.common import point
from juli_backend.services.shopee_builder.engine_families.facts import AdsEditFacts, ProductAdRow
from juli_backend.services.shopee_recommendations.ads_cost import budget_raise_extra_per_day

DEFAULT_DAYS = 30
KIND_LABEL = "Dịch vụ hiển thị"

NOTE_NO_CANCEL_RATE = (
    "Chưa có tỉ lệ huỷ của shop (chưa có số đơn đã đặt và đã xác nhận của Tổng quan): "
    "số đơn quảng cáo là đơn đã đặt, chưa trừ đơn huỷ."
)
NOTE_NO_HISTORY = "Chiến dịch chưa có chi phí và đơn trong 30 ngày: chưa đo được CPA."
CHANGE_KINDS = {
    "budget": "ads_budget",
    "roas": "ads_roas_target",
    "add_product": "ads_add_product",
    "remove_product": "ads_remove_product",
}


def _pct(x: Decimal) -> str:
    return f"{float(x) * 100:.0f} %"


@dataclass(frozen=True)
class _Flow:
    """Ad traffic per running day (or a change of it): spend, impressions, clicks, direct orders
    (confirmed: × (1 − cancel rate)), direct GMV and Shopee's ad GMV (placed)."""

    spend: Decimal
    impressions: Decimal
    clicks: Decimal
    orders: Decimal
    direct_gmv: Decimal
    gmv: Decimal

    def times(self, k: Decimal) -> _Flow:
        return _Flow(
            self.spend * k,
            self.impressions * k,
            self.clicks * k,
            self.orders * k,
            self.direct_gmv * k,
            self.gmv * k,
        )

    def plus(self, o: _Flow) -> _Flow:
        return _Flow(
            self.spend + o.spend,
            self.impressions + o.impressions,
            self.clicks + o.clicks,
            self.orders + o.orders,
            self.direct_gmv + o.direct_gmv,
            self.gmv + o.gmv,
        )


def _rows_flow(rows: list[ProductAdRow], keep: Decimal) -> _Flow:
    """The product lines' traffic per day of their reports' periods."""
    out = _Flow(ZERO, ZERO, ZERO, ZERO, ZERO, ZERO)
    for r in rows:
        n = Decimal(max(1, r.days))
        out = out.plus(
            _Flow(
                r.spend / n,
                r.impressions / n,
                r.clicks / n,
                r.direct_orders * keep / n,
                r.direct_gmv / n,
                r.gmv / n,
            )
        )
    return out


def _share(part: Decimal, whole: Decimal) -> Decimal:
    return part / whole if whole > 0 else ZERO


@dataclass(frozen=True)
class _After:
    """The lever's answer: the change of the per-day flow (None = not estimable), the most it can
    spend extra over the option's days when not estimable, and the sentence that says how."""

    delta: _Flow | None
    basis: str
    text: str
    max_cost: Decimal = ZERO
    #: F6: the change at the ends of its range (a ROAS-target edit: the used targets' spread)
    ends: tuple[_Flow, ...] = ()
    target_basis: str | None = None
    used: tuple[Decimal, ...] = ()
    scope: str = "own"  # own | shop: whose target history the ROAS edit stands on


def _budget_extra_cost(spec: sp.AdsSpec, f: AdsEditFacts, days: Decimal) -> Decimal | None:
    """The extra cost of a budget raise over the option's days: the one rule shared with the card
    (``ads_cost.budget_raise_extra_per_day``). None: keep the spend-based figure."""
    if spec.lever != "budget" or spec.unlimited or spec.daily_budget is None:
        return None
    per_day = budget_raise_extra_per_day(Decimal(spec.daily_budget), f.daily_budget)
    return None if per_day is None else per_day * days


def _budget(spec: sp.AdsSpec, now: _Flow, state: measure.BudgetState) -> _After:
    new = None if spec.unlimited else Decimal(spec.daily_budget or 0)
    r, u = state.rate, state.uncapped_rate
    spend: Decimal | None
    if not state.capped:
        assert u is not None  # budget_state gives an uncapped campaign its own rate
        basis = "not_capped"
        if new is None:
            spend = u
            text = (
                f"Chiến dịch chưa tiêu hết ngân sách (chi {vnd(u)}/ngày khi không chạm ngân "
                "sách): bỏ giới hạn ngân sách giữ mức chi này."
            )
        elif new >= u:
            spend = u
            text = (
                f"Chiến dịch chưa tiêu hết ngân sách (thực chi {vnd(u)}/ngày): ngân sách mới "
                f"{vnd(new)}/ngày không làm tăng chi tiêu."
            )
        else:
            spend = new
            text = (
                f"Ngân sách mới {vnd(new)}/ngày thấp hơn mức chiến dịch thực chi "
                f"({vnd(u)}/ngày): chi tiêu bằng ngân sách mới."
            )
    else:
        basis = "budget_capped"
        free = u if u is not None and u > r else None
        if new is not None and new <= r:
            spend = new
            text = (
                "Chiến dịch đang tiêu hết ngân sách mỗi ngày: chi tiêu theo ngân sách mới "
                f"{vnd(new)}/ngày."
            )
        elif free is not None:
            spend = free if new is None else min(new, free)
            text = (
                "Chiến dịch đang tiêu hết ngân sách; những ngày không chạm ngân sách chi "
                f"{vnd(free)}/ngày: chi tiêu tăng tối đa đến mức đó."
            )
        elif new is not None:
            spend = new
            text = (
                "Chiến dịch đang tiêu hết ngân sách mỗi ngày: tính là chi hết ngân sách mới "
                f"{vnd(new)}/ngày (chi phí tối đa); CPA đo ở mức chi hiện tại, chi nhiều hơn "
                "có thể làm CPA tăng."
            )
        else:
            return _After(
                None,
                "not_estimable",
                "Chiến dịch đang tiêu hết ngân sách mỗi ngày: chưa đo được mức chi khi không "
                "giới hạn ngân sách.",
            )
    return _After(_scaled_spend(now, spend), basis, text)


def _scaled_spend(now: _Flow, spend: Decimal) -> _Flow:
    """The change when spend per day becomes ``spend`` at the campaign's measured CPM / CTR /
    CPA (traffic and orders in proportion to spend)."""
    if now.spend <= 0:
        return _Flow(ZERO, ZERO, ZERO, ZERO, ZERO, ZERO)
    return now.times(spend / now.spend - ONE)


def _at_target(now: _Flow, spend: Decimal, roas: Decimal | None) -> _Flow:
    """F6: the change when spend per day becomes ``spend`` at own-product ROAS ``roas``:
    impressions and clicks follow the spend (measured CPM / CPC), orders and GMV follow the own
    GMV (spend × ROAS). ``roas`` None = today's ROAS (orders in proportion to spend)."""
    if now.spend <= 0:
        return _Flow(ZERO, ZERO, ZERO, ZERO, ZERO, ZERO)
    k_s = spend / now.spend - ONE
    k_g = k_s if roas is None or now.direct_gmv <= 0 else spend * roas / now.direct_gmv - ONE
    return _Flow(
        now.spend * k_s,
        now.impressions * k_s,
        now.clicks * k_s,
        now.orders * k_g,
        now.direct_gmv * k_g,
        now.gmv * k_g,
    )


def _num(x: Decimal) -> str:
    """A ROAS on a screen: 2 decimals, a period (owner #126/#127)."""
    return f"{float(x):.2f}"


def _roas(spec: sp.AdsSpec, f: AdsEditFacts, now: _Flow, days: Decimal) -> _After:
    budget = f.daily_budget
    if spec.roas_mode == "system":
        util = measure.spend_utilisation_system(f.campaigns)
        target = "ROAS do Shopee tối ưu"
        if budget is None or budget <= 0:
            return _After(
                None,
                "not_estimable",
                "Chiến dịch không giới hạn ngân sách: chưa đo được mức chi ở " + target + ".",
            )
        if util is None:
            return _After(
                None,
                "not_estimable",
                f"Chưa có lịch sử ở {target}; chi phí tối đa là tiêu "
                f"hết ngân sách {vnd(budget)}/ngày.",
                max(ZERO, budget - now.spend) * days,
            )
        spend = budget * util
        return _After(
            _scaled_spend(now, spend),
            "roas_history",
            f"Ở {target}, Shopee đã tiêu {_pct(util)} ngân sách: chi {vnd(spend)}/ngày "
            f"trên ngân sách {vnd(budget)}/ngày.",
        )
    assert spec.roas_target is not None
    asked = Decimal(str(spec.roas_target))
    target = f"ROAS mục tiêu {spec.roas_target:g}"
    # fault 3: only the campaign's days read on the day (or the day after) carry that day's
    # target; without them, the shop's campaigns at their current targets over the window
    own = measure.target_points(f.daily)
    points = own or measure.campaign_points(f.campaigns)
    fit = measure.fit_target(points, asked)
    if fit is None:
        return _After(
            None,
            "not_estimable",
            "Chưa có chiến dịch nào chạy ROAS mục tiêu"
            + (
                "."
                if budget is None or budget <= 0
                else f"; chi phí tối đa là tiêu hết ngân sách {vnd(budget)}/ngày."
            ),
            ZERO if budget is None or budget <= 0 else max(ZERO, budget - now.spend) * days,
        )
    by_budget = budget is not None and budget > 0 and fit.utilisation is not None
    spend_band = (
        common.scaled(fit.utilisation, budget)
        if by_budget and fit.utilisation is not None and budget is not None
        else fit.spend_per_day
    )
    # another campaign's ROAS is not this campaign's: the curve's own ROAS only from its own days
    roas = fit.roas.p50 if own and fit.roas is not None else None
    used = ", ".join(_num(t) for t in fit.used)
    scope = "chiến dịch" if own else "các chiến dịch của shop"
    mid = spend_band.p50
    if fit.basis == "measured":
        how = f"Ở {target}, {scope} đã chạy"
    elif fit.basis == "interpolated":
        how = f"Nội suy giữa các ROAS mục tiêu {scope} đã chạy ({used})"
    else:
        how = (
            f"Ngoài các ROAS mục tiêu {scope} đã chạy ({used}): ngoại suy, khoảng rộng hơn "
            f"({vnd(spend_band.p10)}–{vnd(spend_band.p90)}/ngày)"
        )
    text = f"{how}: chi {vnd(mid)}/ngày"
    if by_budget and budget is not None and fit.utilisation is not None:
        text += f" ({_pct(fit.utilisation.p50)} ngân sách {vnd(budget)}/ngày)"
    if roas is not None:
        text += f", ROAS {_num(roas)}"
    text += "."
    return _After(
        _at_target(now, mid, roas),
        "roas_history",
        text,
        ends=tuple(
            _at_target(now, sp_, r_)
            for sp_ in (spend_band.p10, spend_band.p90)
            for r_ in (
                (roas,) if roas is None or fit.roas is None else (fit.roas.p10, fit.roas.p90)
            )
        ),
        target_basis=fit.basis,
        used=fit.used,
        scope="own" if own else "shop",
    )


def _remove(spec: sp.AdsSpec, f: AdsEditFacts, now: _Flow, capped: bool) -> _After:
    key = f.campaign.key if f.campaign is not None else spec.campaign_key
    rows = [r for r in f.product_rows if r.campaign_key == key]
    if not rows:
        return _After(
            None,
            "not_estimable",
            "Chưa có báo cáo quảng cáo theo sản phẩm của chiến dịch: chưa tách được phần của "
            "sản phẩm này.",
        )
    mine = [r for r in rows if r.item_id == spec.item_id]
    if not mine:
        return _After(
            _Flow(ZERO, ZERO, ZERO, ZERO, ZERO, ZERO),
            "product_rows",
            "Sản phẩm chưa có chi phí trong chiến dịch: bỏ ra không đổi chi tiêu.",
        )

    def share(attr: str) -> Decimal:
        part = sum((getattr(r, attr) for r in mine), ZERO)
        return _share(part, sum((getattr(r, attr) for r in rows), ZERO))

    s_spend = share("spend")
    s_orders = share("direct_orders")
    delta = _Flow(
        -now.spend * s_spend,
        -now.impressions * share("impressions"),
        -now.clicks * share("clicks"),
        -now.orders * s_orders,
        -now.direct_gmv * share("direct_gmv"),
        -now.gmv * share("gmv"),
    )
    text = (
        f"Sản phẩm chiếm {_pct(s_spend)} chi phí và {_pct(s_orders)} đơn trực tiếp của chiến "
        "dịch (báo cáo theo sản phẩm): chiến dịch mất phần này."
    )
    if capped:
        text += (
            " Chiến dịch đang tiêu hết ngân sách: phần ngân sách này có thể chuyển sang sản "
            "phẩm khác."
        )
    return _After(delta, "product_rows", text)


def _add(
    spec: sp.AdsSpec,
    f: AdsEditFacts,
    now: _Flow,
    state: measure.BudgetState,
    keep: Decimal,
    days: Decimal,
) -> _After:
    key = f.campaign.key if f.campaign is not None else spec.campaign_key
    if any(r.campaign_key == key and r.item_id == spec.item_id for r in f.product_rows):
        return _After(
            _Flow(ZERO, ZERO, ZERO, ZERO, ZERO, ZERO),
            "product_rows",
            "Sản phẩm đã có trong chiến dịch: không đổi chi tiêu.",
        )
    budget = f.daily_budget
    room = None if budget is None else max(ZERO, budget - now.spend)
    if budget is not None and state.capped:
        return _After(
            None,
            "not_estimable",
            "Chiến dịch đang tiêu hết ngân sách: thêm sản phẩm chỉ chia lại ngân sách hiện có, "
            "chưa đo được phần chia lại.",
        )
    past = [r for r in f.product_rows if r.item_id == spec.item_id and r.spend > 0]
    if not past:
        return _After(
            None,
            "not_estimable",
            "Sản phẩm chưa từng chạy quảng cáo: chưa đo được CPA của sản phẩm"
            + (
                "."
                if room is None
                else f"; chi phí tối đa là phần ngân sách chưa dùng {vnd(room)}/ngày."
            ),
            ZERO if room is None else room * days,
        )
    own = _rows_flow(past, keep)
    if own.orders <= 0:
        return _After(
            None,
            "not_estimable",
            "Sản phẩm đã chạy quảng cáo nhưng chưa có đơn trực tiếp: chưa đo được CPA.",
            own.spend * days if room is None else min(own.spend, room) * days,
        )
    k = ONE if room is None or own.spend <= room else room / own.spend
    delta = own.times(k)
    text = (
        f"Sản phẩm đã chạy quảng cáo: chi {vnd(own.spend)}/ngày, CPA {vnd(own.spend / own.orders)} "
        "(đo trên chính sản phẩm này)."
    )
    if k < ONE:
        text += f" Phần ngân sách còn trống chỉ {vnd(room or ZERO)}/ngày: chi tăng tối đa đến đó."
    return _After(delta, "product_rows", text)


def _days(spec: sp.AdsSpec) -> int | None:
    if spec.start and spec.end:
        return (spec.end - spec.start).days + 1
    return None


def ads_edit_option(spec: sp.AdsSpec, f: AdsEditFacts) -> OptionInput:
    """One edit of one running campaign (``multi.expand`` splits ``campaign_keys``)."""
    duration = _days(spec)
    days = Decimal(duration or DEFAULT_DAYS)
    keep = ONE if f.cancel_rate is None else ONE - common.clamp01(f.cancel_rate)
    notes: list[str] = []
    if f.cancel_rate is None:
        notes.append(NOTE_NO_CANCEL_RATE)
    label = spec.label or f"{KIND_LABEL} · {f.name}"
    kind = CHANGE_KINDS[spec.lever]
    c = f.campaign
    state = None if c is None else measure.budget_state(c.spend, c.days, f.daily_budget, f.daily)
    if c is None or state is None or c.direct_orders <= 0 or c.clicks <= 0 or c.impressions <= 0:
        cost = ZERO
        if spec.lever == "budget" and spec.daily_budget is not None:
            cost = Decimal(spec.daily_budget) * days - (
                ZERO if state is None else state.rate * days
            )
        extra = _budget_extra_cost(spec, f, days)
        if extra is not None:
            cost = extra
        return OptionInput(
            kind=kind,
            label=label,
            drivers=(
                DriverEffect(
                    "views", CARD_SOURCES, "not_estimable", note=common.NOTE_ADS_NOT_ESTIMABLE
                ),
            ),
            duration_days=duration,
            fixed_cost=cost,
            note=" ".join([NOTE_NO_HISTORY, *notes]),
            blocking_note=NOTE_NO_HISTORY,
        )
    # the campaign's rates at its spend per running day (its totals ÷ its running days)
    n = c.spend / state.rate if c.spend > 0 and state.rate > 0 else Decimal(state.running_days)
    now = _Flow(
        c.spend / n,
        c.impressions / n,
        c.clicks / n,
        c.direct_orders * keep / n,
        c.direct_gmv / n,
        (c.gmv if c.gmv is not None else c.direct_gmv) / n,
    )
    if spec.lever == "budget":
        after = _budget(spec, now, state)
    elif spec.lever == "roas":
        after = _roas(spec, f, now, days)
    elif spec.lever == "remove_product":
        after = _remove(spec, f, now, state.capped)
    else:
        after = _add(spec, f, now, state, keep, days)
    ppo = f.profit_per_order_before_ads
    total_now = now.times(days)
    d = None if after.delta is None else after.delta.times(days)
    ends = after.ends or _spread_ends(after.delta, f)
    end_totals = tuple(e.times(days) for e in ends)
    evaluation = AdsEvaluation(
        lever=spec.lever,
        campaign=f.name,
        days=int(days),
        spend_basis=after.basis,
        spend_text=after.text,
        spend_now=total_now.spend,
        spend_after=None if d is None else total_now.spend + d.spend,
        orders_now=total_now.orders,
        orders_after=None if d is None else total_now.orders + d.orders,
        gmv_now=total_now.direct_gmv,
        gmv_after=None if d is None else total_now.direct_gmv + d.direct_gmv,
        break_even_cpa=ppo,
        cancel_rate=f.cancel_rate,
        break_even_roas=f.break_even_roas,
        target_basis=after.target_basis,
        targets_used=after.used,
        spend_low=None
        if d is None
        else total_now.spend + min((e.spend for e in (d, *end_totals)), default=d.spend),
        spend_high=None
        if d is None
        else total_now.spend + max((e.spend for e in (d, *end_totals)), default=d.spend),
        gmv_all_now=None if c.gmv is None else total_now.gmv,
        orders_all_now=None if c.orders_all is None else c.orders_all * keep / n * days,
    )
    driver: DriverEffect
    bound_ends: tuple[BoundEnd, ...] = ()
    if d is None:
        driver = DriverEffect(
            "views", CARD_SOURCES, "not_estimable", note=common.NOTE_ADS_NOT_ESTIMABLE
        )
        cost = after.max_cost
    else:
        cost = d.spend
        traffic = _traffic(d, ppo, keep)
        pooled = after.target_basis is not None and after.scope == "shop"
        driver = DriverEffect(
            "views", CARD_SOURCES, "shop" if pooled else "measured", added=traffic
        )
    extra = _budget_extra_cost(spec, f, days)
    if extra is not None:
        cost = extra
    if d is not None:
        bound_ends = tuple(_bound(d, e, cost, extra is not None) for e in end_totals)
    return OptionInput(
        kind=kind,
        label=label,
        drivers=(driver,),
        duration_days=duration,
        fixed_cost=cost,
        note=" ".join([after.text, *notes]),
        blocking_note=after.text if d is None else None,
        ads=evaluation,
        ends=bound_ends,
    )


def _spread_ends(delta: _Flow | None, f: AdsEditFacts) -> tuple[_Flow, ...]:
    """A budget / product edit: the change's orders at the P10 / P90 day of the campaign's own
    ROAS (spend as planned); none when the days do not say (the range is the point)."""
    spread = measure.own_roas_spread(f.daily)
    if delta is None or spread is None:
        return ()
    return tuple(
        _Flow(
            delta.spend,
            delta.impressions,
            delta.clicks,
            delta.orders * k,
            delta.direct_gmv * k,
            delta.gmv * k,
        )
        for k in spread
    )


def _bound(d: _Flow, end: _Flow, cost: Decimal, fixed: bool) -> BoundEnd:
    """One end for the engine: its views carry its orders at the change's own CTR / CTOR (views
    × CTR × CTOR = the end's orders); its cost moves with its spend unless the cost is the
    budget raise (one cost rule)."""
    views = end.orders * d.impressions / d.orders if d.orders != 0 else end.impressions
    return BoundEnd(views, cost if fixed else cost + (end.spend - d.spend))


def _traffic(d: _Flow, ppo: Decimal | None, keep: Decimal) -> AddedTraffic:
    """The change as added (or removed) card traffic: views = Δ impressions with the change's own
    CTR / CTOR / AOV (direct, own-product orders); every order counts (owner #121: share 1)."""
    if d.impressions == 0 or d.clicks == 0 or d.orders == 0:
        # nothing changes (a budget above what the campaign spends, a product not in it)
        return AddedTraffic(point(ZERO), ONE, ONE, ONE, point(ONE), ppo)
    return AddedTraffic(
        point(d.impressions),
        d.clicks / d.impressions,
        required_ratio(
            "ctor",
            "the zero-click / zero-order change returned above",
            orders=d.orders,
            clicks=d.clicks,
        ),
        d.direct_gmv * keep / d.orders,  # placed direct GMV per placed order
        point(ONE),
        ppo,
    )


__all__ = ["CHANGE_KINDS", "NOTE_NO_CANCEL_RATE", "ads_edit_option"]
