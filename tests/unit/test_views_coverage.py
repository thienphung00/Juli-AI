"""Views coverage (batch-0102, ruling B): a window with a counted day whose shop traffic states
no views has NO views, clicks, CTR or CTOR -- unknown ("—"), never the other days' partial sum.
Orders and GMV are unchanged. A source that states no views by design (Tiếp thị liên kết on
Shopee; Tab cửa hàng on TikTok has no orders) never makes a day lack views. Synthetic figures.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete

from juli_backend.core.windows import Window
from juli_backend.domains.exports.services import collect
from juli_backend.domains.exports.services import tong_quan_xlsx as tq
from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.services.analytics_agent.data_service import ServiceData
from juli_backend.services.shopee_analytics import channel_split, funnel, materialize, metric_view
from juli_backend.services.shopee_analytics.funnel import FunnelRows, ScopeDay, SourceDay
from tests.support import screen_payload as sp
from tests.support.shopee_analytics import CUR_END, CUR_START, NOW, seed_shopee_shop

D = Decimal
FIRST = date(2026, 11, 1)
DAYS = 7
ADS = {"ads_views": 200, "ads_clicks": 20, "ads_orders": 4, "ads_gmv": D(400), "ads_spend": D(40)}
TRAFFIC = ("views", "clicks", "ctr", "ctor")
CARD, SHOP_PAGE, VIDEO, LIVE, AFF = (
    "the_san_pham_khac", "trang_shop", "video", "live", "lien_ket",
)  # fmt: skip


def _day(i: int, *, views: bool = True, ttlk_views: int | None = None) -> list[SourceDay]:
    """One counted day: four traffic sources plus Tiếp thị liên kết (clicks, no views)."""
    d = FIRST + timedelta(days=i)

    def v(n: int) -> int | None:
        return n if views else None

    def c(n: int) -> int | None:
        return n if views else None

    return [
        SourceDay(d, None, CARD, v(1000), c(100), 10, D(1000), D(0), **ADS),
        SourceDay(d, None, SHOP_PAGE, v(100), c(10), 1, D(100), D(0)),
        SourceDay(d, None, VIDEO, v(40), c(8), 1, D(50), D(0)),
        SourceDay(d, None, LIVE, v(20), c(4), 1, D(40), D(0)),
        SourceDay(d, None, AFF, ttlk_views, 5, 2, D(200), D(0)),
    ]


def _rows(*, lacking: tuple[int, ...] = (), ttlk_views: int | None = None) -> FunnelRows:
    sources = tuple(
        r for i in range(DAYS) for r in _day(i, views=i not in lacking, ttlk_views=ttlk_views)
    )
    shop_days = tuple(
        ScopeDay(FIRST + timedelta(days=i), None, 15, D(1390), None,
                 views=None if i in lacking else 1160)
        for i in range(DAYS)
    )  # fmt: skip
    return FunnelRows(Window(FIRST, FIRST + timedelta(days=DAYS - 1)), sources, shop_days)


def _split(rows: FunnelRows, platform: str = "shopee") -> dict[str, dict]:
    base = funnel.on_views_coverage(funnel.base_from_rows(rows, "s"), rows, platform=platform)
    return {r["key"]: r for r in channel_split.split_rows(base, platform=platform)}


def _traffic_keys(by: dict[str, dict]) -> list[str]:
    return [k for k in by if k in {"organic", "organic_card", "organic_shop", "organic_video",
                                   "organic_live", "affiliate"}]  # fmt: skip


# -- the rule ---------------------------------------------------------------------------------


def test_one_counted_day_without_views_blanks_every_traffic_cell_and_keeps_the_sales():
    whole, part = _split(_rows()), _split(_rows(lacking=(3,)))
    for key in _traffic_keys(part):
        assert {m: part[key][m] for m in TRAFFIC} == dict.fromkeys(TRAFFIC), key
    assert part["organic"]["views"] is None and part["organic"]["ctr"] is None
    for key in whole:  # orders and GMV are the shop totals': unchanged
        assert part[key]["orders"] == whole[key]["orders"], key
        assert part[key]["gmv"] == whole[key]["gmv"], key
    assert whole["organic"]["views"] == 7 * 960 and whole["organic"]["ctr"] is not None


def test_coverage_is_data_on_the_answer():
    assert funnel.views_coverage_json(_rows(lacking=(3,)), platform="shopee") == {
        "days_with": 6,
        "days": 7,
        "share": 6 / 7,
    }
    assert funnel.views_coverage_json(_rows(), platform="shopee") == {
        "days_with": 7,
        "days": 7,
        "share": 1.0,
    }
    assert (
        funnel.views_coverage_json(FunnelRows(Window(FIRST, FIRST), ()), platform="shopee") is None
    )


def test_every_day_stated_leaves_the_figures_as_they_are():
    rows = _rows()
    base = funnel.base_from_rows(rows, "s")
    assert funnel.on_views_coverage(base, rows, platform="shopee") is base
    assert base.views_known is True
    assert funnel.known_total(base, "views") == 7 * 1160


def test_guard_a_source_that_states_no_views_by_design_never_blanks_the_window():
    """Tiếp thị liên kết has clicks and orders but no views on any day."""
    rows = _rows(ttlk_views=None)  # every day's shop views are stated by the other sources
    assert funnel.views_coverage(rows, platform="shopee") == (7, 7)
    by = _split(rows)
    assert by["organic"]["views"] == 7 * 960 and by["organic"]["ctr"] is not None
    assert by["affiliate"]["views"] is None  # as today
    assert by["affiliate"]["clicks"] == 35  # TTLK clicks stay


def test_guard_holds_when_the_stated_views_of_a_day_are_all_on_one_source():
    rows = FunnelRows(
        Window(FIRST, FIRST),
        (
            SourceDay(FIRST, None, CARD, 10, 2, 1, D(10), D(0)),
            SourceDay(FIRST, None, AFF, None, 5, 2, D(20), D(0)),
        ),
        (ScopeDay(FIRST, None, 3, D(30), None, views=10),),
    )
    assert funnel.views_coverage(rows, platform="shopee") == (1, 1)


def test_shopee_shop_views_spread_from_product_periods_are_not_the_days_traffic():
    """A Shopee day without a traffic upload can carry shop views spread from the products'
    period flows (materialize, traffic basis "none"): no source states views, so the day lacks
    them and the window is unknown; on TikTok the shop views alone decide (W3.1 #28)."""
    rows = _rows(lacking=(3,))
    spread = tuple(
        replace(d, views=500) if d.day == FIRST + timedelta(days=3) else d for d in rows.shop_days
    )
    rows = FunnelRows(rows.window, rows.sources, spread)
    assert funnel.views_coverage(rows, platform="shopee") == (6, 7)
    assert _split(rows)["organic"]["views"] is None
    assert funnel.views_coverage(rows, platform="tiktok") == (7, 7)


def test_a_counted_day_with_no_source_row_lacks_views():
    rows = _rows()
    extra = ScopeDay(FIRST + timedelta(days=DAYS), None, 2, D(90), None)
    rows = FunnelRows(
        Window(FIRST, FIRST + timedelta(days=DAYS)), rows.sources, (*rows.shop_days, extra)
    )
    assert funnel.views_coverage(rows, platform="shopee") == (7, 8)


def test_a_product_scope_keeps_its_own_rows():
    rows = _rows(lacking=(3,))
    item = SourceDay(FIRST, "A", CARD, 10, 2, 1, D(10), D(0))
    rows = FunnelRows(rows.window, (*rows.sources, item), rows.shop_days)
    base = funnel.base_from_rows(rows, "s", item_ids=("A",))
    assert funnel.on_views_coverage(base, rows, platform="shopee") is base


def test_the_ads_report_never_stands_in_for_the_blanked_overlay_views():
    ad = {"ads_views": 200, "ads_clicks": None, "ads_orders": 4, "ads_gmv": D(400),
          "ads_spend": D(40)}  # fmt: skip
    rows = _rows(lacking=(3,))
    rows = FunnelRows(
        rows.window,
        tuple(
            SourceDay(
                r.day, r.item_id, r.source, r.views, r.clicks, r.orders, r.gmv, r.profit, **ad
            )
            if r.source == CARD
            else r
            for r in rows.sources
        ),
        rows.shop_days,
    )
    base = funnel.on_views_coverage(funnel.base_from_rows(rows, "s"), rows, platform="shopee")
    report = {"ads_roas_custom": {"gmv": D(1), "orders": D(1), "spend": D(1),
                                  "impressions": D(900), "clicks": D(90)}}  # fmt: skip
    by = {r["key"]: r for r in channel_split.split_rows(base, ad_types=report)}
    assert {m: by["ads"][m] for m in TRAFFIC} == dict.fromkeys(TRAFFIC)
    assert by["ads"]["orders"] == 28 and by["ads"]["gmv"] == 2800


# -- TikTok -----------------------------------------------------------------------------------


def _tiktok(
    *,
    lacking: tuple[int, ...] = (),
    ttlk_views: int | None = 30,
    no_breakdown: tuple[int, ...] = (),
) -> FunnelRows:
    """A TikTok window: card, video, LIVE and affiliate add up; Tab cửa hàng has no orders.
    ``lacking``: days with no shop-level views; ``no_breakdown``: days with shop-level views but
    no per-source traffic (A-34)."""
    out: list[SourceDay] = []
    for i in range(DAYS):
        d, ok = FIRST + timedelta(days=i), i not in lacking and i not in no_breakdown
        out += [
            SourceDay(d, None, CARD, 1000 if ok else None, 50 if ok else None, 2, D(200), None),
            SourceDay(d, None, VIDEO, 400 if ok else None, 20 if ok else None, 1, D(100), None),
            SourceDay(d, None, LIVE, 0 if ok else None, 0 if ok else None, 0, D(0), None),
            SourceDay(
                d, None, AFF, ttlk_views if ok else None, 30 if ok else None, 1, D(150), None
            ),
            SourceDay(d, None, SHOP_PAGE, 300 if ok else None, 15 if ok else None, 0, D(0), None),
        ]
    shop_days = tuple(
        ScopeDay(FIRST + timedelta(days=i), None, 4, D(450), None,
                 views=None if i in lacking else 1730)
        for i in range(DAYS)
    )  # fmt: skip
    return FunnelRows(Window(FIRST, FIRST + timedelta(days=DAYS - 1)), tuple(out), shop_days)


def test_tiktok_one_day_without_views_blanks_the_traffic_and_keeps_the_sales():
    part = _split(_tiktok(lacking=(2,)), "tiktok")
    whole = _split(_tiktok(), "tiktok")
    for key in ("organic", "organic_card", "organic_video", "organic_live", "organic_shop"):
        assert {m: part[key][m] for m in TRAFFIC} == dict.fromkeys(TRAFFIC), key
    assert whole["organic"]["views"] is not None
    for key in ("organic", "organic_card", "organic_video"):
        assert part[key]["orders"] == whole[key]["orders"], key
        assert part[key]["gmv"] == whole[key]["gmv"], key
    assert part["organic"]["orders"] is not None  # not the "breakdown missing" blank


def test_tiktok_guard_a_source_without_views_or_orders_by_design_never_blanks():
    rows = _tiktok(ttlk_views=None)  # TTLK states no views; Tab cửa hàng states no orders
    assert funnel.views_coverage(rows, platform="tiktok") == (7, 7)
    by = _split(rows, "tiktok")
    assert by["organic"]["views"] is not None and by["organic"]["ctr"] is not None
    assert by["organic_shop"]["views"] == 7 * 300


def test_tiktok_a_day_with_shop_views_but_no_breakdown_keeps_the_partial_sum():
    """S1 guard (W3.1 #28): shop-level views stated, no A-34 breakdown -> each source is the sum
    over the days that have it; only a day with no shop-level views is unknown."""
    rows = _tiktok(no_breakdown=(2,))
    assert funnel.views_coverage(rows, platform="tiktok") == (7, 7)
    base = funnel.on_views_coverage(funnel.base_from_rows(rows, "s"), rows, platform="tiktok")
    assert base.views_known is True
    by = _split(rows, "tiktok")
    assert by["organic_card"]["views"] == 6 * 1000 and by["organic_card"]["clicks"] == 6 * 50
    assert by["organic_shop"]["views"] == 6 * 300
    assert funnel.views_coverage(_tiktok(no_breakdown=(2,), lacking=(4,)), platform="tiktok") == (
        6,
        7,
    )


# -- Phân tích ---------------------------------------------------------------------------------


def _view(now: FunnelRows, before: FunnelRows, metric: str, **kw) -> dict:
    return metric_view.assemble(
        metric, now=now, before=before, shop_key="s", ad_types_now=None, ad_types_before=None,
        item_ids=[], names={}, margin_now={}, margin_before={}, **kw,
    )  # fmt: skip


@pytest.mark.parametrize("metric", ["views", "ctr", "ctor"])
def test_phan_tich_total_and_channels_are_unknown_for_the_partial_window(metric):
    out = _view(_rows(lacking=(3,)), _rows(), metric)
    assert out["views_coverage"] == {"days_with": 6, "days": 7, "share": 6 / 7}
    assert out["total"]["now"] is None and out["total"]["prev"] is not None
    for c in out["channels"]:
        if c["key"] in ("the_san_pham", "trang_shop", "video", "live"):
            assert c["now"] is None, c["key"]


def test_phan_tich_sales_metrics_are_unchanged_and_full_windows_keep_their_figures():
    part, whole = _rows(lacking=(3,)), _rows()
    for metric in ("orders", "gmv"):
        assert _view(part, whole, metric)["total"] == _view(whole, whole, metric)["total"]
    full = _view(whole, whole, "views")
    assert full["views_coverage"] == {"days_with": 7, "days": 7, "share": 1.0}
    assert full["total"]["now"] == 7 * 1160 + 0


def test_phan_tich_product_answer_states_no_shop_coverage():
    out = _view(_rows(lacking=(3,)), _rows(), "views", product_id="p1")
    assert out["views_coverage"] is None


def test_phan_tich_tiktok_partial_window_is_unknown_not_the_breakdown_missing_blank():
    out = _view(_tiktok(lacking=(2,)), _tiktok(), "views", platform="tiktok")
    assert out["total"]["now"] is None
    orders = _view(_tiktok(lacking=(2,)), _tiktok(), "orders", platform="tiktok")
    assert orders["total"]["now"] == 28


# -- the stored shop: screen, export, chat ------------------------------------------------------


async def _partial_shop(session) -> tuple:
    shop_id = (await seed_shopee_shop(session, materialized=False)).shop_id
    gap = CUR_START + timedelta(days=2)
    await session.execute(
        delete(PlatformDailyMetric).where(
            PlatformDailyMetric.dataset == "traffic_overview", PlatformDailyMetric.day == gap
        )
    )
    await materialize.backfill_shop(session, shop_id)
    return shop_id, {"period": "custom", "start": CUR_START, "end": CUR_END}


async def test_the_screen_export_and_chat_agree_on_the_partial_window(session, ungated_profit):
    whole_id = (await seed_shopee_shop(session, materialized=True)).shop_id
    whole = await channel_split.channel_split(
        session, whole_id, period="custom", start=CUR_START, end=CUR_END
    )
    assert whole["views_coverage"] == {"days_with": 7, "days": 7, "share": 1.0}
    assert {r["key"]: r for r in whole["rows"]}["organic"]["views"] is not None

    shop_id, kw = await _partial_shop(session)
    screen = await channel_split.channel_split(session, shop_id, **kw)
    cov = screen["views_coverage"]
    assert cov is not None and (cov["days_with"], cov["days"]) == (6, 7)
    by = {r["key"]: r for r in screen["rows"]}
    for key in ("organic", "organic_card", "organic_shop", "organic_video", "affiliate"):
        assert {m: by[key][m] for m in TRAFFIC} == dict.fromkeys(TRAFFIC), key
    assert screen["kpis"]["orders"] == whole["kpis"]["orders"]

    # export: the Figures it builds carry the unknown, never a partial sum, and the workbook builds
    data = await collect.collect_tong_quan(session, shop_id, shop_name="Mẫu", now=NOW, **kw)
    for key in ("organic", "affiliate"):
        ch = data.now.channel(key)
        assert ch.views is None and ch.clicks is None, key
    assert len(tq.build(data).sheetnames) > 0

    # chat: the data service returns the same None plus the coverage
    chat = ServiceData(sp.session_factory(session), shop_id)
    for metric in ("views", "ctr", "ctor"):
        body = await chat.metric_view(metric, CUR_START, CUR_END, None)
        assert body["total"]["now"] is None, metric
        assert body["views_coverage"]["days_with"] == 6
    cs = await chat._svc("channel_split", period="custom", start=CUR_START, end=CUR_END)
    assert cs["views_coverage"]["days"] == 7
    assert {r["key"]: r for r in cs["rows"]}["organic"]["views"] is None


def test_the_export_prints_an_unknown_figure_as_a_dash():
    from juli_backend.domains.exports.services import report_sheets as rs

    assert rs._v(None) == rs.DASH
    fig = collect._figures(
        {
            "rows": [{"key": "organic", "views": None, "clicks": None, "orders": 3, "gmv": 90}],
            "kpis": {k: None for k in (
                "gmv", "orders", "profit", "cost_ads", "cost_affiliate", "cost_offers",
            )},
        }
    )  # fmt: skip
    ch = fig.channel("organic")
    assert (ch.views, ch.clicks, ch.orders, ch.gmv) == (None, None, 3.0, 90.0)


def test_a_window_where_no_day_states_views_keeps_its_own_unknown_reading():
    rows = _rows(lacking=tuple(range(DAYS)))
    assert funnel.views_coverage_json(rows, platform="shopee") == {
        "days_with": 0,
        "days": 7,
        "share": 0.0,
    }
    base = funnel.base_from_rows(rows, "s")
    assert funnel.on_views_coverage(base, rows, platform="shopee") is base
