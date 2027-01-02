"""ETL-B5 (rule A, S1 D684 option 1b): the bottleneck step judges the newest COMPLETE day.

- ``MetricWindowsRepo.newest_complete_day``: the newest confirmed ``shop_metrics_daily`` day on or
  before a bound, inside a lookback, with ``orders`` and ``views`` both stated; ``None`` when none;
- ``newest_end_days(..., on_or_before=)``: the stored end days up to a bound;
- ``write_newest(..., yesterday=)``: L = yesterday less the newest complete day (the lookback when
  none); ``stale = L >= STALE_TAIL_DAYS`` (2), Shopee only; a fresh shop is judged on the newest
  stored end day at or before its newest complete day; a stale one on the newest stored end day at
  or before yesterday; never today (the partial day). TikTok: end day at or before yesterday,
  ``stale`` NULL, no log line;
- the chain passes yesterday (VN); ``bottleneck_stale_tail`` carries the judged end day, L, the
  flag and ``basis="newest_complete"`` (counts and dates only).
Synthetic shops and figures only (the ``session`` fixture is SQLite; the Postgres half is
``tests/integration/test_b5_stale_tail_db.py``).
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import delete, select

from juli_backend.jobs import bottleneck_signals as bs
from juli_backend.jobs import metric_windows as mw
from juli_backend.jobs import shop_chain
from juli_backend.models.bottleneck_signals import BottleneckSignal
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.repositories.bottleneck_signals import BottleneckSignalsRepo
from juli_backend.repositories.metric_windows import GOLD_ORDER_TYPE, MetricWindowsRepo
from tests.unit.test_b4_bottleneck_signals import NEWEST, _seeded, _stale_tail, _stored
from tests.unit.test_b4_bottleneck_signals import NOW as B4_NOW
from tests.unit.test_b18_metric_windows import OLD, START, _Factory, _seed, _shop

TODAY = START + timedelta(days=151)  # the partial day of the 06:30 VN run
YESTERDAY = TODAY - timedelta(days=1)
SC_NOW = datetime(2026, 10, 29, 23, 30, tzinfo=UTC)  # 06:30 VN on TODAY
FULL = (5, 100)  # (orders, views): a complete day
NO_ORDERS = (None, 100)
NO_VIEWS = (5, None)
MISSING = None
LOG = "bottleneck_stale_tail"


def _row(shop_id, day: date, orders, views, order_type=GOLD_ORDER_TYPE) -> ShopeeShopMetricsDaily:
    return ShopeeShopMetricsDaily(
        shop_id=shop_id, day=day, order_type=order_type, orders=orders, views=views,
        sources={}, detail={}, built_at=OLD,
    )  # fmt: skip


async def _days(session, shop_id, spec: dict[int, tuple | None], *, today=None) -> None:
    """Restate the last 10 gold days, offset back from YESTERDAY (0 = yesterday): ``spec`` maps an
    offset to (orders, views) or None (no row), every other day is complete. ``today``: the
    current day's own (partial) row, None = none."""
    await session.execute(
        delete(ShopeeShopMetricsDaily).where(
            ShopeeShopMetricsDaily.shop_id == shop_id,
            ShopeeShopMetricsDaily.day >= YESTERDAY - timedelta(days=9),
        )
    )
    for back in range(10):
        stated = spec.get(back, FULL)
        if stated is not None:
            session.add(_row(shop_id, YESTERDAY - timedelta(days=back), *stated))
    if today is not None:
        session.add(_row(shop_id, TODAY, *today))
    await session.flush()


async def _scenario(session, spec, *, platform="shopee", today=(None, None)):
    """A shop whose windows are stored through TODAY (as the windows step does), then its last
    gold days restated as ``spec``."""
    shop = await _shop(session, platform)
    await _seed(session, shop.id, days=152)
    await mw.rebuild_shop(session, shop.id, platform)
    await _days(session, shop.id, spec, today=today)
    return shop


async def _newest(session, shop_id, platform="shopee", window=7):
    return await bs.write_newest(
        session, shop_id, platform, window, yesterday=YESTERDAY, check_tail=platform == "shopee"
    )


def _log(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == LOG]


# -- the repository -----------------------------------------------------------------------------


async def _complete(session, shop_id, on_or_before=YESTERDAY, lookback=7):
    return await MetricWindowsRepo(session).newest_complete_day(shop_id, on_or_before, lookback)


@pytest.mark.parametrize(
    ("spec", "want_back"),
    [
        ({}, 0),
        ({0: NO_ORDERS}, 1),
        ({0: NO_VIEWS}, 1),  # orders but no views is not complete
        ({0: (None, None)}, 1),
        ({0: MISSING, 1: NO_VIEWS}, 2),  # a missing row is incomplete
        ({0: (0, 0)}, 0),  # stated zeros are stated
        ({b: MISSING for b in range(6)}, 6),  # the last day of the lookback
        ({b: MISSING for b in range(7)}, None),  # none in the lookback
    ],
)
async def test_newest_complete_day_is_the_newest_day_with_orders_and_views(
    session, spec, want_back
):
    shop = await _shop(session)
    await _days(session, shop.id, spec)
    want = None if want_back is None else YESTERDAY - timedelta(days=want_back)
    assert await _complete(session, shop.id) == want


async def test_newest_complete_day_ignores_days_after_the_bound(session):
    shop = await _shop(session)
    await _days(session, shop.id, {}, today=FULL)  # today is complete and never counted
    assert await _complete(session, shop.id) == YESTERDAY
    assert await _complete(session, shop.id, YESTERDAY - timedelta(days=2)) == (
        YESTERDAY - timedelta(days=2)
    )


async def test_newest_complete_day_counts_only_this_shops_confirmed_rows(session):
    mine, other = await _shop(session), await _shop(session)
    session.add(_row(mine.id, YESTERDAY, *FULL, order_type="placed"))  # not the gold basis
    session.add(_row(other.id, YESTERDAY, *FULL))  # another shop's day
    await session.flush()
    assert await _complete(session, mine.id) is None


async def test_newest_end_days_stops_at_the_bound(session):
    shop = await _scenario(session, {})
    repo = MetricWindowsRepo(session)
    assert (await repo.newest_end_days(shop.id, 7, 1))[0] == TODAY
    assert await repo.newest_end_days(shop.id, 7, 2, on_or_before=YESTERDAY) == [
        YESTERDAY, YESTERDAY - timedelta(days=1),
    ]  # fmt: skip
    assert await repo.newest_end_days(shop.id, 7, 1, on_or_before=START - timedelta(days=1)) == []


def test_the_threshold_is_two_and_a_tail_of_one_is_the_normal_morning():
    assert bs.STALE_TAIL_DAYS == 2
    assert [bs.stale_from_tail(n) for n in (0, 1, 2, 3, 7)] == [False] * 2 + [True] * 3


# -- write_newest -------------------------------------------------------------------------------


async def test_a_healthy_seller_centre_shop_is_judged_on_the_day_before_yesterday(session, caplog):
    # yesterday has orders but no views (Seller Centre traffic lands in the afternoon); today is
    # partial: the newest complete day is the one before yesterday, L = 1, not stale
    shop = await _scenario(session, {0: NO_VIEWS}, today=(1, None))
    with caplog.at_level(logging.INFO):
        wrote = await _newest(session, shop.id)
    assert wrote is not None and wrote.end_day == (YESTERDAY - timedelta(days=1)).isoformat()
    rows = await _stored(session, shop.id, 7, YESTERDAY - timedelta(days=1))
    assert rows and {r.stale for r in rows} == {False}
    (line,) = _log(caplog)
    assert (line.end_day, line.stale_tail_days, line.stale) == (wrote.end_day, 1, False)


@pytest.mark.parametrize("today", [FULL, NO_VIEWS, (None, None), MISSING])
async def test_a_day_of_today_is_never_judged(session, today):
    shop = await _scenario(session, {}, today=today)
    wrote = await _newest(session, shop.id)
    assert wrote is not None and wrote.end_day == YESTERDAY.isoformat()  # L = 0
    assert await _stored(session, shop.id, 7, TODAY) == []


async def test_orders_but_no_views_yesterday_is_not_judged_on_yesterday(session):
    shop = await _scenario(session, {0: NO_VIEWS})
    wrote = await _newest(session, shop.id)
    assert wrote is not None and wrote.end_day != YESTERDAY.isoformat()


@pytest.mark.parametrize(
    ("spec", "tail", "stale", "end_back"),
    [
        ({}, 0, False, 0),
        ({0: NO_ORDERS}, 1, False, 1),  # L = 1: the normal morning
        ({0: MISSING, 1: NO_VIEWS}, 2, True, 0),  # L = 2: stale, the marker on yesterday
        ({0: NO_VIEWS, 1: NO_ORDERS, 2: MISSING}, 3, True, 0),
    ],
)
async def test_the_boundary_is_two_and_the_end_day_never_passes_yesterday(
    session, caplog, spec, tail, stale, end_back
):
    shop = await _scenario(session, spec, today=FULL)
    with caplog.at_level(logging.INFO):
        wrote = await _newest(session, shop.id)
    end = YESTERDAY - timedelta(days=end_back)
    assert wrote is not None and wrote.end_day == end.isoformat()
    rows = await _stored(session, shop.id, 7, end)
    assert rows and {r.stale for r in rows} == {stale}
    (line,) = _log(caplog)
    assert (line.stale_tail_days, line.stale) == (tail, stale)


async def test_no_complete_day_in_the_lookback_is_stale_with_the_lookback_as_tail(session, caplog):
    shop = await _scenario(session, {b: MISSING for b in range(7)})
    with caplog.at_level(logging.INFO):
        wrote = await _newest(session, shop.id)
    assert wrote is not None and wrote.end_day == YESTERDAY.isoformat()
    (line,) = _log(caplog)
    assert (line.stale_tail_days, line.stale) == (7, True)


async def test_the_lookback_is_the_window(session, caplog):
    spec = {b: MISSING for b in range(9)}  # days 0..8 back incomplete, 9 back complete
    shop = await _scenario(session, spec)
    with caplog.at_level(logging.INFO):
        await _newest(session, shop.id, window=30)
    (line,) = _log(caplog)
    assert (line.stale_tail_days, line.stale) == (9, True)


async def test_a_fresh_shop_with_no_window_on_its_complete_day_takes_the_older_stored_one(session):
    shop = await _scenario(session, {0: NO_VIEWS})  # complete day: YESTERDAY - 1
    await MetricWindowsRepo(session).replace_windows(
        shop.id, 7, [YESTERDAY - timedelta(days=1)], []
    )  # that day's window is gone
    wrote = await _newest(session, shop.id)
    assert wrote is not None and wrote.end_day == (YESTERDAY - timedelta(days=2)).isoformat()


async def test_a_shop_with_no_window_at_or_before_the_day_writes_nothing(session):
    shop = await _shop(session)
    await _days(session, shop.id, {})
    assert await _newest(session, shop.id) is None


async def test_the_log_line_has_the_judged_day_the_tail_and_the_basis(session, caplog):
    shop = await _scenario(session, {0: NO_VIEWS})
    with caplog.at_level(logging.INFO):
        for n in (7, 30, 90):
            await _newest(session, shop.id, window=n)
    events = _log(caplog)
    assert sorted(r.window_days for r in events) == [7, 30, 90]
    end = (YESTERDAY - timedelta(days=1)).isoformat()
    for r in events:
        assert (r.shop_id, r.end_day, r.stale_tail_days, r.stale, r.basis) == (
            str(shop.id), end, 1, False, "newest_complete",
        )  # fmt: skip


async def test_tiktok_is_judged_on_the_newest_stored_day_up_to_yesterday_unchecked(session, caplog):
    shop = await _scenario(session, {b: MISSING for b in range(7)}, platform="tiktok", today=FULL)
    with caplog.at_level(logging.INFO):
        wrote = await _newest(session, shop.id, "tiktok")
    assert wrote is not None and wrote.end_day == YESTERDAY.isoformat()
    rows = await _stored(session, shop.id, 7, YESTERDAY)
    assert rows and {r.stale for r in rows} == {None}
    assert _log(caplog) == []


# -- the chain step -----------------------------------------------------------------------------


async def _run(session, shop_id, platform="shopee", now=B4_NOW):
    ctx = shop_chain.new_context(shop_id, platform)
    return await shop_chain.run_step("bottleneck", _Factory(session), ctx, now=now)


@pytest.mark.parametrize(
    ("tail", "stale"), [(0, False), (1, False), (2, True), (3, True), (5, True)]
)
async def test_the_step_writes_stale_from_the_tail_on_every_window(session, tail, stale):
    shop = await _seeded(session)
    await _stale_tail(session, shop.id, tail)
    ctx = await _run(session, shop.id)
    for n in (7, 30, 90):
        end = date.fromisoformat(ctx["bottleneck"][str(n)]["end_day"])
        assert end <= NEWEST
        rows = await _stored(session, shop.id, n, end)
        assert rows and {r.stale for r in rows} == {stale}, n


async def test_the_step_judges_yesterday_vn_not_the_newest_stored_day(session):
    shop = await _scenario(session, {}, today=FULL)
    ctx = await _run(session, shop.id, now=SC_NOW)
    assert {ctx["bottleneck"][str(n)]["end_day"] for n in (7, 30, 90)} == {YESTERDAY.isoformat()}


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


async def test_a_tiktok_run_logs_no_tail(session, caplog):
    shop = await _seeded(session, "tiktok")
    with caplog.at_level(logging.INFO):
        await _run(session, shop.id, "tiktok")
    assert _log(caplog) == []


def test_the_chain_has_no_data_check_step_and_keeps_the_rest_in_order():
    assert "data_check" not in shop_chain.STEPS and "data_check" not in shop_chain.STEP_FNS
    assert shop_chain.STEPS[:4] == ("facts", "gold", "windows", "bottleneck")
    assert shop_chain.STEPS.index("card_sync") == shop_chain.STEPS.index("bottleneck") + 1


async def test_the_backfill_still_writes_null(session):
    shop = await _seeded(session)
    await _stale_tail(session, shop.id, 5)
    report = bs.BackfillReport()
    await bs.backfill_shop(session, shop.id, "shopee", report, yesterday=NEWEST)
    await session.flush()
    older = await _stored(session, shop.id, 7, NEWEST - timedelta(days=1))
    assert older and {r.stale for r in older} == {None}


# -- the deploy backfill anchors on the newest judged end day, never past yesterday -------------


async def _backfill(session, shop_id, *, yesterday=YESTERDAY) -> bs.BackfillReport:
    report = bs.BackfillReport()
    await bs.backfill_shop(session, shop_id, "shopee", report, yesterday=yesterday)
    await session.flush()
    return report


async def _written_days(session, shop_id) -> dict[int, set[date]]:
    found = (
        await session.execute(
            select(BottleneckSignal.window_days, BottleneckSignal.end_day).where(
                BottleneckSignal.shop_id == shop_id
            )
        )
    ).all()
    out: dict[int, set[date]] = {}
    for n, day in found:
        out.setdefault(n, set()).add(day)
    return out


async def test_after_the_step_judged_the_day_before_yesterday_the_backfill_goes_older(session):
    shop = await _scenario(session, {0: NO_VIEWS})  # the step judges YESTERDAY - 1
    await _run(session, shop.id, now=SC_NOW)
    await _backfill(session, shop.id)
    judged = YESTERDAY - timedelta(days=1)
    want = {judged, judged - timedelta(days=1), judged - timedelta(days=2)}
    assert await _written_days(session, shop.id) == {7: want, 30: want, 90: want}  # not Y, TODAY


async def test_with_no_marker_the_backfill_writes_nothing_after_yesterday(session):
    shop = await _scenario(session, {}, today=FULL)  # windows stored through TODAY
    report = await _backfill(session, shop.id)
    assert report.by_window == {7: 2, 30: 2, 90: 2}
    two_before = {YESTERDAY - timedelta(days=1), YESTERDAY - timedelta(days=2)}
    assert await _written_days(session, shop.id) == {7: two_before, 30: two_before, 90: two_before}


async def test_a_second_backfill_run_after_the_step_writes_nothing(session):
    shop = await _scenario(session, {0: NO_VIEWS})
    await _run(session, shop.id, now=SC_NOW)
    first = await _backfill(session, shop.id)
    assert first.end_days_written == 6
    second = await _backfill(session, shop.id)
    assert (second.end_days_written, second.rows) == (0, 0)
    assert await bs.pending_end_days(session, shop.id, yesterday=YESTERDAY) == []


async def test_latest_judged_still_returns_the_steps_marker_after_the_backfill(session):
    shop = await _scenario(session, {0: NO_VIEWS})
    await _run(session, shop.id, now=SC_NOW)
    await _backfill(session, shop.id)
    for n in (7, 30, 90):
        marker = await BottleneckSignalsRepo(session).latest_judged(shop.id, n)
        assert marker is not None
        assert (marker.end_day, marker.stale) == (YESTERDAY - timedelta(days=1), False)


async def test_the_backfill_never_passes_yesterday_even_with_a_newer_marker(session):
    shop = await _scenario(session, {}, today=FULL)
    await bs.write_end_day(session, shop.id, "shopee", 7, TODAY, stale=False)  # an old-rule row
    await session.flush()
    pending = await bs.pending_end_days(session, shop.id, yesterday=YESTERDAY)
    assert {d for n, d in pending if n == 7} == {
        YESTERDAY - timedelta(days=1), YESTERDAY - timedelta(days=2),
    }  # fmt: skip
