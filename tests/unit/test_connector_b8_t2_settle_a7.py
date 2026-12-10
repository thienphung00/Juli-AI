"""batch 8 (t2-connector): A4 closed-day re-read and A7 promotion programmes / Flash Sale slots.
Synthetic ids and values only (SQLite).

A4 (one rule, ``read_days.SETTLING_DATASETS``): a Connector read of a closed day's shop totals or
ads campaigns taken less than ``SETTLED_AFTER_CLOSE`` (24 h) after the day closed (GMT+7) leaves
the day a hole in the hole list, so the next run reads it again; the newest capture wins.

- S1: shop totals read ~12 h after close (the live 0-order shape) stay a hole; a D+2 read covers it
- S2: ads campaigns read the next day with every cost 0 stay a hole; a D+2 read covers it, and the
  newer capture replaces the zero spend
- S3: freshness / Ops progress still count the early read as held (only the hole list changes)
- P1: a 0.3.40 per-programme row is stored under its raw type id (``type_4`` has no label)
- P2: a 0.3.40 Flash Sale slot row is stored per slot with its impressions and clicks
- P3: a 0.3.39 Connector's post of either dataset is refused with the version code
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.models.ingest import IngestRawPayload, PlatformDailyMetric
from juli_backend.services.ingest import gateway, mapping, min_version, read_days
from juli_backend.services.ingest.gateway import IngestRejected
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.schemas import IngestBody
from tests.unit.test_shopee_file_datasets import _shop

TODAY = date(2026, 11, 20)
DAY = date(2026, 11, 18)  # the closed day; it closed at 2026-11-18 17:00 UTC (00:00 VN on 19/11)


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


def _raw(shop_id, dataset: str, captured: datetime, rows: int = 1) -> IngestRawPayload:
    return IngestRawPayload(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        dataset=dataset,
        source="extension",
        source_version="0.3.40",
        captured_at=captured,
        received_at=captured,
        period_start=DAY,
        period_end=DAY,
        granularity="day",
        order_type="placed",
        content_hash=uuid.uuid4().hex,
        row_count=rows,
        payload={},
    )


async def _holes(session, shop_id, now: datetime) -> dict[str, list[str]]:
    answer = await read_days.read_days(
        session, shop_id, "shopee", now=now, connector_version="0.3.40"
    )
    return {k: v.get("missing", []) for k, v in answer["datasets"].items()}


def test_the_settle_rule_is_one_day_after_close_for_both_datasets():
    # batch 9 (G2): the voucher list settles the same way
    assert read_days.SETTLING_DATASETS == {"shop_overview", "ads_campaign_daily", "voucher_daily"}
    assert read_days.SETTLED_AFTER_CLOSE == read_days.SETTLE_AFTER == timedelta(days=1)
    # 04:55 UTC on D+1 = 11:55 VN: ~12 h after close, not settled; D+2 00:00 VN is
    assert read_days.settled_through(datetime(2026, 11, 19, 4, 55)) == DAY - timedelta(days=1)
    assert read_days.settled_through(datetime(2026, 11, 19, 16, 59)) == DAY - timedelta(days=1)
    assert read_days.settled_through(datetime(2026, 11, 19, 17, 0)) == DAY


@pytest.mark.parametrize("dataset", ["shop_overview", "ads_campaign_daily"])
async def test_s1_s2_an_early_read_stays_a_hole_and_a_settled_read_covers_the_day(session, dataset):
    shop = await _shop(session)
    session.add(_raw(shop.id, dataset, datetime(2026, 11, 19, 4, 55)))  # D+1 11:55 VN
    await session.commit()
    now = datetime(2026, 11, 20, 0, 0)
    assert DAY.isoformat() in (await _holes(session, shop.id, now))[dataset]
    session.add(_raw(shop.id, dataset, datetime(2026, 11, 19, 23, 40)))  # D+2 06:40 VN
    await session.commit()
    assert DAY.isoformat() not in (await _holes(session, shop.id, now)).get(dataset, [])


async def test_s1_a_multi_day_shop_totals_post_counts_its_rows_only_once_settled(session):
    shop = await _shop(session)
    early = datetime(2026, 11, 19, 4, 55)
    post = _raw(shop.id, "shop_overview", early, rows=7)
    post.period_start = DAY - timedelta(days=6)
    session.add(post)
    for n in range(7):
        session.add(
            PlatformDailyMetric(
                id=uuid.uuid4(),
                shop_id=shop.id,
                platform="shopee",
                dataset="shop_overview",
                day=DAY - timedelta(days=n),
                stream="total",
                segment="all",
                order_type="placed",
                orders=Decimal(0) if n == 0 else Decimal(3),
                source="extension",
                source_rank=3,
                source_version="0.3.40",
                confidence="high",
                captured_at=early,
                updated_at=early,
            )
        )
    await session.commit()
    holes = (await _holes(session, shop.id, datetime(2026, 11, 20, 0, 0)))["shop_overview"]
    assert DAY.isoformat() in holes  # the 0-order day read ~12 h after close
    assert (DAY - timedelta(days=1)).isoformat() not in holes  # D-1 was settled at that read


async def test_s3_freshness_and_progress_still_hold_the_early_read(session):
    shop = await _shop(session)
    session.add(_raw(shop.id, "ads_campaign_daily", datetime(2026, 11, 19, 4, 55)))
    await session.commit()
    plain = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert DAY in plain["ads_campaign_daily"]
    settled = await read_days.covered_days(session, shop.id, "shopee", TODAY, settle=True)
    assert DAY not in settled.get("ads_campaign_daily", set())


def _campaign(cost: int, captured: str) -> dict[str, Any]:
    return {
        "source": "extension",
        "source_version": "0.3.40",
        "captured_at": captured,
        "period": {"start": DAY.isoformat(), "end": DAY.isoformat(), "granularity": "day"},
        "order_type": "placed",
        "rows": [
            {
                "date": DAY.isoformat(),
                "campaign_id": f"90{n}",
                "campaign_name": f"Chiến dịch {n}",
                "ad_type": "live_stream" if n else "shop_manual",
                "state": "ongoing",
                "impression": 100,
                "click": 4,
                "cost": cost,
                "broad_gmv": 0,
                "broad_order": 0,
            }
            for n in range(3)
        ],
    }


async def _ingest(session, shop, dataset: str, body: dict[str, Any], now: datetime):
    return await gateway.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset=dataset,
        body=IngestBody.model_validate(body),
        token_id=None,
        now=now,
    )


async def test_s2_the_settled_ads_read_replaces_the_all_zero_spend(session):
    shop = await _shop(session)
    await _ingest(
        session,
        shop,
        "ads_campaign_daily",
        _campaign(0, "2026-11-19T04:55:00+00:00"),
        datetime(2026, 11, 19, 5, 0),
    )
    await _ingest(
        session,
        shop,
        "ads_campaign_daily",
        _campaign(12_000, "2026-11-19T23:40:00+00:00"),
        datetime(2026, 11, 19, 23, 45),
    )
    await session.commit()
    rows = (
        await session.scalars(
            select(PlatformDailyMetric).where(
                PlatformDailyMetric.shop_id == shop.id,
                PlatformDailyMetric.dataset == "ads_campaign_daily",
            )
        )
    ).all()
    assert len(rows) == 3
    assert all(Decimal(str(r.extra["cost"])) == Decimal(12_000) for r in rows)
    assert {r.captured_at for r in rows} == {datetime(2026, 11, 19, 23, 40)}


async def test_g1_an_identical_settled_re_read_closes_the_hole_without_a_second_write(session):
    shop = await _shop(session)
    early = await _ingest(
        session,
        shop,
        "ads_campaign_daily",
        _campaign(0, "2026-11-19T04:55:00+00:00"),
        datetime(2026, 11, 19, 5, 0),
    )
    await session.commit()
    holes = await _holes(session, shop.id, datetime(2026, 11, 19, 6, 0))
    assert DAY.isoformat() in holes["ads_campaign_daily"]
    late = await _ingest(
        session,
        shop,
        "ads_campaign_daily",
        _campaign(0, "2026-11-19T23:40:00+00:00"),
        datetime(2026, 11, 19, 23, 45),
    )
    await session.commit()
    assert late.duplicate and late.raw_payload_id == early.raw_payload_id
    raws = (
        await session.scalars(
            select(IngestRawPayload).where(
                IngestRawPayload.shop_id == shop.id,
                IngestRawPayload.dataset == "ads_campaign_daily",
            )
        )
    ).all()
    assert len(raws) == 1 and raws[0].captured_at == datetime(2026, 11, 19, 23, 40)
    rows = await _metrics(session, shop, "ads_campaign_daily")
    assert len(rows) == 3
    assert {r.captured_at for r in rows} == {datetime(2026, 11, 19, 23, 40)}
    assert {r.updated_at for r in rows} == {datetime(2026, 11, 19, 5, 0)}  # values not rewritten
    holes = await _holes(session, shop.id, datetime(2026, 11, 20, 0, 0))
    assert DAY.isoformat() not in holes["ads_campaign_daily"]


async def test_g1_an_older_duplicate_never_moves_the_stamp_back(session):
    shop = await _shop(session)
    body = _campaign(0, "2026-11-19T23:40:00+00:00")
    await _ingest(session, shop, "ads_campaign_daily", body, datetime(2026, 11, 19, 23, 45))
    older = _campaign(0, "2026-11-19T04:55:00+00:00")
    await _ingest(session, shop, "ads_campaign_daily", older, datetime(2026, 11, 20, 0, 5))
    await session.commit()
    rows = await _metrics(session, shop, "ads_campaign_daily")
    assert {r.captured_at for r in rows} == {datetime(2026, 11, 19, 23, 40)}


def _programme_post(version: str = "0.3.40") -> dict[str, Any]:
    return {
        "source": "extension",
        "source_version": version,
        "captured_at": "2026-11-19T23:40:00+00:00",
        "period": {"start": DAY.isoformat(), "end": DAY.isoformat(), "granularity": "day"},
        "order_type": "placed",
        "rows": [
            {
                "date": DAY.isoformat(),
                "promotion_id": "7000001",
                "promotion_type": 2,
                "promotion_name": "Giảm giá thử",
                "start_time": 1763000000,
                "end_time": 1764000000,
                "sales": 400_000,
                "orders": 3,
                "units": 4,
                "buyers": 2,
                "sales_per_buyer": 200_000,
            },
            {
                "date": DAY.isoformat(),
                "promotion_id": "7000002",
                "promotion_type": 4,
                "sales": 50_000,
                "orders": 1,
                "units": 1,
                "buyers": 1,
            },
        ],
    }


def _slot_post(version: str = "0.3.40") -> dict[str, Any]:
    return {
        "source": "extension",
        "source_version": version,
        "captured_at": "2026-11-19T23:40:00+00:00",
        "period": {"start": DAY.isoformat(), "end": DAY.isoformat(), "granularity": "day"},
        "order_type": "placed",
        "rows": [
            {
                "date": DAY.isoformat(),
                "flash_sale_id": "880001",
                "end_day": DAY.isoformat(),
                "sales": 900_000,
                "orders": 5,
                "units": 6,
                "buyers": 5,
                "sales_per_buyer": 180_000,
                "product_impression": 1200,
                "product_clicks": 80,
                "reminder_clicks": 7,
                "conversion_rate": 0.0625,
            }
        ],
    }


async def _metrics(session, shop, dataset: str) -> list[PlatformDailyMetric]:
    return list(
        (
            await session.scalars(
                select(PlatformDailyMetric).where(
                    PlatformDailyMetric.shop_id == shop.id,
                    PlatformDailyMetric.dataset == dataset,
                )
            )
        ).all()
    )


async def test_p1_programme_rows_keep_the_raw_type_id(session):
    shop = await _shop(session)
    now = datetime(2026, 11, 19, 23, 45)
    await _ingest(session, shop, "promotion_programme_daily", _programme_post(), now)
    await session.commit()
    rows = {r.item_id: r for r in await _metrics(session, shop, "promotion_programme_daily")}
    assert set(rows) == {"7000001", "7000002"}
    assert rows["7000001"].segment == "type_2" and rows["7000001"].gmv == Decimal(400_000)
    assert rows["7000001"].stream == "promo" and rows["7000001"].orders == Decimal(3)
    assert rows["7000001"].extra["promotion_name"] == "Giảm giá thử"
    # type 4 (an add-on deal?) is unconfirmed: stored raw, never as "Mua Kèm Deal Sốc"
    assert rows["7000002"].segment == "type_4"
    assert "add_on" not in rows["7000002"].segment


async def test_p2_flash_sale_slots_are_stored_per_slot(session):
    shop = await _shop(session)
    await _ingest(
        session, shop, "flash_sale_slot_daily", _slot_post(), datetime(2026, 11, 19, 23, 45)
    )
    await session.commit()
    (row,) = await _metrics(session, shop, "flash_sale_slot_daily")
    assert (row.item_id, row.segment, row.day) == ("880001", "flash_sale", DAY)
    assert row.gmv == Decimal(900_000) and row.orders == Decimal(5) and row.units == Decimal(6)
    assert row.impressions == Decimal(1200) and row.clicks == Decimal(80)
    assert row.extra["reminder_clicks"] == 7 and row.extra["end_day"] == DAY.isoformat()


def _voucher_post(version: str = "0.3.40") -> dict[str, Any]:
    base = {
        "date": DAY.isoformat(),
        "voucher_name": "Voucher thử",
        "creator_type": "1",
        "voucher_type": "1",
        "buyers": 3,
        "sales": 300_000,
        "orders": 3,
        "units": 4,
        "cost": 30_000,
        "shopee_contribution": -1_000_000,
        "seller_contribution": -1_000_000,
        "rovi": 10,
    }
    smart = {
        **base,
        "voucher_name": "Thông minh",
        "creator_type": 2,
        "voucher_type": 13,
        "cost": 12_000,
        "shopee_contribution": 0,
    }
    return {
        "source": "extension",
        "source_version": version,
        "captured_at": "2026-11-19T23:40:00+00:00",
        "period": {"start": DAY.isoformat(), "end": DAY.isoformat(), "granularity": "day"},
        "order_type": "placed",
        "rows": [{**base, "promotion_id": "550001"}, {**smart, "promotion_id": "550002"}],
    }


def _flash_product_post(version: str = "0.3.40") -> dict[str, Any]:
    product = {
        "date": DAY.isoformat(),
        "flash_sale_id": "880001",
        "item_id": "330001",
        "end_day": DAY.isoformat(),
        "sequence": 1,
        "campaign_stock": 20,
        "discount_price": 99_000,
        "orders": 4,
        "units": 5,
        "sales": 495_000,
        "product_impression": 400,
        "product_clicks": 30,
        "reminder_clicks": 3,
    }
    model = {
        "date": DAY.isoformat(),
        "flash_sale_id": "880001",
        "item_id": "330001",
        "model_id": "990001",
        "end_day": DAY.isoformat(),
        "orders": 3,
        "units": 3,
        "sales": 297_000,
    }
    return {
        "source": "extension",
        "source_version": version,
        "captured_at": "2026-11-19T23:40:00+00:00",
        "period": {"start": DAY.isoformat(), "end": DAY.isoformat(), "granularity": "day"},
        "order_type": "placed",
        "rows": [product, model],
    }


async def test_p4_vouchers_store_not_available_as_null_and_keep_the_dvht_voucher_apart(session):
    shop = await _shop(session)
    await _ingest(session, shop, "voucher_daily", _voucher_post(), datetime(2026, 11, 19, 23, 45))
    await session.commit()
    rows = {r.item_id: r for r in await _metrics(session, shop, "voucher_daily")}
    own, smart = rows["550001"], rows["550002"]
    assert own.segment == "voucher" and smart.segment == "voucher_dvht"
    assert own.gmv == Decimal(300_000) and own.orders == Decimal(3) and own.units == Decimal(4)
    # -1000000 ("not available") is stored as NULL: no number survives
    assert own.extra.get("shopee_contribution") is None
    assert own.extra.get("seller_contribution") is None
    assert own.extra["cost"] == 30_000 and own.extra["rovi"] == 10
    assert smart.extra["creator_type"] == "2" and smart.extra["voucher_type"] == "13"
    assert smart.extra["cost"] == 12_000 and smart.extra["shopee_contribution"] == 0
    # the smart voucher's cost lives on its own row: no ads row is written by this post
    ads = await _metrics(session, shop, "ads_campaign_daily")
    assert ads == []


async def test_p5_flash_sale_products_store_one_row_per_product_and_model(session):
    shop = await _shop(session)
    await _ingest(
        session,
        shop,
        "flash_sale_product_daily",
        _flash_product_post(),
        datetime(2026, 11, 19, 23, 45),
    )
    await session.commit()
    rows = await _metrics(session, shop, "flash_sale_product_daily")
    by_model = {r.extra.get("model_id"): r for r in rows}
    assert set(by_model) == {None, "990001"}
    product, model = by_model[None], by_model["990001"]
    assert product.item_id == model.item_id == "330001"
    assert product.segment != model.segment and product.day == DAY
    assert product.gmv == Decimal(495_000) and product.impressions == Decimal(400)
    assert product.clicks == Decimal(30) and product.extra["reminder_clicks"] == 3
    assert model.gmv == Decimal(297_000) and model.extra["flash_sale_id"] == "880001"
    # G2: the level is explicit in the key (segment prefix) and in the fields
    assert product.extra["level"] == "product" and model.extra["level"] == "model"
    assert product.segment.startswith("fp") and model.segment.startswith("fm")
    assert mapping.flash_level(product.segment) == mapping.FLASH_LEVEL_PRODUCT
    assert mapping.flash_level(model.segment) == mapping.FLASH_LEVEL_MODEL
    products = [r for r in rows if mapping.flash_level(r.segment) == mapping.FLASH_LEVEL_PRODUCT]
    assert sum(r.gmv for r in products) == Decimal(495_000)  # one level: no double count


@pytest.mark.parametrize(
    ("dataset", "body"),
    [
        ("promotion_programme_daily", _programme_post),
        ("flash_sale_slot_daily", _slot_post),
        ("flash_sale_product_daily", _flash_product_post),
        ("voucher_daily", _voucher_post),
    ],
)
async def test_p3_a_0_3_39_connector_is_refused_for_the_new_datasets(session, dataset, body):
    shop = await _shop(session)
    assert min_version.VERSION_0_3_40 == (0, 3, 40)
    with pytest.raises(IngestRejected) as excinfo:
        await _ingest(session, shop, dataset, body("0.3.39"), datetime(2026, 11, 19, 23, 45))
    assert excinfo.value.code == gateway.ADS_TYPES_VERSION_CODE
    assert dataset in gateway.CONNECTOR_0_3_40_DATASETS
