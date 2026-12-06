"""b1204 T5 round 3: an ad day that states no cost shows "-" end to end (overview, matrix,
rankings, stored rows, the readers), a stated 0 stays 0, and every ratio is on one basis.
Synthetic figures only."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from sqlalchemy import delete, select

from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.platform_data import PlatformPeriodMetric
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.services.ingest import readers
from juli_backend.services.shopee_analytics import (
    channel_split,
    kol_compare,
    loaders,
    materialize,
    queries,
    rankings,
)
from juli_backend.services.shopee_analytics import stored as stored_mod
from juli_backend.services.shopee_analytics.compute import allocate_ads
from juli_backend.services.shopee_analytics.fmt import num, ratio
from juli_backend.services.shopee_analytics.matrix import ads_overlay, build_matrix
from juli_backend.services.shopee_analytics.metrics import from_stored, shop_metrics
from juli_backend.services.shopee_analytics.overview import build_overview
from juli_backend.services.shopee_analytics.windows import Window
from juli_backend.services.shopee_profit.ads_sources import (
    AdDay,
    AdWindow,
    resolve_ad_spend,
)
from juli_backend.services.shopee_profit.shop_profit import AdsFigures, ProductProfit
from tests.support.shopee_analytics import (
    CUR_END,
    CUR_START,
    _daily,
    period_row,
    seed_shopee_shop,
)
from tests.unit.test_p_channel_profit_split import _pair as pair_of
from tests.unit.test_shopee_kol_compare import ROWS as KOL_ROWS
from tests.unit.test_shopee_kol_compare import _model as _kol_model
from tests.unit.test_shopee_kol_compare import _view as _kol_view

D = Decimal
NO_COST, COST, ZERO_COST = date(2026, 10, 3), date(2026, 10, 4), date(2026, 10, 5)


# --- the readers keep an absent figure unknown ----------------------------------------


def test_resolver_marks_an_absent_day_and_window_unknown_and_a_stated_zero_known() -> None:
    day = date(2026, 10, 1)
    known = resolve_ad_spend([AdDay("a", day, D(0), D(5), D(1))], [], day, day)
    assert (known.total, known.spend_unknown) == (D(0), False)
    absent = resolve_ad_spend([AdDay("a", day, None, D(5), D(1))], [], day, day)
    assert (absent.total, absent.spend_unknown) == (D(0), True)
    win = AdWindow("a", day, day, None)
    assert resolve_ad_spend([], [win], day, day).spend_unknown is True
    assert resolve_ad_spend([], [replace(win, spend=D(0))], day, day).spend_unknown is False


async def _seed_ads(session: Any, rows: list[Any]) -> Any:
    seeded = await seed_shopee_shop(session, materialized=False)
    # the fixture's own ad reports go: only the Connector days below state ad figures
    for model, col in ((PlatformDailyMetric, "stream"), (PlatformPeriodMetric, "stream")):
        await session.execute(
            delete(model).where(model.shop_id == seeded.shop_id, getattr(model, col) == "ads")
        )
    session.add_all(
        [
            _daily(seeded.shop_id, d, "ads", "c1", dataset="ads_campaign_daily", gmv=gmv,
                   orders=1, order_type="placed", extra=extra)
            for d, gmv, extra in rows
        ]
    )  # fmt: skip
    await session.flush()
    return seeded


async def test_both_readers_carry_an_absent_cost_as_unknown(session) -> None:
    seeded = await _seed_ads(session, [(NO_COST, 90_000, {}), (COST, 50_000, {"cost": 10_000})])
    win = Window(NO_COST, COST)
    mine = await loaders.load_resolved_ad_spend(session, seeded.shop_id, win)
    theirs = await readers.load_ad_spend(session, seeded.shop_id, NO_COST, COST)
    for got in (mine, theirs):
        assert got.spend_unknown is True
        assert got.total == D(10_000)  # the known part only; never read as the whole
    known_only = await loaders.load_resolved_ad_spend(session, seeded.shop_id, Window(COST, COST))
    assert known_only.spend_unknown is False


async def test_a_period_report_without_ads_expense_is_unknown(session) -> None:
    seeded = await _seed_ads(session, [])
    session.add(
        period_row(
            seeded.shop_id, "ads_campaign_period", CUR_START, CUR_END, stream="ads",
            segment="cp", order_type="placed", gmv=D(10), orders=D(1), extra={},
        )
    )  # fmt: skip
    await session.flush()
    windows = await loaders._period_ad_windows(session, seeded.shop_id, Window(CUR_START, CUR_END))
    assert [w.spend for w in windows] == [None]
    got = await loaders.load_resolved_ad_spend(session, seeded.shop_id, Window(CUR_START, CUR_END))
    assert got.spend_unknown is True


# --- the dashboard "-" path: overview, matrix, rankings, fmt, materialize --------------


def _week(**by_day: Any) -> list[Any]:
    """Connector rows for 10/01..10/07: 5.000 a day and 1.000 GMV, but the days given."""
    out = []
    for n in range(7):
        d = CUR_START + timedelta(days=n)
        gmv, extra = by_day.get(f"d{d.day}", (1_000, {"cost": 5_000}))
        out.append((d, gmv, extra))
    return out


async def _views(session: Any) -> Any:
    seeded = await _seed_ads(
        session,
        _week(d3=(90_000, {}), d4=(50_000, {"cost": 10_000}), d5=(20_000, {"cost": 0})),
    )
    await materialize.backfill_shop(session, seeded.shop_id)
    ctx, now, before = await queries._views(
        session, seeded.shop_id, period="7d", month=None, start=None, end=None, as_of=CUR_END
    )
    return seeded, ctx, now, before


async def test_materialize_stores_null_for_the_absent_day_and_0_for_the_stated_zero(session):
    seeded, *_ = await _views(session)
    rows = (
        await session.execute(
            select(ShopeeShopMetricsDaily).where(ShopeeShopMetricsDaily.shop_id == seeded.shop_id)
        )
    ).scalars()
    spend = {r.day: r.ads_spend for r in rows}
    assert spend[NO_COST] is None
    assert spend[COST] == D(10_000)
    assert spend[ZERO_COST] == D(0)  # a stated 0 is data


async def test_overview_shows_no_spend_and_no_roas_for_a_window_with_an_absent_day(session):
    _, ctx, now, before = await _views(session)
    assert now.data.ads_daily.spend_unknown_days == (NO_COST,)
    ads = build_overview(ctx, now, before)["ads"]
    assert ads["spend"] is None and ads["spend_per_day"] is None
    assert ads["roas"] is None
    assert ads["spend_unknown_days"] == 1
    assert ads["spend"] != 10_000  # the known day's 10k is not shown as the window's spend


async def test_matrix_shows_no_product_spend_or_roas_for_that_window(session):
    _, _, now, _ = await _views(session)
    assert now.ads.known_spend is None
    for pid in now.matrix.totals:
        over = ads_overlay(now, pid)
        assert over["spend"] is None
        assert over["roas_broad"] is None and over["roas_direct"] is None
        assert over["below_break_even"] is None
    rows = build_matrix(now)["products"]
    assert rows and all(r["ads"]["spend"] is None for r in rows)
    assert all((r["profit"] or {}).get("ad_spend") is None for r in rows)


async def test_rankings_take_no_partial_sum_when_a_day_is_unknown(session):
    _, _, now, _ = await _views(session)
    daily = now.data.ads_daily
    assert daily.spend == D(30_000)  # the internal known sum exists (4 x 5.000 + 10.000 + 0)
    assert rankings._daily_spend(daily) is None
    assert rankings._cell_other("campaigns", now).spend is None
    assert rankings._cell_other("keywords", now).spend is None
    assert rankings._cell_products(now, "ads", None).spend is None
    assert rankings._cell_products(now, "all", None).spend is None  # the shop row


def test_a_stated_zero_is_still_a_spend_in_the_rankings() -> None:
    assert rankings._daily_spend(SimpleNamespace(spend=D(0), spend_unknown_days=())) == D(0)
    assert rankings._daily_spend(SimpleNamespace(spend=D(5), spend_unknown_days=())) == D(5)


def test_fmt_renders_an_unknown_as_none_and_a_zero_as_zero() -> None:
    assert num(None) is None and ratio(None, 2) is None
    assert num(D(0)) == 0 and ratio(D(0), 2) == 0.0


# --- the allocation and the shop metrics -------------------------------------------------


def _daily_obj(spend: str, gmv: str, unknown: tuple[date, ...] = ()) -> Any:
    return loaders.AdsDaily(
        spend=D(spend), gmv=D(gmv), orders=D(2), by_type={}, days_covered=3, window_days=3,
        spend_by_day={}, source_by_day={}, missing_days=(), spend_unknown_days=unknown,
    )  # fmt: skip


def _reports() -> Any:
    ch = loaders.PeriodChoice((), "none", 0)
    return loaders.AdsReports([], [], ch, ch)


def test_allocation_has_no_known_spend_while_a_day_is_unknown() -> None:
    win = Window(date(2026, 10, 1), date(2026, 10, 3))
    daily = _daily_obj("100", "300", (date(2026, 10, 2),))
    got = allocate_ads(win, daily, _reports())
    assert got.spend_unknown is True and got.known_spend is None
    ok = allocate_ads(win, _daily_obj("100", "300"), _reports())
    assert ok.known_spend == D(100)


def test_a_report_row_without_ads_expense_makes_the_window_spend_unknown() -> None:
    win = Window(date(2026, 10, 1), date(2026, 10, 3))
    row = loaders.AdsRow(
        "c", "k", "", D(0), D(5), D(5), D(1), D(1), D(1), None, (win.start, win.end)
    )
    reports = replace(_reports(), campaign_rows=[replace(row, spend_known=False)])
    assert allocate_ads(win, _daily_obj("0", "0"), reports).known_spend is None
    stated = replace(_reports(), campaign_rows=[row])
    assert allocate_ads(win, _daily_obj("0", "0"), stated).known_spend == D(0)


async def test_stored_window_with_an_absent_day_has_no_spend_and_no_roas(session) -> None:
    seeded, _, now, _ = await _views(session)
    stored = await stored_mod.load_stored(session, seeded.shop_id, now.window)
    assert stored.ads_spend_unknown is True
    got = from_stored(now, stored)
    assert got.ad_spend is None and got.ads_roas_placed is None
    known = await stored_mod.load_stored(session, seeded.shop_id, Window(COST, ZERO_COST))
    assert known.ads_spend_unknown is False
    ok = from_stored(now, known)
    assert ok.ad_spend == D(10_000)  # day 4 cost 10k + the stated 0 of day 5
    assert ok.ads_roas_placed == D(7)  # (50.000 + 20.000) placed GMV / 10.000, one source


# --- every ratio of the T5-2 audit table: one test each ----------------------------------


def _ads_view(spend: str, gmv: str, unknown: tuple[date, ...] = ()) -> Any:
    win = Window(date(2026, 10, 1), date(2026, 10, 3))
    daily = _daily_obj(spend, gmv, unknown)
    return SimpleNamespace(
        window=win, data=SimpleNamespace(ads_daily=daily), ads=allocate_ads(win, daily, _reports())
    )


def test_ratio_overview_roas_is_placed_ads_gmv_over_ads_spend() -> None:
    from juli_backend.services.shopee_analytics.overview import _ads_block

    block = _ads_block(_ads_view("100", "300"))
    assert (block["gmv_placed"], block["spend"], block["roas"]) == (300, 100, 3.0)
    unknown = _ads_block(_ads_view("100", "300", (date(2026, 10, 2),)))
    assert unknown["roas"] is None and unknown["spend"] is None


async def test_ratio_ads_roas_placed_is_placed_gmv_over_spend_of_the_same_days(session) -> None:
    seeded = await _seed_ads(session, _week(d4=(50_000, {"cost": 10_000})))
    await materialize.backfill_shop(session, seeded.shop_id)
    _, now, _ = await queries._views(
        session, seeded.shop_id, period="custom", month=None, start=COST, end=COST, as_of=CUR_END
    )
    assert now.data.ads_daily.gmv == D(50_000) and now.data.ads_daily.spend == D(10_000)
    assert now.metrics.ads_roas_placed == D(5)  # placed GMV / spend, one source, same day
    seeded2, _, bad, _ = await _views(session)
    assert shop_metrics(bad).ads_roas_placed is None


def test_ratio_roas_broad_and_direct_are_placed_gmv_over_the_same_spend() -> None:
    fig = AdsFigures(D(100), D(300), D(150))
    assert fig.roas_broad == D(3)  # placed GMV / spend
    assert fig.roas_direct == D("1.5")  # placed direct GMV / the same spend
    assert AdsFigures(D(100)).roas_broad is None  # no placed GMV figure: unknown, not 0


def test_ratio_break_even_roas_is_compared_with_roas_direct_and_unknown_stays_unknown() -> None:
    check = ProductProfit.ads_below_break_even.fget  # type: ignore[attr-defined]
    assert check(SimpleNamespace(break_even_roas=D(2), roas_direct=D(1))) is True
    assert check(SimpleNamespace(break_even_roas=D(2), roas_direct=D(3))) is False
    assert check(SimpleNamespace(break_even_roas=None, roas_direct=D(3))) is None
    assert check(SimpleNamespace(break_even_roas=D(2), roas_direct=None)) is None


def test_ratio_cost_pct_gmv_of_ads_is_spend_over_placed_ads_gmv_and_none_when_unknown() -> None:
    def ads_row(spend_unknown: bool) -> dict[str, Any]:
        view = _kol_view()
        view.ads.spend_unknown = spend_unknown
        return kol_compare.stream_strip(view, _kol_model(KOL_ROWS))["rows"][1]

    known = ads_row(False)
    assert (known["cost"], known["gmv"], known["cost_pct_gmv"]) == (300_000, 1_200_000, 25.0)
    unknown = ads_row(True)
    assert unknown["cost"] is None and unknown["cost_pct_gmv"] is None
    assert unknown["gmv"] == 1_200_000  # the placed GMV itself is a figure


def test_ratio_share_of_total_gmv_is_withheld_for_the_ads_report_rows() -> None:
    rows = [
        {"gmv": 40, "ad_base": "confirmed"},
        {"gmv": 90, "ad_base": "ads_report"},  # placed basis: no share of a confirmed total
    ]
    got = channel_split.with_share(rows, D(100))
    assert got[0]["share"] == 0.4
    assert got[1]["share"] is None
    assert channel_split.with_share([{"gmv": 40, "ad_base": "x"}], None)[0]["share"] is None


def test_ratio_split_scope_share_is_placed_ads_gmv_over_confirmed_non_affiliate_gmv() -> None:
    pairs = [pair_of(f"o{i}") for i in range(2)]  # two confirmed lines, 200.000 each
    rest = sum((ln.order_value for ln, _ in pairs), D(0))
    half = channel_split.split_scope(pairs, ads_gmv=rest / 2, ads_spend=D(1))
    assert half["ads"]["gmv"] == rest / 2  # s = placed / confirmed = 0.5 (owner Q6 A: kept)
    over = channel_split.split_scope(pairs, ads_gmv=rest * 3, ads_spend=D(1))
    assert over["ads"]["gmv"] == rest and over["organic"]["gmv"] == 0  # s capped at 1
    none = channel_split.split_scope(pairs, ads_gmv=None, ads_spend=None)
    assert none["ads"]["gmv"] == 0  # no ads report row: s = 0


def test_ratio_reconcile_to_kpi_ads_share_is_placed_over_confirmed_and_capped() -> None:
    pairs = [pair_of(f"o{i}") for i in range(2)]
    rest = sum((ln.order_value for ln, _ in pairs), D(0))
    rows = {
        k: dict.fromkeys(channel_split.SPLIT_COLUMNS, D(0)) for k in ("ads", "organic", "affiliate")
    }
    rows["ads"]["gmv"] = rest / 2
    channel_split._reconcile_to_kpi(rows, pairs, rest, D(2))
    assert (rows["ads"]["gmv"], rows["organic"]["gmv"]) == (rest / 2, rest / 2)
    assert rows["ads"]["orders"] == D(1)  # rest orders x share (0.5)


def test_ratio_partition_is_affiliate_first_in_every_twin() -> None:
    assert channel_split.partition_channels(D(100), D(70), D(60)) == (D(40), D(60), D(0))
