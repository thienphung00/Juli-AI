"""ETL-G7 (v10 §6.7, E11-E20): one calculation on every surface of Tổng quan.

For one shop and one window, each §6.7 money metric has one value on every surface that shows
it: the overview tile (``kpis``), the channel table column and its total row (``profit_split``),
the funnel (``rows``), the Excel export (``collect_tong_quan``) and Chat (``ServiceData``). The
fixture (``tests/support/screen_payload.py``) has ads+affiliate overlap, one missing ads day, one
unflagged-commission order and one untrusted day; its stored rows come from the real
materializer. Synthetic shop, invented figures.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

import pytest

from juli_backend.domains.exports.services import collect
from juli_backend.services.analytics_agent.data_service import ServiceData
from juli_backend.services.shopee_analytics import channel_split
from tests.support import screen_payload as sp

pytestmark = pytest.mark.timeout(240)

SETTLEMENT_COMMISSION = Decimal(
    len(sp.AFFILIATE_DAYS) * sp.AFF_COMMISSION + sp.UNFLAGGED_COMMISSION
)
ADS_PLATFORM_GMV = Decimal((len(sp.DAYS) - 1) * sp.ADS_GMV + sp.CONNECTOR_ADS_GMV)
ADS_PLATFORM_ORDERS = Decimal(2 * len(sp.DAYS))
#: Organic = the shop GMV 1,310,000 less the capped Quảng cáo (1,140,000 − the 80,000 overlap)
#: less TTLK 180,000
ORGANIC_GMV = Decimal(70_000)


def D(v: Any) -> Decimal | None:
    return None if v is None else Decimal(str(v))


async def _surfaces(session: Any) -> tuple[sp.Fixture, dict[str, Any]]:
    fx = await sp.seed_overlap_shop(session)
    body = await channel_split.channel_split(
        session, fx.shop_id, period="custom", start=sp.CUR_START, end=sp.CUR_END
    )
    export = await collect.collect_tong_quan(
        session, fx.shop_id, shop_name="Screen Payload Shop", now=datetime(2026, 10, 8, 3),
        period="custom", start=sp.CUR_START, end=sp.CUR_END,
    )  # fmt: skip
    chat = ServiceData(sp.session_factory(session), fx.shop_id)
    return fx, {
        "body": body,
        "funnel": {r["key"]: r for r in body["rows"]},
        "table": body["profit_split"],
        "export": export,
        "chat_cost": await chat.cost_lines(sp.CUR_START, sp.CUR_END),
        "chat_affiliate": await chat.entity_totals("affiliate", sp.CUR_START, sp.CUR_END),
    }


def _one(values: dict[str, Any]) -> Decimal:
    got = {k: D(v) for k, v in values.items()}
    assert len(set(got.values())) == 1, f"one metric, several values: {got}"
    value = next(iter(got.values()))
    assert value is not None, got
    return value


async def test_affiliate_cost_is_the_settlement_deduction_on_every_surface(session):
    """E12 (GAP-ov-affiliate-two-figures): the tile, table column, table total row, export
    (period and its days) and Chat show ONE affiliate cost: what the platform deducted in
    settlement, the unflagged order's commission included (rule 1, rule 7)."""
    _, s = await _surfaces(session)
    days = s["export"].days
    got = _one(
        {
            "tile": s["body"]["kpis"]["cost_affiliate"],
            "table_affiliate_row": s["table"]["rows"]["affiliate"]["cost_affiliate"],
            "table_total_row": s["table"]["total"]["cost_affiliate"],
            "export_period": s["export"].now.aff_cost,
            "export_days": sum(d.aff_cost or 0 for d in days),
            "chat_cost_lines": s["chat_cost"]["cost_affiliate"],
            "chat_affiliate": s["chat_affiliate"]["cost"],
        }
    )
    assert got == SETTLEMENT_COMMISSION


async def test_table_total_row_is_the_sum_of_its_rows_and_the_headline(session):
    """E13: the channel table's total row = Σ its rows (+ the unattributed row; GMV and đơn less
    the named overlap line) = the headline, for GMV, đơn, each cost line and profit."""
    _, s = await _surfaces(session)
    t, kpis = s["table"], s["body"]["kpis"]
    rows = [*t["rows"].values(), t["unattributed"]]
    overlap = t["channel_overlap"]
    for col in ("cost_ads", "cost_affiliate", "cost_offers", "profit", "net_revenue"):
        parts = sum(D(r[col]) or Decimal(0) for r in rows)
        assert parts == D(t["total"][col]), (col, parts, t["total"][col])
    for col in ("gmv", "orders"):
        parts = sum(D(r[col]) or Decimal(0) for r in t["rows"].values()) - D(overlap[col])
        assert parts == D(t["total"][col]) == D(kpis[col]), (col, parts, t["total"], kpis[col])
    assert D(t["total"]["profit"]) == D(kpis["profit"])
    assert D(t["total"]["cost_ads"]) == D(kpis["cost_ads"])
    assert D(t["total"]["cost_affiliate"]) == D(kpis["cost_affiliate"])


async def test_channels_add_up_with_the_overlap_as_a_named_line(session):
    """E14 (GAP-ov-channels-overlap, GAP-channel-split-daily-writer): each channel's GMV and đơn
    are one value on the funnel, the table and the export; ads keep the platform (ads report)
    figure, TTLK is the flagged lines (rule 9), and the overlap is one named line on every
    surface; organic + ads + TTLK − overlap = the shop total."""
    fx, s = await _surfaces(session)
    funnel, table, export = s["funnel"], s["table"], s["export"].now
    assert "channel_overlap" in funnel and funnel["channel_overlap"]["label"]
    for col in ("gmv", "orders"):
        values = {}
        for ch in ("organic", "ads", "affiliate"):
            values[ch] = _one(
                {
                    "funnel": funnel[ch][col],
                    "table": table["rows"][ch][col],
                    "export": getattr(export.channel(ch), col),
                }
            )
        overlap = _one(
            {
                "funnel": funnel["channel_overlap"][col],
                "table": table["channel_overlap"][col],
                "export": getattr(export.channel("channel_overlap"), col),
            }
        )
        total = D(s["body"]["kpis"][col])
        assert values["organic"] + values["ads"] + values["affiliate"] - overlap == total
    assert _one({"funnel": funnel["ads"]["gmv"]}) == ADS_PLATFORM_GMV
    assert _one({"funnel": funnel["ads"]["orders"]}) == ADS_PLATFORM_ORDERS
    assert _one({"funnel": funnel["affiliate"]["gmv"]}) == fx.flagged_gmv
    assert _one({"funnel": funnel["affiliate"]["orders"]}) == fx.flagged_orders


async def test_chat_reads_the_affiliate_orders_and_gmv_of_the_flagged_lines(session):
    """Rule 9 (D696) on Chat: affiliate đơn and GMV are the flagged order lines, the same as the
    table's TTLK row; the traffic report's figure is funnel-only."""
    fx, s = await _surfaces(session)
    assert (
        D(s["chat_affiliate"]["gmv"]) == D(s["table"]["rows"]["affiliate"]["gmv"]) == fx.flagged_gmv
    )
    assert D(s["chat_affiliate"]["orders"]) == fx.flagged_orders


async def test_listed_cost_parts_sum_to_total_cost_without_offers(session):
    """E15 (GAP-ov-cost-total-display): Tổng chi phí = the listed parts (giá vốn, đóng gói, phí,
    vận chuyển, quảng cáo, tiếp thị liên kết, khác); Ưu đãi is not in it."""
    _, s = await _surfaces(session)
    k = s["body"]["kpis"]
    parts = (
        "cost_cogs", "cost_packaging", "cost_fees", "cost_shipping", "cost_ads",
        "cost_affiliate", "cost_other",
    )  # fmt: skip
    assert sum(D(k[p]) for p in parts) == D(k["cost_total"])
    assert D(s["export"].now.cost_total) == D(k["cost_total"])


async def test_one_missing_ads_day_does_not_blank_the_window(session):
    """E16 (GAP-ov-null-ads-day-blanks-window): the card overlay lacks one selling day but the
    stored day has its ads figure, so Organic and Quảng cáo stay known on the funnel, the
    composition tiles and the table."""
    _, s = await _surfaces(session)
    total = D(s["body"]["kpis"]["gmv"])
    for ch, want in (("organic", ORGANIC_GMV), ("ads", ADS_PLATFORM_GMV)):
        assert D(s["funnel"][ch]["gmv"]) == want, ch
        assert D(s["table"]["rows"][ch]["gmv"]) == want, ch
    share = float(s["funnel"]["organic"]["share"])
    assert share == pytest.approx(float(ORGANIC_GMV / total), abs=1e-6)


async def test_every_row_has_a_backend_label_and_ads_report_rows_have_no_share(session):
    """E17 (GAP-ov-ads-other-label): every row the backend sends names its label (rule 6), and
    no ads-report row carries a % GMV cell (rule 3)."""
    _, s = await _surfaces(session)
    for key, r in s["funnel"].items():
        assert r.get("label"), key
        if r.get("ad_base") == "ads_report":
            assert r["share"] is None, key


async def test_affiliate_row_names_its_unflagged_commission_orders(session):
    """E20 (GAP-ov-affiliate-unflagged-settlement): the TTLK row names how many orders carry a
    settlement commission without an affiliate flag; its cost includes them."""
    _, s = await _surfaces(session)
    row = s["table"]["rows"]["affiliate"]
    assert row["unflagged_orders"] == 1
    assert D(row["cost_affiliate"]) == SETTLEMENT_COMMISSION


async def test_export_days_and_named_lines_add_up_to_the_period(session):
    """A2 (D708, Q277): in the export, the days plus the named overlap line equal the period per
    channel, and the trusted days' profit plus "Chưa chia theo ngày" equal the period profit."""
    _, s = await _surfaces(session)
    data = s["export"]
    now, days = data.now, data.days
    overlap = D(now.channel("channel_overlap").gmv)
    for ch in ("organic", "affiliate"):
        assert sum(D(d.gmv[ch]) for d in days) == D(now.channel(ch).gmv), ch
    assert sum(D(d.gmv["ads"]) for d in days) + overlap == D(now.channel("ads").gmv)
    trusted = [D(d.profit) for d in days if d.profit is not None]
    assert len(trusted) == len(days) - 1  # the in-transit day is "—"
    from juli_backend.domains.exports.services import tong_quan_xlsx as tq

    rest = tq._day_rest(data)
    assert sum(trusted) + D(rest[8]) == D(now.profit)


async def test_every_surface_reads_ads_through_the_one_named_input(session, monkeypatch):
    """Q276 (v10 Q16 open): Quảng cáo is the ads report on every surface, read through ONE named
    registry input (``CHANNEL_ADS_GMV`` / ``CHANNEL_ADS_ORDERS``, evaluated by
    ``channel_split.channel_ads_input``). Halving that input moves the funnel, the table and the
    export together, so the owner's answer to Q16 is a one-line change."""
    from juli_backend.services.metrics import registry

    assert registry.CHANNEL_ADS_GMV in str(registry.METRICS["channel_overlap_gmv"].formula)
    assert registry.CHANNEL_ADS_ORDERS in str(registry.METRICS["channel_overlap_orders"].formula)
    real = channel_split.channel_ads_input

    def halved(view: Any) -> dict[str, Decimal | None]:
        got = real(view)
        return {k: None if v is None else Decimal(v) / 2 for k, v in got.items()}

    monkeypatch.setattr(channel_split, "channel_ads_input", halved)
    _fx, s = await _surfaces(session)
    ads = _one(
        {
            "funnel": s["funnel"]["ads"]["gmv"],
            "table": s["table"]["rows"]["ads"]["gmv"],
            "export": s["export"].now.channel("ads").gmv,
        }
    )
    assert ads == ADS_PLATFORM_GMV / 2


async def test_chat_affiliate_reads_the_stored_days_not_the_whole_split(session):
    """G-SPEED: Chat's affiliate answer reads the window's stored channel days (the funnel TTLK
    row's own source), not the whole channel-split payload (98 queries a call when it did)."""
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    fx, s = await _surfaces(session)
    chat = ServiceData(sp.session_factory(session), fx.shop_id)
    seen: list[str] = []

    def count(_conn: Any, _cur: Any, statement: str, *_a: Any) -> None:
        seen.append(statement)

    event.listen(Engine, "before_cursor_execute", count)
    try:
        got = await chat.entity_totals("affiliate", sp.CUR_START, sp.CUR_END)
    finally:
        event.remove(Engine, "before_cursor_execute", count)
    assert len(seen) <= 5, len(seen)
    assert (D(got["gmv"]), D(got["orders"])) == (
        D(s["funnel"]["affiliate"]["gmv"]),
        D(s["funnel"]["affiliate"]["orders"]),
    )


async def test_the_total_row_is_the_rows_plus_unattributed_on_the_screen_and_the_file(session):
    """GAP-overview-channel-total-profit-mismatch (w4-gate-1226): on the registry basis the
    channel rows are the registry's ``channel_profit_*``; the total row is their sum plus the
    unattributed row (``close_total``), never the old line split, and it is the card's figure.
    The file's Tổng row is the same total."""
    _, s = await _surfaces(session)
    t, kpis, now = s["table"], s["body"]["kpis"], s["export"].now
    rows = [*t["rows"].values(), t["unattributed"]]
    for col in ("net_revenue", "contribution", "profit", "cost_ads"):
        parts = sum(D(r.get(col)) or Decimal(0) for r in rows)
        assert parts == D(t["total"][col]), (col, parts, t["total"][col])
    assert D(t["total"]["profit"]) == D(kpis["profit"])  # the profit card
    channels = [now.channel(ch) for ch in ("organic", "ads", "affiliate")]
    file_profit = sum(Decimal(str(c.profit)) for c in channels) + Decimal(str(now.rest_profit))
    assert file_profit == D(now.split_profit) == D(t["total"]["profit"]) == D(now.profit)
    file_cost = sum(Decimal(str(c.cost)) for c in channels) + Decimal(str(now.rest_cost))
    assert file_cost == D(now.split_cost)


async def test_the_gmv_rows_add_up_and_organic_is_known_when_the_total_is(session):
    """GAP-overview-channel-gmv-rows-below-total (w4-gate-1226): organic + ads + TTLK − overlap
    = the shop total on the funnel and the table, and Organic is never "—" while the total is
    known (the window has a day without the ads card)."""
    _, s = await _surfaces(session)
    total = D(s["body"]["kpis"]["gmv"])
    assert total is not None
    for rows in (s["funnel"], s["table"]["rows"]):
        organic, ads, aff = (D(rows[ch]["gmv"]) for ch in ("organic", "ads", "affiliate"))
        assert organic == ORGANIC_GMV
        assert organic + ads + aff - D(s["funnel"]["channel_overlap"]["gmv"]) == total
