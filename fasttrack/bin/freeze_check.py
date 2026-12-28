#!/usr/bin/env python3
"""R3 freeze check (READ ONLY): does a window's figure equal the sum of its gold days?

    PYTHONPATH=<worktree>/backend/src:<worktree> python fasttrack/bin/freeze_check.py \
        --shop-file F [--shop-file F2] [--window 7d|28d] [--start D --end D] [--out F]

For each shop and window, the dashboard's in-process read path (`channel_split.channel_split`,
shop scope, the same call `live_check.py` makes) is compared with a direct sum of the window's
`shop_metrics_daily` rows (days with order data only, `stored.known_profit` for profit), per
additive component: GMV, đơn, ads, profit, giá vốn, đóng gói, phí, vận chuyển, hoa hồng TTLK,
ưu đãi, lợi nhuận gộp / đóng góp; and the three margins recomputed from the summed components.
Shop ids are read from files and never printed (shops print as `shop N`). Exit 1 on any
difference: a value pair more than 1 đồng apart (0.1 pp for margins, `DIFF`), a window value
missing where the days sum to one (`API-NONE`), or a window value other than zero where the days
have none (`DAYS-NONE`). `differences=` counts all three; a window that shows nothing while its
days add up to a figure is not equal to its days.

One expected case is printed as `GATED` and not counted: net profit and its margin are a display
rule on the whole window, not a sum (R1: shown only when the window's known-cost GMV is 70-100 %
of its GMV). When the window's own Tổng quan read (`queries.overview`, `shop_profit`) reports no
profit with a known-cost share outside those bounds, a missing `profit` / `margin_pct` against a
day sum is the gate. Gross profit, contribution and their margins get no such exception.

Connection: `fasttrack/bin/smoke_deploy.ro_engine` over `~/.juli-prod-ro.dsn` (never printed):
one connection, READ ONLY transaction, rolled back.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import sys
import uuid
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

BIN = Path(__file__).resolve().parent
TOL_MONEY = Decimal(1)
TOL_PP = Decimal("0.1")

#: kpis key -> stored column(s) summed over the window's days with order data
MONEY = {
    "gmv": ("gmv",),
    "cost_ads": ("ads_spend",),
    "cost_cogs": ("cogs",),
    "cost_packaging": ("packaging",),
    "cost_fees": ("fees",),
    "cost_shipping": ("shipping_net",),
    "cost_affiliate": ("affiliate_commission",),
    "cost_offers": ("offer_promo", "offer_voucher", "offer_combo"),
}


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, BIN / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, mod)
    spec.loader.exec_module(mod)
    return mod


def _d(x: Any) -> Decimal | None:
    return None if x is None else Decimal(str(x))


def _sum(values: list[Decimal | None]) -> Decimal | None:
    known = [v for v in values if v is not None]
    return sum(known, Decimal(0)) if known else None


def day_sums(rows: list[Any]) -> dict[str, Decimal | None]:
    """The window's components summed from its gold day rows (days with order data)."""
    from juli_backend.services.shopee_analytics.stored import known_profit

    rows = [r for r in rows if r.orders is not None]
    out: dict[str, Decimal | None] = {
        k: _sum([_sum([getattr(r, c) for c in cols]) for r in rows]) for k, cols in MONEY.items()
    }
    out["orders"] = _sum([None if r.orders is None else Decimal(r.orders) for r in rows])
    out["profit"] = _sum([known_profit(r) for r in rows])
    nrk = _sum([r.net_revenue_known for r in rows])
    out["net_revenue_known"] = nrk
    if nrk is not None and out["cost_cogs"] is not None:
        gross = nrk - out["cost_cogs"] - (out["cost_packaging"] or Decimal(0))
        out["gross_profit"] = gross
        out["contribution"] = gross - (out["cost_fees"] or 0) - (out["cost_shipping"] or 0)
    known_gmv = _sum([_d((r.detail or {}).get("known_cost_gmv")) for r in rows])
    out["known_cost_gmv"] = known_gmv
    out["days_with_data"] = Decimal(len(rows))
    if nrk:
        for key, num in (
            ("margin_gross_pct", out.get("gross_profit")),
            ("margin_contribution_pct", out.get("contribution")),
            ("margin_pct", out["profit"]),
        ):
            out[key] = None if num is None else num * 100 / nrk
    return out


#: R1: the two compared figures the cost-coverage gate withholds on a whole-window ratio
GATED_KEYS = frozenset({"profit", "margin_pct"})


def cost_gated(shop_profit: dict[str, Any] | None) -> bool:
    """The window's profit is withheld by the R1 cost-coverage gate: the overview's
    ``shop_profit`` block has no profit and a known-cost GMV share outside the gate's bounds.
    Not the gate, so the missing value counts: no block, no share, a window withheld for
    missing ads data (``KnownCostProfit.json`` gives ``ads_charged`` ``None`` exactly when
    ``ads_known`` is false), and a window with no known-cost order (``orders`` 0: the profit is
    natively ``None`` and the share 0, nothing was gated)."""
    from juli_backend.services.shopee_profit.shop_profit import (
        MAX_KNOWN_GMV_SHARE_PCT,
        MIN_KNOWN_GMV_SHARE_PCT,
    )

    if not shop_profit or shop_profit.get("profit") is not None:
        return False
    if shop_profit.get("ads_charged") is None or not shop_profit.get("orders"):
        return False
    share = _d(shop_profit.get("gmv_share_pct"))
    if share is None:
        return False
    return not MIN_KNOWN_GMV_SHARE_PCT <= share <= MAX_KNOWN_GMV_SHARE_PCT


#: statuses that make a window unequal to its days
DIFFERENCES = frozenset({"DIFF", "API-NONE", "DAYS-NONE"})


def is_difference(status: str) -> bool:
    return status in DIFFERENCES


def compare(
    api: dict[str, Any], days: dict[str, Decimal | None], *, gated: bool = False
) -> list[tuple[str, Any, Any, str]]:
    """One ``(key, window value, day sum, status)`` per component.

    ``OK``: both missing, or equal within the tolerance (a window 0 with no day value included:
    the window prints 0 for a cost nobody entered). ``DIFF``: both present, apart. ``API-NONE``:
    the days sum to a value and the window has none. ``DAYS-NONE``: the window has a value other
    than 0 and the days have none. ``GATED``: ``API-NONE`` on a :data:`GATED_KEYS` figure while
    the window is ``gated`` (:func:`cost_gated`); expected, not a difference.
    """
    keys = (
        "gmv", "orders", "cost_ads", "profit", "cost_cogs", "cost_packaging", "cost_fees",
        "cost_shipping", "cost_affiliate", "cost_offers", "gross_profit", "contribution",
        "margin_gross_pct", "margin_contribution_pct", "margin_pct",
    )  # fmt: skip
    out = []
    for k in keys:
        a, s = _d(api.get(k)), days.get(k)
        tol = TOL_PP if k.endswith("_pct") else TOL_MONEY
        if a is None and s is None:
            status = "OK"
        elif a is None:
            status = "GATED" if gated and k in GATED_KEYS else "API-NONE"
        elif s is None:
            status = "OK" if abs(a) <= tol else "DAYS-NONE"
        else:
            status = "OK" if abs(a - s) <= tol else "DIFF"
        out.append((k, a, s, status))
    return out


async def read_cost_gate(session: Any, read_overview: Any) -> tuple[bool, str]:
    """``(gated, header note)`` from the window's overview. Never raises: when the overview
    cannot be read nothing is excused and the note says the gate was not read. The read runs in
    a savepoint (allowed in a READ ONLY transaction, it writes nothing), so a failed statement
    leaves the session usable for the day-row read that follows."""
    try:
        async with session.begin_nested():
            ov = await read_overview()
        gated = cost_gated(json.loads(json.dumps(ov.get("shop_profit"), default=str)))
    except Exception as exc:  # noqa: BLE001
        return False, f", cost gate not read ({type(exc).__name__})"
    return gated, (", profit withheld by the cost-coverage gate" if gated else "")


async def run(shops: list[uuid.UUID], windows: list[tuple[date, date]]) -> tuple[str, int]:
    from sqlalchemy import select, text
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily as S
    from juli_backend.services.shopee_analytics import channel_split, queries
    from juli_backend.services.shopee_analytics.stored import ORDER_TYPE

    smoke = _load("smoke_deploy")
    md = _load("metric_diff")
    smoke.APPLICATION_NAME = "ro:freeze_check"
    eng = smoke.ro_engine()
    lines: list[str] = []
    bad = 0
    try:
        factory = async_sessionmaker(eng, expire_on_commit=False)
        for n, sid in enumerate(shops, 1):
            for start, end in windows:
                async with factory() as s:
                    await s.execute(text("SET TRANSACTION READ ONLY"))
                    for setting in md.RO_SESSION_SETTINGS:
                        await s.execute(text(setting))
                    platform = (
                        await s.execute(text("select platform from shops where id=:s"), {"s": sid})
                    ).scalar_one()
                    sp = await channel_split.channel_split(
                        s, sid, period="custom", start=start, end=end, product_id=None,
                        platform=platform,
                    )  # fmt: skip
                    sp = json.loads(json.dumps(sp, default=str))
                    gated, gate_note = await read_cost_gate(
                        s,
                        lambda: queries.overview(
                            s, sid, period="custom", start=start, end=end, platform=platform
                        ),
                    )
                    rows = (
                        (
                            await s.execute(
                                select(S).where(
                                    S.shop_id == sid,
                                    S.order_type == ORDER_TYPE,
                                    S.day >= start,
                                    S.day <= end,
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
                    days = day_sums(list(rows))
                    await s.rollback()
                kp = dict(sp.get("kpis") or {})
                lines.append(
                    f"-- shop {n} ({platform}) {start}..{end}: "
                    f"{int(days['days_with_data'] or 0)} days with data, "
                    f"known-cost GMV {days['known_cost_gmv']}" + gate_note
                )
                for k, a, sm, st in compare(kp, days, gated=gated):
                    diff = "" if a is None or sm is None else f"{a - sm:+.2f}"
                    lines.append(f"  {k:26} api={a!s:>16} sum_days={sm!s:>16} {diff:>12}  {st}")
                    bad += is_difference(st)
    finally:
        await eng.dispose()
    lines.append(f"FREEZE_CHECK shops={len(shops)} windows={len(windows)} differences={bad}")
    return "\n".join(lines), bad


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shop-file", action="append", required=True, type=Path)
    ap.add_argument("--window", choices=("7d", "28d"), action="append")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--each-day", action="store_true", help="every single day of --start..--end")
    a = ap.parse_args(argv)
    shops = [uuid.UUID(p.read_text().strip()) for p in a.shop_file]
    smoke = _load("smoke_deploy")
    end = date.fromisoformat(a.end) if a.end else smoke.yesterday_vn()
    windows: list[tuple[date, date]] = []
    if a.start and a.each_day:
        d = date.fromisoformat(a.start)
        while d <= end:
            windows.append((d, d))
            d += timedelta(days=1)
    elif a.start:
        windows.append((date.fromisoformat(a.start), end))
    for w in a.window or ([] if a.start else ["7d", "28d"]):
        n = {"7d": 7, "28d": 28}[w]
        windows.append((end - timedelta(days=n - 1), end))
    text_out, bad = asyncio.run(run(shops, windows))
    import juli_backend

    head = f"code: {Path(juli_backend.__file__).resolve().parents[2]}"
    report = head + "\n" + text_out
    print(report)
    if a.out:
        a.out.write_text(report + "\n")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
