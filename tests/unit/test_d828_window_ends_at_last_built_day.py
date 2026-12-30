"""D828 (GAP-gmv-window-unbuilt-day-api-sql): the window ends at the last built day.

The 12-29 case: a 7-day custom window whose days 0-5 each have a Seller Centre day and an order
line, and whose last day (6) has neither and no built ``shop_metrics_daily`` row. On base the
screen summed the 6 stored days and named the window 7 days long (``metrics_of``'s stored-rows
branch: day 6 is no data day, so no row counted as missing), a partial figure shown as the whole.

Now the window a custom range resolves to ends at the anchor (the last complete built day,
``facts.anchor``), so the range the screen names and its figures are the same 6 days; the days
before the shop's first data (D469 D6, a young shop) are untouched, and a fully built range is
unchanged. Chat's resolve path (``ServiceData``) reads the same. The live_check side (A3) and these
bodies on Postgres: ``tests/integration/test_d828_window_end_db.py``.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker

from tests.support.shopee_analytics import CUR_END, CUR_START
from tests.unit.test_gap_live_sparse_shop import _screen, _shop

BUILT = (0, 1, 2, 3, 4, 5)  # day 6 (CUR_END) is not built
ALL = (0, 1, 2, 3, 4, 5, 6)
LAST_BUILT = CUR_START + timedelta(days=5)
DAY_GMV = Decimal(79_000)


async def _overview(session: Any, shop_id: Any) -> dict[str, Any]:
    from juli_backend.services.shopee_analytics import queries

    return await queries.overview(
        session, shop_id, period="custom", start=CUR_START, end=CUR_END, platform="shopee"
    )


async def test_a1_a2_the_window_and_its_figures_end_at_the_last_built_day(session) -> None:
    from juli_backend.services.shopee_analytics import channel_split

    shop_id = await _shop(session, list(BUILT), sc_days=BUILT)
    ov = await _overview(session, shop_id)
    assert ov["period"]["window"] == {
        "from": CUR_START.isoformat(),
        "to": LAST_BUILT.isoformat(),
        "days": 6,
    }
    sp = await channel_split.channel_split(
        session,
        shop_id,
        product_id=None,
        platform="shopee",
        period="custom",
        start=CUR_START,
        end=CUR_END,
    )
    assert (sp["from"], sp["to"]) == (CUR_START.isoformat(), LAST_BUILT.isoformat())
    got = await _screen(session, shop_id)
    assert Decimal(str(got["gmv"])) == 6 * DAY_GMV
    assert got["orders"] == 6
    assert Decimal(str(got["aov"])) == DAY_GMV


async def test_a4_an_unbuilt_day_without_lines_is_never_in_the_sum(session) -> None:
    """The observed input: the view the screen sums has no day the lines or Seller Centre do not
    speak for, so the one-GMV rule (M185) over the window it names gives the headline."""
    from juli_backend.services.metrics.gmv_window import span_days
    from juli_backend.services.shopee_analytics import loaders, queries, service
    from juli_backend.services.shopee_analytics.compute import shop_gmv_window

    shop_id = await _shop(session, list(BUILT), sc_days=BUILT)
    window = await queries.resolve_window(
        session, shop_id, period="custom", start=CUR_START, end=CUR_END
    )
    assert window is not None and window.end == LAST_BUILT
    assert CUR_END not in span_days(window.start, window.end)
    ctx = await loaders.load_context(session, shop_id)
    view = await service.load_view(session, shop_id, ctx, window, funnel=True)
    gw = shop_gmv_window(view.data, [ln for ln, _ in view.pairs])
    assert gw.missing_days == ()
    assert view.window_totals.gmv == gw.gmv == 6 * DAY_GMV


async def test_a_month_whose_tail_is_not_built_ends_at_the_last_built_day(session) -> None:
    """Ruling 2: the month view (October) asked while its last built day is 10-06 ends there, as a
    custom range does (``core.windows.resolve_window`` cuts the month containing the anchor)."""
    from juli_backend.services.shopee_analytics import queries

    shop_id = await _shop(session, list(BUILT), sc_days=BUILT)
    ov = await queries.overview(
        session, shop_id, period="month", month="2026-10", platform="shopee"
    )
    assert ov["period"]["window"] == {
        "from": CUR_START.isoformat(),
        "to": LAST_BUILT.isoformat(),
        "days": 6,
    }
    assert Decimal(str(ov["kpi_strip"]["gmv"]["value"])) == 6 * DAY_GMV
    assert ov["kpi_strip"]["orders"]["value"] == 6


async def test_a5_a_fully_built_custom_window_is_unchanged(session) -> None:
    shop_id = await _shop(session, list(ALL), sc_days=ALL)
    ov = await _overview(session, shop_id)
    assert ov["period"]["window"] == {
        "from": CUR_START.isoformat(),
        "to": CUR_END.isoformat(),
        "days": 7,
    }
    got = await _screen(session, shop_id)
    assert Decimal(str(got["gmv"])) == 7 * DAY_GMV
    assert got["orders"] == 7


async def test_a5_a_young_shops_leading_empty_days_stay_in_the_window(session) -> None:
    """D469 D6 holds: D828 only clips TRAILING unbuilt days."""
    days = (3, 4, 5, 6)
    shop_id = await _shop(session, list(days), sc_days=days)
    ov = await _overview(session, shop_id)
    assert ov["period"]["window"]["from"] == CUR_START.isoformat()
    assert ov["period"]["window"]["to"] == CUR_END.isoformat()
    got = await _screen(session, shop_id)
    assert Decimal(str(got["gmv"])) == 4 * DAY_GMV


async def test_a7_chat_reads_the_same_window_and_figures_as_the_screen(engine, session) -> None:
    from juli_backend.services.analytics_agent.data_service import ServiceData

    shop_id = await _shop(session, list(BUILT), sc_days=BUILT)
    await session.commit()
    ov = await _overview(session, shop_id)
    chat = ServiceData(async_sessionmaker(engine, expire_on_commit=False), shop_id)
    body = await chat.overview(CUR_START, CUR_END)
    assert body["period"]["window"] == ov["period"]["window"]
    assert body["period"]["window"]["to"] == LAST_BUILT.isoformat()
    for key in ("gmv", "orders", "aov"):
        assert body["kpi_strip"][key]["value"] == ov["kpi_strip"][key]["value"], key
    # the reco env Chat's product answers read (``_reco_env``) ends on the same day
    env = await chat._reco_env(session, CUR_START, CUR_END)
    assert env is not None
    assert env.view.window.end == LAST_BUILT and env.as_of == LAST_BUILT


async def test_luong_flows_window_without_an_anchor_stays_as_asked(session) -> None:
    """A shop with no built day and no raw data has no anchor: the luồng range is kept as asked."""
    from juli_backend.services.ops import shopee_dashboards as dash
    from tests.support.builders import make_shop, make_user

    user = await make_user(session)
    shop = await make_shop(session, user, platform="shopee", shop_name="Empty Shop")
    await session.flush()
    asked = dash.DateRange(CUR_START, CUR_END)
    assert await dash.built_window(session, shop.id, asked) == asked


async def test_luong_flows_window_ends_at_the_anchor(session) -> None:
    from juli_backend.services.ops import shopee_dashboards as dash

    shop_id = await _shop(session, list(BUILT), sc_days=BUILT)
    got = await dash.built_window(session, shop_id, dash.DateRange(CUR_START, CUR_END))
    assert (got.start, got.end) == (CUR_START, LAST_BUILT)


def test_chat_previous_period_has_the_clipped_current_windows_length() -> None:
    """Verifier F6: Chat's explicit range (``build_windows(explicit=...)``) is clipped to the newest
    complete day by ``clip_to_freshness`` (engine ``_requested_ranges``), and the compare window
    keeps the clipped current window's length, never the asked one's."""
    from juli_backend.services.analytics_agent import windows as chat_windows

    w = chat_windows.build_windows("last_7d_vs_prev_7d", CUR_END, explicit=(CUR_START, CUR_END))
    assert w.prev is not None and (w.prev[1] - w.prev[0]).days + 1 == 7
    w = chat_windows.clip_to_freshness(w, LAST_BUILT)
    assert w.cur == (CUR_START, LAST_BUILT)
    assert w.prev is not None
    assert (w.prev[1] - w.prev[0]).days + 1 == (w.cur[1] - w.cur[0]).days + 1 == 6
