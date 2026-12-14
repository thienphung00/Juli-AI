"""Data answers (E4): what / how much, no cause, no card. Rendered by code; no LLM.

Kinds: metric_total, top_products (from product rows), daily_trend, channel_breakdown (per-platform
labels, "thiếu dữ liệu" for a source without data). Every answer carries the freshness line.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from juli_backend.services.analytics_agent import fmt
from juli_backend.services.analytics_agent.chains import (
    CHAIN_METRIC,
    COST_METRIC,
    COUNTS,
    LEDGER_METRICS,
    MONEY_METRICS,
    bucket,
    cost_ratio_of,
    metric_value,
)
from juli_backend.services.analytics_agent.types import DataPort, LabelTable
from juli_backend.services.analytics_agent.windows import (
    anchor_for,
    build_windows,
    clip_to_freshness,
    sale_days_vi,
    window_meta,
    window_notes_vi,
)

MISSING = "thiếu dữ liệu"
#: the lead of a total Chat has no figure for (a NULL column, a partial funnel, a product the
#: tables do not carry): the gap in words beside the "—"
NO_FIGURE_VI = "Chưa có dữ liệu {label} cho đủ kỳ này."


#: G5-2: a cancelled total Shopee states for only some of the window's days is said with its
#: coverage, never as a silent partial or a 0
PARTIAL_COUNT_VI = "{value} đơn (dữ liệu {days_with}/{days} ngày)"


def partial_cancelled_vi(overview: dict[str, Any], value: str) -> str | None:
    """The sentence of a PARTIAL cancelled figure (`shop_metrics.cancelled_coverage` below 100 %),
    else None: a full or unknown total needs no coverage."""
    sm = overview.get("shop_metrics") or {}
    cov = sm.get("cancelled_coverage") or {}
    days_with, days = cov.get("days_with"), cov.get("days")
    if not sm.get("cancelled_known") or sm.get("cancelled_complete") or not days:
        return None
    return PARTIAL_COUNT_VI.format(value=value, days_with=days_with, days=days)


def fresh_line(latest: date) -> str:
    return f"Số liệu đến hết {latest:%d/%m}"


async def run_lookup(
    data: DataPort,
    labels: LabelTable,
    kind: str,
    metric: str,
    preset: str,
    as_of: date,
    *,
    explicit: tuple[date, date] | None = None,
    named_month: str | None = None,
    item_id: str | None = None,
    n_days: int | None = None,
) -> dict[str, Any]:
    """Returns the `data_answer` event payload, {"stop": "data_missing"} when the shop has no
    data, or {"stop": "not_applicable"} for a channel split of a metric the split does not carry
    (the engine says so with `applies.channel_refusal`). `top_decliners` ranks by the orders
    lost for an orders question, by the GMV lost for every other metric."""
    rows = await data.shop_daily(as_of, item_id)
    latest = max((r["day"] for r in rows if r["complete"]), default=None)
    if latest is None:
        return {"stop": "data_missing"}
    w = build_windows(
        preset,
        anchor_for(preset, as_of, latest),
        explicit=explicit,
        named_month=named_month,
        sale_aware=True,
        n_days=n_days,
    )
    w = clip_to_freshness(w, latest)  # no sum past the day the footer names
    out: dict[str, Any] = {
        "type": "data_answer",
        "kind": kind,
        "window_vi": w.label(),
        "fresh_vi": fresh_line(latest),
        "stop": "data_answer",
    }
    if sale := sale_days_vi(w):
        out["sale_vi"] = sale
    out.update(window_meta(w, latest))
    if notes := window_notes_vi(w, latest, as_of):
        out["notes_vi"] = notes
    label = labels.metric(metric)
    if kind == "top_products":
        tot: dict[str, list[float]] = {}
        for r in await data.product_daily(*w.cur):
            t = tot.setdefault(r["item_id"], [0.0, 0.0])
            t[0] += float(r["gmv"] or 0)
            t[1] += float(r["orders"] or 0)
        top = sorted(tot.items(), key=lambda kv: -kv[1][0])[:5]
        names = await data.item_names([k for k, _ in top])
        out["title_vi"] = "Top sản phẩm theo GMV"
        out["rows"] = [
            {
                "rank": i + 1,
                "item_id": k,
                "name": names.get(k, k),
                "gmv": g,
                "orders": o,
                "gmv_vi": fmt.value("gmv", g),
                "orders_vi": fmt.value("orders", o),
                # the UI row contract (`JuliDataRow`): label, value, detail, link
                "label_vi": names.get(k, k),
                "value_vi": fmt.value("gmv", g),
                "detail_vi": f"{fmt.value('orders', o)} đơn",
                "link": {"kind": "product", "item_id": k},
            }
            for i, (k, (g, o)) in enumerate(top)
        ]
    elif kind == "top_decliners" and metric == "orders":
        compared = not w.prev or any(
            r["complete"] and w.prev[0] <= r["day"] <= w.prev[1] for r in rows
        )
        out.update(await _order_decliners(data, w) if compared else _nothing_to_compare())
    elif kind == "top_decliners":
        cur: dict[str, float] = {}
        old: dict[str, float] = {}
        for r in await data.product_daily(*w.cur):
            cur[r["item_id"]] = cur.get(r["item_id"], 0.0) + float(r["gmv"] or 0)
        for r in await data.product_daily(*w.prev) if w.prev else []:
            old[r["item_id"]] = old.get(r["item_id"], 0.0) + float(r["gmv"] or 0)
        drops = sorted(
            ((k, cur.get(k, 0.0) - v, cur.get(k, 0.0), v) for k, v in old.items()),
            key=lambda t: t[1],
        )
        drops = [t for t in drops if t[1] < 0][:5]
        names = await data.item_names([k for k, *_ in drops])
        out["kind"] = "top_products"  # the UI's ranked-list kind
        out["title_vi"] = "Sản phẩm giảm mạnh nhất (GMV)"
        out["rows"] = [
            {
                "rank": i + 1,
                "item_id": k,
                "name": names.get(k, k),
                "label_vi": names.get(k, k),
                "value_vi": "▼ " + fmt.value("gmv", abs(d)),
                "detail_vi": f"{fmt.value('gmv', before)} → {fmt.value('gmv', now)}",
                "link": {"kind": "product", "item_id": k},
            }
            for i, (k, d, now, before) in enumerate(drops)
        ]
    elif kind == "daily_trend":
        series = [
            (
                r["day"],
                metric_value(rows, metric, r["day"], r["day"])
                if metric in (*COUNTS, "aov", "ctr", "ctor")
                else None,
            )
            for r in rows
            if w.cur[0] <= r["day"] <= w.cur[1]
        ]
        out["title_vi"] = f"{label} theo ngày"
        out["series"] = [
            {
                "day": f"{d:%d/%m}",
                "label_vi": f"{d:%d/%m}",
                "value": v,
                "value_vi": fmt.value(metric, v),
            }
            for d, v in series
        ]
    elif kind == "channel_breakdown":
        from juli_backend.services.shopee_analytics.metric_view import METRICS as SPLIT

        if metric not in SPLIT:  # a cost / ads figure has no channel split: refused, not raised
            return {"stop": "not_applicable"}
        v = await data.metric_view(metric, w.cur[0], w.cur[1], item_id)
        srows = await data.source_daily(*w.cur, item_id)
        n = (w.cur[1] - w.cur[0]).days + 1
        cov: dict[str, float] = {}
        for s in {bucket(r["source"]) for r in srows}:
            cov[s] = (
                len(
                    {r["day"] for r in srows if bucket(r["source"]) == s and r["views"] is not None}
                )
                / n
            )
        ch = []
        for c in v.get("channels") or []:
            partial = c["key"] in cov and cov[c["key"]] < 0.8
            missing = c.get("now") is None
            ch.append(
                {
                    "channel": c["key"],
                    "label_vi": labels.source(c["key"]),
                    "value": c.get("now"),
                    "value_vi": fmt.value(metric, c.get("now")) if not missing else MISSING,
                    "note_vi": MISSING if (partial or missing) else None,
                    "missing": bool(partial or missing),
                }
            )
        out["title_vi"] = f"{label} theo kênh"
        out["rows"] = ch
    else:
        now, before = await _total(data, metric, w, rows, item_id)
        out["title_vi"] = label
        # `value` is the display string the UI renders (`JuliDataAnswerData.value`); an object here
        # crashed the page (React #31). The raw numbers ride beside it.
        out["value"] = fmt.value(metric, now)
        out["value_raw"] = now
        if now is None:  # a gap is named, never shown as 0 or filled with a guess (D432)
            out["lead_vi"] = NO_FIGURE_VI.format(label=label)
        elif metric == "cancelled_orders" and item_id is None:  # G5-2: the partial, with coverage
            if partial_vi := partial_cancelled_vi(await data.overview(*w.cur), out["value"]):
                out["lead_vi"] = partial_vi
        out["before"] = before
        out["before_vi"] = fmt.value(metric, before) if w.prev else None
        out["delta"] = fmt.delta(metric, now, before) if w.prev else None
    return out


NO_ORDER_DECLINE_VI = "Không sản phẩm nào giảm đơn"
ORDER_DECLINE_VI = "Sản phẩm giảm đơn nhiều nhất"


def _nothing_to_compare() -> dict[str, Any]:
    """The window before holds no complete day: no list, and never "none lost orders"."""
    return {
        "kind": "top_products",
        "title_vi": ORDER_DECLINE_VI,
        "rows": [],
        "lead_vi": f"{fmt.THIN_BASE_VI}.",
    }


async def _order_decliners(data: DataPort, w: Any) -> dict[str, Any]:
    """The products that sold fewer orders than in the window before (the biggest loss first,
    then the bigger GMV loss); with none, the answer says so (`lead_vi`). "Hôm qua" compares
    with the average of the same weekdays its window names."""

    async def sums(a: date, b: date) -> dict[str, tuple[float, float]]:
        out: dict[str, tuple[float, float]] = {}
        for r in await data.product_daily(a, b):
            o, g = out.get(r["item_id"], (0.0, 0.0))
            out[r["item_id"]] = o + float(r["orders"] or 0), g + float(r["gmv"] or 0)
        return out

    cur = await sums(*w.cur)
    sides = [w.prev] if w.prev else [(d, d) for d in w.same_weekday]
    old: dict[str, tuple[float, float]] = {}
    for side in sides:
        for k, (o, g) in (await sums(*side)).items():
            o0, g0 = old.get(k, (0.0, 0.0))
            old[k] = o0 + o / len(sides), g0 + g / len(sides)
    drops = sorted(
        (
            (cur.get(k, (0.0, 0.0))[0] - o, cur.get(k, (0.0, 0.0))[1] - g, k, o)
            for k, (o, g) in old.items()
            if cur.get(k, (0.0, 0.0))[0] < o
        ),
    )[:5]
    names = await data.item_names([k for _, _, k, _ in drops])
    rows = [
        {
            "rank": i + 1,
            "item_id": k,
            "name": names.get(k, k),
            "label_vi": names.get(k, k),
            "value_vi": f"▼ {fmt.count(-d)} đơn",
            "detail_vi": f"{fmt.count(before)} → {fmt.count(before + d)} đơn",
            "link": {"kind": "product", "item_id": k},
        }
        for i, (d, _, k, before) in enumerate(drops)
    ]
    out: dict[str, Any] = {"kind": "top_products", "rows": rows}
    if rows:
        out["title_vi"] = ORDER_DECLINE_VI
    else:
        out["title_vi"] = NO_ORDER_DECLINE_VI
        out["lead_vi"] = NO_ORDER_DECLINE_VI + "."
    return out


def _ladder_value(metric: str, lines: dict[str, Any]) -> float | None:
    """Ưu đãi (đ) or a margin (kpi points -> fraction) of one window; None = unknown."""
    if metric == "cost_offers":
        v = lines.get("cost_offers")
        return None if v is None else float(v)
    pts = lines.get(f"{metric}_pct")
    return None if pts is None else float(pts) / 100


def _cancelled_orders(overview: dict[str, Any]) -> float | None:
    """The orders cancelled after confirmation (`shop_metrics.cancelled_after_confirm`). The row
    is absent when Shopee's total is unknown or zero: unknown stays None, never 0."""
    sm = overview.get("shop_metrics") or {}
    if not sm.get("cancelled_known"):
        return None
    row = sm.get("cancelled_after_confirm")
    if row:
        return float(row.get("orders") or 0)
    return 0.0 if sm.get("cancelled_complete") else None


async def _total(
    data: DataPort, metric: str, w: Any, rows: list[dict[str, Any]], item_id: str | None = None
) -> tuple[float | None, float | None]:
    """One metric over the window and the window before, for the shop or one product
    (`item_id`). A product never gets a shop-only figure: the overview rows below are the shop's
    own, so a product asked for them has no figure (None, a gap), never the shop's."""
    if item_id is not None and metric in _SHOP_ONLY:
        return None, None
    if metric == "roas_break_even":  # the shop's figure from the shared profit service
        # the shop's ROAS hoà vốn is the overview's `profit` block (Tổng quan's own figure)
        o1 = (await data.overview(*w.cur)).get("profit") or {}
        o0 = ((await data.overview(*w.prev)).get("profit") or {}) if w.prev else {}
        return _break_even(o1), (_break_even(o0) if w.prev else None)
    if metric == COST_METRIC:  # Chi phí marketing / doanh thu thực: the cost chain's own figure
        a0, b0 = w.prev if w.prev else w.cur
        a1, b1 = w.cur
        l1, l0 = await data.cost_lines_pair(a1, b1, a0, b0, item_id)
        return cost_ratio_of(l1), (cost_ratio_of(l0) if w.prev else None)
    if metric == "cancelled_orders":  # Tổng quan's own row: Shopee's stored cancelled total
        o1 = await data.overview(*w.cur)
        o0 = await data.overview(*w.prev) if w.prev else {}
        return _cancelled_orders(o1), (_cancelled_orders(o0) if w.prev else None)
    if metric in LEDGER_METRICS:  # the profit ladder's figures (Tổng quan's own kpis)
        a0, b0 = w.prev if w.prev else w.cur
        a1, b1 = w.cur
        l1, l0 = await data.cost_lines_pair(a1, b1, a0, b0, item_id)
        return _ladder_value(metric, l1), (_ladder_value(metric, l0) if w.prev else None)
    if metric in MONEY_METRICS:
        o1 = await data.overview(*w.cur)
        o0 = await data.overview(*w.prev) if w.prev else {}
        key = {
            "profit": ("shop_profit", "profit"),
            "margin": ("shop_profit", "margin_pct"),
            "ads_spend": ("shop_metrics", "ad_spend"),
            "roas": ("shop_metrics", "ads_roas_placed"),
        }[metric]
        now = (o1.get(key[0]) or {}).get(key[1])
        before = (o0.get(key[0]) or {}).get(key[1]) if o0 else None
        if metric == "margin":
            now = None if now is None else now / 100
            before = None if before is None else before / 100
        return now, before
    now = metric_value(rows, metric, *w.cur)
    return now, (metric_value(rows, metric, *w.prev) if w.prev else None)


#: metrics `_total` reads from the shop's overview only (Tổng quan rows); a product has its own
#: profit / margin / ads / ROAS hoà vốn on the entity path (`entities.run_entity`)
_SHOP_ONLY = frozenset({"roas_break_even", "cancelled_orders", *MONEY_METRICS})


def default_metric(chain: str | None) -> str:
    return CHAIN_METRIC.get(chain or "", "gmv")


def _break_even(profit: dict[str, Any]) -> float | None:
    """The shop's ROAS hoà vốn as Tổng quan shows it (overview `profit.break_even_roas`)."""
    v = profit.get("break_even_roas")
    return None if v is None else float(v)
