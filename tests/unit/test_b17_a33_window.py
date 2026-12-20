"""ETL-B17 C1 (verifier, A7): the per-product A-33 read has a rolling ~180-day window; past it
TikTok refuses every product with 28001022 (PLATFORM probe 2026-12-19/20) while the A-34 list
keeps answering.

- The channel-block re-read must reach the history floor and stop, never repeating a window.
- Once A-33 refused, older windows make list calls only: no further A-33 call.
- The list rows of those days are still stored.

Synthetic shop only; rows go through the real ETL (``Handoffs``).
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from juli_backend.integrations.tiktok import TikTokAPIError
from juli_backend.workers.services.polling.analytics_range import (
    A33_LOOKBACK_STATE_KEY,
    reread_product_blocks,
)
from tests.support.shop_ingestion_fakes import (
    FakeAnalyticsResource,
    FakeRateLimiter,
    make_resources,
)
from tests.unit.test_b17_history_walk import _history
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
)

PRODUCTS = ("p1", "p2", "p3")


def _a33_calls(analytics, *, before: date | None = None) -> list[dict]:
    calls = analytics.calls.get("get_product_performance", [])
    if before is None:
        return list(calls)
    return [c for c in calls if date.fromisoformat(c["start"]) < before]


@pytest.mark.asyncio
async def test_the_nightly_re_read_reaches_the_history_floor_past_the_a33_window(session):
    today = LATEST + timedelta(days=1)
    a33_floor = today - timedelta(days=180)
    history_floor = today - timedelta(days=365)
    analytics = FakeAnalyticsResource(
        prefix="c1r", earliest_data=today - timedelta(days=1000), products=PRODUCTS, skus=()
    )
    analytics.out_of_range_before_by_call["get_product_performance"] = a33_floor
    state: dict = {}
    windows: list[tuple[date, date]] = []
    for _night in range(40):  # one window a night is the slowest pace; 13 are needed
        reread = await reread_product_blocks(
            resource=analytics,
            rate_limiter=FakeRateLimiter(),
            handoff_fn=Handoffs(session),
            app_id="app",
            shop_id="shop-c1r",
            sync_state=state,
            today=today,
            history_floor=history_floor,
        )
        if reread is None:
            break
        windows.append((reread.start, reread.end_exclusive))
    else:
        pytest.fail(f"the re-read never finished; last windows {windows[-3:]}")

    assert len(windows) == len(set(windows)), "a window was read twice"
    assert windows[-1][0] == history_floor
    # Past the A-33 window each night's window costs ONE refused call (one product asked
    # first), never one per product.
    refused = _a33_calls(analytics, before=a33_floor)
    starts = [c["start"] for c in refused]
    assert len(starts) == len(set(starts)), starts
    assert all(c["id"] == analytics.pid(PRODUCTS[0]) for c in refused)


@pytest.mark.asyncio
async def test_one_night_re_reads_several_windows_with_one_a33_refusal(session):
    """Within one night (``run_blocks_reread`` walks up to 3 windows) the first refusal is
    carried to the next windows: they make no A-33 call."""
    today = LATEST + timedelta(days=1)
    a33_floor = today - timedelta(days=45)
    analytics = FakeAnalyticsResource(
        prefix="c1n", earliest_data=today - timedelta(days=400), products=PRODUCTS, skus=()
    )
    analytics.out_of_range_before_by_call["get_product_performance"] = a33_floor
    state: dict = {}
    ended = None
    for _window in range(3):
        reread = await reread_product_blocks(
            resource=analytics,
            rate_limiter=FakeRateLimiter(),
            handoff_fn=Handoffs(session),
            app_id="app",
            shop_id="shop-c1n",
            sync_state=state,
            today=today,
            history_floor=today - timedelta(days=200),
            a33_ended_before=ended,
        )
        assert reread is not None and reread.complete
        ended = reread.a33_ended_before
    assert len(_a33_calls(analytics, before=a33_floor)) == 1


@pytest.mark.asyncio
async def test_past_the_a33_floor_a_history_chunk_makes_list_calls_only(session):
    shop = await _make_shop(session, label="c1walk")
    a33_floor = LATEST - timedelta(days=90)
    analytics = FakeAnalyticsResource(
        prefix="c1w", earliest_data=LATEST - timedelta(days=210), products=PRODUCTS, skus=()
    )
    await _fast(session, shop, analytics, score_fn=_count_score)
    analytics.out_of_range_before_by_call["get_product_performance"] = a33_floor

    result = await _history(session, shop, analytics, max_chunks=20)

    assert result.done and result.reason == "no_data"
    past = _a33_calls(analytics, before=a33_floor)
    # The first refused window costs ONE call (one product asked first); every older
    # chunk then makes list calls only.
    assert len(past) == 1, [c["start"] for c in past]
    list_days_past = {
        c["start"]
        for c in analytics.calls["list_product_performance_all"]
        if date.fromisoformat(c["start"]) < a33_floor
    }
    assert len(list_days_past) >= 90
    # The list rows of every day past the A-33 window are stored.
    assert min(await _product_days(session, shop.id)) == LATEST - timedelta(days=210)


@pytest.mark.asyncio
async def test_a_product_refused_for_another_reason_does_not_end_the_a33_read(session):
    """Only TikTok's look-back refusal (28001022) ends the A-33 read; a product-level error
    (a deleted product, say) fails that product alone."""
    shop = await _make_shop(session, label="c1other")
    analytics = FakeAnalyticsResource(
        prefix="c1o", earliest_data=LATEST - timedelta(days=100), products=PRODUCTS, skus=()
    )
    await _fast(session, shop, analytics, score_fn=_count_score)
    real = analytics.get_product_performance
    first = analytics.pid(PRODUCTS[0])

    def detail(*, product_id, **kwargs):
        if product_id == first:
            analytics._record(
                "get_product_performance", id=product_id, start=kwargs["start_date_ge"]
            )
            raise TikTokAPIError(12052700, "product not found")
        return real(product_id=product_id, **kwargs)

    analytics.get_product_performance = detail

    await _history(session, shop, analytics, max_chunks=3)

    others = [c for c in _a33_calls(analytics) if c.get("id") != first]
    assert others, "the other products were still read"


# -- Q192 (a): the A-33 end is stored across runs -----------------------------------------


async def _stored_a33_end(session, shop):
    from juli_backend.repositories.tiktok_credentials import TikTokSyncStateRepo

    return (await TikTokSyncStateRepo(session).load(shop.id)).get(A33_LOOKBACK_STATE_KEY)


@pytest.mark.asyncio
async def test_a_second_history_run_starts_with_the_stored_a33_end(session):
    shop = await _make_shop(session, label="c1persist")
    a33_floor = LATEST - timedelta(days=90)
    analytics = FakeAnalyticsResource(
        prefix="c1p", earliest_data=LATEST - timedelta(days=300), products=PRODUCTS, skus=()
    )
    await _fast(session, shop, analytics, score_fn=_count_score)
    analytics.out_of_range_before_by_call["get_product_performance"] = a33_floor

    await _history(session, shop, analytics, max_chunks=4)
    assert len(_a33_calls(analytics, before=a33_floor)) == 1, "run 1 finds the end"
    assert await _stored_a33_end(session, shop), "and stores it"

    analytics.calls["get_product_performance"] = []
    await _history(session, shop, analytics, max_chunks=3)

    assert analytics.calls["list_product_performance_all"], "run 2 walked on"
    assert _a33_calls(analytics, before=a33_floor) == [], "0 refused A-33 calls in run 2"


async def _set_history_floor(session, shop, earliest):
    """The history walk has stored days back to ``earliest`` (the re-read's floor)."""
    from sqlalchemy import update

    from juli_backend.models.ingestion import ShopIngestionState

    await session.execute(
        update(ShopIngestionState)
        .where(ShopIngestionState.shop_id == shop.id)
        .values(history_earliest_date=earliest)
    )
    await session.commit()


@pytest.mark.asyncio
async def test_a_second_nightly_re_read_starts_with_the_stored_a33_end(session):
    from juli_backend.workers.services.polling.ingestion import run_blocks_reread

    shop = await _make_shop(session, label="c1nightly")
    a33_floor = LATEST - timedelta(days=45)
    analytics = FakeAnalyticsResource(
        prefix="c1q", earliest_data=LATEST - timedelta(days=400), products=PRODUCTS, skus=()
    )
    await _fast(session, shop, analytics, score_fn=_count_score)
    analytics.out_of_range_before_by_call["get_product_performance"] = a33_floor
    await _set_history_floor(session, shop, LATEST - timedelta(days=200))

    async def night():
        return await run_blocks_reread(
            session=session,
            config=CONFIG,
            shop_id=shop.id,
            rate_limiter=FakeRateLimiter(),
            handoff_fn=Handoffs(session),
            create_resources=lambda _cfg: make_resources(analytics),
            sleep=_no_sleep,
            now=NOW,
            max_windows=2,
        )

    await night()
    assert len(_a33_calls(analytics, before=a33_floor)) == 1, "night 1 finds the end"

    analytics.calls["get_product_performance"] = []
    await night()

    assert analytics.calls["list_product_performance_all"], "night 2 read windows"
    assert _a33_calls(analytics, before=a33_floor) == [], "0 refused A-33 calls on night 2"
