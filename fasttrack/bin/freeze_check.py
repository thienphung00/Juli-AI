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

Two more families (GAP-freeze-check-views-product-r1), each fail-soft like the cost gate:
`overview` (the window's `queries.overview` `shop_metrics` views and clicks against the stored
shop-day sums, platforms shopee and tiktok) and `product_gmv` (for the top `--products N` products
of the window by stored product-day GMV, default 5, 0 = off: the product-scope kpi GMV of
`channel_split(..., product_id=)` against that product's stored product-day sum; printed as
`product 1..N`, never an id or a name). Same statuses, counted in `differences=`; a platform
without the read prints one `n/a` line and counts nothing; a read that raises prints `not read
(<ExcName>)` in the header and counts nothing. `FREEZE_FAMILIES` precedes the last line.
Exit 1 = differences, 2 = none but a read was incomplete (`not_read=` at the end of the
last line), 0 = complete and equal.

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
    out["views"] = _sum([_d(r.views) for r in rows])
    out["clicks"] = _sum([_d(r.product_clicks) for r in rows])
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
        out.append((k, a, s, pair_status(a, s, tol, gated=gated and k in GATED_KEYS)))
    return out


def pair_status(a: Decimal | None, s: Decimal | None, tol: Decimal, *, gated: bool = False) -> str:
    """The status of one window value ``a`` against its day sum ``s`` (see :func:`compare`)."""
    if a is None and s is None:
        return "OK"
    if a is None:
        return "GATED" if gated else "API-NONE"
    if s is None:
        return "OK" if abs(a) <= tol else "DAYS-NONE"
    return "OK" if abs(a - s) <= tol else "DIFF"


#: overview ``shop_metrics`` key -> the stored shop-day sum it must equal
OVERVIEW_KEYS = ("views", "clicks")
#: platforms with an overview read and a product-scope channel_split read
EXTRA_PLATFORMS = frozenset({"shopee", "tiktok"})
DEFAULT_PRODUCTS = 5


def compare_overview(metrics: dict[str, Any] | None, days: dict[str, Decimal | None]) -> list[Any]:
    """``(key, window value, day sum, status)`` for the overview's views and clicks."""
    metrics = metrics or {}
    return [
        (f"overview_{k}", _d(metrics.get(k)), days.get(k), pair_status(
            _d(metrics.get(k)), days.get(k), TOL_MONEY))
        for k in OVERVIEW_KEYS
    ]  # fmt: skip


def top_products(
    rows: list[tuple[str, Any]], n: int, residual: str, sku_prefix: str = "sku:"
) -> list[tuple[str, Decimal]]:
    """The ``n`` products with the largest stored GMV sum: ``rows`` are ``(item_id, gmv)`` per
    product day. The residual bucket and ``sku:`` rows are not products. Ties go by item id so
    the order is stable; the ids stay in memory and are never printed."""
    sums: dict[str, Decimal] = {}
    for item, gmv in rows:
        if item == residual or item.startswith(sku_prefix) or gmv is None:
            continue
        sums[item] = sums.get(item, Decimal(0)) + Decimal(str(gmv))
    ranked = sorted(sums.items(), key=lambda kv: (-kv[1], kv[0]))
    return ranked[: max(n, 0)]


class OverviewOnce:
    """One ``queries.overview`` read shared by the cost gate and the overview family (the read
    is the heaviest one in the run): a failure is kept and re-raised to the second caller."""

    def __init__(self, read: Any) -> None:
        self._read, self._done, self._value, self._exc = read, False, None, None

    async def __call__(self) -> Any:
        if not self._done:
            self._done = True
            try:
                self._value = await self._read()
            except Exception as exc:
                self._exc = exc
                raise
        if self._exc is not None:
            raise self._exc
        return self._value


class Families:
    """What the extra families of one window found: report lines, header note, counts."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.note = ""
        self.counts = {"overview": 0, "product_gmv": 0}
        self.unread = {"overview": 0, "product_gmv": 0}

    def rows(self, family: str, rows: list[Any], name: Any = None) -> None:
        for k, a, sm, st in rows:
            diff = "" if a is None or sm is None else f"{a - sm:+.2f}"
            label = name(k) if name else k
            self.lines.append(f"  {label:26} api={a!s:>16} sum_days={sm!s:>16} {diff:>12}  {st}")
            self.counts[family] += is_difference(st)


async def read_families(
    session: Any,
    platform: str,
    *,
    shop_rows: list[Any],
    read_product_rows: Any,
    days: dict[str, Decimal | None],
    read_overview: Any,
    read_product_gmv: Any,
    products: int = DEFAULT_PRODUCTS,
) -> Families:
    """The overview and product-scope GMV families of one window. Never raises: each read runs
    in a savepoint; one that fails counts nothing and is named in the note.
    ``read_product_rows()`` gives ``(item_id, day, gmv)`` product-day rows and
    ``read_product_gmv(product_id)`` the product-scope kpi GMV."""
    fam = Families()
    if platform not in EXTRA_PLATFORMS:
        fam.lines.append(f"  overview views/clicks, product GMV: n/a for platform {platform}")
        return fam
    try:
        async with session.begin_nested():
            ov = await read_overview()
        metrics = json.loads(json.dumps(ov.get("shop_metrics"), default=str))
        if not isinstance(metrics, dict):
            raise TypeError("no shop_metrics")
        fam.rows("overview", compare_overview(metrics, days))
    except Exception as exc:  # noqa: BLE001
        fam.unread["overview"] = 1
        fam.note += f", overview views/clicks not read ({type(exc).__name__})"
    if products <= 0:
        return fam
    from juli_backend.models.shopee_metrics import RESIDUAL_ITEM

    order_days = {r.day for r in shop_rows if r.orders is not None}
    try:
        async with session.begin_nested():
            product_rows = await read_product_rows()
    except Exception as exc:  # noqa: BLE001
        fam.unread["product_gmv"] = 1
        fam.note += f", product GMV not read ({type(exc).__name__})"
        return fam
    top = top_products(
        [(i, g) for i, d, g in product_rows if d in order_days], products, RESIDUAL_ITEM
    )
    if not top:
        # nothing to compare is not a pass: the family was not read
        fam.unread["product_gmv"] = 1
        fam.lines.append("  product GMV: no stored product days in the window (not read)")
        fam.note += ", product GMV not read (no stored product days)"
        return fam
    out = []
    failed = 0
    for n, (item, total) in enumerate(top, 1):
        try:
            async with session.begin_nested():  # one savepoint per product
                kpi_gmv = _d(await read_product_gmv(item))
        except Exception as exc:  # noqa: BLE001
            failed += 1
            fam.lines.append(f"  product {n} gmv: not read ({type(exc).__name__})")
            continue
        out.append((f"product {n} gmv", kpi_gmv, total, pair_status(kpi_gmv, total, TOL_MONEY)))
    fam.rows("product_gmv", out)
    fam.lines.append(f"  products compared: {len(out)} of {len(top)} (limit {products})")
    if failed:
        fam.unread["product_gmv"] = 1
        fam.note += f", product GMV not read for {failed} product(s)"
    return fam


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


async def open_read_only(session: Any, md: Any) -> None:
    """The read-only transaction and the session settings of the production read engine."""
    from sqlalchemy import text

    await session.execute(text("SET TRANSACTION READ ONLY"))
    for setting in md.RO_SESSION_SETTINGS:
        await session.execute(text(setting))


async def run(
    shops: list[uuid.UUID],
    windows: list[tuple[date, date]],
    products: int = DEFAULT_PRODUCTS,
) -> tuple[str, int, int]:
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from juli_backend.models.platform_kernel import Shop
    from juli_backend.models.shopee_metrics import ShopeeProductMetricsDaily as P
    from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily as S
    from juli_backend.services.shopee_analytics import channel_split, queries
    from juli_backend.services.shopee_analytics.stored import ORDER_TYPE

    smoke = _load("smoke_deploy")
    md = _load("metric_diff")
    smoke.APPLICATION_NAME = "ro:freeze_check"
    eng = smoke.ro_engine()
    lines: list[str] = []
    bad = 0
    totals = {"shop_kpis": 0, "overview": 0, "product_gmv": 0}
    unread = {"overview": 0, "product_gmv": 0}
    gate_unread = 0
    try:
        factory = async_sessionmaker(eng, expire_on_commit=False)
        for n, sid in enumerate(shops, 1):
            for start, end in windows:
                async with factory() as s:
                    await open_read_only(s, md)
                    platform = (
                        await s.execute(select(Shop.platform).where(Shop.id == sid))
                    ).scalar_one()
                    sp = await channel_split.channel_split(
                        s, sid, period="custom", start=start, end=end, product_id=None,
                        platform=platform,
                    )  # fmt: skip
                    sp = json.loads(json.dumps(sp, default=str))
                    overview_once = OverviewOnce(
                        lambda: queries.overview(
                            s, sid, period="custom", start=start, end=end, platform=platform
                        )
                    )
                    gated, gate_note = await read_cost_gate(s, overview_once)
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

                    async def product_rows() -> list[tuple[str, Any, Any]]:
                        got = await s.execute(
                            select(P.item_id, P.day, P.gmv).where(
                                P.shop_id == sid,
                                P.order_type == ORDER_TYPE,
                                P.day >= start,
                                P.day <= end,
                            )
                        )
                        return [(i, d, g) for i, d, g in got.all()]

                    async def product_gmv(item: str) -> Any:
                        got = await channel_split.channel_split(
                            s, sid, period="custom", start=start, end=end, product_id=item,
                            platform=platform,
                        )  # fmt: skip
                        return (json.loads(json.dumps(got, default=str)).get("kpis") or {}).get(
                            "gmv"
                        )

                    fam = await read_families(
                        s, platform, shop_rows=list(rows),
                        read_product_rows=product_rows, days=days, read_overview=overview_once,
                        read_product_gmv=product_gmv, products=products,
                    )  # fmt: skip
                    await s.rollback()
                kp = dict(sp.get("kpis") or {})
                lines.append(
                    f"-- shop {n} ({platform}) {start}..{end}: "
                    f"{int(days['days_with_data'] or 0)} days with data, "
                    f"known-cost GMV {days['known_cost_gmv']}" + gate_note + fam.note
                )
                for k, a, sm, st in compare(kp, days, gated=gated):
                    diff = "" if a is None or sm is None else f"{a - sm:+.2f}"
                    lines.append(f"  {k:26} api={a!s:>16} sum_days={sm!s:>16} {diff:>12}  {st}")
                    bad += is_difference(st)
                    totals["shop_kpis"] += is_difference(st)
                lines.extend(fam.lines)
                gate_unread += "cost gate not read" in gate_note
                for family in unread:
                    totals[family] += fam.counts[family]
                    unread[family] += fam.unread[family]
                bad += sum(fam.counts.values())
    finally:
        await eng.dispose()
    not_read = gate_unread + sum(unread.values())
    lines.append(
        f"FREEZE_FAMILIES shop_kpis={totals['shop_kpis']} overview={totals['overview']} "
        f"product_gmv={totals['product_gmv']} overview_windows_not_read={unread['overview']} "
        f"product_gmv_windows_not_read={unread['product_gmv']} "
        f"cost_gate_windows_not_read={gate_unread} products={products}"
    )
    # new fields go at the END of the line: parsers of the earlier fields keep working
    lines.append(
        f"FREEZE_CHECK shops={len(shops)} windows={len(windows)} differences={bad} "
        f"not_read={not_read}"
    )
    return "\n".join(lines), bad, not_read


def exit_code(differences: int, not_read: int) -> int:
    """1 = differences found (also when something was not read: the marker is in the last
    line), 2 = no difference but a read was incomplete, 0 = complete and equal."""
    return 1 if differences else 2 if not_read else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shop-file", action="append", required=True, type=Path)
    ap.add_argument("--window", choices=("7d", "28d"), action="append")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--out", type=Path)
    ap.add_argument(
        "--products",
        type=int,
        default=DEFAULT_PRODUCTS,
        help="top N products by stored GMV for the product-scope GMV check (0 = off)",
    )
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
    text_out, bad, not_read = asyncio.run(run(shops, windows, max(a.products, 0)))
    import juli_backend

    head = f"code: {Path(juli_backend.__file__).resolve().parents[2]}"
    report = head + "\n" + text_out
    print(report)
    if a.out:
        a.out.write_text(report + "\n")
    return exit_code(bad, not_read)


if __name__ == "__main__":
    raise SystemExit(main())
