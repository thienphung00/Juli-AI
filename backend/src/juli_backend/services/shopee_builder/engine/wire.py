"""The wire shape of an ``OptionResult`` (contract ``WIRE_KEYS`` / ``option-result.ts``).

Money and counts are plain numbers, rates are percent numbers (3.5 = 3,5 %), unknown = ``None``.
Delta money is whole đồng so the build-up adds up to it exactly.
"""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Any

from juli_backend.services.shopee_builder.engine.contract import (
    AdsEvaluation,
    OptionResult,
    Scenario,
)
from juli_backend.services.shopee_builder.engine.vn import DRIVER_LABELS, count, vnd, vs_shopee
from juli_backend.services.shopee_builder.reasons import reason_of
from juli_backend.services.shopee_profit import registry_ratios as rr

AOV_ONLY_NOTE = "Đòn bẩy này tăng giá trị mỗi đơn, không tăng số đơn."
#: the ONE visible text of a result that is not estimable (owner 2026-11-19); the detail
#: stays in ``reason_code`` / ``reason_text`` (the G5 hover) and in the stored core's ``notes``
#: (internal use, the Excel export)
NOT_ESTIMABLE_NOTE = "—"
#: G4: registry id + label of the card figure (kept equal to metrics.registry by a test)
CARD_RETURN_ID = "card_return"
CARD_RETURN_LABEL = "ΔGMV / chi phí"
PER_30D_LABEL = "Quy đổi 30 ngày (tham khảo)"
#: #42 / #44: the registry id of the card's profit figures (Lợi nhuận đóng góp) and its margin
PROFIT_BASIS = "contribution"
MARGIN_ID = "margin_contribution"


def _f(x: Decimal | None) -> float | None:
    return None if x is None else float(x)


def _ceil(x: Decimal) -> int:
    return math.ceil(float(x) - 1e-6)


def _pct(x: Decimal | None) -> float | None:
    return None if x is None else float(x) * 100.0


def _whole(x: Decimal | None) -> float | None:
    return None if x is None else float(round(x))


def round_count(x: Decimal | float | None) -> float | None:
    """Δ Đơn at the precision the card shows (``vn.count``): whole orders from 1 up; under one
    order the value stays (to 2 decimals) so the screen can say "< 1" instead of "0"."""
    if x is None:
        return None
    v = float(x)
    return float(int(abs(v) + 0.5)) * (1 if v >= 0 else -1) if abs(v) >= 1 else round(v, 2)


def _ratio(delta: Decimal | None, before: Decimal | None) -> float | None:
    if delta is None or before is None or before <= 0:
        return None
    return float(delta / before) * 100.0


def _column(s: Scenario) -> dict[str, Any]:
    ctr = ctor = aov = None
    if s.views and s.clicks is not None:
        ctr = rr.ctr(s.clicks, s.views)
    if s.clicks and s.clicks > 0:
        ctor = rr.ctor(s.orders, s.clicks)
    if s.orders > 0:
        aov = rr.aov(s.gmv, s.orders)
    by_source: dict[str, dict[str, float | None]] = {}
    for key, row in s.by_source.items():
        by_source[key] = {k: (_pct(v) if k in ("ctr", "ctor") else _f(v)) for k, v in row.items()}
    return {
        "views": _f(s.views),
        "ctr": _pct(ctr),
        "ctor": _pct(ctor),
        "orders": float(s.orders),
        "aov": _f(aov),
        "gmv": float(s.gmv),
        "profit": _f(s.profit),
        "by_source": by_source,
    }


def _delta(r: OptionResult, field: str) -> tuple[Decimal | None, Decimal | None]:
    """(likely delta, before value) of orders / gmv / profit; None when not estimable."""
    if r.likely is None:
        return None, getattr(r.before, field)
    a, b = getattr(r.likely, field), getattr(r.before, field)
    return (None if a is None or b is None else a - b), b


def per_30d_profit(r: OptionResult) -> Decimal | None:
    d, _ = _delta(r, "profit")
    return None if d is None else d * 30 / r.days


def _margin_pct(profit: Decimal | None, net: Decimal | None) -> float | None:
    """The card's margin: Lợi nhuận đóng góp ÷ doanh thu thực, registry
    ``margin_contribution`` (D422, the dashboard's Biên đóng góp; ``shop_profit`` rounding).
    ``profit`` is the contribution (see ``MarginBasis``).
    Unknown profit or a net revenue <= 0 is None: never a ÷ GMV fallback."""
    return rr.margin_points(profit, net, metric="margin_contribution")


def _margin(r: OptionResult) -> dict[str, Any]:
    """P3 (#42 / #44): the card's Biên đóng góp = Lợi nhuận đóng góp ÷ doanh thu thực, before and
    after on the card's OWN days (one denominator). Doanh thu thực of a column = its GMV x the
    scope's net/GMV ratio (``margin_basis``) less the offers that lower it (voucher, combo, add-on
    price: ``Scenario.revenue_offer_cost``). So Δ lợi nhuận and Δ biên are on one basis and can
    move in opposite directions (a voucher that adds profit at a lower margin)."""
    mb = r.margin_basis
    if mb is None or mb.net_revenue <= 0 or mb.gmv <= 0:
        return {"before_pct": None, "after_pct": None, "shift_pts": None}
    ratio = mb.net_revenue / mb.gmv

    def pct(s: Scenario | None) -> float | None:
        if s is None or s.profit is None:
            return None
        return _margin_pct(s.profit, s.gmv * ratio - s.revenue_offer_cost)

    before, after = pct(r.before), pct(r.likely)
    shift = None if before is None or after is None else after - before
    return {"before_pct": before, "after_pct": after, "shift_pts": shift}


def _roi(r: OptionResult, d_gmv: Decimal | None) -> dict[str, Any]:
    """P100-C (B.4): ROI = ΔGMV ÷ chi phí (incremental). None without a cost or an estimate."""
    if d_gmv is None or r.cost_total <= 0:
        return {
            "metric_id": CARD_RETURN_ID,
            "label": CARD_RETURN_LABEL,
            "value": None,
            "text": None,
        }
    v = float(d_gmv / r.cost_total)
    # G4: the metric is ``card_return`` (label "ΔGMV / chi phí"), never the shop "ROI"
    return {
        "metric_id": CARD_RETURN_ID,
        "label": CARD_RETURN_LABEL,
        "value": v,
        "text": f"{CARD_RETURN_LABEL} " + f"{v:.1f}",
    }


def result_json(r: OptionResult) -> dict[str, Any]:
    from juli_backend.services.shopee_recommendations.forecast import forecast_of

    d_profit, b_profit = _delta(r, "profit")
    d_gmv, b_gmv = _delta(r, "gmv")
    d_orders, b_orders = _delta(r, "orders")

    profit: dict[str, Any] | None = None
    if d_profit is not None and r.low and r.high and b_profit is not None:
        lo = r.low.profit
        hi = r.high.profit
        profit = {
            "value": _whole(d_profit),
            "pct": _ratio(d_profit, b_profit),
            "low": None if lo is None else _whole(lo - b_profit),
            "high": None if hi is None else _whole(hi - b_profit),
            # #42: the card's Δ is Lợi nhuận đóng góp (before ads and affiliate)
            "basis": PROFIT_BASIS,
        }
    aov_only = r.estimable and bool(r.drivers) and all(m == "aov" for m in r.drivers)
    if aov_only:
        note: str | None = AOV_ONLY_NOTE
    elif not r.estimable:
        note = NOT_ESTIMABLE_NOTE
    else:
        note = None

    # G5: the real reason there is no estimate; the UI shows "—" with this text on hover
    reason_code, reason_text = (None, None) if r.estimable else reason_of(r.notes)

    n_cost = r.cost_total
    if n_cost > 0:
        parts = [f"Chi phí {vnd(n_cost)}"]
    elif n_cost < 0:  # P100 B.15: an Ads edit that spends less
        parts = [f"Chi phí giảm {vnd(-n_cost)}"]
    else:
        parts = ["Không có chi phí thêm"]
    be = []
    if r.break_even_orders is not None:
        be.append(f"thêm ≥ {count(_ceil(r.break_even_orders))} đơn")
    if r.break_even_aov is not None:
        be.append(f"AOV ≥ {vnd(r.break_even_aov)}")
    if be:
        parts.append("hoà vốn khi " + " hoặc ".join(be))
    after_label = f"Sau {r.days} ngày" if r.horizon == "duration" else "30 ngày đầu"
    k = Decimal(30) / r.days

    def per30(x: Decimal | None) -> float | None:
        return None if x is None else float(x * k)

    hidden = set(r.within_noise)  # F5: within normal swing -> the shown value is null
    if "profit" in hidden:
        profit = None
    return {
        "kind": r.kind,
        "label": r.label,
        "days": r.days,
        "horizon": r.horizon,
        "drivers": list(r.drivers),
        "estimable": r.estimable,
        "reason_code": reason_code,
        "reason_text": reason_text,  # G5: the hover keeps the real reason
        "basis": r.basis,
        "basis_weak": r.basis == "prior",
        # F5: the metrics ("gmv" | "orders" | "profit") whose delta is null (within normal swing)
        "within_noise": list(r.within_noise),
        # F2: the newest data is too old: {dataset, through: ISO day}; the screen says
        # "Đơn hàng đến dd/mm" and shows no forecast numbers
        "stale": (
            None
            if r.stale is None
            else {"dataset": r.stale.dataset, "through": r.stale.through.isoformat()}
        ),
        "delta": {
            "profit": profit,
            "gmv": (
                {"value": None, "pct": None}
                if "gmv" in hidden
                else {"value": _whole(d_gmv), "pct": _ratio(d_gmv, b_gmv)}
            ),
            "orders": {
                "value": None if "orders" in hidden else round_count(d_orders),
                "pct": None if "orders" in hidden else _ratio(d_orders, b_orders),
                "note": note,
            },
        },
        "build_up": (
            []
            if "profit" in hidden
            else [{"key": p.key, "amount": float(p.amount), "text": p.text} for p in r.build_up]
        ),
        "drivers_pct": list(_drivers_pct(r)),
        "cost": {
            "total": float(n_cost),
            "break_even_orders": (
                None if r.break_even_orders is None else float(_ceil(r.break_even_orders))
            ),
            "break_even_aov": _f(r.break_even_aov),
            "text": " · ".join(parts),
            # #78 / #87: the offers the total is made of (the voucher panel reads these)
            "offers": [
                {
                    "label": o.label,
                    "expected_uses": float(o.expected_uses),
                    "per_use": float(o.per_use),
                    "total": float(o.total),
                    "max_discount": None
                    if o.max_discount is None
                    else {
                        "cap": float(o.max_discount.cap),
                        "binding_orders": o.max_discount.binding_orders,
                        "qualifying_orders": o.max_discount.qualifying_orders,
                    },
                    # owner #116: the take-up the uses stand on (measured | prior)
                    "takeup": None
                    if o.takeup is None
                    else {"rate": float(o.takeup.rate), "basis": o.takeup.basis},
                    # owner #116: the movers' part of ``expected_uses`` (Chat's voucher groups)
                    "upgrade_uses": _f(o.upgrade_uses),
                }
                for o in r.offers
            ],
            "fixed": float(n_cost - sum((o.total for o in r.offers), Decimal(0))),
        },
        "after": {
            "days": r.days,
            "label": after_label,
            "gmv_before": float(r.before.gmv),
            "gmv_after": None if r.likely is None else float(r.likely.gmv),
            "profit_before": _f(r.before.profit),
            "profit_after": None if r.likely is None else _f(r.likely.profit),
        },
        # P99b: secondary only -- the primary Δ / cost (``delta`` / ``cost``) is for the version's
        # own days; this is the same Δ rescaled to 30 days (the comparison's sort key)
        "per_30d": {
            "profit": None if "profit" in hidden else per30(d_profit),
            "gmv": None if "gmv" in hidden else per30(d_gmv),
            "orders": None if "orders" in hidden else round_count(per30(d_orders)),
            "secondary": True,
            "label": PER_30D_LABEL,
        },
        "roi": _roi(r, d_gmv),  # wire key kept; the metric is card_return (G4)
        "margin": {"metric_id": MARGIN_ID, **_margin(r)},
        "detail": {
            "before": _column(r.before),
            "low": None if r.low is None else _column(r.low),
            "likely": None if r.likely is None else _column(r.likely),
            "high": None if r.high is None else _column(r.high),
        },
        "notes": list(r.notes) if r.estimable else [NOT_ESTIMABLE_NOTE],
        "ads": ads_json(r.ads),
        # F2: the one forecast (the same block the stored card carries)
        "forecast": forecast_of(r, reason=None, data_through=r.data_through),
    }


VERDICT_TEXT = {"co_lai": "có lãi", "lo": "lỗ"}


def _verdict(cpa: Decimal | None, break_even: Decimal | None) -> str | None:
    """P100 B.15: CPA below the break-even CPA -> "có lãi", else "lỗ"."""
    if cpa is None or break_even is None:
        return None
    return "co_lai" if cpa < break_even else "lo"


def _vs_shopee(a: AdsEvaluation, roas: Any) -> dict[str, Any]:
    """Owner #124 Q8: Shopee's all-credited GMV / orders / ROAS beside our own-product ones
    (``shopee``; the "after" moves with ours at today's Shopee ÷ own ratio) and the texts that
    show both when they differ (``vs_shopee``: "ROAS 3,99 (Shopee: 5,81)")."""

    def scaled(all_now: Decimal | None, own_now: Decimal, own_after: Decimal | None) -> Any:
        if all_now is None or own_after is None or own_now <= 0:
            return None
        return all_now / own_now * own_after

    gmv = {"now": a.gmv_all_now, "after": scaled(a.gmv_all_now, a.gmv_now, a.gmv_after)}
    orders = {
        "now": a.orders_all_now,
        "after": scaled(a.orders_all_now, a.orders_now, a.orders_after),
    }
    r_all = {"now": roas(gmv["now"], a.spend_now), "after": roas(gmv["after"], a.spend_after)}
    own = {
        "gmv": {"now": a.gmv_now, "after": a.gmv_after},
        "orders": {"now": a.orders_now, "after": a.orders_after},
        "roas": {"now": roas(a.gmv_now, a.spend_now), "after": roas(a.gmv_after, a.spend_after)},
    }
    theirs = {"gmv": gmv, "orders": orders, "roas": r_all}
    kinds = {"gmv": ("GMV", "money"), "orders": ("Đơn", "count"), "roas": ("ROAS", "ratio")}
    return {
        "shopee": {
            "gmv": {k: _whole(v) for k, v in gmv.items()},
            "orders": {k: round_count(v) for k, v in orders.items()},
            "roas": r_all,
        },
        "vs_shopee": {
            m: {
                when: vs_shopee(label, own[m][when], theirs[m][when], kind)
                for when in ("now", "after")
            }
            for m, (label, kind) in kinds.items()
        },
    }


def ads_json(a: AdsEvaluation | None) -> dict[str, Any] | None:
    """P100 B.15: the Ads edit's own lines (CPA → CPA mới, CPA hoà vốn, kết luận, lợi nhuận sau
    quảng cáo, ROAS of the own products, ROAS Shopee tham khảo) and its Δ orders."""
    if a is None:
        return None
    cpa_now, cpa_after = a.cpa_now, a.cpa_after
    v_now, v_after = _verdict(cpa_now, a.break_even_cpa), _verdict(cpa_after, a.break_even_cpa)

    def roas(gmv: Decimal | None, spend: Decimal | None) -> float | None:
        return None if gmv is None or not spend or spend <= 0 else float(gmv / spend)

    all_delta = None if a.orders_after is None else a.orders_after - a.orders_now
    return {
        "lever": a.lever,
        "campaign": a.campaign,
        "days": a.days,
        "spend_basis": a.spend_basis,
        "spend_text": a.spend_text,
        "spend": {"now": _whole(a.spend_now), "after": _whole(a.spend_after)},
        "orders": {"now": round_count(a.orders_now), "after": round_count(a.orders_after)},
        "cpa": {"now": _whole(cpa_now), "after": _whole(cpa_after)},
        "break_even_cpa": _whole(a.break_even_cpa),
        # owner #121: the profit per order the forecast stands on; Đo lường measures the applied
        # card on this same figure (``running.build_ads_actual``)
        "profit_per_order": _whole(a.break_even_cpa),
        "break_even_roas": None if a.break_even_roas is None else float(a.break_even_roas),
        "spend_range": {"low": _whole(a.spend_low), "high": _whole(a.spend_high)},
        "target": None
        if a.target_basis is None
        else {"basis": a.target_basis, "used": [float(t) for t in a.targets_used]},
        "verdict": {"now": v_now, "after": v_after},
        "verdict_text": {
            "now": None if v_now is None else VERDICT_TEXT[v_now],
            "after": None if v_after is None else VERDICT_TEXT[v_after],
        },
        "profit_after_ads": {
            "now": _whole(a.profit_after_ads(a.spend_now, a.orders_now)),
            "after": _whole(a.profit_after_ads(a.spend_after, a.orders_after)),
        },
        # owner #121: the card's ROAS is the campaign's own products (direct GMV ÷ spend; the
        # surfaces read ``roas_shopee``); Shopee's all-credited ROAS (Tổng quan's) is
        # ``roas_all``, today only, for reference
        "gmv": {"now": _whole(a.gmv_now), "after": _whole(a.gmv_after)},
        "roas_shopee": {
            "now": roas(a.gmv_now, a.spend_now),
            "after": roas(a.gmv_after, a.spend_after),
        },
        "roas_all": {"now": roas(a.gmv_all_now, a.spend_now)},
        **_vs_shopee(a, roas),
        # no incrementality share (owner #121): every own-product ad order counts
        "incremental": {"share": None, "orders_all": round_count(all_delta), "orders_extra": None},
        "cancel_rate_pct": _pct(a.cancel_rate),
    }


def _drivers_pct(r: OptionResult) -> list[dict[str, Any]]:
    """Per driver metric: the likely change of that funnel metric (percent), from the columns."""
    out: list[dict[str, Any]] = []
    b = _column(r.before)
    a = _column(r.likely) if r.likely is not None else None
    for m in r.drivers:
        pct: float | None = None
        if a is not None and b[m] not in (None, 0) and a[m] is not None:
            pct = (a[m] / b[m] - 1.0) * 100.0
        out.append({"metric": m, "label": DRIVER_LABELS[m], "pct": pct})
    return out
