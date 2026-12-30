"""ETL-B5 t5 (D846), producer side: the per-day funnel sums of the (a) candidates reach the engine.

- ``adapters.with_day_sums``: stored daily rows (plain mappings) become ``ItemSeries.day_sums`` of
  the asked items only; an asked item without a row gets an empty tuple (edge 5 in the engine);
- ``load_engine_input`` reads the days in ONE statement per engine run, only for the items whose
  rule 1 reaches (a) and only over the current window's days; no candidate, no read (egress, S1);
- on the real gold rows, the days sum to the stored window (the engine's check is live).
Synthetic shops and figures only (the ``session`` fixture is SQLite; the Postgres half, RLS, is
``tests/integration/test_b5_single_day_dips_db.py``).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal as D
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import Engine

from juli_backend.jobs import metric_windows as mw
from juli_backend.repositories.metric_windows import MetricWindowsRepo
from juli_backend.services.bottleneck_engine import EngineInput, ItemSeries, PeriodSums
from juli_backend.services.bottleneck_engine import adapters as ad
from tests.unit.test_b18_metric_windows import DAYS, START, _seed, _shop
from tests.unit.test_bottleneck_engine import END, FLAT_SHOP

NEWEST = START + timedelta(days=DAYS - 1)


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
def _day(item_id: str, day: date, views=10, clicks=2, orders=1, gmv=100) -> dict[str, Any]:
    return {"item_id": item_id, "day": day, "views": views, "clicks": clicks, "orders": orders,
            "gmv": None if gmv is None else D(gmv)}  # fmt: skip


def test_with_day_sums_sets_the_asked_items_days_oldest_first():
    a, b, c = (ItemSeries(i, PeriodSums()) for i in ("a", "b", "c"))
    inp = EngineInput("shopee", 7, END, FLAT_SHOP, (a, b, c))
    rows = [_day("a", END), _day("a", END - timedelta(days=1), views=None), _day("c", END)]
    out = ad.with_day_sums(inp, ("a", "b"), rows)
    got = {p.item_id: p.day_sums for p in out.products}
    assert got["a"] == (
        PeriodSums(views=None, clicks=D(2), orders=D(1), gmv=D(100), end_day=END - timedelta(1)),
        PeriodSums(views=D(10), clicks=D(2), orders=D(1), gmv=D(100), end_day=END),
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
    assert all(p.day_sums is None for p in inp.products)


async def test_with_a_candidate_exactly_one_extra_statement_over_the_window_days(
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
        got = by_item[item_id].day_sums
        assert got and all(first <= d.end_day <= NEWEST for d in got)
    assert {p.item_id for p in inp.products if p.day_sums is not None} == {"1001", "1002"}


async def test_the_read_days_sum_to_the_stored_window(session, monkeypatch):
    """Producer side: the gold days the read returns ARE the stored window's days (the engine's
    match check passes on real rows, so the leave-one-out check is live, not edge 5)."""
    shop = await _stored_shop(session)
    monkeypatch.setattr(mw, "a_candidate_items", lambda inp: tuple(p.item_id for p in inp.products))
    inp = await mw.load_engine_input(session, shop.id, "shopee", 7, NEWEST)
    assert inp.products
    for p in inp.products:
        assert p.day_sums
        for f in ("views", "clicks", "orders", "gmv"):
            stated = [getattr(d, f) for d in p.day_sums if d.orders is not None]
            stated = [v for v in stated if v is not None]
            want = getattr(p.window, f)
            assert (sum(stated, D(0)) if stated else None) == want, (p.item_id, f)


async def test_the_real_candidate_rule_decides_the_read(session):
    """No monkeypatch: the job asks the engine's own ``a_candidate_items`` (one place)."""
    from juli_backend.services.bottleneck_engine.engine import a_candidate_items

    assert mw.a_candidate_items is a_candidate_items
    shop = await _stored_shop(session)
    with statements() as seen:
        inp = await mw.load_engine_input(session, shop.id, "shopee", 7, NEWEST)
    reads = [
        s for s in seen if "product_metrics_daily" in s and "product_metrics_daily.item_id IN" in s
    ]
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
