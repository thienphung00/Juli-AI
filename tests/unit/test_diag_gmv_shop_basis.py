"""D681/D682/D720: the TikTok diagnosis report's shop GMV is the gold shop GMV, not the sum of
its per-product series; the difference is its own "unattributed" row.

Each product day here is 700_000 (two products); the gold shop days state their own figure.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.services.shop_diagnosis.heroes import Ranking
from juli_backend.services.shop_diagnosis.message import build_message
from juli_backend.services.shop_diagnosis.render import REMAINDER_LABEL, render_html
from juli_backend.services.shop_diagnosis.report import (
    PRODUCTS_AVG_HEADING,
    PRODUCTS_TOTAL_LABEL,
    ShopDiagnosis,
    build_report,
)
from juli_backend.services.shop_diagnosis.snapshot import load_snapshot
from juli_backend.services.shop_diagnosis_daily import build_and_store_shop_diagnosis
from juli_backend.services.shop_diagnosis_daily.gold_source import GoldWindow
from tests.support.shop_diagnosis import (
    END,
    Block,
    DayRow,
    FakeTikTokReadResources,
    window_days,
    write_snapshot,
)

DAYS = window_days(END)
PRODUCT_DAY = 700_000.0


def _shop_day(gmv: int, orders: int | None = 5) -> dict[str, Decimal | None]:
    return {"gmv": Decimal(gmv), "orders": None if orders is None else Decimal(orders)}


def _report(tmp_path: Path, shop_days) -> ShopDiagnosis:
    daily = {
        d: [
            DayRow("p1", card=Block(400, 40, 8, 4, 600_000)),
            DayRow("p2", card=Block(200, 10, 2, 1, 100_000)),
        ]
        for d in DAYS
    }
    folder = write_snapshot(tmp_path / "snap", daily)
    return build_report(load_snapshot(folder), Ranking.COMBINED_60D, shop_days=shop_days)


def test_shop_gmv_above_the_product_sum_is_the_shop_basis(tmp_path: Path) -> None:
    report = _report(tmp_path, {d: _shop_day(800_000) for d in DAYS})

    assert set(report.daily_gmv) == set(DAYS)
    assert all(v == pytest.approx(800_000) for v in report.daily_gmv.values())
    assert report.shop_gmv is not None
    assert report.shop_gmv.prior == pytest.approx(800_000)
    assert report.shop_gmv.last == pytest.approx(800_000)
    assert report.remainder_gmv is not None
    assert report.remainder_gmv.prior == pytest.approx(800_000 - PRODUCT_DAY)
    assert report.remainder_gmv.last == pytest.approx(800_000 - PRODUCT_DAY)
    html = render_html(report)
    assert REMAINDER_LABEL in html


def test_a_day_without_a_gold_shop_row_stays_empty(tmp_path: Path) -> None:
    gap = DAYS[40]
    days = {d: _shop_day(800_000) for d in DAYS if d != gap}
    report = _report(tmp_path, days)

    assert gap not in report.daily_gmv
    assert len(report.daily_gmv) == len(DAYS) - 1
    # the whole-shop average is over the days that have a gold row: no product-sum fill
    assert report.shop_gmv is not None
    assert report.shop_gmv.last == pytest.approx(800_000)


def test_a_day_without_order_data_is_no_day(tmp_path: Path) -> None:
    gap = DAYS[5]
    days = {d: _shop_day(800_000) for d in DAYS}
    days[gap] = _shop_day(999_999, orders=None)
    report = _report(tmp_path, days)

    assert gap not in report.daily_gmv


def test_no_remainder_when_the_shop_equals_the_product_sum(tmp_path: Path) -> None:
    report = _report(tmp_path, {d: _shop_day(int(PRODUCT_DAY)) for d in DAYS})

    assert report.remainder_gmv is None
    assert report.to_dict()["remainder_gmv"] is None
    assert REMAINDER_LABEL not in render_html(report)


def test_product_level_lines_keep_the_product_sums(tmp_path: Path) -> None:
    before = _report(tmp_path / "a", None)
    after = _report(tmp_path / "b", {d: _shop_day(800_000) for d in DAYS})

    for key in ("total", "channels", "groups", "profiles", "rest_total", "timelines", "titles"):
        assert after.to_dict()[key] == before.to_dict()[key], key
    assert before.shop_gmv is None and before.remainder_gmv is None


@pytest.mark.asyncio
async def test_the_job_passes_the_gold_shop_days_of_a_real_shop(session, engine, tmp_path):
    from tests.unit.test_shop_diagnosis_daily import NOW, _make_shop

    shop = await _make_shop(session, label="gold")
    gap = END - timedelta(days=3)
    session.add_all(
        ShopeeShopMetricsDaily(
            shop_id=shop.id, day=d, order_type="confirmed", gmv=Decimal(900_000_000), orders=5
        )
        for d in DAYS
        if d != gap
    )
    await session.commit()

    result = await build_and_store_shop_diagnosis(
        session_factory=async_sessionmaker(engine, expire_on_commit=False),
        shop_id=shop.id,
        app_key="app-key",
        app_secret="app-secret",
        create_resources=lambda _config: FakeTikTokReadResources(),
        now=NOW,
        tmp_root=tmp_path,
        sleep_s=0,
        backoff_sleep=lambda _s: None,
    )
    assert result.built

    from tests.unit.test_shop_diagnosis_daily import _rows

    stored = next(r for r in await _rows(session, shop.id) if r.ranking == "60d").report
    # D682: a day inside the shop's history without a gold row is a real 0
    assert stored["daily_gmv"][gap.isoformat()] == 0
    assert stored["daily_gmv"][DAYS[0].isoformat()] == pytest.approx(900_000_000)
    assert stored["shop_gmv"]["last"] == pytest.approx(900_000_000 * 29 / 30)  # the 0 day counts
    assert stored["remainder_gmv"] is not None


# --- round 2 (D721) --------------------------------------------------------


def test_h1_message_and_bar_scale_use_the_shop_gmv_and_product_rows_are_relabelled(
    tmp_path: Path,
) -> None:
    from juli_backend.services.shop_diagnosis.render import money

    report = _report(
        tmp_path, {d: _shop_day(800_000 + (100_000 if d in DAYS[30:] else 0)) for d in DAYS}
    )
    message = build_message(report)
    html = render_html(report)

    assert f"{money(800_000)} → {money(900_000)}" in message
    (overall,) = [ln for ln in message.splitlines() if "GMV toàn shop" in ln]
    assert money(700_000) not in overall
    assert "Theo phễu toàn shop" not in message
    # the funnel row and the KPI table carry the label and keep the product values
    assert html.count(f">{PRODUCTS_TOTAL_LABEL}<") >= 2
    assert report.total.last.gmv == pytest.approx(PRODUCT_DAY)
    # the bar scale is the shop GMV: the widest bar (900_000) spans the full width
    # widest card bar of the last window: 700_000 of the 900_000 shop scale over 640 px
    assert 'width="497.8"' in html
    assert 'width="640.0"' not in html


def test_l2_a_shop_without_gold_days_has_no_shop_gmv_and_no_fallback(tmp_path: Path) -> None:
    report = _report(tmp_path, {})

    assert report.daily_gmv == {}
    assert report.shop_gmv is None
    assert report.remainder_gmv is None
    assert report.shop_basis is True
    html = render_html(report)
    assert "Tất cả kênh (toàn shop)" not in html
    assert "GMV toàn shop" not in build_message(report)


def test_l3_the_remainder_compares_the_days_both_bases_state(tmp_path: Path) -> None:
    # last window: the product series lacks DAYS[30] (gold has it, an outlier) and gold lacks
    # DAYS[31] (the product has it, an outlier); on every other day 800_000 vs 700_000
    product_only, gold_only = DAYS[31], DAYS[30]
    daily = {
        d: [
            DayRow("p1", card=Block(400, 40, 8, 4, 1_900_000 if d == product_only else 600_000)),
            DayRow("p2", card=Block(200, 10, 2, 1, 100_000)),
        ]
        for d in DAYS
        if d != gold_only
    }
    shop = {
        d: _shop_day(5_000_000 if d == gold_only else 800_000) for d in DAYS if d != product_only
    }
    folder = write_snapshot(tmp_path / "snap", daily)
    report = build_report(load_snapshot(folder), Ranking.COMBINED_60D, shop_days=shop)

    assert report.remainder_gmv is not None
    assert report.remainder_gmv.prior == pytest.approx(100_000)
    # only the days both bases state: 800_000 - 700_000, outliers on either side excluded
    assert report.remainder_gmv.last == pytest.approx(100_000)


def test_l3_a_non_positive_remainder_is_hidden_and_a_negative_one_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        report = _report(tmp_path / "zero", {d: _shop_day(int(PRODUCT_DAY)) for d in DAYS})
    assert report.remainder_gmv is None
    assert not [r for r in caplog.records if r.message == "shop_diagnosis_remainder_negative"]

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        report = _report(tmp_path / "neg", {d: _shop_day(600_000) for d in DAYS})
    assert report.remainder_gmv is None
    (record,) = [r for r in caplog.records if r.message == "shop_diagnosis_remainder_negative"]
    assert record.remainder_prior == pytest.approx(-100_000)
    assert record.common_days_last == 30


# --- round 3 (D721): KPI heading and shares ----------------------------------


def _moving_report(tmp_path: Path, product_last: int, shop_prior: int, shop_last: int):
    """Product card GMV 700_000 in the prior window and ``product_last`` in the last."""
    daily = {
        d: [
            DayRow(
                "p1",
                card=Block(400, 40, 8, 4, 600_000 if d in DAYS[:30] else product_last - 100_000),
            ),
            DayRow("p2", card=Block(200, 10, 2, 1, 100_000)),
        ]
        for d in DAYS
    }
    shop = {d: _shop_day(shop_prior if d in DAYS[:30] else shop_last) for d in DAYS}
    folder = write_snapshot(tmp_path / "snap", daily)
    return build_report(load_snapshot(folder), Ranking.COMBINED_60D, shop_days=shop)


def _additive_shares(report: ShopDiagnosis) -> list[float | None]:
    return [r.share_of_change for r in report.channels if r.additive]


def test_kpi_section_names_the_products_not_the_shop(tmp_path: Path) -> None:
    html = render_html(_report(tmp_path, {d: _shop_day(800_000) for d in DAYS}))

    assert f"<h2>{PRODUCTS_AVG_HEADING}</h2>" in html
    assert "Chỉ số trung bình của shop" not in html


def test_shares_over_the_shop_change_sum_to_100_with_the_remainder(tmp_path: Path) -> None:
    # product 700k -> 800k (+100k), shop 800k -> 1_000k (+200k): remainder +100k
    report = _moving_report(tmp_path, 800_000, 800_000, 1_000_000)

    assert report.remainder_gmv is not None and report.shop_gmv is not None
    shares = [x for x in _additive_shares(report) if x is not None]
    remainder_share = report.remainder_gmv.change / report.shop_gmv.change
    assert sum(shares) + remainder_share == pytest.approx(1.0)
    assert sum(shares) == pytest.approx(0.5)


def test_a_zero_shop_change_gives_no_share_and_no_error(tmp_path: Path) -> None:
    report = _moving_report(tmp_path, 750_000, 800_000, 800_000)

    assert report.shop_gmv is not None and report.shop_gmv.change == 0
    assert [r.share_of_change for r in report.channels] == [None] * len(report.channels)
    assert REMAINDER_LABEL in render_html(report)  # still renders, remainder share is a dash


def test_a_hidden_remainder_leaves_the_shares_raw(tmp_path: Path) -> None:
    # product 700k -> 800k (+100k), shop 650k -> 700k (+50k): remainder negative, hidden
    report = _moving_report(tmp_path, 800_000, 650_000, 700_000)

    assert report.remainder_gmv is None
    shares = [x for x in _additive_shares(report) if x is not None]
    assert sum(shares) == pytest.approx(100_000 / 50_000)
    assert sum(shares) != pytest.approx(1.0)


def test_a_group_share_is_the_sum_of_its_channel_shares_on_the_shop_basis(
    tmp_path: Path,
) -> None:
    from juli_backend.services.shop_diagnosis.channels import ADDITIVE

    report = _moving_report(tmp_path, 800_000, 800_000, 1_000_000)
    by_channel = {r.channel: r for r in report.channels}
    checked = 0
    for group in report.groups:
        # Shop Tab overlaps the other channels (not additive), so a group holding it is not the
        # sum of its rows: the equality is asserted only for an all-additive group
        if not all(c in ADDITIVE for c in group.channels):
            continue
        expected = sum(by_channel[c].share_of_change or 0.0 for c in group.channels)
        assert group.share_of_change == pytest.approx(expected)
        checked += 1
    assert checked >= 1
    # and every group shares the one base: its change over the shop change
    assert report.shop_gmv is not None
    for group in report.groups:
        assert group.share_of_change == pytest.approx(
            group.comparison.gmv_change / report.shop_gmv.change
        )


def test_a_group_share_is_none_when_the_shop_change_is_zero(tmp_path: Path) -> None:
    report = _moving_report(tmp_path, 750_000, 800_000, 800_000)

    assert [g.share_of_change for g in report.groups] == [None, None]


# --- round 5: the shop basis follows the D682 history bounds ----------------


def _gold(data: dict[date, int], first_before: date | None = None) -> GoldWindow:
    return GoldWindow(
        days=(),
        data_days=frozenset(data),
        first_before=first_before,
        shop_gmv={d: Decimal(v) for d, v in data.items()},
    )


def test_d682_a_gap_day_inside_the_history_is_a_zero_and_counted() -> None:
    first, last = DAYS[0], DAYS[-1]
    window = DAYS
    gap = DAYS[10]
    data = {d: 800_000 for d in window[5:50] if d != gap}
    days = _gold(data).shop_days(window)

    assert days[gap]["gmv"] == 0
    assert days[gap]["orders"] is not None
    assert days[window[5]]["gmv"] == 800_000
    assert first not in days and last not in days


def test_d682_a_day_before_the_first_or_after_the_last_data_day_is_absent() -> None:
    data = {d: 800_000 for d in DAYS[5:50]}
    days = _gold(data).shop_days(DAYS)

    assert sorted(days) == DAYS[5:50]


def test_d682_a_first_data_day_before_the_window_opens_the_history() -> None:
    before = DAYS[0] - timedelta(days=3)
    data = {d: 800_000 for d in DAYS[20:30]}
    days = _gold(data, first_before=before).shop_days(DAYS)

    assert sorted(days) == DAYS[:30]
    assert days[DAYS[0]]["gmv"] == 0


def test_d682_a_shop_without_history_has_no_shop_days() -> None:
    assert _gold({}).shop_days(DAYS) == {}
