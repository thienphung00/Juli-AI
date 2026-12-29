"""EG-2: the Shopee analytics readers load only the columns they read, with identical values.

Every loader runs twice over the synthetic shop of ``tests/support/shopee_analytics.py``: once as
shipped (lean reads) and once with the repositories forced to read the whole row. The two
results must be equal, and the lean run must leave the audit columns (and ``extra`` where no
key is read) unloaded. Invented numbers only.
"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import inspect

from juli_backend.repositories import shopee_analytics as repo_mod
from juli_backend.repositories.shopee_analytics import (
    AUDIT_COLUMNS,
    PROMOTION_UNUSED,
    PlatformDailyMetricsRepo,
    PlatformPeriodMetricsRepo,
    PlatformPromotionsRepo,
)
from juli_backend.services.shopee_analytics import loaders
from juli_backend.services.shopee_analytics.windows import Window
from tests.support.shopee_analytics import CUR_END, CUR_START, Seeded, seed_shopee_shop

CUR = Window(CUR_START, CUR_END)
LOADERS = [
    "load_shop_totals",
    "load_cancel_rate",
    "load_shop_traffic",
    "load_ad_days",
    "load_ads_daily",
    "load_product_flows",
    "load_ads_reports",
    "load_resolved_ad_spend",
    "load_vouchers",
    "load_promotions",
    "load_affiliate",
    "load_product_ads_input",
]


@pytest.fixture
async def seeded(session) -> Seeded:
    return await seed_shopee_shop(session)


def _force_whole_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every repo read ignore ``lean`` / ``with_extra``: the pre-EG-2 whole-row select."""
    for repo, method in (
        (PlatformDailyMetricsRepo, "window"),
        (PlatformPeriodMetricsRepo, "overlapping"),
        (PlatformPromotionsRepo, "overlapping"),
    ):
        original = getattr(repo, method)

        async def whole(self, *a, _orig=original, **kw):  # type: ignore[no-untyped-def]
            kw.pop("lean", None)
            kw.pop("with_extra", None)
            return await _orig(self, *a, **kw)

        monkeypatch.setattr(repo, method, whole)


@pytest.mark.parametrize("name", LOADERS)
async def test_lean_reads_give_the_values_of_the_whole_row_reads(
    session, seeded, monkeypatch, name
):
    load = getattr(loaders, name)
    session.expunge_all()
    lean = await load(session, seeded.shop_id, CUR)
    session.expunge_all()
    _force_whole_rows(monkeypatch)
    whole = await load(session, seeded.shop_id, CUR)
    assert lean == whole
    assert repr(lean) == repr(whole)


async def test_the_seed_exercises_the_readers_with_real_figures(session, seeded):
    totals = await loaders.load_shop_totals(session, seeded.shop_id, CUR)
    assert totals.gmv is not None and totals.gmv > 0
    traffic = await loaders.load_shop_traffic(session, seeded.shop_id, CUR)
    assert traffic.days_covered == CUR.days
    vouchers = await loaders.load_vouchers(session, seeded.shop_id, CUR)
    assert len(vouchers.rows) > 0


async def test_the_product_day_readers_match_the_whole_row_reads(session, seeded, monkeypatch):
    item = "1001"
    session.expunge_all()
    lean = (
        await loaders.load_product_daily(session, seeded.shop_id, item, CUR),
        await loaders.load_flow_series(session, seeded.shop_id, CUR_END, days=30),
    )
    session.expunge_all()
    _force_whole_rows(monkeypatch)
    whole = (
        await loaders.load_product_daily(session, seeded.shop_id, item, CUR),
        await loaders.load_flow_series(session, seeded.shop_id, CUR_END, days=30),
    )
    assert lean == whole


async def test_a_lean_day_read_leaves_the_audit_columns_and_extra_unloaded(session, seeded):
    session.expunge_all()
    rows = await PlatformDailyMetricsRepo(session).window(
        seeded.shop_id,
        datasets=["shop_overview"],
        start=CUR_START,
        end=CUR_END,
        lean=True,
        with_extra=False,
    )
    assert len(rows) > 0
    unloaded = inspect(rows[0]).unloaded
    assert {*AUDIT_COLUMNS, "extra"} <= unloaded
    assert {"gmv", "orders", "day", "segment", "stream"}.isdisjoint(unloaded)


async def test_a_lean_read_that_keeps_extra_still_loads_it(session, seeded):
    session.expunge_all()
    rows = await PlatformPeriodMetricsRepo(session).overlapping(
        seeded.shop_id,
        datasets=["ads_campaign_period", "item_by_source_period"],
        start=date(2026, 9, 1),
        end=date(2026, 10, 31),
        lean=True,
    )
    assert len(rows) > 0
    unloaded = inspect(rows[0]).unloaded
    assert "extra" not in unloaded
    assert "source_version" in unloaded


async def test_a_lean_promotion_read_defers_the_unused_columns(session, seeded):
    session.expunge_all()
    rows = await PlatformPromotionsRepo(session).overlapping(
        seeded.shop_id,
        promo_types=["voucher"],
        start=CUR_START,
        end=CUR_END,
        lean=True,
        with_extra=False,
    )
    assert len(rows) > 0
    unloaded = inspect(rows[0]).unloaded
    assert {*PROMOTION_UNUSED, "extra", "source_version"} <= unloaded
    assert rows[0].program_name


async def test_the_default_read_is_still_the_whole_row(session, seeded):
    session.expunge_all()
    rows = await PlatformDailyMetricsRepo(session).window(
        seeded.shop_id, datasets=["shop_overview"], start=CUR_START, end=CUR_END
    )
    assert len(rows) > 0
    assert inspect(rows[0]).unloaded == set()
    assert repo_mod.AUDIT_COLUMNS[0] == "source"
