"""TD-16 (G4): the gmvsplit leftovers inside services/metrics and the Ops ads dashboard."""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D
from itertools import product
from types import SimpleNamespace

from juli_backend.services.metrics.allocation import channel_partition
from juli_backend.services.ops import shopee_dashboards as dash


def _figure(gmv: int, orders: int, spend: int | None, kind: str = "product") -> SimpleNamespace:
    t = SimpleNamespace(gmv=D(gmv), orders=D(orders), spend=None if spend is None else D(spend))
    return SimpleNamespace(
        gmv=D(gmv), orders=D(orders), spend=t.spend, by_type={kind: t}, source="connector"
    )


def test_leftover_ops_monthly_ads_reads_the_one_ad_day_not_a_duplicate_sql() -> None:
    assert not hasattr(dash, "_ADS_MONTHLY_DAILY")
    days = {date(2026, 1, 1): _figure(100, 1, 10), date(2026, 1, 2): _figure(200, 2, 20)}
    rows = dash.monthly_ad_rows(days)
    # one row per (month, type): the two days add once each
    assert rows == [(date(2026, 1, 1), "product", D(300), D(3), D(30))]


def test_leftover_ops_monthly_unknown_spend_is_none_not_zero() -> None:
    rows = dash.monthly_ad_rows({date(2026, 2, 3): _figure(100, 1, None)})
    assert rows == [(date(2026, 2, 1), "product", D(100), D(1), None)]


def test_leftover_channel_parts_never_exceed_day_gmv() -> None:
    values = [None, D(0), D(50), D(100), D(250)]
    for gmv, aff, ads in product(values, values, values):
        parts = channel_partition(gmv, aff, ads)
        known = [p for p in parts.values() if p is not None]
        assert all(p >= 0 for p in known)
        if gmv is not None:
            assert all(p <= gmv for p in known), (gmv, aff, ads, parts)
            if len(known) == 3:
                assert sum(known) == gmv
