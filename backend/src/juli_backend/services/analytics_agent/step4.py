"""Step 4's figures (owner #128): every figure a frame shows, built here from what steps 1-4
already read, in the field names of `frames.contract`. A frame computes nothing.

- `ads`: per campaign from `DataPort.campaign_rows` (the ads report through the analytics view,
  `merge_campaigns`): own-product ROAS (direct GMV ÷ spend) beside Shopee's all-credited one, own
  orders (Shopee's direct_order, `measure.load_campaign_days`), profit per order of the own
  products (`integrate.campaign_profit_per_order`), CPA, break-even CPA (= profit per order),
  ads profit = own orders × (profit per order − CPA) (#121), under-budget days; the changes are
  the engine cards behind each recommended change (F6: Δ profit / day).
- `voucher_analysis`: the window's voucher figures (`data_service.voucher_figures_of`, the view
  the tabs read) and the vouchers that ran (their settings: owner #107, no result per voucher).
- `voucher_plan`: the voucher card's versions (one engine draw each, #116) with the base the
  card engine read (`ServiceCardEngine.plan_base`).

Money is đồng (float), rates are fractions, ROAS a ratio, dates ISO. NULL is never 0.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from juli_backend.services.analytics_agent import fmt, registry_reads
from juli_backend.services.analytics_agent.frames.contract import FIGURES_KEY

#: the card kinds whose recommendation is an ads change (the `ads` frame's `changes`)
ADS_PREFIX = "ads_"
#: the card kinds that are a voucher plan (the `voucher_plan` frame)
VOUCHER_KINDS = ("min_spend_voucher", "review_voucher", "voucher_cap")
STATUS_DRAFT_VI = "Nháp"
STATUS_OPEN_VI = "Đã có"
#: owner #151: a value Juli cannot work out reads "—" (as `result_store.NOT_ESTIMABLE_TEXT`)
NOT_ESTIMABLE_VI = "—"
OPEN_CARD_VI = "Dự báo xem trên thẻ đã có trong Đề xuất"
#: the advisor's voucher line when no version of the card adds profit (never a positive claim)
NONE_PAYS_VI = (
    "Chưa có phương án voucher nào có lãi: mọi phương án đều làm giảm lợi nhuận, nên chưa nên chạy."
)


def _f(v: Any) -> float | None:
    return None if v is None else float(v)


def window_fig(a: date, b: date, phrase_vi: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"start": a.isoformat(), "end": b.isoformat()}
    if phrase_vi:
        out["phrase_vi"] = phrase_vi
    return out


def window_of(w: Any) -> dict[str, Any]:
    """The frame's window from a `Windows` object (its current side and its label)."""
    a, b = w.cur
    return window_fig(a, b, w.label())


def carry(event: dict[str, Any], figures: dict[str, Any] | None) -> dict[str, Any]:
    """`event` with its `figures` attached (nothing when there are none)."""
    if figures:
        event[FIGURES_KEY] = figures
    return event


def without_figures(res: Any) -> Any:
    """A tool result as the model reads it: the step-4 figures stay with code (#128)."""
    if isinstance(res, dict) and FIGURES_KEY in res:
        return {k: v for k, v in res.items() if k != FIGURES_KEY}
    return res


# ------------------------------------------------------------------ ads (D1)

#: an ads line's Vietnamese name (Tổng quan's Quảng cáo rows)
AD_LINE_VI = {
    "ads_product": "Dịch vụ hiển thị Sản phẩm",
    "ads_shop": "Dịch vụ hiển thị Shop+",
    "ads_livestream": "Livestream",
    "ads_other": "Khác",
}
ADS_TOTAL_VI = "Tổng chi phí quảng cáo"
#: the whole ads' figures of one period (`DataPort.ads_period`): key, format, label
ADS_PERIOD_ROWS = (
    ("spend", "ads_spend", "Chi phí quảng cáo"),
    ("gmv", "ads_gmv", "GMV từ quảng cáo"),
    ("roas", "roas", "ROAS"),
    ("profit_after_ads", "profit", "Lợi nhuận sau quảng cáo"),
)


def ads_total_figures(w: Any, now: dict[str, Any], before: dict[str, Any] | None) -> dict[str, Any]:
    """The `ads_total` frame's figures: the whole ads in the window and in the window before."""
    keys = [k for k, *_ in ADS_PERIOD_ROWS]
    out: dict[str, Any] = {
        "frame": "ads_total",
        "window": window_of(w),
        "now": {k: now.get(k) for k in keys},
    }
    if before is not None:
        out["before"] = {k: before.get(k) for k in keys}
    return out


def ads_lines(period: dict[str, Any], camps: list[dict[str, Any]]) -> dict[str, Any]:
    """The ads cost outside the campaigns and the shop's ads cost of the same days, so the
    campaigns plus these lines add up to it: the ads report's Shop+ / Livestream / Khác lines,
    with any spend neither a campaign nor a line explains counted in Khác. Spend of a period
    the ads report does not fully cover is None."""
    total = _f(period.get("spend"))
    spend = {str(x["key"]): _f(x.get("spend")) for x in period.get("lines") or []}
    if total is not None:
        listed = sum(float(c["spend"]) for c in camps if c.get("spend") is not None)
        rest = total - listed - sum(v or 0 for v in spend.values())
        if rest >= 1:
            spend["ads_other"] = (spend.get("ads_other") or 0) + rest
    return {
        "lines": [{"label_vi": AD_LINE_VI[k], "spend": v} for k, v in spend.items()],
        "total_spend": total,
    }


def ads_campaign(c: dict[str, Any], latest: date | None = None) -> dict[str, Any]:
    """One campaign (contract `AdsCampaign`) from a merged `campaign_rows` row. An under-budget
    day after `latest` (the newest complete day) is still being spent: never evidence (#137 10)."""
    spend = _f(c.get("spend"))
    own = _f(c.get("own_orders"))
    ppo = _f(c.get("profit_per_order"))
    cpa = registry_reads.cpa(spend, own)
    if own is not None and spend is not None and own <= 0:
        ads_profit: float | None = -spend  # spent and sold none of its own products
    elif own is None or ppo is None or cpa is None:
        ads_profit = None
    else:
        ads_profit = own * (ppo - cpa)  # owner #121
    running = c.get("running")
    return {
        "key": str(c.get("key") or c.get("name")),
        "name": str(c.get("name")),
        "running": None if running is None else bool(running),
        "roas_own": _f(c.get("roas")),
        "roas_shopee": _f(c.get("roas_shopee")),
        "break_even_roas": _f(c.get("break_even")),
        "break_even_scope": c.get("break_even_scope"),
        "spend": spend,
        "gmv_own": _f(c.get("gmv")),
        "own_orders": own,
        "profit_per_order": ppo,
        "cpa": cpa,
        "break_even_cpa": ppo,
        "ads_profit": ads_profit,
        "under_budget_days": [
            {"day": _iso(d["day"]), "spend": _f(d.get("spend")), "budget": _f(d.get("budget"))}
            for d in c.get("under_budget_days") or []
            if _settled(d["day"], latest)
        ],
    }


def _day_of(d: Any) -> date | None:
    if isinstance(d, date):
        return d
    try:
        return date.fromisoformat(str(d)[:10])
    except ValueError:
        return None


def _settled(d: Any, latest: date | None) -> bool:
    day = _day_of(d)
    return latest is None or day is None or day <= latest


def _iso(d: Any) -> str:
    return d.isoformat() if isinstance(d, date) else str(d)


def ads_figures(
    camps: list[dict[str, Any]],
    w: Any,
    changes: list[dict[str, Any]] | None = None,
    latest: date | None = None,
    period: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The `ads` frame's figures: every campaign of the window, the changes so far, and the
    ads cost outside the campaigns with the total (`ads_lines`, from `period`)."""
    out: dict[str, Any] = {
        "frame": "ads",
        "window": window_of(w),
        "campaigns": [ads_campaign(c, latest) for c in camps],
        "changes": list(changes or []),
    }
    known = next((c.get("known_cost_vi") for c in camps if c.get("known_cost_vi")), None)
    if known:
        out["known_cost_vi"] = f"đã biết chi phí {known}"
    if period is not None:
        out.update(ads_lines(period, camps))
    return out


def _pick(card: dict[str, Any], recommended: str | None) -> dict[str, Any] | None:
    vers = card.get("versions") or []
    return next((v for v in vers if v.get("label") == recommended), vers[0] if vers else None)


def _spec(v: dict[str, Any]) -> dict[str, Any]:
    return dict((v.get("result") or {}).get("_spec") or {})


def change_delta(v: dict[str, Any] | None) -> tuple[float | None, str | None]:
    """(Δ lợi nhuận / ngày, why none): F6's ads lines (profit after ads, after − now, over the
    card's days) when the card has them, else the card's own Δ profit p50 over its days."""
    if v is None:
        return None, NOT_ESTIMABLE_VI
    r = v.get("result") or {}
    ads = (r.get("option") or {}).get("ads") or {}
    pa = ads.get("profit_after_ads") or {}
    if pa.get("now") is not None and pa.get("after") is not None and ads.get("days"):
        return (float(pa["after"]) - float(pa["now"])) / float(ads["days"]), None
    own = r.get("own") or {}
    p50 = ((own.get("delta") or {}).get("profit") or {}).get("p50")
    if r.get("estimable") and p50 is not None and own.get("days"):
        return float(p50) / float(own["days"]), None
    why = (r.get("forecast") or {}).get("reason_text") or r.get("message") or NOT_ESTIMABLE_VI
    return None, str(why)


def ads_change(
    kind: str,
    card: dict[str, Any] | None,
    recommended: str | None,
    status_vi: str,
    title_vi: str | None = None,
    *,
    draft_ref: str | None = None,
    card_code: str | None = None,
) -> dict[str, Any]:
    """One recommended change (contract `AdsChange`) from its engine card; `draft_ref` /
    `card_code` name the card behind it (a draft, or an open card) for the Chat's link."""
    v = _pick(card or {}, recommended) if card else None
    # an open card's forecast is the stored one on that card, not re-read here
    delta, why = change_delta(v) if card else (None, OPEN_CARD_VI)
    key = _spec(v).get("campaign_key") if v else None
    return {
        "kind": kind,
        "campaign_key": key,
        "title_vi": title_vi or str((card or {}).get("title") or ""),
        "delta_profit_per_day": delta,
        "reason_vi": why,
        "status_vi": status_vi,
        "draft_ref": draft_ref,
        "card_code": card_code,
    }


# ------------------------------------------------------------------ voucher analysis (D3)


def _run_uses(v: dict[str, Any], a: date, b: date) -> float | None:
    """Shopee's usage count of one voucher counts as the window's uses only when the voucher
    started inside the window and the count was read inside it too; else it may hold uses from
    outside the window (never a result of the window)."""
    usage, on = v.get("usage"), v.get("usage_on")
    if usage is None or on is None or v["starts"] < a or on > b:
        return None
    return float(usage)


def voucher_analysis_figures(now: dict[str, Any], w: Any) -> dict[str, Any]:
    """The `voucher_analysis` frame's figures over the window (`voucher_figures`): the total of the
    orders that used a shop voucher (orders, GMV, the voucher part of Ưu đãi) and the vouchers that
    ran. Per voucher only its settings exist (owner #107): its orders / GMV / cost are None."""
    a, b = w.cur
    runs = [
        {
            "name": str(v["name"]),
            "start": _iso(v["starts"]),
            "end": _iso(v["ends"]) if v.get("ends") else None,
            "uses": _run_uses(v, a, b),
            "orders": None,
            "gmv": None,
            "cost": None,
            "profit": None,
        }
        for v in now.get("settings") or []
    ]
    total = {
        "name": "Tất cả voucher của shop",
        "start": a.isoformat(),
        "end": b.isoformat(),
        # every order that used a shop voucher used it once
        "uses": _f(now.get("orders")),
        "orders": _f(now.get("orders")),
        "gmv": _f(now.get("gmv")),
        "cost": _f(now.get("cost")),
        "profit": None,  # Δ lợi nhuận vs not running: no reader has it
    }
    return {"frame": "voucher_analysis", "window": window_of(w), "runs": runs, "total": total}


# ------------------------------------------------------------------ voucher plan (D2)


def _letter(i: int) -> str:
    return chr(ord("A") + i)


def version_profit(v: dict[str, Any]) -> float | None:
    """The card's Δ lợi nhuận of one version (its own days, p50); None when not estimable."""
    r = v.get("result") or {}
    if not r.get("estimable"):
        return None
    p50 = (((r.get("own") or {}).get("delta") or {}).get("profit") or {}).get("p50")
    return _f(p50)


def none_pays(card: dict[str, Any]) -> bool:
    """Every version with a Δ lợi nhuận loses profit (and at least one has one)."""
    got = [p for p in (version_profit(v) for v in card.get("versions") or []) if p is not None]
    return bool(got) and all(p < 0 for p in got)


def voucher_groups(option: str, wire: dict[str, Any]) -> list[dict[str, Any]]:
    """The three groups of one version, from the engine's middle column (ONE draw, #116): the
    orders already at / over the minimum that use it (pure cost), the orders that move up to it
    (their added basket's profit − their voucher) and the new orders (their profit − their
    voucher; break-even = the card's `break_even_orders`). The three Δ add up to the card's Δ."""
    d = wire.get("detail") or {}
    before, likely = d.get("before") or {}, d.get("likely") or {}
    offers = (wire.get("cost") or {}).get("offers") or []
    be = _f((wire.get("cost") or {}).get("break_even_orders"))
    o0, o1 = _f(before.get("orders")), _f(likely.get("orders"))
    if not wire.get("estimable") or not offers or o0 is None or o1 is None:
        return [
            {"option": option, "group": g, "orders": None, "delta_profit": None}
            | ({"break_even_orders": be} if g == "new" else {})
            for g in ("above", "moving_up", "new")
        ]
    off = offers[0]
    per = float(off.get("per_use") or 0)
    uses = float(off.get("expected_uses") or 0)
    movers = float(off.get("upgrade_uses") or 0)
    new = o1 - o0
    base_uses = max(0.0, uses - movers)
    new_uses = base_uses * new / o1 if o1 > 0 else 0.0
    above_uses = base_uses - new_uses
    parts = {p["key"]: float(p["amount"]) for p in wire.get("build_up") or []}
    known = bool(parts)  # no build-up: the profit is within normal swing (hidden)

    def dp(gain: float, n_uses: float) -> float | None:
        return gain - n_uses * per if known else None

    return [
        {
            "option": option,
            "group": "above",
            "orders": above_uses,
            "delta_profit": dp(parts.get("price", 0.0), above_uses),
        },
        {
            "option": option,
            "group": "moving_up",
            "orders": movers,
            "delta_profit": dp(parts.get("aov", 0.0), movers),
        },
        {
            "option": option,
            "group": "new",
            "orders": new,
            "delta_profit": dp(parts.get("extra_orders", 0.0), new_uses),
            "break_even_orders": be,
        },
    ]


def _option(option: str, v: dict[str, Any]) -> dict[str, Any]:
    r = v.get("result") or {}
    wire = r.get("option") or {}
    prof = (wire.get("delta") or {}).get("profit") or {}
    spec = _spec(v)
    est = bool(r.get("estimable"))
    return {
        "option": option,
        "min_spend": _f(spec.get("min_spend") or (v.get("inputs") or {}).get("min_spend")),
        "discount": _f(spec.get("value") or (v.get("inputs") or {}).get("value")),
        "delta_profit": _f(prof.get("value")) if est else None,
        "low": _f(prof.get("low")) if est else None,
        "high": _f(prof.get("high")) if est else None,
        "days": wire.get("days") or (r.get("own") or {}).get("days"),
        "reason_vi": _option_reason(r, est, prof.get("value")),
    }


def _option_reason(r: dict[str, Any], est: bool, value: Any) -> str | None:
    """Why a version has no Δ lợi nhuận: not estimable (the engine's reason), or within the
    normal swing (F5: the card shows no figure then)."""
    if not est:
        return str((r.get("forecast") or {}).get("reason_text") or NOT_ESTIMABLE_VI)
    if value is None:
        from juli_backend.services.shopee_recommendations.result_store import WITHIN_NOISE_TEXT

        return WITHIN_NOISE_TEXT
    return None


def threshold_of(
    name: str,
    opt: dict[str, Any],
    t: dict[str, Any],
    orders: float | None,
    margin_rate: float | None,
) -> dict[str, Any]:
    """One option's minimum order value with what one order of each group does (#137 7): an
    order already at the minimum loses the voucher's cost to profit (with − without); a
    customer who adds to the basket to reach it pays it back from `break_even_added_basket` on
    (the cost ÷ the profit rate); the count of the base's orders at or above the minimum."""
    w0, w1 = _f(t.get("profit_per_order_without")), _f(t.get("profit_per_order_with"))
    share = _f(t.get("share_at_or_above"))
    cost = None if w0 is None or w1 is None else w1 - w0
    need = (
        registry_reads.break_even_added_basket(-cost, margin_rate)
        if cost is not None and cost < 0 and margin_rate is not None and margin_rate > 0
        else None
    )
    return {
        "option": name,
        "min_spend": opt["min_spend"],
        "discount": _f(t.get("per_use", opt["discount"])),
        "share_at_or_above": share,
        "orders_at_or_above": None if share is None or orders is None else share * orders,
        "profit_per_order_without": w0,
        "profit_per_order_with": w1,
        "cost_per_order_above": cost,
        "break_even_added_basket": need,
    }


def voucher_plan_figures(card: dict[str, Any], base: dict[str, Any] | None) -> dict[str, Any]:
    """The `voucher_plan` frame's figures: the base (`base`: what the card engine read on the
    card's own window) and, per version (A, B, ...), its threshold, groups and Δ lợi nhuận."""
    base = base or {}
    per = base.get("versions") or {}
    options, groups, thresholds = [], [], []
    plan_window: dict[str, Any] | None = None
    for i, v in enumerate(card.get("versions") or []):
        name = _letter(i)
        opt = _option(name, v)
        options.append(opt)
        groups += voucher_groups(name, (v.get("result") or {}).get("option") or {})
        t = per.get(str(v.get("label"))) or {}
        thresholds.append(
            threshold_of(name, opt, t, _f(base.get("orders")), _f(base.get("margin_rate")))
        )
        dates = ((v.get("result") or {}).get("own") or {}).get("dates") or {}
        if plan_window is None and dates.get("from") and dates.get("to"):
            plan_window = {"start": dates["from"], "end": dates["to"]}
    out: dict[str, Any] = {
        "frame": "voucher_plan",
        "orders": _f(base.get("orders")),
        "aov": _f(base.get("aov")),
        "margin_rate": _f(base.get("margin_rate")),
        "fee_rate": _f(base.get("fee_rate")),
        "voucher_orders": _f(base.get("voucher_orders")),
        "voucher_cost": _f(base.get("voucher_cost")),
        "thresholds": thresholds,
        "groups": groups,
        "options": options,
        "assumptions_vi": list(base.get("assumptions_vi") or []),
    }
    if base.get("window"):
        out["window"] = base["window"]
    if plan_window:
        out["plan_window"] = plan_window
    if base.get("known_cost_vi"):
        out["known_cost_vi"] = f"đã biết chi phí {base['known_cost_vi']}"
    return out


def evidence_vi(levels: list[dict[str, Any]]) -> list[str]:
    """The voucher plan's assumptions in the seller's words, from the card's evidence (F3)."""
    out = []
    for e in levels:
        mid = e.get("mid")
        if mid is None:
            continue
        pct = f"{fmt.decimal(float(mid) * 100, 0)} %"
        measured = e.get("level") != "prior"
        if e.get("driver") == "voucher_takeup":
            head = f"Tỉ lệ đơn đủ điều kiện dùng voucher: {pct}"
        elif e.get("driver") == "voucher_rho":
            head = f"Tỉ lệ đơn gần mức tối thiểu mua thêm cho đủ: {pct}"
        else:
            continue
        tail = (
            f" (đo trên {int(e.get('n') or 0)} {e.get('unit') or 'đơn'} của shop)"
            if measured
            else " (mức chung, shop chưa đủ đơn để đo)"
        )
        out.append(head + tail)
    return out


__all__ = [
    "NONE_PAYS_VI",
    "VOUCHER_KINDS",
    "ads_change",
    "ads_figures",
    "carry",
    "none_pays",
    "voucher_analysis_figures",
    "voucher_groups",
    "voucher_plan_figures",
    "without_figures",
]
