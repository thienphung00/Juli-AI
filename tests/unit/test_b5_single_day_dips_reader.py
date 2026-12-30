"""ETL-B5 t5 (D846), producer side: the worst day of each (a) candidate reaches the engine.

Egress (S1, D684 option B): the read returns ONE row per (candidate item, funnel metric), the
day whose removal raises the window value the most (ties: the earliest) with the window's stated
sums and day count, never the window's every day.

- ``adapters.with_worst_days``: those rows (plain mappings) become ``ItemSeries.worst_days`` of the
  asked items only; an asked item without a row gets ``()`` (edge 5 in the engine);
- ``load_engine_input`` reads them in ONE statement per engine run, only for the items whose rule 1
  reaches (a) and over the current window's days; no candidate, no read;
- on the real gold rows of the B18 fixture, every leave-one-out result (status, day, value) equals
  the per-day path's (``tests/support/single_day_dips.per_day_leave_one_out``, the oracle), for
  windows 7, 30 and 90;
- ties go to the earliest day.
Synthetic shops and figures only (the ``session`` fixture is SQLite; the Postgres half, RLS, is
``tests/integration/test_b5_single_day_dips_db.py``).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from typing import Any

import pytest
from sqlalchemy import event, select
from sqlalchemy.engine import Engine

from juli_backend.jobs import metric_windows as mw
from juli_backend.models.shopee_metrics import ShopeeProductMetricsDaily
from juli_backend.repositories.metric_windows import GOLD_ORDER_TYPE, MetricWindowsRepo
from juli_backend.services.bottleneck_engine import EngineInput, ItemSeries, PeriodSums, dips
from juli_backend.services.bottleneck_engine import adapters as ad
from juli_backend.services.bottleneck_engine.inputs import WorstDay
from tests.support.single_day_dips import per_day_leave_one_out
from tests.unit.test_b18_metric_windows import DAYS, START, _seed, _shop
from tests.unit.test_bottleneck_engine import END, FLAT_SHOP

NEWEST = START + timedelta(days=DAYS - 1)
METRICS = ("views", "ctr", "ctor", "aov")


@contextmanager
def statements() -> Iterator[list[str]]:
    seen: list[str] = []

    def count(_conn: Any, _cur: Any, statement: str, *_a: Any) -> None:
        seen.append(statement)

    event.listen(Engine, "before_cursor_execute", count)
    try:
        yield seen
    finally:
        event.remove(Engine, "before_cursor_execute", count)


# ---- the adapter (pure) ---------------------------------------------------------------------
def _row(item_id: str, metric: str, day: date, n=7) -> dict[str, Any]:
    return {"item_id": item_id, "metric": metric, "day": day, "views": 10, "clicks": None,
            "orders": 1, "gmv": D(100), "w_views": 70, "w_clicks": 14, "w_orders": 7,
            "w_gmv": D(700), "days": n}  # fmt: skip


def test_with_worst_days_sets_the_asked_items_rows():
    a, b, c = (ItemSeries(i, PeriodSums()) for i in ("a", "b", "c"))
    inp = EngineInput("shopee", 7, END, FLAT_SHOP, (a, b, c))
    rows = [_row("a", "ctor", END), _row("a", "views", END - timedelta(1)), _row("c", "ctr", END)]
    out = ad.with_worst_days(inp, ("a", "b"), rows)
    got = {p.item_id: p.worst_days for p in out.products}
    window = PeriodSums(views=D(70), clicks=D(14), orders=D(7), gmv=D(700))
    day = PeriodSums(views=D(10), clicks=None, orders=D(1), gmv=D(100))
    assert got["a"] == (
        WorstDay("ctor", END, day, window, 7),
        WorstDay("views", END - timedelta(1), day, window, 7),
    )
    assert got["b"] == ()  # asked, no row: unavailable in the engine (edge 5)
    assert got["c"] is None  # not asked: not read
    assert out.shop is inp.shop


# ---- the read (SQLite) ----------------------------------------------------------------------
async def _stored_shop(session):
    shop = await _shop(session)
    await _seed(session, shop.id)
    await mw.rebuild_shop(session, shop.id, "shopee")
    await session.flush()
    return shop


async def _old_path(session, shop_id, n, end) -> int:
    """The statements ``load_engine_input`` issued before t5: the windows key read and the SKU
    prices (Seller Centre)."""
    keys = (end, *ad.baseline_end_days(end, n))
    with statements() as seen:
        await MetricWindowsRepo(session).windows(shop_id, n, keys)
        await mw._sku_prices(session, shop_id, n, end)
    return len(seen)


async def test_no_a_candidate_no_extra_statement(session, monkeypatch):
    shop = await _stored_shop(session)
    old = await _old_path(session, shop.id, 7, NEWEST)
    monkeypatch.setattr(mw, "a_candidate_items", lambda _inp: ())
    with statements() as seen:
        inp = await mw.load_engine_input(session, shop.id, "shopee", 7, NEWEST)
    assert len(seen) == old
    assert all(p.worst_days is None for p in inp.products)


async def test_with_a_candidate_one_extra_statement_and_one_row_per_item_and_metric(
    session, monkeypatch
):
    shop = await _stored_shop(session)
    old = await _old_path(session, shop.id, 30, NEWEST)
    monkeypatch.setattr(mw, "a_candidate_items", lambda _inp: ("1001", "1002"))
    with statements() as seen:
        inp = await mw.load_engine_input(session, shop.id, "shopee", 30, NEWEST)
    assert len(seen) == old + 1
    assert "product_metrics_daily" in seen[-1]
    by_item = {p.item_id: p for p in inp.products}
    first = NEWEST - timedelta(days=29)
    for item_id in ("1001", "1002"):
        got = by_item[item_id].worst_days
        assert got is not None
        assert sorted(w.metric for w in got) == sorted(METRICS)  # 4 rows, not 30
        assert all(first <= w.day <= NEWEST for w in got)
    assert {p.item_id for p in inp.products if p.worst_days is not None} == {"1001", "1002"}


async def test_the_repo_returns_one_row_per_item_and_metric(session):
    shop = await _stored_shop(session)
    rows = await MetricWindowsRepo(session).worst_funnel_days(
        shop.id, ("1001", "1002"), NEWEST - timedelta(days=89), NEWEST
    )
    assert sorted((r["item_id"], r["metric"]) for r in rows) == sorted(
        (i, m) for i in ("1001", "1002") for m in METRICS
    )
    assert await MetricWindowsRepo(session).worst_funnel_days(shop.id, (), START, NEWEST) == []


async def _per_day(session, shop_id, start: date, end: date) -> dict[str, list[PeriodSums]]:
    """The oracle's input: every gold day of the window (the read t5 first shipped)."""
    p = ShopeeProductMetricsDaily
    stmt = select(p.item_id, p.day, p.views, p.clicks, p.orders, p.gmv).where(
        p.shop_id == shop_id, p.order_type == GOLD_ORDER_TYPE, p.day >= start, p.day <= end
    )
    out: dict[str, list[PeriodSums]] = defaultdict(list)
    for item_id, day, views, clicks, orders, gmv in (await session.execute(stmt)).all():
        f = [None if v is None else D(v) for v in (views, clicks, orders, gmv)]
        out[item_id].append(PeriodSums(*f, end_day=day))
    return out


@pytest.mark.parametrize("n", [7, 30, 90])
async def test_the_batched_read_gives_the_per_day_paths_results(session, monkeypatch, n):
    shop = await _stored_shop(session)
    monkeypatch.setattr(mw, "a_candidate_items", lambda inp: tuple(p.item_id for p in inp.products))
    checked = 0
    for end in (NEWEST, NEWEST - timedelta(days=5), NEWEST - timedelta(days=17)):
        inp = await mw.load_engine_input(session, shop.id, "shopee", n, end)
        per_day = await _per_day(session, shop.id, end - timedelta(days=n - 1), end)
        assert inp.products
        for p in inp.products:
            for m in METRICS:
                got = dips.leave_one_out(p, m)
                assert got == per_day_leave_one_out(p.window, per_day[p.item_id], m), (end, m)
                checked += got.status == "checked"
    assert checked > 0  # the fixture exercises the check itself, not only its skips


async def test_ties_go_to_the_earliest_day(session):
    shop = await _shop(session)
    days = [END - timedelta(days=6 - i) for i in range(7)]
    tied = {"views": 500, "clicks": 100, "orders": 20, "gmv": D(200_000)}
    for i, day in enumerate(days):
        # "flat": seven equal days; "dip": days 3 and 5 equally bad on every metric
        bad = i in (3, 5)
        for item_id, row in (
            ("flat", tied),
            ("dip", {"views": 300, "clicks": 50, "orders": 5, "gmv": D(25_000)} if bad else tied),
        ):
            session.add(
                ShopeeProductMetricsDaily(
                    shop_id=shop.id, day=day, order_type=GOLD_ORDER_TYPE, item_id=item_id,
                    units=row["orders"], source="order_lines",
                    built_at=datetime(2026, 12, 1, tzinfo=UTC), **row,
                )
            )  # fmt: skip
    await session.flush()
    rows = await MetricWindowsRepo(session).worst_funnel_days(
        shop.id, ("flat", "dip"), days[0], days[-1]
    )
    got = {(r["item_id"], r["metric"]): r["day"] for r in rows}
    assert got == {
        **{("flat", m): days[0] for m in METRICS},
        **{("dip", m): days[3] for m in METRICS},
    }


async def test_the_real_candidate_rule_decides_the_read(session):
    """No monkeypatch: the job asks the engine's own ``a_candidate_items`` (one place)."""
    from juli_backend.services.bottleneck_engine.engine import a_candidate_items

    assert mw.a_candidate_items is a_candidate_items
    shop = await _stored_shop(session)
    with statements() as seen:
        inp = await mw.load_engine_input(session, shop.id, "shopee", 7, NEWEST)
    reads = [s for s in seen if "product_metrics_daily" in s and "row_number" in s.lower()]
    candidates = a_candidate_items(inp)
    assert len(reads) == (1 if candidates else 0)


async def test_the_unavailable_count_is_logged_per_run_without_client_data(
    session, monkeypatch, caplog
):
    import logging

    from juli_backend.jobs import bottleneck_signals as bs
    from juli_backend.services.bottleneck_engine import EngineResult

    shop = await _stored_shop(session)
    monkeypatch.setattr(bs, "run_engine", lambda _inp: EngineResult((), (), 2))
    with caplog.at_level(logging.INFO):
        await bs.write_end_day(session, shop.id, "shopee", 7, NEWEST, stale=None)
    (line,) = [r for r in caplog.records if r.getMessage() == "a_leave_one_out_unavailable"]
    assert (line.shop_id, line.window_days, line.end_day, line.count) == (
        str(shop.id), 7, NEWEST.isoformat(), 2,
    )  # fmt: skip
    plain = logging.LogRecord("", 0, "", 0, "", None, None).__dict__
    extra = {k for k in line.__dict__ if k not in plain and k != "message"}
    assert extra == {"shop_id", "window_days", "end_day", "count"}  # no item id, no figure
