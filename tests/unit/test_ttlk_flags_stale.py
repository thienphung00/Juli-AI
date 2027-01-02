"""GAP-ttlk-flags-stale (S1 under D684, 2027-01-02): the unknown-vs-0 rule + D163.

A day whose TTLK flags are not in yet has TTLK and Organic unknown, never 0 and never
−commission. That is a day after the latest period the shop's per-order affiliate report
(``affiliate_order_lines``) covered, or, for a shop with no such report, a day with affiliate
commission. S1's rule: anything computed from TTLK is "—", and the partition is affiliate-first,
so that is TTLK, Organic, the overlap line and Quảng cáo's CAPPED figures (its split share and
profit). What stays: the ads report's own figures (Quảng cáo GMV/đơn on the funnel, ads spend),
the commission and the shop totals. A shop with no affiliate activity is unchanged."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete, update

from juli_backend.facts.channel_days import ChannelCells
from juli_backend.models.ingest import IngestRawPayload
from juli_backend.services.shopee_analytics import channel_split
from tests.support import long_window_shop as lw
from tests.support import screen_payload as sp
from tests.support import shopee_analytics as sa

pytestmark = pytest.mark.timeout(240)

START = lw.END - timedelta(days=6)


async def _screen(session, shop_id, start=START, end=lw.END):
    return await channel_split.channel_split(
        session, shop_id, period="custom", start=start, end=end
    )


def _parents(body) -> dict:
    return {r["key"]: r for r in body["rows"] if r["parent"] is None}


async def _cover_until(session, shop_id, end) -> None:
    await session.execute(
        update(IngestRawPayload)
        .where(IngestRawPayload.shop_id == shop_id)
        .where(IngestRawPayload.dataset == channel_split.AFFILIATE_FLAG_DATASET)
        .values(period_end=end)
    )
    await session.flush()


def _assert_ttlk_unknown(body, before) -> None:
    rows, was = _parents(body), _parents(before)
    for ch in ("affiliate", "organic"):
        assert rows[ch]["gmv"] is None and rows[ch]["orders"] is None, ch
    split, split_was = body["profit_split"]["rows"], before["profit_split"]["rows"]
    for ch in ("affiliate", "organic", "ads"):
        shown = {c: split[ch][c] for c in channel_split.TTLK_SPLIT_COLUMNS}
        assert set(shown.values()) == {None}, (ch, shown)  # not 0, not −commission
    assert body["profit_split"][channel_split.OVERLAP] is None
    assert rows["ads"][channel_split.CAPPED_GMV] is None  # the capped part needs TTLK
    # the ads report's own figures stay: Quảng cáo GMV / đơn (placed basis) and ads spend
    assert was["ads"]["gmv"] is not None and rows["ads"]["gmv"] == was["ads"]["gmv"]
    assert rows["ads"]["orders"] == was["ads"]["orders"]
    assert split_was["ads"]["cost_ads"] and split["ads"]["cost_ads"] == split_was["ads"]["cost_ads"]
    # the commission stays
    assert split_was["affiliate"]["cost_affiliate"]
    assert split["affiliate"]["cost_affiliate"] == split_was["affiliate"]["cost_affiliate"]
    for k in ("gmv", "orders", "profit"):  # shop totals unchanged
        assert body["kpis"][k] == before["kpis"][k], k
    assert body["profit_split"]["total"]["profit"] == before["profit_split"]["total"]["profit"]
    for col in ("cost_ads", "cost_affiliate"):  # the spend moves no đồng off the total
        assert body["profit_split"]["total"][col] == before["profit_split"]["total"][col], col


async def test_a_window_past_the_report_coverage_shows_ttlk_and_organic_unknown(session):
    shop = await lw.seed_long_window_shop(session)
    before = await _screen(session, shop.shop_id)
    assert _parents(before)["affiliate"]["gmv"] > 0  # covered: TTLK known
    await _cover_until(session, shop.shop_id, lw.END - timedelta(days=2))
    after = await _screen(session, shop.shop_id)
    _assert_ttlk_unknown(after, before)
    # D796: Thẻ sản phẩm (Organic less the other sub-rows) is unknown with Organic; the traffic
    # report's sub-rows and the ads report's Quảng cáo sub-row are not TTLK figures and stay
    subs = {r["key"]: (r["gmv"], r["orders"]) for r in after["rows"] if r["parent"]}
    subs_was = {r["key"]: (r["gmv"], r["orders"]) for r in before["rows"] if r["parent"]}
    assert subs["organic_card"] == (None, None)
    for key in ("organic_shop", "organic_video", "organic_live", "ads_product"):
        assert subs[key] == subs_was[key], key


async def test_a_window_within_the_coverage_is_unchanged(session):
    shop = await lw.seed_long_window_shop(session)
    end = lw.END - timedelta(days=3)
    before = await _screen(session, shop.shop_id, end=end)
    await _cover_until(session, shop.shop_id, end)
    after = await _screen(session, shop.shop_id, end=end)
    assert _parents(after)["affiliate"] == _parents(before)["affiliate"]
    assert after["profit_split"]["rows"] == before["profit_split"]["rows"]


async def test_commission_with_no_report_at_all_is_unknown_too(session):
    shop = await lw.seed_long_window_shop(session)
    before = await _screen(session, shop.shop_id)
    await session.execute(delete(IngestRawPayload).where(IngestRawPayload.shop_id == shop.shop_id))
    await session.flush()
    after = await _screen(session, shop.shop_id)
    # commission and no report: TTLK and Organic unknown, not 0 and not the shop total
    assert [_parents(after)[ch]["gmv"] for ch in ("affiliate", "organic")] == [None, None]
    _assert_ttlk_unknown(after, before)


def _cells(commission) -> ChannelCells:
    known = {"organic": Decimal(100), "ads": Decimal(200), "affiliate": Decimal(0)}
    return ChannelCells(dict(known), dict(known), Decimal(0), Decimal(10), commission)


def test_a_shop_with_no_affiliate_activity_keeps_its_cells():
    day = lw.END
    mark = channel_split._mark_affiliate_unknown
    assert mark({day: _cells(Decimal(0))}, None)[day] == _cells(Decimal(0))
    assert mark({day: _cells(None)}, None)[day].affiliate_unknown is False
    paid = mark({day: _cells(Decimal(5))}, None)[day]  # commission, never a report: S1's guard
    assert paid.affiliate_unknown is True
    assert {ch: paid.gmv[ch] for ch in ("affiliate", "organic", "ads")} == dict.fromkeys(
        ("affiliate", "organic", "ads")
    )
    assert paid.affiliate_commission == Decimal(5) and paid.ads_spend == Decimal(10)
    # a covered day is kept, a day after the coverage is not
    assert mark({day: _cells(Decimal(5))}, day)[day] == _cells(Decimal(5))
    assert mark({day: _cells(Decimal(0))}, day - timedelta(days=1))[day].affiliate_unknown


def _all_through_the_ads_report(cells, covered):
    """Every cell takes the stale path's Quảng cáo basis (the ads report), its values untouched."""
    return {d: replace(c, affiliate_unknown=True) for d, c in cells.items()}


async def _seeded(session, which):
    if which == "sample":
        return (await sa.seed_shopee_shop(session)).shop_id, sa.CUR_START, sa.CUR_END
    if which == "overlap":
        return (await sp.seed_overlap_shop(session)).shop_id, sp.CUR_START, sp.CUR_END
    return (await lw.seed_long_window_shop(session)).shop_id, lw.START, lw.END


@pytest.mark.parametrize("which", ["sample", "overlap", "long"])
async def test_the_ads_report_basis_changes_no_known_day_number(session, monkeypatch, which):
    """S1's guard (D326, placed basis): on a window with no stale day, Quảng cáo from the ads
    report is the figure capped + overlap gave: the funnel's GMV and đơn are identical."""
    shop_id, start, end = await _seeded(session, which)
    known = _parents(await _screen(session, shop_id, start, end))["ads"]
    assert known["gmv"] is not None and known["orders"] is not None
    monkeypatch.setattr(channel_split, "_mark_affiliate_unknown", _all_through_the_ads_report)
    report = _parents(await _screen(session, shop_id, start, end))["ads"]
    assert (report["gmv"], report["orders"]) == (known["gmv"], known["orders"])
