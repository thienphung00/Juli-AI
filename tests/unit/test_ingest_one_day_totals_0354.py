"""Connector 0.3.54 (batch-1226, CONN-0354 (8), D684): a shop totals (``shop_overview``) day whose
stored Connector row came from a ONE-DAY post of a Connector older than 0.3.54 holds the last
hour's figures (the one-day answer's points are hourly; 0.3.11-0.3.53 took the last point). Such
a day is handed out again on the hole list, only to a Connector >= 0.3.54 (which posts the
headline value), once: a day any 0.3.54+ post wrote is never selected again. A multi-day post's
days (daily points) are right and not selected; days past the shop_overview window (30 days,
what Shopee's key-metrics serves) are not asked. Synthetic shop, no client data."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.models.ingest import IngestRawPayload, PlatformDailyMetric
from juli_backend.services.ingest import gateway, read_days
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.schemas import IngestBody
from tests.unit.test_shopee_file_datasets import _shop

TODAY = date(2026, 12, 29)
NOW = datetime(2026, 12, 29, 3, 0)  # 10:00 VN
ONE_DAY_OLD = date(2026, 12, 25)  # written by a 0.3.53 one-day read: last hour's figures
RANGE_DAY = date(2026, 12, 22)  # written by a 0.3.53 7-day read (daily points): right
NEW_DAY = date(2026, 12, 24)  # written by a 0.3.54 one-day read (headline): right
PAST_WINDOW = date(2026, 11, 20)  # 39 days back: Shopee's key-metrics day is not asked


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


def _settled(day: date) -> datetime:
    """A capture three days after ``day`` (the day has settled)."""
    return datetime.combine(day, datetime.min.time()) + timedelta(days=3, hours=3)


def _post(session, shop_id, start: date, end: date, version: str, rows_for: list[date]) -> None:
    captured = _settled(end)
    raw = IngestRawPayload(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        dataset="shop_overview",
        source="extension",
        source_version=version,
        captured_at=captured,
        received_at=captured,
        period_start=start,
        period_end=end,
        granularity="day",
        order_type="confirmed",
        content_hash=uuid.uuid4().hex,
        row_count=len(rows_for),
        payload={},
    )
    session.add(raw)
    for day in rows_for:
        session.add(
            PlatformDailyMetric(
                id=uuid.uuid4(),
                shop_id=shop_id,
                platform="shopee",
                dataset="shop_overview",
                day=day,
                stream="total",
                segment="all",
                order_type="confirmed",
                orders=Decimal(1),
                gmv=Decimal(1000),
                source="extension",
                source_rank=3,
                source_version=version,
                confidence="high",
                raw_payload_id=raw.id,
                captured_at=captured,
                updated_at=captured,
            )
        )


async def _missing(session, shop_id, version: str) -> set[date]:
    answer = await read_days.read_days(
        session, shop_id, "shopee", now=NOW, connector_version=version
    )
    datasets = answer["datasets"]
    assert isinstance(datasets, dict)
    entry = datasets.get("shop_overview") or {}
    return {date.fromisoformat(d) for d in entry.get("missing", [])}


async def _seed(session):
    shop = await _shop(session)
    _post(session, shop.id, ONE_DAY_OLD, ONE_DAY_OLD, "0.3.53", [ONE_DAY_OLD])
    _post(session, shop.id, date(2026, 12, 20), date(2026, 12, 26), "0.3.53", [RANGE_DAY])
    _post(session, shop.id, NEW_DAY, NEW_DAY, "0.3.54", [NEW_DAY])
    _post(session, shop.id, PAST_WINDOW, PAST_WINDOW, "0.3.53", [PAST_WINDOW])
    await session.commit()
    return shop


async def test_a_one_day_row_of_an_older_connector_is_handed_out_to_0354(session):
    shop = await _seed(session)
    missing = await _missing(session, shop.id, "0.3.54")
    assert ONE_DAY_OLD in missing


async def test_a_multi_day_payload_row_is_not_selected(session):
    shop = await _seed(session)
    assert RANGE_DAY not in await _missing(session, shop.id, "0.3.54")


async def test_a_day_written_by_0354_is_not_re_read(session):
    shop = await _seed(session)
    assert NEW_DAY not in await _missing(session, shop.id, "0.3.54")


async def test_a_day_past_the_shopee_window_is_not_asked(session):
    shop = await _seed(session)
    assert PAST_WINDOW not in await _missing(session, shop.id, "0.3.54")
    assert read_days.one_day_totals_days  # the selection exists (red before 0.3.54)


async def test_an_older_connector_is_not_handed_the_re_read(session):
    # 0.3.53 would read the day one-day again (last hour): only >= 0.3.54 gets it
    shop = await _seed(session)
    assert ONE_DAY_OLD not in await _missing(session, shop.id, "0.3.53")


async def test_the_re_read_happens_once(session):
    shop = await _seed(session)
    assert ONE_DAY_OLD in await _missing(session, shop.id, "0.3.54")
    # 0.3.54 reads it (one-day, headline value): the row is rewritten by that post
    _post(session, shop.id, ONE_DAY_OLD, ONE_DAY_OLD, "0.3.54", [])
    row = (
        await session.execute(
            PlatformDailyMetric.__table__.select().where(
                PlatformDailyMetric.shop_id == shop.id, PlatformDailyMetric.day == ONE_DAY_OLD
            )
        )
    ).first()
    raw_new = (
        await session.execute(
            IngestRawPayload.__table__.select().where(
                IngestRawPayload.shop_id == shop.id,
                IngestRawPayload.source_version == "0.3.54",
                IngestRawPayload.period_start == ONE_DAY_OLD,
            )
        )
    ).first()
    assert row is not None and raw_new is not None
    await session.execute(
        PlatformDailyMetric.__table__.update()
        .where(PlatformDailyMetric.id == row.id)
        .values(source_version="0.3.54", raw_payload_id=raw_new.id)
    )
    await session.commit()
    assert ONE_DAY_OLD not in await _missing(session, shop.id, "0.3.54")


# -- round 5 (verify-r2 M1): an identical 0.3.54 re-read is a duplicate post; it still fixes the day

ZERO_DAY = date(2026, 12, 20)


def _gateway_body(version: str, captured: str) -> dict[str, Any]:
    """A one-day shop totals post of a zero day (the last hour equals the day: identical rows)."""
    return {
        "source": "extension",
        "source_version": version,
        "captured_at": captured,
        "period": {
            "start": ZERO_DAY.isoformat(),
            "end": ZERO_DAY.isoformat(),
            "granularity": "day",
        },
        "order_type": "confirmed",
        "rows": [{"date": ZERO_DAY.isoformat(), "sales": 0, "orders": 0, "visitors": 0}],
    }


async def _gateway_post(session, shop, version: str, captured: str, now: datetime):
    return await gateway.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="shop_overview",
        body=IngestBody.model_validate(_gateway_body(version, captured)),
        token_id=None,
        now=now,
    )


async def test_an_identical_0354_re_read_is_a_duplicate_and_still_ends_the_re_read(session):
    shop = await _shop(session)
    await _gateway_post(
        session, shop, "0.3.53", "2026-12-23T03:00:00+00:00", datetime(2026, 12, 23, 3, 1)
    )
    await session.commit()
    assert ZERO_DAY in await _missing(session, shop.id, "0.3.54")
    again = await _gateway_post(
        session, shop, "0.3.54", "2026-12-29T02:00:00+00:00", datetime(2026, 12, 29, 2, 1)
    )
    await session.commit()
    assert again.duplicate  # the real gateway duplicate path: nothing is written twice
    assert ZERO_DAY not in await _missing(session, shop.id, "0.3.54")
    rows = (
        await session.scalars(
            select(PlatformDailyMetric).where(
                PlatformDailyMetric.shop_id == shop.id, PlatformDailyMetric.day == ZERO_DAY
            )
        )
    ).all()
    assert {r.source_version for r in rows} == {"0.3.54"}


async def test_an_older_duplicate_never_moves_the_version_back(session):
    shop = await _shop(session)
    await _gateway_post(
        session, shop, "0.3.54", "2026-12-23T03:00:00+00:00", datetime(2026, 12, 23, 3, 1)
    )
    await _gateway_post(
        session, shop, "0.3.53", "2026-12-29T02:00:00+00:00", datetime(2026, 12, 29, 2, 1)
    )
    await session.commit()
    rows = (
        await session.scalars(
            select(PlatformDailyMetric).where(
                PlatformDailyMetric.shop_id == shop.id, PlatformDailyMetric.day == ZERO_DAY
            )
        )
    ).all()
    assert rows and {r.source_version for r in rows} == {"0.3.54"}
    assert ZERO_DAY not in await _missing(session, shop.id, "0.3.54")
