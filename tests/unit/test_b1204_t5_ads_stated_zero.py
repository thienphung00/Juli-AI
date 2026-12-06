"""b1204 T5: a stated ad 0 stays 0, an absent figure is unknown (None), never 0; the overlap of
ads + affiliate over the total is an explicit number. Synthetic figures only."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from juli_backend.services.exports import report_calc as calc
from juli_backend.services.metrics import allocation
from juli_backend.services.shopee_analytics import channel_split, loaders
from juli_backend.services.shopee_analytics.windows import Window
from juli_backend.services.shopee_profit.ads_days import SOURCE_CONNECTOR, DayAds

D = Decimal
DAY = date(2026, 11, 3)


def _row(gmv="100", orders="2", extra=None):
    return SimpleNamespace(gmv=D(gmv), orders=D(orders), impressions=None, clicks=None, extra=extra)


def _day(cost_extra: dict, *, key="cost") -> DayAds:
    cell = [D(0)] * 3 + [D(0), D(0)]
    cell = list(cell)
    spend = loaders.campaign_day_spend_known(cost_extra)
    loaders._add_type_cell(cell, spend, _row())
    return loaders._type_day({"product": cell}, SOURCE_CONNECTOR)


def test_connector_stated_zero_is_zero() -> None:
    day = _day({"cost": 0})
    assert day.spend == D(0)
    assert day.by_type["product"].spend == D(0)


def test_connector_absent_cost_is_unknown_not_zero() -> None:
    day = _day({})
    assert day.spend is None
    assert day.by_type["product"].spend is None


def test_csv_ads_expense_is_not_the_connector_figure() -> None:
    assert loaders.campaign_day_spend_known({"ads_expense": 50}) is None
    assert loaders.campaign_day_spend_known({"cost": 7}) == D(7)


def test_spend_positive_with_gmv_zero_stays_zero() -> None:
    cell = [D(0)] * 5
    loaders._add_type_cell(cell, D(30), _row(gmv="0", orders="0"))
    day = loaders._type_day({"product": cell}, SOURCE_CONNECTOR)
    assert (day.spend, day.gmv) == (D(30), D(0))


def test_unknown_day_never_enters_the_totals_or_roas() -> None:
    window = Window(DAY, DAY.replace(day=4))
    known = _day({"cost": 10})
    unknown = _day({})
    out = loaders.ads_daily_of({DAY: known, DAY.replace(day=4): unknown}, window)
    assert out.spend == D(10)
    assert out.spend_by_day == {DAY: D(10)}
    assert out.spend_unknown_days == (DAY.replace(day=4),)


def test_all_known_has_no_unknown_days() -> None:
    window = Window(DAY, DAY)
    out = loaders.ads_daily_of({DAY: _day({"cost": 0})}, window)
    assert out.spend == D(0)
    assert out.spend_unknown_days == ()
    assert out.spend_by_day == {DAY: D(0)}


def test_overlap_order_both_affiliate_and_ad_attributed() -> None:
    # total 100; an order counted by both the affiliate lines (60) and the ads overlay (70)
    assert channel_split.channel_overlap(D(100), D(70), D(60)) == D(30)
    assert calc.channel_overlap(100.0, 70.0, 60.0) == 30.0
    assert allocation.channel_overlap(D(100), D(70), D(60)) == D(30)


def test_overlap_never_negative_and_unknown_stays_unknown() -> None:
    assert channel_split.channel_overlap(D(100), D(20), D(30)) == D(0)
    assert channel_split.channel_overlap(None, D(20), D(30)) is None
    assert channel_split.channel_overlap(D(100), None, D(30)) is None
    assert calc.channel_overlap(100.0, 20.0, None) is None


def test_overlap_by_day_and_partition_values_unchanged() -> None:
    days = {DAY: (D(100), D(70), D(60)), DAY.replace(day=4): (D(100), D(10), D(20))}
    assert allocation.channel_overlap_by_day(days) == {DAY: D(30), DAY.replace(day=4): D(0)}
    assert channel_split.partition_channels(D(100), D(70), D(60)) == (D(40), D(60), D(0))
    assert calc.partition_channels(100.0, 70.0, 60.0, None) == (0.0, 40.0, 60.0)


def test_channel_split_and_report_calc_and_registry_split_alike() -> None:
    # ads + affiliate (130) over the total (100); an order both affiliate and ad-attributed
    ads, aff, organic = channel_split.partition_channels(D(100), D(70), D(60))
    c_organic, c_ads, c_aff = calc.partition_channels(100.0, 70.0, 60.0, None)
    reg = allocation.channel_partition(D(100), D(60), D(70))
    assert (ads, aff, organic) == (D(40), D(60), D(0))
    assert (float(ads), float(aff), float(organic)) == (c_ads, c_aff, c_organic)
    assert (reg["ads"], reg["affiliate"], reg["organic"]) == (ads, aff, organic)


def test_affiliate_first_when_affiliate_alone_exceeds_total() -> None:
    assert channel_split.partition_channels(D(100), D(30), D(150)) == (D(0), D(100), D(0))


def test_report_calc_overlap_is_the_registry_figure_not_a_second_formula(monkeypatch) -> None:
    seen: list[tuple] = []

    def fake(gmv, affiliate, ads):
        seen.append((gmv, affiliate, ads))
        return D(7)

    monkeypatch.setattr(allocation, "channel_overlap", fake)
    assert calc.channel_overlap(100.0, 70.0, 60.0) == 7.0  # whatever the registry says
    assert seen == [(D(100), D(60), D(70))]
    assert calc.channel_overlap(None, 70.0, 60.0) is None
