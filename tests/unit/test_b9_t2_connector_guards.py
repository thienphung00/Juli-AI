"""batch 9 (t2-connector-guards): capture guard, voucher re-read, programme sums, rebuild cost.
Synthetic ids and values only (SQLite).

- G1 (B9-capture-overwrite-guard, D416): an all-zero capture never replaces a settled (A4)
  non-zero stored row of ``shop_overview``, ``ads_campaign_daily``, ``voucher_daily`` or the Flash
  Sale product ranking; the refusal is logged and the raw copy kept. Every other capture is stored
  and updates the day, a partial (``complete=false``) one included; the stored row is looked up
  only for an all-zero capture; a partial day is read again until 2 partial reads captured after
  it settled exist (R2-1, Q113), then never again; the cache
  counter moves only when the upsert changed a stored value.
- G2 (B9-voucher-reread-settle): ``voucher_daily`` follows the A4 closed-day rule: an early read
  is a re-read hole (Connector >= 0.3.41), a settled read closes it, the newest good capture wins.
- G3 (B9-promo-programme-overlap): the per-programme GMV / orders / units are not summable (an
  order in two programmes would count twice; the capture carries no order ids to dedupe).
- G4 (B9-new-dataset-rebuild-cost): a post of a per-programme / Flash Sale / voucher dataset
  rebuilds no day; an input dataset still does; no dataset the rebuild reads is ignored.
"""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import event, select

from juli_backend.models.ingest import IngestRawPayload, PlatformDailyMetric
from juli_backend.services.ingest import gateway, mapping, min_version, read_days
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.schemas import IngestBody
from juli_backend.services.metrics import compute
from juli_backend.services.metrics.components import COMPONENTS
from juli_backend.services.metrics.registry import METRICS
from juli_backend.services.shopee_analytics import materialize
from tests.support.shopee_analytics import CUR_END, seed_shopee_shop
from tests.unit.test_shopee_file_datasets import _shop

TODAY = date(2026, 11, 21)
DAY = date(2026, 11, 18)  # closed 2026-11-18 17:00 UTC (00:00 VN on 19/11)
EARLY = "2026-11-19T04:55:00+00:00"  # D+1 11:55 VN: not settled
SETTLED = "2026-11-19T23:40:00+00:00"  # D+2 06:40 VN: settled
LATER = "2026-11-20T23:40:00+00:00"  # D+3: settled, newer
NOW = datetime(2026, 11, 21, 0, 0)


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


def _body(
    rows: list[dict[str, Any]], captured: str, *, complete: bool | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "source": "extension",
        "source_version": "0.3.41",
        "captured_at": captured,
        "period": {"start": DAY.isoformat(), "end": DAY.isoformat(), "granularity": "day"},
        "order_type": "placed",
        "rows": rows,
    }
    if complete is not None:
        body["complete"] = complete
    return body


def _shop_totals(scale: int) -> list[dict[str, Any]]:
    return [
        {
            "date": DAY.isoformat(),
            "sales": 500_000 * scale,
            "orders": 5 * scale,
            "visitors": 40 * scale,
            "buyers": 4 * scale,
            "cancelled_orders": 1 * scale,
        }
    ]


def _campaigns(scale: int) -> list[dict[str, Any]]:
    return [
        {
            "date": DAY.isoformat(),
            "campaign_id": f"90{n}",
            "campaign_name": f"Chiến dịch {n}",
            "ad_type": "shop_manual",
            "state": "ongoing",
            "daily_budget": 100_000,  # a setting, not a figure: it never makes a row "good"
            "impression": 100 * scale,
            "click": 4 * scale,
            "cost": 12_000 * scale,
            "broad_gmv": 60_000 * scale,
            "broad_order": 1 * scale,
        }
        for n in range(2)
    ]


def _ranking(scale: int) -> list[dict[str, Any]]:
    return [
        {
            "date": DAY.isoformat(),
            "flash_sale_id": "880001",
            "item_id": "330001",
            "end_day": DAY.isoformat(),
            "sequence": 1,
            "campaign_stock": 20,  # settings, not figures
            "discount_price": 99_000,
            "orders": 4 * scale,
            "units": 5 * scale,
            "sales": 495_000 * scale,
            "product_impression": 400 * scale,
            "product_clicks": 30 * scale,
            "reminder_clicks": 3 * scale,
        }
    ]


def _vouchers(scale: int) -> list[dict[str, Any]]:
    return [
        {
            "date": DAY.isoformat(),
            "promotion_id": "550001",
            "voucher_name": "Voucher thử",
            "creator_type": "1",
            "voucher_type": "1",
            "buyers": 3 * scale,
            "sales": 300_000 * scale,
            "orders": 3 * scale,
            "units": 4 * scale,
            "cost": 30_000 * scale,
        }
    ]


GUARDED = {
    "shop_overview": _shop_totals,
    "ads_campaign_daily": _campaigns,
    "flash_sale_product_daily": _ranking,
    "voucher_daily": _vouchers,
}


async def _ingest(session, shop, dataset: str, body: dict[str, Any], now: datetime = NOW):
    return await gateway.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset=dataset,
        body=IngestBody.model_validate(body),
        token_id=None,
        now=now,
    )


async def _rows(session, shop, dataset: str) -> list[PlatformDailyMetric]:
    stmt = (
        select(PlatformDailyMetric)
        .where(PlatformDailyMetric.shop_id == shop.id, PlatformDailyMetric.dataset == dataset)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(stmt)).all())


def _orders(rows: list[PlatformDailyMetric]) -> set[Decimal | None]:
    return {r.orders for r in rows}


# -------------------------------------------------------------------------------------- G1


def test_g1_one_rule_guards_the_settling_datasets_and_the_flash_sale_ranking():
    assert read_days.CAPTURE_GUARDED == read_days.SETTLING_DATASETS | {"flash_sale_product_daily"}
    assert {"shop_overview", "ads_campaign_daily", "flash_sale_product_daily"} <= (
        read_days.CAPTURE_GUARDED
    )


def test_g1_the_rule_compares_only_the_figures_a_row_carries():
    good = {"orders": Decimal(3), "gmv": None}
    zero = {"orders": Decimal(0), "gmv": None}
    assert read_days.refuses_capture(good, settled=True, new=zero) is True
    # D416: completeness never blocks; a capture with a non-zero figure always lands
    assert read_days.refuses_capture(good, settled=True, new=good) is False
    # a stored row that is all zero (or holds no figure) is not good: the newer capture wins
    assert read_days.refuses_capture(zero, settled=True, new=zero) is False
    assert read_days.refuses_capture({}, settled=True, new={}) is False
    # a stored row read before its day settled never blocks the newer capture
    assert read_days.refuses_capture(good, settled=False, new=zero) is False
    # a real non-zero correction wins
    fixed = {"orders": Decimal(5), "gmv": None}
    assert read_days.refuses_capture(good, settled=True, new=fixed) is False


@pytest.mark.parametrize("dataset", sorted(GUARDED))
async def test_g1_an_all_zero_capture_never_replaces_a_settled_day(session, dataset, caplog):
    shop = await _shop(session)
    rows = GUARDED[dataset]
    await _ingest(session, shop, dataset, _body(rows(1), SETTLED))
    with caplog.at_level(logging.INFO, logger=gateway.logger.name):
        await _ingest(session, shop, dataset, _body(rows(0), LATER))
    await session.commit()
    stored = await _rows(session, shop, dataset)
    assert stored and Decimal(0) not in _orders(stored)
    assert {r.captured_at for r in stored} == {datetime(2026, 11, 19, 23, 40)}
    refused = [r for r in caplog.records if r.getMessage() == "ingest_capture_refused"]
    assert len(refused) == 1
    assert refused[0].dataset == dataset and refused[0].reason == "all_zero"
    assert refused[0].rows == len(rows(1))
    # the refused capture is kept (its raw copy), never silently dropped
    raws = (
        await session.scalars(
            select(IngestRawPayload).where(
                IngestRawPayload.shop_id == shop.id, IngestRawPayload.dataset == dataset
            )
        )
    ).all()
    assert len(raws) == 2


@pytest.mark.parametrize("dataset", sorted(GUARDED))
async def test_d416_a_partial_capture_is_stored_and_updates_a_settled_day(session, dataset, caplog):
    shop = await _shop(session)
    rows = GUARDED[dataset]
    await _ingest(session, shop, dataset, _body(rows(1), SETTLED))
    with caplog.at_level(logging.INFO, logger=gateway.logger.name):
        await _ingest(session, shop, dataset, _body(rows(2), LATER, complete=False))
    await session.commit()
    stored = await _rows(session, shop, dataset)
    assert {r.captured_at for r in stored} == {datetime(2026, 11, 20, 23, 40)}
    assert Decimal(0) not in _orders(stored) and len(_orders(stored)) == 1
    refused = [r for r in caplog.records if r.getMessage() == "ingest_capture_refused"]
    assert refused == []


@pytest.mark.parametrize("dataset", sorted(GUARDED))
async def test_d416_a_partial_all_zero_capture_is_refused_as_all_zero(session, dataset, caplog):
    shop = await _shop(session)
    rows = GUARDED[dataset]
    await _ingest(session, shop, dataset, _body(rows(1), SETTLED))
    with caplog.at_level(logging.INFO, logger=gateway.logger.name):
        await _ingest(session, shop, dataset, _body(rows(0), LATER, complete=False))
    await session.commit()
    stored = await _rows(session, shop, dataset)
    assert {r.captured_at for r in stored} == {datetime(2026, 11, 19, 23, 40)}
    refused = [r for r in caplog.records if r.getMessage() == "ingest_capture_refused"]
    assert [r.reason for r in refused] == ["all_zero"]


@pytest.mark.parametrize("dataset", sorted(GUARDED))
async def test_g1_a_real_correction_still_wins(session, dataset):
    shop = await _shop(session)
    rows = GUARDED[dataset]
    await _ingest(session, shop, dataset, _body(rows(1), SETTLED))
    await _ingest(session, shop, dataset, _body(rows(2), LATER))
    await session.commit()
    stored = await _rows(session, shop, dataset)
    assert {r.captured_at for r in stored} == {datetime(2026, 11, 20, 23, 40)}
    assert Decimal(0) not in _orders(stored) and len(_orders(stored)) == 1


@pytest.mark.parametrize("dataset", sorted(GUARDED))
async def test_g1_a_first_capture_is_accepted_even_all_zero(session, dataset):
    shop = await _shop(session)
    await _ingest(session, shop, dataset, _body(GUARDED[dataset](0), SETTLED))
    await session.commit()
    stored = await _rows(session, shop, dataset)
    assert stored and _orders(stored) == {Decimal(0)}


@pytest.mark.parametrize("dataset", sorted(GUARDED))
async def test_g1_a_day_stored_before_it_settled_takes_the_newer_capture(session, dataset):
    shop = await _shop(session)
    rows = GUARDED[dataset]
    await _ingest(session, shop, dataset, _body(rows(1), EARLY))
    await _ingest(session, shop, dataset, _body(rows(0), SETTLED))
    await session.commit()
    assert _orders(await _rows(session, shop, dataset)) == {Decimal(0)}


async def test_g1_a_settled_all_zero_day_takes_a_newer_all_zero_capture(session):
    shop = await _shop(session)
    await _ingest(session, shop, "shop_overview", _body(_shop_totals(0), SETTLED))
    later = _body(_shop_totals(0), LATER)
    later["rows"][0]["visitors"] = 0
    await _ingest(session, shop, "shop_overview", later)
    await session.commit()
    stored = await _rows(session, shop, "shop_overview")
    assert {r.captured_at for r in stored} == {datetime(2026, 11, 20, 23, 40)}


async def test_g1_only_the_zero_campaign_is_refused_the_others_update(session):
    shop = await _shop(session)
    await _ingest(session, shop, "ads_campaign_daily", _body(_campaigns(1), SETTLED))
    newer = _campaigns(2)
    for key in ("impression", "click", "cost", "broad_gmv", "broad_order"):
        newer[0][key] = 0
    await _ingest(session, shop, "ads_campaign_daily", _body(newer, LATER))
    await session.commit()
    by_stamp = {r.captured_at for r in await _rows(session, shop, "ads_campaign_daily")}
    assert by_stamp == {datetime(2026, 11, 19, 23, 40), datetime(2026, 11, 20, 23, 40)}


# -------------------------------------------------------------------------------------- G2


async def _holes(session, shop, now: datetime, version: str = "0.3.41") -> dict[str, list[str]]:
    answer = await read_days.read_days(
        session, shop.id, "shopee", now=now, connector_version=version
    )
    return {k: v.get("missing", []) for k, v in answer["datasets"].items()}


def test_g2_voucher_daily_joins_the_a4_rule_from_connector_0_3_41():
    assert "voucher_daily" in read_days.SETTLING_DATASETS
    assert "voucher_daily" in read_days.REREAD_ONLY_DATASETS
    assert min_version.VERSION_0_3_41 == (0, 3, 41)


async def test_g2_an_early_voucher_read_is_re_read_and_a_settled_read_closes_it(session):
    shop = await _shop(session)
    await _ingest(
        session, shop, "voucher_daily", _body(_vouchers(1), EARLY), datetime(2026, 11, 19, 5)
    )
    await session.commit()
    assert DAY.isoformat() in (await _holes(session, shop, NOW))["voucher_daily"]
    # a 0.3.40 Connector has no re-read path for it: no voucher list
    assert "voucher_daily" not in await _holes(session, shop, NOW, version="0.3.40")
    await _ingest(session, shop, "voucher_daily", _body(_vouchers(2), SETTLED))
    await session.commit()
    assert "voucher_daily" not in await _holes(session, shop, NOW)
    # the newest good capture wins
    (row,) = await _rows(session, shop, "voucher_daily")
    assert row.orders == Decimal(6) and row.captured_at == datetime(2026, 11, 19, 23, 40)


async def test_g2_an_identical_settled_voucher_re_read_closes_the_hole(session):
    shop = await _shop(session)
    body = _body(_vouchers(1), EARLY)
    await _ingest(session, shop, "voucher_daily", body, datetime(2026, 11, 19, 5))
    again = {**body, "captured_at": SETTLED}
    result = await _ingest(session, shop, "voucher_daily", again)
    await session.commit()
    assert result.duplicate
    assert "voucher_daily" not in await _holes(session, shop, NOW)


async def test_g2_a_day_never_read_for_vouchers_is_not_a_hole(session):
    shop = await _shop(session)
    assert "voucher_daily" not in await _holes(session, shop, NOW)


async def test_d416_a_partial_early_voucher_read_is_read_again(session):
    shop = await _shop(session)
    partial = _body(_vouchers(1), EARLY, complete=False)
    await _ingest(session, shop, "voucher_daily", partial, datetime(2026, 11, 19, 5))
    await session.commit()
    assert DAY.isoformat() in (await _holes(session, shop, NOW))["voucher_daily"]


# -------------------------------------------------------------------------------------- G3

PROGRAMME = ("promo_programme_gmv", "promo_programme_orders", "promo_programme_units")


@pytest.mark.parametrize("metric_id", PROGRAMME)
def test_g3_programme_totals_are_not_summable_across_programmes(metric_id):
    assert METRICS[metric_id].summable is False
    assert COMPONENTS[metric_id].summable is False
    with pytest.raises(ValueError, match="not summable") as excinfo:
        compute.per_day(metric_id, Decimal(10), 2)
    assert metric_id in str(excinfo.value)


def test_g3_the_programme_capture_carries_no_order_id_to_dedupe_by():
    fields = set(mapping.ShopeePromotionProgrammeDailyRow.model_fields)
    assert {f for f in fields if "order" in f and f != "orders"} == set()


# -------------------------------------------------------------------------------------- G4

NEW_DATASETS = (
    "promotion_programme_daily",
    "flash_sale_slot_daily",
    "flash_sale_product_daily",
    "voucher_daily",
)


@pytest.mark.parametrize("dataset", NEW_DATASETS)
async def test_g4_a_post_of_a_new_dataset_rebuilds_no_day(session, dataset, monkeypatch):
    calls: list[list[date]] = []

    async def counted(session, shop_id, days):
        calls.append(list(days))
        return 0

    monkeypatch.setattr(materialize, "rebuild_days", counted)
    await materialize.after_ingest(
        session, uuid.uuid4(), platform="shopee", dataset=dataset, start=DAY, end=DAY
    )
    assert calls == []


async def test_g4_a_post_of_an_input_dataset_still_rebuilds(session, monkeypatch):
    calls: list[list[date]] = []

    async def counted(session, shop_id, days):
        calls.append(list(days))
        return 0

    monkeypatch.setattr(materialize, "rebuild_days", counted)
    await materialize.after_ingest(
        session, uuid.uuid4(), platform="shopee", dataset="shop_overview", start=DAY, end=DAY
    )
    assert calls == [[DAY]]


async def test_g4_no_dataset_the_rebuild_reads_is_ignored(session):
    """The guard for later changes: every dataset name the rebuild path sends to the database
    (traced on a seeded shop) must still trigger rebuilds. A dataset that becomes a stored-figure
    input while it stays ignored fails here."""
    seeded = await seed_shopee_shop(session, materialized=False)
    known = {name for (_platform, name) in mapping.DATASETS}
    seen: set[str] = set()

    def trace(conn, cursor, statement, parameters, context, executemany):
        values = parameters.values() if isinstance(parameters, dict) else parameters or ()
        for value in values:
            if isinstance(value, str) and value in known:
                seen.add(value)
            elif isinstance(value, list | tuple):
                seen.update(v for v in value if isinstance(v, str) and v in known)

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", trace)
    try:
        assert await materialize.rebuild_days(session, seeded.shop_id, [CUR_END]) == 1
    finally:
        event.remove(engine, "before_cursor_execute", trace)
    assert {"shop_overview", "ads_campaign_daily"} <= seen  # the trace sees the inputs
    assert seen & materialize.IGNORED_DATASETS == set()
    assert set(NEW_DATASETS) <= materialize.IGNORED_DATASETS
    assert set(NEW_DATASETS) == materialize.NOT_STORED_INPUTS


# ------------------------------------------------------------------------------- D416 (GAP-2)

AFTER = "2026-11-20T23:50:00+00:00"  # 10 minutes after LATER: the same settling window
R21_SECOND = "2026-11-21T23:50:00+00:00"  # 24 h 10 min after LATER
R21_THIRD_PASS = datetime(2026, 11, 22, 2, 0)  # the next main pass (09:00 VN)
NEXT_WINDOW = "2026-11-21T23:55:00+00:00"  # a day after AFTER: the next settling window
POSTED = datetime(2026, 11, 22, 1, 0)  # the request time of the posts read after NOW


def _guard_value(stored: PlatformDailyMetric, scale: int) -> dict[str, Any]:
    """A ``platform_daily_metrics`` value on ``stored``'s key, as ``gateway._write`` builds one."""
    key = ("shop_id", "platform", "dataset", "day", "item_id", "stream", "segment", "order_type")
    value: dict[str, Any] = {column: getattr(stored, column) for column in key}
    value.update({column: None for column in mapping.KPI_COLUMNS}, extra={})
    value.update(orders=Decimal(5 * scale), gmv=Decimal(500_000 * scale))
    return value


async def test_d416_the_stored_row_is_looked_up_only_for_an_all_zero_capture(session):
    shop = await _shop(session)
    await _ingest(session, shop, "shop_overview", _body(_shop_totals(1), SETTLED))
    await session.commit()
    (stored,) = await _rows(session, shop, "shop_overview")
    statements: list[str] = []

    def trace(_conn, _cursor, statement, *_args):
        statements.append(statement)

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", trace)
    try:
        good = [_guard_value(stored, 2)]
        keep, refused = await read_days.refused_captures(session, good)
        assert (keep, refused) == (good, 0)
        assert statements == []  # a capture with a non-zero figure costs no query
        zero = [_guard_value(stored, 0)]
        keep, refused = await read_days.refused_captures(session, zero)
        assert (keep, refused) == ([], 1)
        assert len(statements) == 1  # only the all-zero capture reads the stored row
    finally:
        event.remove(engine, "before_cursor_execute", trace)


@pytest.mark.parametrize("dataset", ["shop_overview", "ads_campaign_daily", "voucher_daily"])
async def test_r21_a_settled_partial_day_stops_after_two_settled_partial_reads(session, dataset):
    shop = await _shop(session)
    rows = GUARDED[dataset]
    await _ingest(session, shop, dataset, _body(rows(1), SETTLED))
    await session.commit()
    assert DAY.isoformat() not in (await _holes(session, shop, NOW)).get(dataset, [])
    # the newest read was cut short (settled partial read 1): the day goes back on the list
    await _ingest(session, shop, dataset, _body(rows(2), LATER, complete=False))
    await session.commit()
    partial = _orders(await _rows(session, shop, dataset))
    assert DAY.isoformat() in (await _holes(session, shop, NOW))[dataset]
    # settled partial read 2, 24 h 10 min later (the old rule's coin flip): the day is done
    again = await _ingest(
        session, shop, dataset, _body(rows(2), R21_SECOND, complete=False), POSTED
    )
    await session.commit()
    assert again.duplicate is False  # a partial re-read is a read of its own
    assert DAY.isoformat() not in (await _holes(session, shop, R21_THIRD_PASS)).get(dataset, [])
    # a third pass a day later still does not re-read it: never again
    later = R21_THIRD_PASS + timedelta(days=1)
    assert DAY.isoformat() not in (await _holes(session, shop, later)).get(dataset, [])
    # a later complete read overwrites the stored figures (newest capture wins)
    await _ingest(session, shop, dataset, _body(rows(3), "2026-11-22T00:30:00+00:00"), POSTED)
    await session.commit()
    assert DAY.isoformat() not in (await _holes(session, shop, R21_THIRD_PASS)).get(dataset, [])
    stored = await _rows(session, shop, dataset)
    assert {r.captured_at for r in stored} == {datetime(2026, 11, 22, 0, 30)}
    assert _orders(stored) == {orders * 3 / 2 for orders in partial}


@pytest.mark.parametrize("dataset", ["shop_overview", "ads_campaign_daily"])
async def test_r21_a_partial_read_before_settle_does_not_count(session, dataset):
    shop = await _shop(session)
    rows = GUARDED[dataset]
    # partial read before the day settled, then one settled partial read: only 1 counts
    await _ingest(session, shop, dataset, _body(rows(1), EARLY, complete=False))
    await _ingest(session, shop, dataset, _body(rows(2), LATER, complete=False))
    await session.commit()
    assert DAY.isoformat() in (await _holes(session, shop, NOW))[dataset]
    # the second settled partial read ends it
    await _ingest(session, shop, dataset, _body(rows(2), R21_SECOND, complete=False), POSTED)
    await session.commit()
    assert DAY.isoformat() not in (await _holes(session, shop, R21_THIRD_PASS)).get(dataset, [])


def test_r21_the_stop_rule_counts_settled_partial_reads_only():
    at = datetime(2026, 11, 20, 23, 40)  # settled for DAY
    early = datetime(2026, 11, 19, 4, 55)  # not settled for DAY
    gap = timedelta(hours=24, minutes=10)
    assert read_days.REREAD_SETTLED_PARTIALS == 2
    # one settled partial read: read again
    assert read_days.reread_incomplete({DAY: [(at, False)]}) == ({DAY}, set())
    # two settled partial reads 24 h 10 min apart: done (deterministic, whatever the gap)
    assert read_days.reread_incomplete({DAY: [(at, False), (at + gap, False)]}) == (set(), {DAY})
    # two partial reads, one before settle: read again
    assert read_days.reread_incomplete({DAY: [(early, False), (at, False)]}) == ({DAY}, set())
    # a complete read in between resets the count
    reads = [(at, False), (at + gap, True), (at + 2 * gap, False)]
    assert read_days.reread_incomplete({DAY: reads}) == ({DAY}, set())
    # newest read complete: neither list
    assert read_days.reread_incomplete({DAY: [(at, False), (at + gap, True)]}) == (set(), set())


class _CountingRedis:
    """Just the calls ``data_version.bump`` makes; counts the INCRs."""

    def __init__(self) -> None:
        self.incr_calls = 0

    async def set(self, *_args: Any, **_kwargs: Any) -> bool:
        return True

    async def incr(self, *_args: Any) -> int:
        self.incr_calls += 1
        return self.incr_calls


async def _bumps(session, monkeypatch, shop, body: dict[str, Any], minute: int) -> int:
    """The INCRs of the shop's data version after one committed post (``now`` is the request
    time, distinct per post as in production). ETL-R2: the post emits ``shop.ingested`` and the
    shop's chain rebuilds (and bumps) in its gold step, run here on the events the real gateway
    emitted."""
    from juli_backend.services.ingest import events
    from juli_backend.services.kpi_cache import data_version
    from juli_backend.workers import shop_chain

    redis = _CountingRedis()
    monkeypatch.setattr(data_version, "get_shared_redis_client", lambda: redis)
    received: list[events.ShopIngested] = []
    previous = events.set_dispatcher(received.extend)
    try:
        await _ingest(session, shop, "shop_overview", body, datetime(2026, 11, 22, 0, minute))
        await session.commit()
    finally:
        events.set_dispatcher(previous)
    await shop_chain.apply_gold(session, shop.id, received)
    await session.commit()
    await data_version.flush_pending()
    return redis.incr_calls


async def test_d416_an_identical_re_read_leaves_the_data_version(session, monkeypatch):
    shop = await _shop(session)
    body = _body(_shop_totals(1), SETTLED)
    assert await _bumps(session, monkeypatch, shop, body, 1) == 1
    # the same figures read again (a duplicate post) change nothing: no bump
    assert await _bumps(session, monkeypatch, shop, {**body, "captured_at": LATER}, 2) == 0
    # the same figures in a post that is not a duplicate (a partial one) change nothing either
    partial = _body(_shop_totals(1), AFTER, complete=False)
    assert await _bumps(session, monkeypatch, shop, partial, 3) == 0
    (row,) = await _rows(session, shop, "shop_overview")
    assert row.updated_at == datetime(2026, 11, 22, 0, 1)  # the figures last changed then
    # a changed figure bumps once
    assert await _bumps(session, monkeypatch, shop, _body(_shop_totals(2), NEXT_WINDOW), 4) == 1
