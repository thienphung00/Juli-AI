"""ETL-B5 (rule A, S1 D684): ``stale`` on the judged marker comes from the engine's own days.

- ``MetricWindowsRepo.incomplete_tail_days``: the consecutive incomplete days at the end of the
  window, counted back from the end day, over the confirmed ``shop_metrics_daily`` rows. A day is
  complete when its row exists with ``orders`` and ``views`` both stated; a missing row is
  incomplete; the count stops at the first complete day and never passes the window length;
- ``stale = L >= STALE_TAIL_DAYS`` (3) for a Shopee shop, NULL for TikTok (not checked);
- the chain's ``bottleneck`` step writes it from the rule, not from the Ops freshness alert, and
  logs L on every run (counts and dates only); the chain has no ``data_check`` step any more.
Synthetic shops and figures only (the ``session`` fixture is SQLite; the Postgres half is
``tests/integration/test_b5_stale_tail_db.py``).
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta

import pytest

from juli_backend.jobs import bottleneck_signals as bs
from juli_backend.jobs import shop_chain
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.repositories.metric_windows import GOLD_ORDER_TYPE, MetricWindowsRepo
from tests.unit.test_b4_bottleneck_signals import NEWEST, _seeded, _stale_tail, _stored
from tests.unit.test_b18_metric_windows import OLD, _Factory, _shop

END = date(2027, 1, 1)
NOW = datetime(2027, 1, 1, 6, 30, tzinfo=UTC)
FULL = (5, 100)  # (orders, views): a complete day
NO_ORDERS = (None, 100)
NO_VIEWS = (5, None)
MISSING = None


def _row(shop_id, day: date, orders, views, order_type=GOLD_ORDER_TYPE) -> ShopeeShopMetricsDaily:
    return ShopeeShopMetricsDaily(
        shop_id=shop_id, day=day, order_type=order_type, orders=orders, views=views,
        sources={}, detail={}, built_at=OLD,
    )  # fmt: skip


async def _days(session, shop_id, spec: dict[int, tuple | None], *, window=7) -> int:
    """Store the days of ``spec`` (offset back from END -> (orders, views), None = no row), every
    other day of the window complete, and return the repository's L."""
    for back in range(window + 2):
        stated = spec.get(back, FULL)
        if stated is not None:
            session.add(_row(shop_id, END - timedelta(days=back), *stated))
    await session.flush()
    return await MetricWindowsRepo(session).incomplete_tail_days(shop_id, END, window)


@pytest.mark.parametrize(
    ("spec", "want"),
    [
        ({}, 0),
        ({0: NO_ORDERS}, 1),
        ({0: MISSING, 1: NO_VIEWS}, 2),
        ({0: MISSING, 1: MISSING, 2: MISSING}, 3),
        ({0: NO_ORDERS, 1: NO_VIEWS, 2: MISSING, 3: NO_ORDERS}, 4),
        ({0: MISSING}, 1),  # a missing row is incomplete
        ({0: NO_ORDERS}, 1),  # orders NULL alone
        ({0: NO_VIEWS}, 1),  # views NULL alone
        ({0: (None, None)}, 1),
        ({0: MISSING, 2: MISSING}, 1),  # a complete day in the middle stops the count
        ({1: MISSING, 2: MISSING, 3: MISSING}, 0),  # an incomplete run that does not end at END
        ({b: MISSING for b in range(7)}, 7),  # all of the window
        ({b: MISSING for b in range(9)}, 7),  # capped at the window length
        ({0: (0, 0)}, 0),  # stated zeros are stated
    ],
)
async def test_the_tail_counts_incomplete_days_back_from_the_end_day(session, spec, want):
    shop = await _shop(session)
    assert await _days(session, shop.id, spec) == want


async def test_the_real_case_three_incomplete_days_after_a_complete_one_is_stale(session):
    shop = await _shop(session)
    spec = {0: MISSING, 1: NO_VIEWS, 2: NO_ORDERS}  # 01-01, 12-31, 12-30; 12-29 complete
    tail = await _days(session, shop.id, spec)
    assert tail == 3 and bs.stale_from_tail(tail) is True


async def test_the_window_is_the_cap_of_the_tail(session):
    shop = await _shop(session)
    assert await _days(session, shop.id, {b: MISSING for b in range(9)}, window=3) == 3


async def test_only_the_confirmed_rows_of_this_shop_count(session):
    mine, other = await _shop(session), await _shop(session)
    session.add(_row(mine.id, END, *FULL, order_type="placed"))  # not the gold basis
    session.add(_row(other.id, END, *FULL))  # another shop's day
    await session.flush()
    assert await MetricWindowsRepo(session).incomplete_tail_days(mine.id, END, 7) == 7


def test_the_threshold_is_three_and_two_is_the_normal_morning():
    assert bs.STALE_TAIL_DAYS == 3
    assert [bs.stale_from_tail(n) for n in (0, 1, 2, 3, 4, 7)] == [False] * 3 + [True] * 3


# -- the chain step -------------------------------------------------------------------------------


async def _run(session, shop_id, platform="shopee"):
    ctx = shop_chain.new_context(shop_id, platform)
    return await shop_chain.run_step("bottleneck", _Factory(session), ctx, now=NOW)


@pytest.mark.parametrize(("tail", "stale"), [(0, False), (2, False), (3, True), (5, True)])
async def test_the_step_writes_stale_from_the_tail_on_every_window(session, tail, stale):
    shop = await _seeded(session)
    await _stale_tail(session, shop.id, tail)
    ctx = await _run(session, shop.id)
    for n in (7, 30, 90):
        end = date.fromisoformat(ctx["bottleneck"][str(n)]["end_day"])
        rows = await _stored(session, shop.id, n, end)
        assert rows and {r.stale for r in rows} == {stale}, n


async def test_an_alert_that_would_fire_does_not_make_the_day_stale(session, monkeypatch):
    from juli_backend.services.ingest import freshness

    async def fires(*_a, **_k):
        return {"title": "synthetic alert"}

    monkeypatch.setattr(freshness, "alert_content", fires)
    shop = await _seeded(session)  # the tail is complete: L = 0
    await _run(session, shop.id)
    assert {r.stale for r in await _stored(session, shop.id)} == {False}


async def test_a_silent_alert_does_not_hide_a_stale_tail(session, monkeypatch):
    from juli_backend.services.ingest import freshness

    async def silent(*_a, **_k):
        return None

    monkeypatch.setattr(freshness, "alert_content", silent)
    shop = await _seeded(session)
    await _stale_tail(session, shop.id, 3)
    await _run(session, shop.id)
    assert {r.stale for r in await _stored(session, shop.id)} == {True}


async def test_tiktok_stays_unchecked_whatever_its_tail(session):
    shop = await _seeded(session, "tiktok")
    await _stale_tail(session, shop.id, 5)
    await _run(session, shop.id, "tiktok")
    rows = await _stored(session, shop.id)
    assert rows and {r.stale for r in rows} == {None}


async def test_the_step_logs_the_tail_per_window_with_counts_and_dates_only(session, caplog):
    shop = await _seeded(session)
    await _stale_tail(session, shop.id, 3)
    with caplog.at_level(logging.INFO):
        await _run(session, shop.id)
    events = [r for r in caplog.records if r.getMessage() == "bottleneck_stale_tail"]
    assert sorted(r.window_days for r in events) == [7, 30, 90]
    for r in events:
        assert (r.shop_id, r.end_day) == (str(shop.id), NEWEST.isoformat())
        assert (r.stale_tail_days, r.stale) == (3, True)


async def test_a_tiktok_run_logs_no_tail(session, caplog):
    shop = await _seeded(session, "tiktok")
    with caplog.at_level(logging.INFO):
        await _run(session, shop.id, "tiktok")
    assert [r for r in caplog.records if r.getMessage() == "bottleneck_stale_tail"] == []


def test_the_chain_has_no_data_check_step_and_keeps_the_rest_in_order():
    assert "data_check" not in shop_chain.STEPS and "data_check" not in shop_chain.STEP_FNS
    assert shop_chain.STEPS[:4] == ("facts", "gold", "windows", "bottleneck")
    assert shop_chain.STEPS.index("card_sync") == shop_chain.STEPS.index("bottleneck") + 1


async def test_the_backfill_still_writes_null(session):
    shop = await _seeded(session)
    await _stale_tail(session, shop.id, 5)
    report = bs.BackfillReport()
    await bs.backfill_shop(session, shop.id, "shopee", report)
    await session.flush()
    older = await _stored(session, shop.id, 7, NEWEST - timedelta(days=1))
    assert older and {r.stale for r in older} == {None}
