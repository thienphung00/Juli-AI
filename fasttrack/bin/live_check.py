#!/usr/bin/env python3
"""fasttrack/bin/live_check.py --shop ID [--shop ID2] --window 7d|28d [--base-url URL] [--out F]

After a deploy: do the headline numbers the dashboard shows (GMV, đơn, AOV, ads, profit, the three
margins) equal a direct READ ONLY SQL read of the stored facts for the same window? Every mismatch
is listed with its likely cause.

Formulas: `services/metrics/registry.py` + `docs/architecture/metric-registry.md` §5.
- T8: GMV and đơn = the Seller Centre shop totals (`platform_daily_metrics`, shop_overview,
  confirmed). AOV = GMV / đơn.
- Profit ladder on the known-cost orders: gross = net_revenue_known - cogs - packaging;
  contribution = gross - fees - shipping_net; profit = contribution - ads - affiliate - other
  marketing. The three margins are all / net_revenue_known (doanh thu thực).
- R1 gate: profit and margins are withheld ("—") unless the known-cost share of GMV is 70-100 %.

API side: in-process (default; the same service functions the routes call, at this checkout's
code, over `~/.juli-prod-ro.dsn` with READ ONLY transactions) or HTTP (`--base-url`, token in env
JULI_API_TOKEN, never printed). One window: end date (default yesterday, Asia/Ho_Chi_Minh), the same
dates for the API and the SQL; it is printed.

Tolerances: money +-1 đồng, margins +-0.1 pp, đơn exact. Exit 1 on any mismatch beyond them.
Output holds shop data: keep `--out` under ~/Juli-AI-v2/fasttrack-notes/.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import os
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
GATE_LOW, GATE_HIGH = Decimal("0.70"), Decimal("1.00")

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

OK, MISMATCH, WITHHELD = "OK", "MISMATCH", "WITHHELD"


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

    @property
    def mismatches(self) -> list[Check]:
        return [c for c in self.checks if c.status == MISMATCH]


# ------------------------------------------------------------------ reference from SQL rows
def _d(v: Any) -> Decimal | None:
    return None if v is None else Decimal(str(v))


def reference_from_rows(
    platform: dict[str, Any], daily: dict[str, Any], win: Window
) -> dict[str, Any]:
    """Expected values (registry formulas) from two aggregate rows. Missing stays None, never 0."""
    gmv, orders = _d(platform.get("gmv")), _d(platform.get("orders"))
    has_platform = int(platform.get("days") or 0) > 0
    if not has_platform:
        gmv = orders = None
    nrk = _d(daily.get("net_revenue_known"))
    parts = {k: _d(daily.get(k)) for k in ("cogs", "packaging", "fees", "shipping_net")}
    ads_known = _d(daily.get("ads_spend_known"))
    aff = _d(daily.get("affiliate_commission_known"))
    other = _d(daily.get("other_marketing")) or Decimal(0)
    known_gmv = _d(daily.get("cogs_known_gmv"))
    coverage = None if not gmv or known_gmv is None else known_gmv / gmv
    ref: dict[str, Any] = {
        "gmv": gmv,
        "orders": orders,
        "aov": None if not orders else gmv / orders,
        "ads": _d(daily.get("ads_spend")),
        "coverage": coverage,
        "platform_days": int(platform.get("days") or 0),
        "daily_days": int(daily.get("days") or 0),
        "window_days": win.days,
        "profit": None,
        "margin_gross": None,
        "margin_contribution": None,
        "margin": None,
    }
    if nrk and nrk > 0 and all(v is not None for v in parts.values()):
        gross = nrk - parts["cogs"] - parts["packaging"]  # type: ignore[operator]
        contrib = gross - parts["fees"] - parts["shipping_net"]  # type: ignore[operator]
        profit = contrib - (ads_known or Decimal(0)) - (aff or Decimal(0)) - other
        ref["profit"] = profit
        ref["margin_gross"] = gross / nrk * 100
        ref["margin_contribution"] = contrib / nrk * 100
        ref["margin"] = profit / nrk * 100
    ref["gated"] = coverage is None or not (GATE_LOW <= coverage <= GATE_HIGH)
    return ref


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
def _tol(kind: str) -> Decimal:
    return {"money": TOL_MONEY, "count": Decimal(0), "pp": TOL_PP}[kind]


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
        if ref["platform_days"] < ref["window_days"]:
            return (
                f"coverage: SQL has platform totals for {ref['platform_days']} of "
                f"{ref['window_days']} days"
            )
        if metric != "aov" and sql and abs(diff) / abs(sql) < Decimal("0.5") and diff:
            per_day = sql / ref["window_days"]
            if per_day and abs(abs(diff) - per_day) / per_day < Decimal("0.35"):
                return "window/time zone: the difference is about one day of the average"
        if metric == "aov":
            return "follows gmv / đơn above (AOV = GMV / đơn); else rounding"
        return (
            "source: the API reads another basis than platform_daily_metrics (line vs shop totals)"
        )
    cov = ref.get("coverage")
    if cov is not None and cov < 1:
        return f"coverage: known-cost share of GMV is {cov * 100:.1f} %, a day or an order may be uncosted"
    if ref["daily_days"] < ref["window_days"]:
        return f"coverage: stored daily rows for {ref['daily_days']} of {ref['window_days']} days"
    if metric == "ads":
        return "ads resolver: stored ads_spend vs the API's one resolver (registry §5)"
    return "formula: known vs total ads / affiliate in the SQL reference, or rounding of an input"


def compare(api: dict[str, Decimal | None], ref: dict[str, Any]) -> list[Check]:
    out: list[Check] = []
    for key, label, kind in METRICS:
        a, s = api.get(key), ref.get(key)
        if key in _PROFIT_LEVEL and ref["gated"]:
            # R1: the known-cost share is outside 70-100 %, so "—" is the right answer
            if a is None:
                out.append(
                    Check(key, label, a, s, WITHHELD, "R1 gate: known-cost share outside 70-100 %")
                )
                continue
            out.append(
                Check(
                    key, label, a, s, MISMATCH, "R1 gate: the API shows a value the gate withholds"
                )
            )
            continue
        if a is None and s is None:
            out.append(Check(key, label, a, s, OK, "both empty"))
            continue
        if a is None or s is None:
            out.append(Check(key, label, a, s, MISMATCH, likely_cause(key, kind, a, s, ref)))
            continue
        if abs(a - s) <= _tol(kind):
            out.append(Check(key, label, a, s, OK))
        else:
            out.append(Check(key, label, a, s, MISMATCH, likely_cause(key, kind, a, s, ref)))
    return out


def _fmt(v: Decimal | None, kind: str) -> str:
    if v is None:
        return "—"
    return f"{v:,.1f} pp" if kind == "pp" else f"{v:,.0f}"


def render(win: Window, results: list[ShopResult], mode: str) -> str:
    lines = [f"window {win.text()} | mode {mode}"]
    for r in results:
        lines.append(f"-- {r.name}")
        for c, (_, _, kind) in zip(r.checks, METRICS, strict=True):
            lines.append(
                f"  {c.label:16} api={_fmt(c.api, kind):>18} sql={_fmt(c.sql, kind):>18} {c.status:8} {c.cause}"
            )
    bad = sum(len(r.mismatches) for r in results)
    total = sum(len(r.checks) for r in results)
    lines.append(
        f"LIVE_CHECK window={win.start}..{win.end} shops={len(results)} metrics={total} "
        f"mismatch={bad} tolerance=money1/pp0.1/orders0 mode={mode}"
    )
    return "\n".join(lines)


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
                    "select sum(ads_spend) ads_spend, sum(net_revenue_known) net_revenue_known, "
                    "sum(cogs) cogs, sum(packaging) packaging, sum(fees) fees, "
                    "sum(shipping_net) shipping_net, sum(ads_spend_known) ads_spend_known, "
                    "sum(affiliate_commission_known) affiliate_commission_known, "
                    "sum(other_marketing) other_marketing, sum(cogs_known_gmv) cogs_known_gmv, "
                    "count(*) days from shop_metrics_daily where shop_id=:s and "
                    "order_type='confirmed' and day between :a and :b"
                ),
                p,
            )
        )
        .mappings()
        .one()
    )
    return dict(plat), dict(daily)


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


async def amain(args: argparse.Namespace) -> int:
    win = window_of(args.window, date.fromisoformat(args.end) if args.end else None)
    token = os.environ.get("JULI_API_TOKEN", "")
    http = bool(args.base_url) and bool(token)
    if args.base_url and not token:
        print("JULI_API_TOKEN is not set: running in-process instead of HTTP", file=sys.stderr)
    mode = "http" if http else "in-process"
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import async_sessionmaker

    eng = smoke.ro_engine()
    factory = async_sessionmaker(eng, expire_on_commit=False)
    results: list[ShopResult] = []
    try:
        for i, shop in enumerate(args.shop, 1):
            sid = uuid.UUID(shop)
            async with factory() as s:
                await smoke.assert_read_only(s)
                platform = (
                    await s.execute(text("select platform from shops where id=:s"), {"s": sid})
                ).scalar_one()
                plat, daily = await sql_rows(s, sid, platform, win)
                api = (
                    await http_api(args.base_url, shop, token, win)
                    if http
                    else await in_process_api(s, sid, platform, win)
                )
                await s.rollback()
            results.append(
                ShopResult(
                    f"shop {i} ({platform})", compare(api, reference_from_rows(plat, daily, win))
                )
            )
    finally:
        await eng.dispose()
    report = render(win, results, mode)
    print(report)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(report + "\n")
    return 1 if any(r.mismatches for r in results) else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--shop", action="append", required=True, help="shop id; repeat for a second")
    ap.add_argument("--window", choices=("7d", "28d"), default="7d")
    ap.add_argument("--end", help="last day YYYY-MM-DD (default: yesterday, Vietnam)")
    ap.add_argument("--base-url", help="deployed API; omit for in-process")
    ap.add_argument("--out", help="write the report here (under ~/Juli-AI-v2/fasttrack-notes/)")
    return asyncio.run(amain(ap.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
