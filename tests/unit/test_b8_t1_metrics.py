"""Batch 8 t1-metrics: per-ads-type split adds up to the day's spend (A2), a paid-then-cancelled
order is outside the Seller Centre line figures (A3), the profit_unknown refusal has its text
(A12). Synthetic data only."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from juli_backend.services.shopee_analytics.compute import PeriodView
from juli_backend.services.shopee_analytics.loaders import (
    AD_UNKNOWN,
    ad_type_class,
    ads_daily_of,
)
from juli_backend.services.shopee_analytics.metrics import _aov_seller_centre
from juli_backend.services.shopee_analytics.windows import Window
from juli_backend.services.shopee_profit.ads_days import (
    SOURCE_CONNECTOR,
    DayAds,
    TypeFigure,
    add_income_topup,
    complete_types,
    resolve_ad_days,
)
from juli_backend.services.shopee_profit.ads_sources import AdWindow
from juli_backend.services.shopee_profit.order_profit import OrderStatus
from juli_backend.services.shopee_recommendations import manual
from tests.unit.test_c1_in_transit_ads import _pair

D = Decimal
DAY = date(2026, 12, 5)


def _split_sum(days):
    daily = ads_daily_of(days, Window(min(days), max(days)))
    typed = sum((c["spend"] or D(0) for c in daily.by_type.values()), D(0))
    return daily.spend, typed


def test_a_day_with_a_total_beyond_its_typed_campaigns_gets_a_residual_type():
    # Connector day: two typed campaigns state 93, the day figure states 130 (shop-stats spend)
    day = DayAds(
        D(130),
        D(0),
        D(0),
        SOURCE_CONNECTOR,
        {"product_mpd": TypeFigure(D(93)), "shop_manual": TypeFigure(D(0))},
    )
    spend, typed = _split_sum({DAY: complete_types(day)})
    assert spend == typed == D(130)


def test_period_spread_and_income_topup_days_carry_their_spend_under_a_type():
    window = AdWindow("c1", date(2026, 12, 1), date(2026, 12, 10), D(1000))
    days = resolve_ad_days({}, {}, [window], date(2026, 12, 1), date(2026, 12, 2))
    days = add_income_topup(days, {date(2026, 12, 3): D(500)})
    spend, typed = _split_sum(days)
    assert spend == typed == D(200) + D(500)
    for figure in days.values():
        assert all(ad_type_class(k) == AD_UNKNOWN for k in figure.by_type)


def test_a_complete_day_is_left_unchanged_and_an_unknown_typed_spend_stays_unknown():
    day = DayAds(D(10), D(0), D(0), SOURCE_CONNECTOR, {"product_mpd": TypeFigure(D(10))})
    assert complete_types(day) is day
    unknown = DayAds(None, D(0), D(0), SOURCE_CONNECTOR, {"product_mpd": TypeFigure(None)})
    assert complete_types(unknown) is unknown


def _view(*pairs):
    return SimpleNamespace(pairs=list(pairs))


def test_paid_then_cancelled_line_is_outside_the_seller_centre_line_figures():
    # a day with one paid-then-cancelled and one in_transit order of the same value
    view = _view(
        _pair("o1", 200_000, 5, status=OrderStatus.CANCELLED),
        _pair("o2", 200_000, 5, status=OrderStatus.IN_TRANSIT),
    )
    assert PeriodView.sale_line_orders.fget(view) == 1
    assert PeriodView.sale_line_gmv.fget(view) == D(200_000)
    assert _aov_seller_centre(view) == D(200_000)


def test_profit_unknown_refusal_has_its_own_text():
    out = manual.refusal("profit_unknown")
    assert out["code"] == "profit_unknown"
    assert out["message"] != "profit_unknown"


def test_margin_is_none_on_a_zero_net_revenue_day_and_never_zero():
    from juli_backend.services.shopee_profit.money import safe_div

    assert safe_div(D(5), D(0)) is None
    assert safe_div(D(0), D(100)) == D(0)


# -- rework: the Đo lường reconcile sums to the day total (G1, G4), typed-over-total (G2),
#    live and stored share one basis (G3), residual keys read "Khác" (G5) -------------------


def _reconciled(days, campaigns):
    from juli_backend.services.shopee_analytics import campaign_ad_days as cad

    totals = cad.class_totals_of(days, ad_type_class)
    return cad.reconcile(campaigns, totals)


def test_a_daily_report_day_with_only_the_all_row_adds_its_remainder_to_unattributed():
    from juli_backend.services.shopee_profit.ads_days import SOURCE_DAILY_REPORT

    # a day total above the campaigns' cost; the report has no per-type row (only "all")
    days = {DAY: DayAds(D(1000), D(0), D(0), SOURCE_DAILY_REPORT, {"all": TypeFigure(D(1000))})}
    out = _reconciled(days, {("c1", DAY): ("product", D(400))})
    assert sum(out.values(), D(0)) == D(1000)
    from juli_backend.services.shopee_analytics.campaign_ad_days import UNATTRIBUTED

    assert out[(UNATTRIBUTED, DAY)] == D(600)
    assert out[("c1", DAY)] == D(400)


def test_a_daily_report_day_with_all_zero_campaigns_is_all_unattributed():
    from juli_backend.services.shopee_analytics.campaign_ad_days import UNATTRIBUTED
    from juli_backend.services.shopee_profit.ads_days import SOURCE_DAILY_REPORT

    days = {DAY: DayAds(D(500), D(0), D(0), SOURCE_DAILY_REPORT, {"all": TypeFigure(D(500))})}
    campaigns = {("c1", DAY): ("livestream", D(0)), ("c2", DAY): ("shop_plus", D(0))}
    out = _reconciled(days, campaigns)
    assert out[(UNATTRIBUTED, DAY)] == D(500)
    assert sum(out.values(), D(0)) == D(500)


def test_a_typed_daily_report_day_still_scales_the_class_and_adds_no_remainder():
    from juli_backend.services.shopee_profit.ads_days import SOURCE_DAILY_REPORT

    days = {
        DAY: DayAds(
            D(1000), D(0), D(0), SOURCE_DAILY_REPORT, {"ads_roas_custom": TypeFigure(D(1000))}
        )
    }
    out = _reconciled(days, {("c1", DAY): ("product", D(400))})
    assert round(sum(out.values(), D(0))) == 1000 and len(out) == 1


def test_period_spread_and_topup_days_make_no_unattributed_remainder():
    from juli_backend.services.shopee_profit.ads_days import (
        SOURCE_INCOME_TOPUP,
        SOURCE_PERIOD_SPREAD,
        TYPE_INCOME_TOPUP,
        TYPE_PERIOD_REPORT,
    )

    days = {
        DAY: DayAds(
            D(200), D(0), D(0), SOURCE_PERIOD_SPREAD, {TYPE_PERIOD_REPORT: TypeFigure(D(200))}
        ),
        date(2026, 12, 6): DayAds(
            D(500), D(0), D(0), SOURCE_INCOME_TOPUP, {TYPE_INCOME_TOPUP: TypeFigure(D(500))}
        ),
    }
    campaigns = {("c1", DAY): ("product", D(150)), ("c1", date(2026, 12, 6)): ("product", D(10))}
    out = _reconciled(days, campaigns)
    assert out == {("c1", DAY): D(150), ("c1", date(2026, 12, 6)): D(10)}  # as read, no remainder


def test_typed_rows_over_the_day_total_keep_the_total_and_set_the_marker():
    day = DayAds(D(100), D(0), D(0), SOURCE_CONNECTOR, {"product_mpd": TypeFigure(D(130))})
    done = complete_types(day)
    assert done.spend == D(100) and done.by_type == day.by_type  # nothing scaled
    assert done.typed_over_total is True
    daily = ads_daily_of({DAY: done}, Window(DAY, DAY))
    assert daily.spend == D(100) and daily.typed_over_total_days == (DAY,)


def test_live_and_stored_scales_use_the_same_kept_basis():
    from juli_backend.services.shopee_analytics.metrics import _splits, stored_gmv_scale

    # shop total 300k states the 100k cancelled one; one delivered 200k, one cancelled 100k
    pairs = [
        _pair("o1", 200_000, 5),
        _pair("o2", 100_000, 5, status=OrderStatus.CANCELLED),
    ]
    view = SimpleNamespace(
        pairs=pairs,
        sale_line_orders=PeriodView.sale_line_orders.fget(SimpleNamespace(pairs=pairs)),
        line_orders=2,
    )
    live_splits, live_scale, o_scale = _splits(view, D(300_000), 1, None, D(100_000))
    stored = stored_gmv_scale(D(300_000), D(100_000), PeriodView.sale_line_gmv.fget(view))
    assert live_scale == stored == D(1)
    assert o_scale == D(1) / D(2)  # the total states the cancelled one: its đơn hold it too
    assert sum(sp.orders for sp in live_splits.values()) <= 1
    # cancelled order outside Shopee's total (and its đơn): the kept orders are the basis
    out_view = SimpleNamespace(pairs=pairs, sale_line_orders=1, line_orders=2)
    _, scale_out, o_scale_out = _splits(out_view, D(200_000), 1, None, D(0))
    assert scale_out == stored_gmv_scale(D(200_000), D(0), D(200_000)) == D(1)
    assert o_scale_out == D(1)


def test_residual_keys_read_khac_on_the_ops_screen():
    from juli_backend.services.ops.shopee_dashboards import AD_TYPE_LABELS
    from juli_backend.services.shopee_profit.ads_days import UNTYPED_KEYS

    assert {AD_TYPE_LABELS[k] for k in UNTYPED_KEYS} == {"Khác"}


def test_the_overview_by_type_block_folds_residual_keys_into_one_unknown_row():
    from juli_backend.services.shopee_analytics.overview import _by_type_block

    out = _by_type_block(
        {"all": {"spend": D(5)}, "unallocated": {"spend": D(7)}, "ads_shop": {"spend": D(1)}}
    )
    assert sorted(out) == ["ads_shop", "unknown"]
    assert out["unknown"]["spend"] == 12


def test_a_class_the_day_does_not_state_never_lifts_the_day_above_its_total():
    from juli_backend.services.shopee_profit.ads_days import SOURCE_DAILY_REPORT

    # typed day of 130 (ads_shop); an unstated product campaign of 20 has no untyped part to take
    days = {DAY: DayAds(D(130), D(0), D(0), SOURCE_DAILY_REPORT, {"ads_shop": TypeFigure(D(130))})}
    out = _reconciled(days, {("s", DAY): ("shop_plus", D(130)), ("p", DAY): ("product", D(20))})
    assert sum(out.values(), D(0)) == D(130)
    assert out[("p", DAY)] == D(0)


def test_the_reconcile_sums_to_the_day_total_on_every_daily_report_and_connector_shape():
    from juli_backend.services.shopee_analytics.campaign_ad_days import UNATTRIBUTED
    from juli_backend.services.shopee_profit.ads_days import SOURCE_DAILY_REPORT

    camps = {("s", DAY): ("shop_plus", D(80)), ("p", DAY): ("product", D(40))}
    shapes = [
        {"all": TypeFigure(D(500))},  # untyped above the campaigns: remainder
        {"all": TypeFigure(D(100))},  # untyped under the unstated campaigns: scaled down
        {"all": TypeFigure(D(120))},  # exactly the campaigns
        {"ads_shop": TypeFigure(D(90))},  # shop class scaled, product class takes the rest (0)
        {"ads_shop": TypeFigure(D(80)), "all": TypeFigure(D(70))},
        {"ads_roas_custom": TypeFigure(D(25))},
    ]
    for by_type in shapes:
        total = sum((t.spend for t in by_type.values()), D(0))
        day = DayAds(total, D(0), D(0), SOURCE_DAILY_REPORT, by_type)
        out = _reconciled({DAY: day}, camps)
        assert round(sum(out.values(), D(0))) == total, by_type
        assert (UNATTRIBUTED, DAY) not in out or out[(UNATTRIBUTED, DAY)] > 0


def test_a_campaign_of_an_unstated_class_may_take_a_stated_class_no_campaign_carries():
    from juli_backend.services.shopee_analytics.campaign_ad_days import UNATTRIBUTED
    from juli_backend.services.shopee_profit.ads_days import SOURCE_DAILY_REPORT

    # the report states 300 of product ads; the only campaign reads as another class (140): it is
    # the part of that 300 the campaigns carry, the other 160 is the remainder
    days = {
        DAY: DayAds(
            D(300), D(0), D(0), SOURCE_DAILY_REPORT, {"ads_roas_custom": TypeFigure(D(300))}
        )
    }
    out = _reconciled(days, {("c", DAY): ("livestream", D(140))})
    assert out == {("c", DAY): D(140), (UNATTRIBUTED, DAY): D(160)}
