"""ETL-B17: full TikTok history -- the walk has no look-back cap (A4), stops per dataset (edge 1),
counts empty DAYS (edge 2), and ties the channel-block re-read to the history floor (A7).

Synthetic shops only (``FakeAnalyticsResource``); analytics rows go through the real ETL
consumer into ``analytics_performance_intervals`` (``Handoffs`` in ``test_shop_ingestion``).
"""

from __future__ import annotations

import inspect
from datetime import date, timedelta

import pytest

from juli_backend.services.onboarding import history
from juli_backend.workers.services.polling import analytics_range
from juli_backend.workers.services.polling import ingestion as ingestion_module
from juli_backend.workers.services.polling.analytics_range import (
    BLOCKS_REREAD_DAYS,
    reread_product_blocks,
)
from juli_backend.workers.services.polling.ingestion import run_history_chunks
from tests.support.shop_ingestion_fakes import (
    FakeAnalyticsResource,
    FakeRateLimiter,
    make_resources,
)
from tests.unit.test_shop_ingestion import (
    CONFIG,
    LATEST,
    NOW,
    Handoffs,
    _count_score,
    _fast,
    _make_shop,
    _no_sleep,
    _product_days,
    _state,
)

FAST_START = LATEST - timedelta(days=29)


async def _history(session, shop, analytics, *, chunk_days: int = 30, **kwargs):
    return await run_history_chunks(
        session=session,
        config=CONFIG,
        shop_id=shop.id,
        rate_limiter=FakeRateLimiter(),
        handoff_fn=Handoffs(session),
        create_resources=lambda _cfg: make_resources(analytics),
        sleep=_no_sleep,
        now=NOW,
        chunk_days=chunk_days,
        **kwargs,
    )


# -- A4: no fixed look-back cap ---------------------------------------------------------------


def test_there_is_no_look_back_setting_left():
    assert not hasattr(history, "max_lookback_days")
    assert not hasattr(history, "MAX_LOOKBACK_DAYS_ENV")
    assert not hasattr(ingestion_module, "history_max_lookback_days")
    assert "max_lookback_days" not in inspect.signature(run_history_chunks).parameters
    # The onboarding strip keeps its progress target; it limits nothing.
    assert history.history_target_days() == history.HISTORY_TARGET_DAYS == 180


@pytest.mark.asyncio
async def test_a_shop_tiktok_answers_200_days_back_for_walks_past_180_days(session, monkeypatch):
    monkeypatch.setenv("SHOP_HISTORY_MAX_LOOKBACK_DAYS", "30")  # a stale env value: ignored
    shop = await _make_shop(session, label="b17deep")
    analytics = FakeAnalyticsResource(
        prefix="b17d", earliest_data=LATEST - timedelta(days=200), products=("p1",), skus=()
    )
    await _fast(session, shop, analytics, score_fn=_count_score)

    result = await _history(session, shop, analytics, max_chunks=30, chunk_days=60)

    assert result.done and result.reason == "no_data"
    days = await _product_days(session, shop.id)
    assert min(days) == LATEST - timedelta(days=200)
    assert len(days) == 201  # every day TikTok had, none skipped
    assert (await _state(session, shop.id)).history_done_at is not None


@pytest.mark.asyncio
async def test_a_refusal_before_day_n_ends_the_walk_at_day_n(session):
    shop = await _make_shop(session, label="b17oor")
    analytics = FakeAnalyticsResource(
        prefix="b17o", earliest_data=date(2024, 1, 1), products=("p1",), skus=()
    )
    await _fast(session, shop, analytics, score_fn=_count_score)
    limit = LATEST - timedelta(days=190)
    analytics.out_of_range_before = limit

    result = await _history(session, shop, analytics, max_chunks=40, chunk_days=60)

    assert result.done and result.reason == "out_of_range"
    state = await _state(session, shop.id)
    assert state.history_earliest_date == limit
    assert min(await _product_days(session, shop.id)) == limit


# -- edge 1: out of range is per dataset ------------------------------------------------------


@pytest.mark.asyncio
async def test_one_dataset_refusing_does_not_end_the_walk_for_the_others(session):
    shop = await _make_shop(session, label="b17per")
    analytics = FakeAnalyticsResource(
        prefix="b17p", earliest_data=LATEST - timedelta(days=100), products=("p1",)
    )
    await _fast(session, shop, analytics, score_fn=_count_score)
    # The SKU list stops at ~60 days; products and the shop read keep answering.
    analytics.out_of_range_before_by_call["list_sku_performance_all"] = LATEST - timedelta(days=60)

    result = await _history(session, shop, analytics, max_chunks=20)

    assert result.done and result.reason == "no_data"
    assert min(await _product_days(session, shop.id)) == LATEST - timedelta(days=100)


@pytest.mark.asyncio
async def test_every_dataset_refusing_ends_the_walk(session):
    shop = await _make_shop(session, label="b17all")
    analytics = FakeAnalyticsResource(
        prefix="b17a", earliest_data=date(2024, 1, 1), products=("p1",), skus=()
    )
    await _fast(session, shop, analytics, score_fn=_count_score)
    limit = LATEST - timedelta(days=50)
    for call in ("list_sku_performance_all", "list_product_performance_all"):
        analytics.out_of_range_before_by_call[call] = limit - timedelta(days=40)
    analytics.out_of_range_before_by_call["get_shop_performance"] = limit

    result = await _history(session, shop, analytics, max_chunks=40)

    # Products answer 40 days past the shop read's limit: the walk goes on until all refuse.
    assert result.done and result.reason == "out_of_range"
    assert min(await _product_days(session, shop.id)) == limit - timedelta(days=40)


# -- edge 2: the empty streak is counted in days ---------------------------------------------


def test_the_empty_stop_is_sixty_days():
    assert ingestion_module.HISTORY_EMPTY_DAYS_TO_STOP == 60
    assert "empty_chunks_to_stop" not in inspect.signature(run_history_chunks).parameters


@pytest.mark.asyncio
async def test_two_quiet_days_do_not_end_the_walk(session):
    shop = await _make_shop(session, label="b17quiet")
    quiet = frozenset({FAST_START - timedelta(days=3), FAST_START - timedelta(days=4)})
    analytics = FakeAnalyticsResource(
        prefix="b17q", earliest_data=FAST_START - timedelta(days=10), quiet_days=quiet
    )
    await _fast(session, shop, analytics, score_fn=_count_score)

    # One-day chunks: under the old rule, two empty chunks in a row ended the walk here.
    result = await _history(
        session, shop, analytics, max_chunks=12, chunk_days=1, empty_days_to_stop=5
    )

    days = await _product_days(session, shop.id)
    assert min(days) == FAST_START - timedelta(days=10)
    assert not quiet & days
    assert result.reason in {"chunk_budget", "no_data"}


@pytest.mark.asyncio
async def test_sixty_empty_days_end_the_walk_whatever_the_chunk_size(session):
    shop = await _make_shop(session, label="b17empty")
    analytics = FakeAnalyticsResource(prefix="b17e", earliest_data=FAST_START - timedelta(days=5))
    await _fast(session, shop, analytics, score_fn=_count_score)

    result = await _history(session, shop, analytics, max_chunks=20, chunk_days=20)

    assert result.done and result.reason == "no_data"
    state = await _state(session, shop.id)
    # The first 20-day chunk has 5 days with data; then three empty 20-day chunks.
    assert state.history_earliest_date == FAST_START - timedelta(days=80)
    assert state.history_empty_chunks == 60  # the column now holds the streak in days


# -- G-SPEED 0: calls per history day stay bounded ---------------------------------------------


@pytest.mark.asyncio
async def test_a_history_chunk_spends_one_product_list_call_per_day(session):
    shop = await _make_shop(session, label="b17speed")
    analytics = FakeAnalyticsResource(prefix="b17s", earliest_data=LATEST - timedelta(days=200))
    await _fast(session, shop, analytics, score_fn=_count_score)
    before_lists = len(analytics.calls["list_product_performance_all"])
    before_details = len(analytics.calls["get_product_performance"])

    result = await _history(session, shop, analytics, max_chunks=1)

    assert len(result.chunks) == 1
    days = (result.chunks[0][1] - result.chunks[0][0]).days
    assert days == 30
    assert len(analytics.calls["list_product_performance_all"]) - before_lists == days
    # One 1D detail call per listed product for the whole chunk, never per day.
    assert len(analytics.calls["get_product_performance"]) - before_details == len(
        analytics.products
    )


# -- A7: the channel-block re-read follows the history floor ----------------------------------


def test_the_block_re_read_floor_is_the_history_floor():
    blocks_reread_floor = analytics_range.blocks_reread_floor
    today = date(2026, 12, 19)
    assert blocks_reread_floor(today, None) == today - timedelta(days=BLOCKS_REREAD_DAYS)
    deep = today - timedelta(days=400)
    assert blocks_reread_floor(today, deep) == deep


@pytest.mark.asyncio
async def test_the_block_re_read_walks_past_90_days_to_the_history_floor(session):
    analytics = FakeAnalyticsResource(prefix="b17r", earliest_data=LATEST - timedelta(days=200))
    today = LATEST + timedelta(days=1)
    floor = today - timedelta(days=120)
    state: dict = {}
    windows = []
    while True:
        reread = await reread_product_blocks(
            resource=analytics,
            rate_limiter=FakeRateLimiter(),
            handoff_fn=Handoffs(session),
            app_id="app",
            shop_id="shop-b17r",
            sync_state=state,
            today=today,
            history_floor=floor,
        )
        if reread is None:
            break
        windows.append(reread)
    assert windows[-1].start == floor
    assert sum(len(w.days) for w in windows) == 120


# -- shops whose walk ended at the old 180-day cap are reopened once (N1) ---------------------
#
# The old code stopped a walk with reason ``max_lookback`` exactly at ``today - 180`` (its
# floor) and logged the reason only; the stored shape of such a stop is: done, earliest day ==
# done day - 180, fewer than 60 empty days. The new code never produces that stop.


async def _finish_walk(session, shop, *, done_at, earliest, empty):
    from sqlalchemy import update

    from juli_backend.models.ingestion import ShopIngestionState
    from juli_backend.repositories.tiktok_credentials import TikTokSyncStateRepo

    await session.execute(
        update(ShopIngestionState)
        .where(ShopIngestionState.shop_id == shop.id)
        .values(history_done_at=done_at, history_earliest_date=earliest, history_empty_chunks=empty)
    )
    await TikTokSyncStateRepo(session).save(
        shop.id,
        {analytics_range.BLOCKS_REREAD_STATE_KEY: (LATEST - timedelta(days=90)).toordinal()},
    )
    await session.commit()


async def _reread_cursor(session, shop):
    from juli_backend.repositories.tiktok_credentials import TikTokSyncStateRepo

    return (await TikTokSyncStateRepo(session).load(shop.id)).get(
        analytics_range.BLOCKS_REREAD_STATE_KEY
    )


def _capped_stop(done_on):
    from datetime import datetime

    done_at = datetime(done_on.year, done_on.month, done_on.day, 19, 43)
    return done_at, done_on - timedelta(days=180)


@pytest.mark.asyncio
async def test_a_walk_stopped_at_the_old_cap_is_reopened_whenever_it_finished(session):
    """Including a walk the old code finished AFTER 2026-12-19 but before the deploy."""
    shop = await _make_shop(session, label="b17reopen")
    analytics = FakeAnalyticsResource(prefix="b17o", earliest_data=LATEST - timedelta(days=400))
    await _fast(session, shop, analytics, score_fn=_count_score)
    done_at, earliest = _capped_stop(date(2026, 12, 21))
    await _finish_walk(session, shop, done_at=done_at, earliest=earliest, empty=0)

    result = await _history(session, shop, analytics, max_chunks=1)

    assert result.reason != "already_done" and result.chunks, "the walk goes on"
    state = await _state(session, shop.id)
    assert state.history_done_at is None
    assert not await _reread_cursor(session, shop), "the re-read starts again from today"


@pytest.mark.asyncio
async def test_a_walk_that_ended_on_no_data_or_a_refusal_is_left_alone(session):
    shop = await _make_shop(session, label="b17keep")
    analytics = FakeAnalyticsResource(prefix="b17k", earliest_data=LATEST - timedelta(days=200))
    await _fast(session, shop, analytics, score_fn=_count_score)
    done_at, capped = _capped_stop(date(2026, 11, 2))
    cases = (
        (capped, ingestion_module.HISTORY_EMPTY_DAYS_TO_STOP),  # the 60-empty-day stop
        (capped + timedelta(days=7), 0),  # a refusal short of the old floor
    )
    for earliest, empty in cases:
        await _finish_walk(session, shop, done_at=done_at, earliest=earliest, empty=empty)

        result = await _history(session, shop, analytics, max_chunks=1)

        assert (result.done, result.reason) == (True, "already_done")
        assert await _reread_cursor(session, shop) == (LATEST - timedelta(days=90)).toordinal()


@pytest.mark.parametrize("refused_days_past_the_old_floor", [20, 0], ids=["further", "at-once"])
@pytest.mark.asyncio
async def test_a_reopened_walk_that_finishes_at_the_refusal_is_not_reopened_again(
    session, refused_days_past_the_old_floor
):
    """R2-6: reopen -> the walk finishes again where TikTok refuses -> the next run leaves it
    alone (``already_done``), its done stamp and re-read cursor untouched."""
    from datetime import datetime

    shop = await _make_shop(session, label=f"b17once{refused_days_past_the_old_floor}")
    done_at = datetime(2026, 7, 15, 19, 43)  # the old code finished the day before NOW
    old_floor = done_at.date() - timedelta(days=180)
    analytics = FakeAnalyticsResource(
        prefix=f"b17r{refused_days_past_the_old_floor}",
        earliest_data=LATEST - timedelta(days=400),
        out_of_range_before=old_floor - timedelta(days=refused_days_past_the_old_floor),
    )
    await _fast(session, shop, analytics, score_fn=_count_score)
    await _finish_walk(session, shop, done_at=done_at, earliest=old_floor, empty=0)

    first = await _history(session, shop, analytics, max_chunks=20)

    assert (first.done, first.reason) == (True, "out_of_range"), "reopened, finished again"
    state = await _state(session, shop.id)
    assert state.history_done_at is not None and state.history_done_at != done_at
    assert not ingestion_module.stopped_at_old_cap(state)
    stamp, cursor = state.history_done_at, await _reread_cursor(session, shop)

    second = await _history(session, shop, analytics, max_chunks=20)

    assert (second.done, second.reason) == (True, "already_done"), "not reopened again"
    assert (await _state(session, shop.id)).history_done_at == stamp
    assert await _reread_cursor(session, shop) == cursor


def test_the_reopen_runs_once():
    """After a reopen the walk ends under the new rules, which never leave the old stop's
    shape behind with fewer than 60 empty days at exactly done - 180 unless TikTok itself
    refuses there; the date-keyed constant is gone."""
    assert not hasattr(ingestion_module, "HISTORY_UNCAPPED_SINCE")
    assert ingestion_module.OLD_MAX_LOOKBACK_DAYS == 180


def test_the_lookback_refusal_tiktok_sends_ends_a_dataset_walk():
    """PLATFORM probe 2026-12-19: A-33 refuses 365/730 days back with 28001022 ("Invalid
    Parameter ... lookback window"); that is an end of history, not a failure or a retry."""
    from juli_backend.integrations.tiktok import TikTokAPIError

    refusal = TikTokAPIError(28001022, "Invalid Parameter ... lookback window ...")
    assert analytics_range.is_out_of_range(refusal) is True


@pytest.mark.asyncio
async def test_a_list_that_answers_empty_forever_ends_on_the_empty_day_stop(session):
    """PLATFORM probe 2026-12-20: the 202611 list answered every depth from 30 to 1095 days
    back, empty, and never refused. Such a walk ends on ``HISTORY_EMPTY_DAYS_TO_STOP``."""
    shop = await _make_shop(session, label="b17empty")
    analytics = FakeAnalyticsResource(prefix="b17e", earliest_data=FAST_START)
    await _fast(session, shop, analytics, score_fn=_count_score)

    result = await _history(session, shop, analytics, max_chunks=10)

    assert (result.done, result.reason) == (True, "no_data")
    assert result.earliest_date == FAST_START - timedelta(
        days=ingestion_module.HISTORY_EMPTY_DAYS_TO_STOP
    )
    state = await _state(session, shop.id)
    assert state.history_empty_chunks == ingestion_module.HISTORY_EMPTY_DAYS_TO_STOP
    refused = [c for c in analytics.calls.get("list_product_performance_all", [])]
    assert refused, "the list was asked, day by day, and always answered"


@pytest.mark.asyncio
async def test_past_the_per_product_window_the_list_still_stores_each_day(session):
    """PLATFORM probe: A-33 (per product) has a rolling ~180-day window (28001022 beyond
    it) while the A-34 list keeps answering. Past the A-33 window the walk goes on and each
    day keeps its list row; the walk never sticks on the refused detail call."""
    shop = await _make_shop(session, label="b17a33")
    analytics = FakeAnalyticsResource(
        prefix="b17d", earliest_data=LATEST - timedelta(days=150), products=("p1",), skus=()
    )
    await _fast(session, shop, analytics, score_fn=_count_score)
    analytics.out_of_range_before_by_call["get_product_performance"] = LATEST - timedelta(days=90)

    result = await _history(session, shop, analytics, max_chunks=20)

    assert result.done and result.reason == "no_data"
    assert min(await _product_days(session, shop.id)) == LATEST - timedelta(days=150)
