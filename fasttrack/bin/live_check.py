#!/usr/bin/env python3
"""fasttrack/bin/live_check.py --all-shops | --shop ID [--shop ID2] --window 7d|28d [--out F]

After a deploy: do the headline numbers the dashboard shows (GMV, đơn, AOV, ads, profit, the three
margins) equal a direct READ ONLY SQL read of the stored facts for the same window? Every mismatch
is listed with its likely cause.

Reference (the stored layer the screens read; only columns with a writer, see SQL_DAILY):
- GMV and đơn = the Seller Centre shop totals (`platform_daily_metrics`, shop_overview, confirmed);
  with partial_daily totals and order lines covering the window, the stored line sums.
- Profit = the sum of the stored raw day profits. The three margins divide by the registry base
  `net_revenue_known` (registry.py margin_gross / margin_contribution / margin): the stored column
  of that name when every day has it, else `buyer_paid_known`, the column materialize writes for
  that component (metrics/components.py: net_revenue_known <- order_lines buyer_paid_known; the
  same known-order rule as shopee_profit.ladder.components_of).
- Biên lợi nhuận = profit / base. Biên gộp = (base - cogs - packaging) / base; Biên đóng góp =
  (base - cogs - packaging - fees - shipping_net) / base, each only when every day stores those
  components; otherwise UNVERIFIABLE naming the components no writer stores.
- R1 gate (`share_passes`): sum(detail.known_cost_gmv) / headline GMV, rounded 0.1, 70..100.

API side: in-process (default; the same service functions the routes call, at this checkout's
code, over `~/.juli-prod-ro.dsn` with READ ONLY transactions) or HTTP (`--base-url`, token in env
JULI_API_TOKEN, never printed). One window: end date (default yesterday, Asia/Ho_Chi_Minh), the same
dates for the API and the SQL; it is printed.

Tolerances: money +-1 đồng (profit: +0.5 per day, it sums stored rounded days), margins +-0.1 pp,
đơn exact. Exit 1 on a NEW mismatch only; one listed in `--baseline` (same shop, metric, cause)
prints PRE-EXISTING. Statuses: OK, MISMATCH, PRE-EXISTING, WITHHELD (R1), FALLBACK (partial_daily
totals, order lines stand in), UNVERIFIABLE (the stored layer cannot answer).
Output holds shop data: keep `--out` under $JULI_WORK_DIR/<batch>/live/ (default ~/Juli-AI-v2/work; on the VPS: ~/live-checks/).

W52 T3 (after every deploy, ON THE VPS, infra/scripts/live-check-vps.sh): `--summary-only --tag T`
prints only `LIVE_CHECK tag=T shops=N metrics=M new=X pre_existing=Y unverifiable=Z stale=S` (the public
Actions log); the table goes to `--out`, the API values to `--api-json`. `--baseline` reads a JSON
list or text lines `<shop label> | <metric key> | <cause>`; a report with new mismatches ends with
those lines ready to copy.

D364 (owner 2026-12-08): no hard-coded shops, never one shop. `--all-shops` discovers the shops
itself in a READ ONLY transaction (`shops`: every `is_active` shop of kind sample or real; sandbox
only with `--include-sandbox`), sample shops first (the screen walk reads index 0), then by id.
EG-4 (batch-1228-egress): `--rotate N` (with --all-shops) checks the sample and sandbox shops plus
`--real-per-deploy` (2) real shops, picked from the deploy number N so every real shop is covered
within ceil(R/2) deploys; the table notes list the rotated-out shops. Without `--rotate` every shop
is checked (the daily full sweep, a manual run).
Fewer than 2 discovered shops: refuse (exit 2, says why). A shop with no orders in the window is
listed `skipped (no data)`, never a mismatch. `--max-shops N` (default 50) caps the list, with a
note in the table. Discovered shops are labelled `<kind> <id prefix> (<platform>)` (VPS only).
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import os
import re
import sys
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("smoke_deploy", _HERE / "smoke_deploy.py")
assert _spec and _spec.loader
smoke = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("smoke_deploy", smoke)
_spec.loader.exec_module(smoke)

TOL_MONEY = Decimal(1)
TOL_PP = Decimal("0.1")
GATE_LOW, GATE_HIGH = Decimal(70), Decimal(100)  # percent, shop_profit.share_passes

#: (key, label, kind) kind: money | count | pp
METRICS = (
    ("gmv", "GMV", "money"),
    ("orders", "Đơn", "count"),
    ("aov", "AOV", "money"),
    ("ads", "Quảng cáo", "money"),
    ("profit", "Lợi nhuận ròng", "money"),
    ("margin_gross", "Biên gộp", "pp"),
    ("margin_contribution", "Biên đóng góp", "pp"),
    ("margin", "Biên lợi nhuận", "pp"),
)
_PROFIT_LEVEL = {"profit", "margin_gross", "margin_contribution", "margin"}
_MARGINS = {"margin_gross", "margin_contribution", "margin"}

#: D364 shop discovery: the kinds checked by default (sample first: the screen walk reads index 0)
DISCOVER_KINDS = ("sample", "real")
SANDBOX_KIND = "sandbox"
REAL_KIND = "real"
#: EG-4: a deploy reads the sample and sandbox shops plus this many real shops (`--rotate`).
DEFAULT_REAL_PER_DEPLOY = 2
MIN_SHOPS = 2
DEFAULT_MAX_SHOPS = 50
SKIPPED_NO_DATA = "skipped (no data)"
#: GAP-live-check-real-shop (S1 D684): the default end is the latest day the chain built, up to
#: yesterday (VN); a latest built day more than this many days before yesterday is a stuck chain.
CHAIN_STALE_DAYS = 2
NO_REAL_SHOP = "no-real-shop-comparable"
CHAIN_STALE = "chain-stale"

OK, MISMATCH, WITHHELD = "OK", "MISMATCH", "WITHHELD"
PRE_EXISTING = "PRE-EXISTING"  # a mismatch the baseline already lists: shown, never fails
FALLBACK = "FALLBACK"  # partial_daily totals, order lines stand in (loaders / compute.py)
UNVERIFIABLE = "UNVERIFIABLE"  # the stored layer cannot answer: not a mismatch
#: stored day-row columns this check reads. The first group has a writer (materialize.py); the
#: ladder group exists on shop_metrics_daily (migration 140) and is used only when every day of the
#: window stores it (no writer yet: NULL, so the margins it feeds are UNVERIFIABLE).
SQL_DAILY = (
    "gmv", "orders", "ads_spend", "profit", "buyer_paid_known", "line_gmv", "line_orders",
)  # fmt: skip
#: the registry's ladder components per margin (registry.py gross_profit / contribution)
LADDER_COMPONENTS: dict[str, tuple[str, ...]] = {
    "margin_gross": ("cogs", "packaging"),
    "margin_contribution": ("cogs", "packaging", "fees", "shipping_net"),
}


@dataclass(frozen=True)
class Window:
    start: date
    end: date

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def text(self) -> str:
        return f"{self.start}..{self.end} ({self.days} days, Asia/Ho_Chi_Minh)"


def window_of(spec: str, end: date | None = None) -> Window:
    n = {"7d": 7, "28d": 28}.get(spec)
    if n is None:
        raise ValueError("window must be 7d or 28d")
    end = end or smoke.yesterday_vn()
    return Window(end - timedelta(days=n - 1), end)


def shop_window(win: Window, built: list[date]) -> tuple[Window | None, list[date], bool]:
    """The window ended at the shop's last built day (a `shop_metrics_daily` row).

    Just after VN midnight the end day is not built yet; comparing it would be a false failure.
    Returns (window or None when no day is built, the unbuilt days after it, stale). `stale` is
    True when the last built day is 2+ days behind the end (not the just-after-midnight case).
    """
    days = sorted(d for d in built if win.start <= d <= win.end)
    if not days:
        return None, [], False
    last = days[-1]
    gap = (win.end - last).days
    unbuilt = [last + timedelta(days=i) for i in range(1, gap + 1)]
    return (win if gap == 0 else Window(win.start, last)), unbuilt, gap >= 2


@dataclass
class Check:
    metric: str
    label: str
    api: Decimal | None
    sql: Decimal | None
    status: str
    cause: str = ""


@dataclass
class ShopResult:
    name: str
    checks: list[Check] = field(default_factory=list)
    skipped: str = ""  # a reason (SKIPPED_NO_DATA): the shop was listed, not compared
    #: days after the shop's last built day, left out of the comparison (UNVERIFIABLE, not MISMATCH)
    unverifiable_days: list[date] = field(default_factory=list)
    #: the last built day is 2+ days behind the window end: a Connector stall, counted, never fails
    stale: bool = False
    real: bool = False  # a discovered shop of kind real (D364: at least one must be compared)

    @property
    def mismatches(self) -> list[Check]:
        return [c for c in self.checks if c.status == MISMATCH]


# ------------------------------------------------------------------ reference from SQL rows
def _d(v: Any) -> Decimal | None:
    return None if v is None else Decimal(str(v))


def reference_from_rows(
    platform: dict[str, Any], daily: dict[str, Any], win: Window, shop_platform: str = ""
) -> dict[str, Any]:
    """Expected values from the stored layer the screens read. Missing stays None, never 0.

    - GMV / đơn: the platform shop totals (T8). With partial_daily totals (fewer total days than
      the window) and the order lines covering every day, the dashboard stands the line sums in
      (`loaders` + `compute.py`): the reference is then the stored line sums.
    - Profit: the sum of the stored raw day profits (`shop_profit_raw`, what `materialize` writes).
    - Margins on the registry base `net_revenue_known` (:func:`margin_base`); gross and
      contribution from the stored ladder components when every profit day has them, else the
      missing component names in ``ladder_missing`` (UNVERIFIABLE, never a guessed number).
    - R1 gate (`share_passes`): sum(detail.known_cost_gmv) / headline GMV rounded to 0.1, 70..100.
    """
    wd = win.days
    p_days = int(platform.get("days") or 0)
    gmv, orders = (_d(platform.get("gmv")), _d(platform.get("orders"))) if p_days else (None, None)
    line_days = int(daily.get("line_days") or 0)
    partial = 0 < p_days < wd
    lines_stand_in = (partial or p_days == 0) and line_days == wd
    stored_orders = _d(daily.get("line_orders"))
    recount = _d(daily.get("recount_orders"))
    # B7 (TikTok only: no Seller Centre totals; the headline is the analytics, the line basis is the
    # paid order lines): a shop with 0 platform days compares the API with a RECOUNT of its
    # order lines under the sales rule, and a stored line_orders that differs from the recount
    # is stale (a day built before the lines last changed).
    recounted = shop_platform == "tiktok" and p_days == 0 and recount is not None
    # LC step 1 (D489): like for like. The stored line_orders is built from the sale lines (paid and
    # NOT cancelled, counts_in_product_sales), so it is compared with that recount, never with the
    # headline recount that keeps paid-then-cancelled orders. And a day is only stale when a line
    # was written after its built_at (otherwise the gap is a basis difference, not an old build).
    sale_recount = _d(daily.get("recount_sale_orders"))
    lines_after_build = int(daily.get("lines_after_build") or 0)
    stale = (
        recounted
        and stored_orders is not None
        and sale_recount is not None
        and stored_orders != sale_recount
        and lines_after_build > 0
    )
    per_day = (
        partial
        and daily.get("missing_line_days") is not None
        and int(daily["missing_line_days"]) == wd - p_days
    )
    rule = "rule_basis" in daily  # M185: the per-day read (sql_rows) is there
    if rule:
        # M185 one-GMV rule, the dashboard's own function (metrics.gmv_window, via sql_rows): per
        # day Seller Centre, else the day's sale lines (cancelled in), else the window is unknown
        gmv, orders = _d(daily.get("rule_gmv")), _d(daily.get("rule_orders"))
    elif per_day:
        # B8 (A14): ONE or more days lack Seller Centre totals. The Seller Centre days compare with
        # the Seller Centre totals and only the missing days with the order lines (the dashboard
        # sums per day: loaders / compute.py), never the whole window swapped to line sums.
        gmv = (gmv or Decimal(0)) + (_d(daily.get("missing_line_gmv")) or Decimal(0))
        orders = (orders or Decimal(0)) + (_d(daily.get("missing_line_orders")) or Decimal(0))
    elif lines_stand_in:
        gmv, orders = _d(daily.get("line_gmv")), stored_orders
        if recounted:
            orders = recount
    tolerated = None
    if recounted:  # the documented definitions only: see :func:`tolerated_orders`
        tolerated = tolerated_orders(_d(daily.get("cancelled_unpaid_orders")))
    ref: dict[str, Any] = {
        "gmv": gmv,
        "orders": orders,
        "aov": None if not orders or gmv is None else gmv / orders,
        "ads": _d(daily.get("ads_spend")),
        "platform_days": p_days,
        "daily_days": int(daily.get("days") or 0),
        "window_days": wd,
        # D490: for a TikTok shop (no Seller Centre totals) the paid order lines ARE the headline
        # basis, so they never "stand in": GMV / đơn / AOV compare as OK, not FALLBACK
        "fallback": False
        if recounted
        else (
            (daily.get("rule_basis") in ("mixed", "lines"))
            if rule
            else ((lines_stand_in or per_day) and partial)
        ),
        "gmv_rule_basis": daily.get("rule_basis"),
        "per_day_fallback": per_day,
        "lines_basis": recounted,
        "line_days": line_days,
        "stale_lines": stale,
        "stored_line_orders": stored_orders,
        "recount_orders": recount,
        "recount_sale_orders": sale_recount,
        "lines_after_build": lines_after_build,
        "tolerated_orders": tolerated,
        "profit": None,
        "margin_gross": None,
        "margin_contribution": None,
        "margin": None,
        "margin_base": None,
        "ladder_missing": {},
    }
    if int(daily.get("profit_days") or 0) > 0:
        profit = _d(daily.get("profit"))
        ref["profit"] = profit
        base_col, base = margin_base(daily)
        ref["margin_base"] = base_col
        if profit is not None and base and base > 0:
            ref["margin"] = profit / base * 100
        for mid, comps in LADDER_COMPONENTS.items():
            missing = [c for c in comps if not _stored_every_day(daily, c)]
            if missing:
                ref["ladder_missing"][mid] = missing
            elif base and base > 0:
                cost = sum((_d(daily.get(c)) or Decimal(0) for c in comps), Decimal(0))
                ref[mid] = (base - cost) / base * 100
    # the gate
    ref["gate_unverifiable"] = int(daily.get("key_days") or 0) < int(daily.get("days") or 0)
    known = _d(daily.get("known_cost_gmv"))
    share = None
    if not ref["gate_unverifiable"] and known is not None and gmv and gmv > 0:
        share = (known * 100 / gmv).quantize(Decimal("0.1"))
    ref["share_pct"] = share
    ref["gated"] = (not ref["gate_unverifiable"]) and (
        share is None or not (GATE_LOW <= share <= GATE_HIGH)
    )
    return ref


#: day-boundary slack of the lines basis: TikTok's analytics day and the order create-time day
#: can put one order on different sides of midnight (GMT+7).
BOUNDARY_ORDERS = 1


def tolerated_orders(cancelled_unpaid: Decimal | None) -> int:
    """B7 tolerance rule (explicit, never wider): the API headline (TikTok analytics) may differ
    from the paid-lines recount by the orders cancelled before payment (they have no paid line by
    definition, so the lines basis leaves them out) plus :data:`BOUNDARY_ORDERS` for the day
    boundary. Any larger gap is a real gap and fails. Money follows: the tolerated orders at the
    window's average order value (:func:`_tol`)."""
    return int(cancelled_unpaid or 0) + BOUNDARY_ORDERS


def _stored_every_day(daily: dict[str, Any], col: str) -> bool:
    """The column is stored (non-NULL) on every day row of the window."""
    days = int(daily.get("days") or 0)
    return days > 0 and int(daily.get(f"{col}_days") or 0) == days


def margin_base(daily: dict[str, Any]) -> tuple[str, Decimal | None]:
    """The registry's margin denominator ``net_revenue_known``: its own column when every day
    stores it, else ``buyer_paid_known`` (the column materialize writes for that component)."""
    if _stored_every_day(daily, "net_revenue_known"):
        return "net_revenue_known", _d(daily.get("net_revenue_known"))
    return "buyer_paid_known", _d(daily.get("buyer_paid_known"))


# ------------------------------------------------------------------ API side
def api_values(overview: dict[str, Any], split: dict[str, Any]) -> dict[str, Decimal | None]:
    """The dashboard's figures out of the overview and channel-split payloads."""
    strip = overview.get("kpi_strip") or {}
    kp = split.get("kpis") or {}

    def val(x: Any) -> Decimal | None:
        return None if x is None else Decimal(str(x))

    return {
        "gmv": val((strip.get("gmv") or {}).get("value")),
        "orders": val((strip.get("orders") or {}).get("value")),
        "aov": val((strip.get("aov") or {}).get("value")),
        "ads": val(kp.get("cost_ads")),
        "profit": val(kp.get("profit")),
        "margin_gross": val(kp.get("margin_gross_pct")),
        "margin_contribution": val(kp.get("margin_contribution_pct")),
        "margin": val(kp.get("margin_pct")),
    }


# ------------------------------------------------------------------ comparison
def _tol(kind: str, metric: str, ref: dict[str, Any]) -> Decimal:
    if metric == "profit":  # a sum of per-day rounded stored values: up to 0.5 đồng per day
        return TOL_MONEY + Decimal("0.5") * ref["window_days"]
    return {"money": TOL_MONEY, "count": Decimal(0), "pp": TOL_PP}[kind]


def _lines_band(metric: str, ref: dict[str, Any]) -> tuple[Decimal, Decimal]:
    """B7 one-sided band of ``api - recount`` for a TikTok lines-basis shop: the API may be ABOVE
    the paid-lines recount by the orders cancelled before payment plus the day boundary
    (:func:`tolerated_orders`), and BELOW it by the day boundary only. Money and AOV follow at
    the window's average order value."""
    hi, lo = Decimal(ref["tolerated_orders"]), Decimal(BOUNDARY_ORDERS)
    if metric == "orders":
        return -lo, hi
    orders = ref.get("orders")
    if not orders:
        return -TOL_MONEY, TOL_MONEY
    avg = (ref.get("gmv") or Decimal(0)) / orders
    scale = Decimal(1) if metric == "gmv" else 1 / orders
    return -(TOL_MONEY + lo * avg * scale), TOL_MONEY + hi * avg * scale


def _metric_band(metric: str, ref: dict[str, Any]) -> tuple[Decimal, Decimal]:
    """The accepted ``api - reference`` band of gmv / orders: the one-sided lines band for a TikTok
    lines-basis shop, else the plain tolerance."""
    if ref.get("lines_basis"):
        return _lines_band(metric, ref)
    tol = _tol("count" if metric == "orders" else "money", metric, ref)
    return -tol, tol


def aov_passes(api: dict[str, Decimal | None], ref: dict[str, Any]) -> bool | None:
    """B8 (A14): AOV = GMV / đơn, so when GMV and đơn both pass it passes too. Its band is derived
    from both: the extreme ratios of (reference GMV + GMV band) / (reference đơn + đơn band), with
    the money tolerance for display rounding. None when GMV or đơn does not pass (or is missing):
    the plain AOV rule then applies, and the AOV follows the failing parent."""
    g, o, big_g, big_o = api.get("gmv"), api.get("orders"), ref.get("gmv"), ref.get("orders")
    if None in (g, o, big_g, big_o, api.get("aov")) or not big_o:
        return None
    gl, gh = _metric_band("gmv", ref)
    ol, oh = _metric_band("orders", ref)
    if not (gl <= g - big_g <= gh and ol <= o - big_o <= oh):
        return None
    corners = [(big_g + dg) / (big_o + do) for dg in (gl, gh) for do in (ol, oh) if big_o + do > 0]
    if not corners:
        return None
    a = api["aov"]
    return min(corners) - TOL_MONEY <= a <= max(corners) + TOL_MONEY


def likely_cause(
    metric: str, kind: str, api: Decimal | None, sql: Decimal | None, ref: dict[str, Any]
) -> str:
    if api is None and sql is not None:
        return "missing vs zero: the API shows no value (gated or no data) while SQL has one"
    if sql is None and api is not None:
        return "missing vs zero: SQL has no stored row for the window but the API shows a value"
    if api is None or sql is None:
        return ""
    diff = api - sql
    if metric in ("gmv", "orders", "aov"):
        if ref.get("stale_lines") and metric in ("orders", "gmv", "aov"):
            return (
                f"stale: stored line_orders {ref['stored_line_orders']} != recount "
                f"{ref['recount_sale_orders']} of the sale lines ({ref['lines_after_build']} "
                "lines written after the day was built: rebuild_outdated)"
            )
        if ref.get("lines_basis"):
            return (
                "basis: platform day figure (TikTok analytics) vs paid order lines; the gap "
                f"exceeds the {ref.get('tolerated_orders')} orders the definitions explain "
                "(cancelled before payment, day boundary)"
            )
        if (
            ref["platform_days"] < ref["window_days"]
            and not ref["fallback"]
            and ref.get("line_days", 0) < ref["window_days"]
        ):
            return (
                f"coverage: SQL has platform totals for {ref['platform_days']} of "
                f"{ref['window_days']} days and the order lines do not cover the window"
            )
        if metric != "aov" and sql and abs(diff) / abs(sql) < Decimal("0.5") and diff:
            per_day = sql / ref["window_days"]
            if per_day and abs(abs(diff) - per_day) / per_day < Decimal("0.35"):
                return "window/time zone: the difference is about one day of the average"
        if metric == "aov":
            return "follows gmv / đơn above (AOV = GMV / đơn); else rounding"
        return "source: the API reads another basis than the stored totals / line sums"
    if ref["daily_days"] < ref["window_days"]:
        return f"coverage: stored daily rows for {ref['daily_days']} of {ref['window_days']} days"
    if metric == "ads":
        return "ads resolver: stored ads_spend vs the API's one resolver (registry §5)"
    return "stored day profits differ from the window's figure (per-day vs window ads share)"


def compare(api: dict[str, Decimal | None], ref: dict[str, Any]) -> list[Check]:
    out: list[Check] = []
    for key, label, kind in METRICS:
        a, s = api.get(key), ref.get(key)

        def add(status: str, cause: str = "") -> None:
            out.append(Check(key, label, a, s, status, cause))

        if key in _PROFIT_LEVEL:
            if ref["gate_unverifiable"]:
                add(UNVERIFIABLE, "stored rows lack known_cost_gmv (built before ROWS_VERSION 5)")
                continue
            if ref["gated"]:  # R1: the known-cost share is outside 70-100 %
                if a is None:
                    add(WITHHELD, "R1 gate: known-cost share outside 70-100 %")
                else:
                    add(MISMATCH, "R1 gate: the API shows a value the gate withholds")
                continue
            missing = ref.get("ladder_missing", {}).get(key)
            if missing:
                add(UNVERIFIABLE, "no stored writer for " + ", ".join(missing))
                continue
        if a is None and s is None:
            add(OK, "both empty")
        elif a is None or s is None:
            add(MISMATCH, likely_cause(key, kind, a, s, ref))
        elif key == "orders" and ref.get("stale_lines"):
            add(MISMATCH, likely_cause(key, kind, a, s, ref))
        elif key == "aov" and aov_passes(api, ref):
            if ref["fallback"]:
                add(FALLBACK, "FALLBACK (partial_daily, lines stand in)")
            else:
                add(OK, "" if a == s else "follows gmv and đơn (both pass)")
        elif ref.get("lines_basis") and key in ("gmv", "orders", "aov"):
            low, high = _lines_band(key, ref)
            if low <= a - s <= high:
                add(
                    OK,
                    ""
                    if a == s
                    else "within the documented definitions (cancelled before "
                    "payment, day boundary)",
                )
            else:
                add(MISMATCH, likely_cause(key, kind, a, s, ref))
        elif abs(a - s) <= _tol(kind, key, ref):
            if ref["fallback"] and key in ("gmv", "orders", "aov"):
                add(FALLBACK, "FALLBACK (partial_daily, lines stand in)")
            elif key in _MARGINS and ref.get("margin_base"):
                add(OK, f"÷ {ref['margin_base']}")
            else:
                add(OK)
        else:
            add(MISMATCH, likely_cause(key, kind, a, s, ref))
    return out


# ------------------------------------------------------------------ baseline
def baseline_of(results: list[ShopResult]) -> list[dict[str, str]]:
    """The mismatches (new and already-baselined) as plain records: shop, metric, cause."""
    return [
        {"shop": r.name, "metric": c.metric, "cause": c.cause}
        for r in results
        for c in r.checks
        if c.status in (MISMATCH, PRE_EXISTING)
    ]


def apply_baseline(results: list[ShopResult], baseline: list[dict[str, str]]) -> None:
    """A mismatch whose (shop, metric, cause) is in the baseline becomes PRE-EXISTING."""
    known = {(b["shop"], b["metric"], b["cause"]) for b in baseline}
    for r in results:
        for c in r.checks:
            if c.status == MISMATCH and (r.name, c.metric, c.cause) in known:
                c.status = PRE_EXISTING


BASELINE_SEP = " | "
BASELINE_HEADER = "# baseline lines (append one to baseline.txt to accept that mismatch)"


def baseline_line(shop: str, metric: str, cause: str) -> str:
    """One text-baseline line: `<shop label> | <metric key> | <cause>` (the report prints them)."""
    return BASELINE_SEP.join((shop, metric, cause))


def parse_baseline_text(text: str) -> list[dict[str, str]]:
    """The text baseline (W52 T3c, `~/live-checks/baseline.txt` on the VPS): one accepted mismatch
    per line, `<shop label> | <metric key> | <cause>`, exactly as the report's baseline lines print
    them; blank lines and `#` comments are skipped. A JSON list (the --write-baseline format) is
    read as before."""
    import json

    if text.lstrip().startswith("["):
        return list(json.loads(text))
    out: list[dict[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(BASELINE_SEP, 2)
        if len(parts) != 3:
            raise ValueError(f"baseline line is not '<shop> | <metric> | <cause>': {line[:80]}")
        shop, metric, cause = (x.strip() for x in parts)
        out.append({"shop": shop, "metric": metric, "cause": cause})
    return out


def read_baseline(path: Path | None) -> list[dict[str, str]]:
    if path is None or not Path(path).exists():
        return []
    return parse_baseline_text(Path(path).read_text())


def write_baseline(path: Path, results: list[ShopResult]) -> None:
    import json

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(baseline_of(results), indent=2, ensure_ascii=False) + "\n")


def exit_code(results: list[ShopResult]) -> int:
    """1 only for a NEW mismatch; PRE-EXISTING ones do not fail."""
    return 1 if any(r.mismatches for r in results) else 0


def _fmt(v: Decimal | None, kind: str) -> str:
    if v is None:
        return "—"
    return f"{v:,.1f} pp" if kind == "pp" else f"{v:,.0f}"


def render(
    win: Window, results: list[ShopResult], mode: str, notes: list[str] | None = None
) -> str:
    lines = [f"window {win.text()} | mode {mode}"]
    lines += [f"note: {n}" for n in notes or ()]
    for r in results:
        if r.skipped:
            lines.append(f"-- {r.name}: {r.skipped}")
            continue
        lines.append(f"-- {r.name}")
        if r.unverifiable_days:
            tag = "stale, " if r.stale else ""
            lines.append(
                f"  {tag}unverifiable days "
                + ", ".join(str(d) for d in r.unverifiable_days)
                + " (not built yet, not compared)"
            )
        for c, (_, _, kind) in zip(r.checks, METRICS, strict=True):
            lines.append(
                f"  {c.label:16} api={_fmt(c.api, kind):>18} sql={_fmt(c.sql, kind):>18} "
                f"{c.status:12} {c.cause}"
            )
    new = sum(len(r.mismatches) for r in results)
    old = sum(c.status == PRE_EXISTING for r in results for c in r.checks)
    total = sum(len(r.checks) for r in results)
    if new:  # copy-ready lines for ~/live-checks/baseline.txt; the counts line stays last
        lines.append(BASELINE_HEADER)
        lines += [baseline_line(r.name, c.metric, c.cause) for r in results for c in r.mismatches]
    lines.append(
        f"LIVE_CHECK window={win.start}..{win.end} shops={len(results)} metrics={total} "
        f"new={new} pre_existing={old} tolerance=money1/pp0.1/orders0 mode={mode}"
    )
    return "\n".join(lines)


def counts(results: list[ShopResult]) -> dict[str, int]:
    """The only numbers the public deploy log may show (W52 T3b)."""
    checks = [c for r in results for c in r.checks]
    return {
        "shops": len(results),
        "metrics": len(checks),
        "new": sum(c.status == MISMATCH for c in checks),
        "pre_existing": sum(c.status == PRE_EXISTING for c in checks),
        "unverifiable": sum(c.status == UNVERIFIABLE for c in checks),
        "stale": sum(r.stale for r in results),
        "real": sum(1 for r in results if r.real and compared(r)),
    }


#: statuses that put an API value next to a stored one (WITHHELD and UNVERIFIABLE do not)
_COMPARED = frozenset((OK, MISMATCH, PRE_EXISTING, FALLBACK))


def compared(r: ShopResult) -> bool:
    """GAP-live-check-real-shop (verify F2): the shop was really compared: not skipped, and at least
    one metric set a value (API or stored) against the other. A shop whose every metric is
    withheld, unverifiable or empty on both sides does not count toward `real=`."""
    return not r.skipped and any(
        c.status in _COMPARED and (c.api is not None or c.sql is not None) for c in r.checks
    )


_TAG_SAFE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


def summary_line(tag: str, results: list[ShopResult], *, real: bool = False) -> str:
    """`LIVE_CHECK tag=<tag> shops=N metrics=M new=X pre_existing=Y unverifiable=Z stale=S`: counts
    only, no window dates, no shop label, no value (it is printed in a PUBLIC Actions log). With
    `real` (discovered shops, whose kind is known) it ends ` real=R`: the real shops compared."""
    if not _TAG_SAFE.match(tag):
        raise ValueError("tag must be [A-Za-z0-9._-]")
    n = counts(results)
    return (
        f"LIVE_CHECK tag={tag} shops={n['shops']} metrics={n['metrics']} new={n['new']} "
        f"pre_existing={n['pre_existing']} unverifiable={n['unverifiable']} stale={n['stale']}"
        + (f" real={n['real']}" if real else "")
    )


def api_json(win: Window, results: list[ShopResult]) -> dict[str, Any]:
    """The API side per shop, for the screen walk (W52 T6) to compare with what the screen shows.
    Written ON THE VPS only (`--api-json`); never printed."""
    return {
        "window": {"start": str(win.start), "end": str(win.end)},
        "shops": [
            {
                "label": r.name,
                "skipped": bool(r.skipped),
                "values": {
                    **{m: None for m, _, _ in METRICS},
                    **{c.metric: (None if c.api is None else str(c.api)) for c in r.checks},
                },
            }
            for r in results
        ],
    }


# ------------------------------------------------------------------ data access
async def sql_rows(session: Any, shop: uuid.UUID, platform: str, win: Window) -> tuple[dict, dict]:
    from sqlalchemy import text

    p = {"s": shop, "a": win.start, "b": win.end}
    plat = (
        (
            await session.execute(
                text(
                    "select sum(gmv) gmv, sum(orders) orders, count(distinct day) days "
                    "from platform_daily_metrics where shop_id=:s and platform=:p and "
                    "dataset='shop_overview' and stream='total' and segment='all' and "
                    "order_type='confirmed' and day between :a and :b"
                ),
                {**p, "p": platform},
            )
        )
        .mappings()
        .one()
    )
    daily = (
        (
            await session.execute(
                text(
                    "select sum(gmv) gmv, sum(orders) orders, sum(ads_spend) ads_spend, "
                    "sum(profit) profit, sum(buyer_paid_known) buyer_paid_known, "
                    "sum(line_gmv) line_gmv, sum(line_orders) line_orders, "
                    "sum((detail->>'known_cost_gmv')::numeric) known_cost_gmv, "
                    "count(*) filter (where detail->>'known_cost_gmv' is not null) key_days, "
                    "sum(net_revenue_known) net_revenue_known, sum(cogs) cogs, "
                    "sum(packaging) packaging, sum(fees) fees, sum(shipping_net) shipping_net, "
                    "count(net_revenue_known) net_revenue_known_days, count(cogs) cogs_days, "
                    "count(packaging) packaging_days, count(fees) fees_days, "
                    "count(shipping_net) shipping_net_days, "
                    "count(line_gmv) line_days, count(profit) profit_days, count(*) days "
                    "from shop_metrics_daily where shop_id=:s and order_type='confirmed' "
                    "and day between :a and :b"
                ),
                p,
            )
        )
        .mappings()
        .one()
    )
    # B8 (A14): the stored line sums of the days WITHOUT Seller Centre totals (per-day fallback)
    missing = (
        (
            await session.execute(
                text(
                    "select sum(line_gmv) missing_line_gmv, sum(line_orders) missing_line_orders, "
                    "count(line_gmv) missing_line_days from shop_metrics_daily "
                    "where shop_id=:s and order_type='confirmed' and day between :a and :b "
                    "and day not in (select day from platform_daily_metrics where shop_id=:s "
                    "and platform=:p and dataset='shop_overview' and stream='total' and "
                    "segment='all' and order_type='confirmed' and day between :a and :b)"
                ),
                {**p, "p": platform},
            )
        )
        .mappings()
        .one()
    )
    # B7: the sales rule recounted straight from order_lines (paid line, qty > 0, no refund
    # status; compute.line_orders), and the orders cancelled before payment (no paid line)
    recount = (
        (
            await session.execute(
                text(
                    "select count(distinct order_ref) filter (where paid_at is not null and "
                    "qty > 0 and (status is null or status not in "
                    "('returned','refunded_accepted','refunded_not_received'))) recount_orders, "
                    "count(distinct order_ref) filter (where paid_at is not null and "
                    "qty > 0 and status is distinct from 'cancelled' and (status is null or "
                    "status not in ('returned','refunded_accepted','refunded_not_received'))) "
                    "recount_sale_orders, "
                    "count(distinct order_ref) filter (where paid_at is null and "
                    "status = 'cancelled') cancelled_unpaid_orders "
                    "from order_lines where shop_id=:s and platform=:p and day between :a and :b"
                ),
                {**p, "p": platform},
            )
        )
        .mappings()
        .one()
    )
    # LC step 1: lines written after their day was built (the only honest "stale")
    after = (
        (
            await session.execute(
                text(
                    "select count(*) lines_after_build from order_lines ol join "
                    "shop_metrics_daily m on m.shop_id = ol.shop_id and m.day = ol.day and "
                    "m.order_type='confirmed' where ol.shop_id=:s and ol.platform=:p and "
                    "ol.day between :a and :b and ol.updated_at > m.built_at"
                ),
                {**p, "p": platform},
            )
        )
        .mappings()
        .one()
    )
    rule = await gmv_rule_rows(session, shop, platform, win)
    return dict(plat), {**dict(daily), **dict(recount), **dict(missing), **dict(after), **rule}


async def gmv_rule_rows(session: Any, shop: uuid.UUID, platform: str, win: Window) -> dict:
    """M185: the window's GMV / đơn by the dashboard's one rule (``metrics.gmv_window``) from the
    per-day Seller Centre rows (``loaders.order_day`` decides a counted day) and the per-day
    order lines (non-cancelled sale lines), never a second SQL rule."""
    from types import SimpleNamespace

    from sqlalchemy import text

    from juli_backend.services.metrics.gmv_window import DayFigure, gmv_window, span_days
    from juli_backend.services.shopee_analytics.loaders import order_day

    p = {"s": shop, "p": platform, "a": win.start, "b": win.end}
    sc_rows = (
        await session.execute(
            text(
                "select day, gmv, orders, visitors, clicks from platform_daily_metrics "
                "where shop_id=:s and platform=:p and dataset='shop_overview' and "
                "stream='total' and segment='all' and order_type='confirmed' "
                "and day between :a and :b"
            ),
            p,
        )
    ).mappings()
    sc: dict[date, DayFigure] = {}
    for r in sc_rows:
        got = order_day(SimpleNamespace(**dict(r)))
        if got is not None:
            sc[r["day"]] = DayFigure(*got)
    ol_rows = (
        await session.execute(
            text(
                "select day, sum(deal_price * qty) filter (where paid_at is not null and qty > 0 "
                "and (status is null or status not in "
                "('returned','refunded_accepted','refunded_not_received'))) gmv, "
                "count(distinct order_ref) filter (where paid_at is not null and qty > 0 "
                "and (status is null or status not in "
                "('returned','refunded_accepted','refunded_not_received'))) orders "
                "from order_lines where shop_id=:s and platform=:p and day between :a and :b "
                "group by day"
            ),
            p,
        )
    ).mappings()
    lines: dict[date, DayFigure] = {}
    cover: set[date] = set()
    for r in ol_rows:
        cover.add(r["day"])
        if r["orders"]:
            lines[r["day"]] = DayFigure(_d(r["gmv"]) or Decimal(0), Decimal(r["orders"]))
    span = (
        (
            await session.execute(
                text(
                    "select min(day) first_day, max(day) last_day from order_lines "
                    "where shop_id=:s and platform=:p"
                ),
                p,
            )
        )
        .mappings()
        .one()
    )
    if span["first_day"] is not None:
        lo, hi = max(span["first_day"], win.start), min(span["last_day"], win.end)
        cover |= set(span_days(lo, hi))
    gw = gmv_window(span_days(win.start, win.end), sc, lines, cover)
    return {"rule_gmv": gw.gmv, "rule_orders": gw.orders, "rule_basis": gw.basis}


async def in_process_api(
    session: Any, shop: uuid.UUID, platform: str, win: Window
) -> dict[str, Decimal | None]:
    from juli_backend.services.shopee_analytics import channel_split, queries

    args = {"period": "custom", "start": win.start, "end": win.end}
    ov = await queries.overview(session, shop, platform=platform, **args)
    sp = await channel_split.channel_split(
        session, shop, product_id=None, platform=platform, **args
    )
    return api_values(_plain(ov), _plain(sp))


def _plain(x: Any) -> Any:
    import json

    return json.loads(json.dumps(x, default=str))


async def http_api(base_url: str, shop: str, token: str, win: Window) -> dict[str, Decimal | None]:
    import httpx

    q = {"period": "custom", "from": str(win.start), "to": str(win.end)}
    async with httpx.AsyncClient(
        base_url=base_url,
        headers={"Authorization": f"Bearer {token}", "X-Shop-Id": shop},
        timeout=120,
    ) as c:
        ov = await c.get("/demo/shopee/overview", params=q)
        ov.raise_for_status()
        sp = await c.get("/demo/shopee/channel-split", params=q)
        sp.raise_for_status()
    return api_values(ov.json(), sp.json())


@dataclass(frozen=True)
class Shop:
    """One shop to check: from discovery (`--all-shops`) or a `--shop` id."""

    id: uuid.UUID
    label: str
    platform: str | None = None  # None: read from `shops` in the shop's own transaction
    kind: str = ""  # discovered shops only


class TooFewShops(Exception):
    """Discovery found fewer than MIN_SHOPS shops: the check refuses to run (D364)."""


def discovery_kinds(include_sandbox: bool) -> tuple[str, ...]:
    return DISCOVER_KINDS + ((SANDBOX_KIND,) if include_sandbox else ())


def _label(row: dict[str, Any]) -> str:
    return f"{row['kind']} {str(row['id'])[:8]} ({row['platform']})"


def rotate_rows(
    rows: list[dict[str, Any]],
    rotation: int | None,
    per: int = DEFAULT_REAL_PER_DEPLOY,
    with_data: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """EG-4: (checked, rotated out). Every non-real shop (sample, sandbox) is always checked; of the
    real shops, sorted by id, `per` consecutive ones starting at `rotation * per` (wrapping), so
    all R real shops are covered within ceil(R / per) consecutive rotation numbers. No rotation,
    or no more real shops than `per`: nothing is rotated out.

    GAP-live-check-real-shop: with `with_data` (the real shop ids with an order in the window)
    the rotation runs over those only, so a deploy never picks two shops with nothing to compare;
    the real shops without data are left out (the caller notes them)."""
    real = sorted((r for r in rows if r["kind"] == REAL_KIND), key=lambda r: str(r["id"]))
    if rotation is not None and with_data is not None:
        rows = [r for r in rows if r["kind"] != REAL_KIND or str(r["id"]) in with_data]
        real = [r for r in real if str(r["id"]) in with_data]
    if rotation is None or len(real) <= per:
        return list(rows), []
    start = (rotation * per) % len(real)
    chosen = {str(real[(start + i) % len(real)]["id"]) for i in range(per)}
    kept = [r for r in rows if r["kind"] != REAL_KIND or str(r["id"]) in chosen]
    return kept, [r for r in real if str(r["id"]) not in chosen]


def pick_shops(
    rows: list[dict[str, Any]],
    kinds: tuple[str, ...],
    max_shops: int,
    rotation: int | None = None,
    per: int = DEFAULT_REAL_PER_DEPLOY,
    with_data: set[str] | None = None,
) -> tuple[list[Shop], list[str]]:
    """The discovered rows (id, kind, platform; already active and of `kinds`) in check order:
    kind order of `kinds` (sample first), then id. Returns the shops and the table notes.
    Raises TooFewShops below MIN_SHOPS; caps at `max_shops` with a note. With `rotation` (EG-4)
    only `per` real shops are checked; the note lists the others as rotated out."""
    rank = {k: i for i, k in enumerate(kinds)}
    found = sorted(
        (r for r in rows if r["kind"] in rank), key=lambda r: (rank[r["kind"]], str(r["id"]))
    )
    if len(found) < MIN_SHOPS:
        raise TooFewShops(
            f"refusing to run: discovery found {len(found)} active shop(s) of kind "
            f"{', '.join(kinds)}; the live check needs at least {MIN_SHOPS} (D364)"
        )
    notes = [f"discovered {len(found)} active shop(s) of kind {', '.join(kinds)}"]
    if rotation is not None and with_data is not None:
        no_data = [r for r in found if r["kind"] == REAL_KIND and str(r["id"]) not in with_data]
        if no_data:
            notes.append(
                "no data in window (not rotated in): " + ", ".join(_label(r) for r in no_data)
            )
    found_rows, out_rows = rotate_rows(found, rotation, per, with_data)
    if out_rows:
        n_real = sum(1 for r in found_rows if r["kind"] == REAL_KIND) + len(out_rows)
        notes.append(
            f"rotation {rotation}: checked {n_real - len(out_rows)} of {n_real} real shop(s); "
            f"rotated out: {', '.join(_label(r) for r in out_rows)}"
        )
    found = found_rows
    if len(found) > max_shops:
        notes.append(
            f"capped: checked the first {max_shops} of {len(found)} discovered shops "
            f"(--max-shops {max_shops}); the rest were not checked"
        )
        found = found[:max_shops]
    shops = [
        Shop(uuid.UUID(str(r["id"])), _label(r), str(r["platform"]), str(r["kind"])) for r in found
    ]
    return shops, notes


async def discover_shops(session: Any, kinds: tuple[str, ...]) -> list[dict[str, Any]]:
    """Every active shop of `kinds` from `shops` (the caller asserted READ ONLY first)."""
    from sqlalchemy import bindparam, text

    stmt = text(
        "select id, kind, platform from shops where is_active and kind in :kinds"
    ).bindparams(bindparam("kinds", expanding=True))
    rows = (await session.execute(stmt, {"kinds": list(kinds)})).mappings().all()
    return [dict(r) for r in rows]


async def built_days(session: Any, shop: uuid.UUID, win: Window) -> list[date]:
    """The shop's last built day in the window, by the dashboard's own definition (G-ONE-CALC):
    ``facts.anchor.last_complete_day`` (a confirmed ``shop_metrics_daily`` row with
    ``complete`` true). A row with ``complete`` false is NOT built. Returned as a list for
    :func:`shop_window`, which takes the newest; empty when nothing is built up to the end."""
    from juli_backend.facts.anchor import last_complete_day

    last = await last_complete_day(session, shop, win.end)
    return [] if last is None else [last]


def has_no_orders(plat: dict[str, Any], daily: dict[str, Any]) -> bool:
    """No order in the window on any stored layer (shop totals, day rows, order lines)."""
    return not any(
        (_d(x) or Decimal(0)) > 0
        for x in (plat.get("orders"), daily.get("orders"), daily.get("line_orders"))
    )


async def real_shops_with_data(factory: Any, rows: list[dict[str, Any]], win: Window) -> set[str]:
    """GAP-live-check-real-shop: the discovered real shops with an order in the window, by the same
    stored layers `has_no_orders` reads (one READ ONLY transaction per shop)."""
    out: set[str] = set()
    for r in rows:
        if r["kind"] != REAL_KIND:
            continue
        async with factory() as s:
            await smoke.assert_read_only(s)
            plat, daily = await sql_rows(s, uuid.UUID(str(r["id"])), str(r["platform"]), win)
            await s.rollback()
        if not has_no_orders(plat, daily):
            out.add(str(r["id"]))
    return out


class ChainStale(RuntimeError):
    """The latest built day is more than CHAIN_STALE_DAYS before yesterday: a stuck chain."""


def built_end(latest: date | None, yesterday: date) -> date:
    """The default end day: the latest built day, never after yesterday (VN). None, or more than
    CHAIN_STALE_DAYS before yesterday, raises ChainStale (S1 D684: surface it, never quietly
    check old days)."""
    if latest is None or latest < yesterday - timedelta(days=CHAIN_STALE_DAYS):
        raise ChainStale(
            f"refusing to run: the latest built day is {latest or 'none'}, more than "
            f"{CHAIN_STALE_DAYS} days before yesterday ({yesterday}, Vietnam): the chain is stuck"
        )
    return min(latest, yesterday)


async def latest_built_day(args: argparse.Namespace, yesterday: date) -> date | None:
    """The latest day up to `yesterday` with a stored day row (shop_metrics_daily, confirmed) for
    the sample shop(s) (`--all-shops`; every discovered shop if none) or the `--shop` ids, in a
    READ ONLY transaction."""
    from sqlalchemy import bindparam, text
    from sqlalchemy.ext.asyncio import async_sessionmaker

    smoke.APPLICATION_NAME = "ro:live_check"
    eng = smoke.ro_engine()
    factory = async_sessionmaker(eng, expire_on_commit=False)
    try:
        async with factory() as s:
            await smoke.assert_read_only(s)
            if getattr(args, "all_shops", False):
                rows = await discover_shops(s, DISCOVER_KINDS)
                ids = [uuid.UUID(str(r["id"])) for r in rows if r["kind"] != REAL_KIND] or [
                    uuid.UUID(str(r["id"])) for r in rows
                ]
            else:
                ids = [uuid.UUID(sh) for sh in args.shop]
            stmt = text(
                "select max(day) from shop_metrics_daily where order_type='confirmed' "
                "and shop_id in :ids and day <= :y"
            ).bindparams(bindparam("ids", expanding=True))
            got = (await s.execute(stmt, {"ids": ids, "y": yesterday})).scalar_one_or_none()
            await s.rollback()
    finally:
        await eng.dispose()
    return got


async def collect(
    args: argparse.Namespace,
    win: Window,
    http: bool,
    token: str,
    notes: list[str] | None = None,
) -> list[ShopResult]:
    """One ShopResult per shop (`--shop` ids, or discovered with `--all-shops`): the API figures
    vs the stored layer, over the read-only DSN. Discovery notes are appended to `notes`."""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import async_sessionmaker

    smoke.APPLICATION_NAME = "ro:live_check"
    eng = smoke.ro_engine()
    factory = async_sessionmaker(eng, expire_on_commit=False)
    results: list[ShopResult] = []
    try:
        if getattr(args, "all_shops", False):
            kinds = discovery_kinds(getattr(args, "include_sandbox", False))
            async with factory() as s:
                await smoke.assert_read_only(s)
                rows = await discover_shops(s, kinds)
                await s.rollback()
            rotation = getattr(args, "rotate", None)
            with_data = (
                await real_shops_with_data(factory, rows, win) if rotation is not None else None
            )
            shops, found_notes = pick_shops(
                rows,
                kinds,
                getattr(args, "max_shops", DEFAULT_MAX_SHOPS),
                rotation,
                getattr(args, "real_per_deploy", DEFAULT_REAL_PER_DEPLOY),
                with_data,
            )
            if notes is not None:
                notes.extend(found_notes)
        else:
            shops = [Shop(uuid.UUID(sh), f"shop {i}") for i, sh in enumerate(args.shop, 1)]
        for shop in shops:
            sid = shop.id
            async with factory() as s:
                await smoke.assert_read_only(s)
                platform = (
                    shop.platform
                    or (
                        await s.execute(text("select platform from shops where id=:s"), {"s": sid})
                    ).scalar_one()
                )
                label = shop.label if shop.platform else f"{shop.label} ({platform})"
                built = await built_days(s, sid, win)
                shop_win, unbuilt, stale = shop_window(win, built)
                # no day row: compare the whole window as before (no-data shops). Accepted: a 1-day
                # window with an unbuilt end day can still false-fail.
                if shop_win is None:
                    shop_win = win
                plat, daily = await sql_rows(s, sid, platform, shop_win)
                real = shop.kind == REAL_KIND
                if shop.platform and has_no_orders(plat, daily):  # discovered, nothing to compare
                    await s.rollback()
                    results.append(ShopResult(label, skipped=SKIPPED_NO_DATA, real=real))
                    continue
                if http:  # no prod transaction may stay open while we wait on the network
                    await s.rollback()
                    api = await http_api(args.base_url, str(sid), token, shop_win)
                else:
                    api = await in_process_api(s, sid, platform, shop_win)
                await s.rollback()
            ref = reference_from_rows(plat, daily, shop_win, platform)
            results.append(
                ShopResult(
                    label,
                    compare(api, ref),
                    unverifiable_days=unbuilt,
                    stale=stale,
                    real=real,
                )
            )
    finally:
        await eng.dispose()
    return results


async def amain(args: argparse.Namespace) -> int:
    tag = getattr(args, "tag", "manual")
    summary_only = getattr(args, "summary_only", False)
    if getattr(args, "dsn_file", None):  # the VPS keeps its read-only DSN in its own file
        smoke.DSN_FILE = Path(args.dsn_file).expanduser()
    end_note = ""
    if args.end:
        end = date.fromisoformat(args.end)
    else:
        yesterday = smoke.yesterday_vn()
        try:
            end = built_end(await latest_built_day(args, yesterday), yesterday)
        except ChainStale as exc:
            print(str(exc), file=sys.stderr)
            print(f"LIVE_CHECK tag={tag} error={CHAIN_STALE}" if summary_only else str(exc))
            return 2
        end_note = f"end day {end} (latest built day; yesterday {yesterday}, Vietnam)"
    win = window_of(args.window, end)
    token = os.environ.get("JULI_API_TOKEN", "")
    http = bool(args.base_url) and bool(token)
    if args.base_url and not token:
        print("JULI_API_TOKEN is not set: running in-process instead of HTTP", file=sys.stderr)
    mode = "http" if http else "in-process"
    # W52 T3 options; read with defaults so a hand-built Namespace (older callers) still works
    out, api_out = getattr(args, "out", None), getattr(args, "api_json", None)
    notes: list[str] = [end_note] if end_note else []
    try:
        results = await collect(args, win, http, token, notes)
    except TooFewShops as exc:  # D364: never a one-shop check
        print(str(exc), file=sys.stderr)
        print(f"LIVE_CHECK tag={tag} error=too-few-shops" if summary_only else str(exc))
        return 2
    for n in notes:
        print(n, file=sys.stderr)
    apply_baseline(results, read_baseline(Path(args.baseline) if args.baseline else None))
    if args.write_baseline:  # record today's mismatches as the accepted state
        write_baseline(Path(args.write_baseline), results)
        apply_baseline(results, baseline_of(results))
    report = render(win, results, mode, notes)
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(report + "\n")
    if api_out:
        import json

        Path(api_out).parent.mkdir(parents=True, exist_ok=True)
        Path(api_out).write_text(json.dumps(api_json(win, results), indent=2) + "\n")
    discovered = bool(getattr(args, "all_shops", False))
    if discovered and counts(results)["real"] == 0:  # D364 / CLAUDE.md: a real shop with data
        msg = (
            "refusing to pass: no real shop with data in the window was compared (sample only); "
            "an owner waiver is state.py live-waive"
        )
        print(msg, file=sys.stderr)
        print(f"LIVE_CHECK tag={tag} error={NO_REAL_SHOP}" if summary_only else f"{report}\n{msg}")
        return 2
    print(summary_line(tag, results, real=discovered) if summary_only else report)
    return exit_code(results)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    who = ap.add_mutually_exclusive_group(required=True)
    who.add_argument(
        "--all-shops",
        action="store_true",
        help="discover the shops (active, kind sample/real) in a READ ONLY transaction (D364)",
    )
    who.add_argument("--shop", action="append", help="shop id; repeat for a second")
    ap.add_argument("--include-sandbox", action="store_true", help="--all-shops: also kind sandbox")
    ap.add_argument(
        "--max-shops",
        type=int,
        default=DEFAULT_MAX_SHOPS,
        help=f"--all-shops: check at most N shops (default {DEFAULT_MAX_SHOPS}; a note says so)",
    )
    ap.add_argument(
        "--rotate",
        type=int,
        help="EG-4, --all-shops: check the sample and sandbox shops plus --real-per-deploy real "
        "shops chosen by this deploy number (every real shop is covered within a few deploys); "
        "omit for a full sweep of every shop",
    )
    ap.add_argument(
        "--real-per-deploy",
        type=int,
        default=DEFAULT_REAL_PER_DEPLOY,
        help=f"--rotate: real shops checked per deploy (default {DEFAULT_REAL_PER_DEPLOY})",
    )
    ap.add_argument("--window", choices=("7d", "28d"), default="7d")
    ap.add_argument("--end", help="last day YYYY-MM-DD (default: yesterday, Vietnam)")
    ap.add_argument("--base-url", help="deployed API; omit for in-process")
    ap.add_argument("--baseline", help="JSON of accepted mismatches: those print PRE-EXISTING")
    ap.add_argument("--write-baseline", help="record this run's mismatches as the baseline")
    ap.add_argument("--out", help="write the report here (under $JULI_WORK_DIR/<batch>/live/)")
    ap.add_argument(
        "--limit-seconds",
        type=float,
        default=smoke.DEFAULT_LIMIT_SECONDS,
        help="hard wall-clock limit; exits 3 when reached (default 600)",
    )
    ap.add_argument(
        "--summary-only",
        action="store_true",
        help="stdout = ONE counts line (LIVE_CHECK tag=... shops= metrics= new= pre_existing= "
        "unverifiable=); the full table goes to --out (required). For public logs (W52 T3b)",
    )
    ap.add_argument("--tag", default="manual", help="deploy tag named in the summary line")
    ap.add_argument("--dsn-file", help="read-only DSN file (default ~/.juli-prod-ro.dsn)")
    ap.add_argument("--api-json", help="write the API values per shop here (screen walk input)")
    args = ap.parse_args(argv)
    if args.summary_only and not args.out:
        ap.error("--summary-only needs --out (the full table goes there)")
    if not _TAG_SAFE.match(args.tag):
        ap.error("--tag must be [A-Za-z0-9._-]")
    if args.max_shops < MIN_SHOPS:
        ap.error(f"--max-shops must be at least {MIN_SHOPS} (D364: never a one-shop check)")
    if args.include_sandbox and not args.all_shops:
        ap.error("--include-sandbox needs --all-shops")
    if args.rotate is not None and not args.all_shops:
        ap.error("--rotate needs --all-shops")
    if args.rotate is not None and args.rotate < 0:
        ap.error("--rotate must be 0 or more")
    if args.real_per_deploy < 1:
        ap.error("--real-per-deploy must be at least 1")
    return asyncio.run(smoke.with_wall_limit(amain(args), args.limit_seconds))


if __name__ == "__main__":
    sys.exit(main())
