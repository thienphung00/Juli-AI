"""GAP-inputs-change-time (D831 step 2, S1 under D684): two more inputs of a stored day keep
``updated_at`` as their change time, so a later "changed since built" check can trust it.

1. A duplicate settling post from a NEWER Connector moves the rows' ``source_version`` forward
   (``gateway._advance_settled_read``; read_days then counts the day as re-read): a stored change,
   stamped with the post's write time. An older duplicate moves nothing and keeps it.
2. ``platform_items``: the product list's names replace a higher-ranked row's names
   (``names_win``): a rename moves ``updated_at``. A newer post that changes no stored value
   keeps it (before: every winning post moved it).
Synthetic shop and values only."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.models.ingest import SOURCE_API, SOURCE_RANK, PlatformDailyMetric
from juli_backend.models.platform_data import PlatformItem
from juli_backend.services.ingest import gateway
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.schemas import IngestBody
from tests.unit.test_shopee_file_datasets import _shop

DAY = date(2026, 12, 20)
FIRST = datetime(2026, 12, 23, 3, 1)  # naive UTC write times of the posts
LATER = datetime(2026, 12, 29, 2, 1)


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


async def _post(session, shop, dataset: str, body: dict[str, Any], now: datetime):
    return await gateway.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset=dataset,
        body=IngestBody.model_validate(body),
        token_id=None,
        now=now,
    )


def _totals(version: str, captured: str) -> dict[str, Any]:
    """A one-day shop totals post of a settled zero day: identical rows on every read."""
    return {
        "source": "extension",
        "source_version": version,
        "captured_at": captured,
        "period": {"start": DAY.isoformat(), "end": DAY.isoformat(), "granularity": "day"},
        "order_type": "confirmed",
        "rows": [{"date": DAY.isoformat(), "sales": 0, "orders": 0, "visitors": 0}],
    }


async def _day_rows(session, shop) -> list[PlatformDailyMetric]:
    rows = (
        await session.scalars(
            select(PlatformDailyMetric).where(
                PlatformDailyMetric.shop_id == shop.id, PlatformDailyMetric.day == DAY
            )
        )
    ).all()
    assert rows
    return list(rows)


async def test_a_newer_connector_duplicate_moves_the_version_and_the_change_time(session):
    shop = await _shop(session)
    await _post(session, shop, "shop_overview", _totals("0.3.53", "2026-12-23T03:00:00Z"), FIRST)
    await session.commit()
    again = await _post(
        session, shop, "shop_overview", _totals("0.3.54", "2026-12-29T02:00:00Z"), LATER
    )
    await session.commit()
    assert again.duplicate
    rows = await _day_rows(session, shop)
    assert {r.source_version for r in rows} == {"0.3.54"}
    assert {r.updated_at for r in rows} == {LATER}  # before: FIRST (the version moved silently)


async def test_an_older_connector_duplicate_keeps_the_change_time(session):
    shop = await _shop(session)
    await _post(session, shop, "shop_overview", _totals("0.3.54", "2026-12-23T03:00:00Z"), FIRST)
    await session.commit()
    await _post(session, shop, "shop_overview", _totals("0.3.53", "2026-12-29T02:00:00Z"), LATER)
    await session.commit()
    rows = await _day_rows(session, shop)
    assert {r.source_version for r in rows} == {"0.3.54"}
    assert {r.updated_at for r in rows} == {FIRST}


def _catalog(captured: str, items: list[tuple[str, str]]) -> dict[str, Any]:
    day = captured[:10]
    return {
        "source": "extension",
        "source_version": "0.3.54",
        "captured_at": captured,
        "period": {"start": day, "end": day, "granularity": "period"},
        "rows": [{"item_id": i, "item_name": n, "seller_sku": f"SKU-{i}"} for i, n in items],
    }


async def _item(session, shop, item_id: str) -> PlatformItem:
    row = (
        await session.scalars(
            select(PlatformItem).where(
                PlatformItem.shop_id == shop.id, PlatformItem.item_id == item_id
            )
        )
    ).one()
    await session.refresh(row)
    return row


async def test_a_newer_catalog_post_that_changes_nothing_keeps_the_change_time(session):
    shop = await _shop(session)
    first = _catalog("2026-12-23T03:00:00Z", [("1001", "Áo A")])
    await _post(session, shop, "item_catalog", first, FIRST)
    await session.commit()
    # same day, same name; a second item keeps the post from being a duplicate
    same = _catalog("2026-12-23T05:00:00Z", [("1001", "Áo A"), ("1002", "Áo B")])
    await _post(session, shop, "item_catalog", same, LATER)
    await session.commit()
    assert (await _item(session, shop, "1001")).updated_at == FIRST  # before: LATER
    assert (await _item(session, shop, "1002")).updated_at == LATER  # a new row is written now


async def test_a_product_list_rename_of_a_higher_ranked_row_moves_the_change_time(session):
    shop = await _shop(session)
    session.add(
        PlatformItem(
            id=uuid.uuid4(),
            shop_id=shop.id,
            platform="shopee",
            item_id="1001",
            variation_id="",
            name="Áo A",
            seller_sku="SKU-1001",
            first_seen_on=date(2026, 12, 23),
            last_seen_on=date(2026, 12, 23),
            source=SOURCE_API,
            source_rank=SOURCE_RANK[SOURCE_API],
            source_version="api",
            captured_at=datetime(2026, 12, 23, 3, 0),
            updated_at=FIRST,
        )
    )
    await session.commit()
    # the Connector ranks below the API: only the names_win statement may write the new name
    renamed = _catalog("2026-12-23T05:00:00Z", [("1001", "Áo A mới")])
    await _post(session, shop, "item_catalog", renamed, LATER)
    await session.commit()
    row = await _item(session, shop, "1001")
    assert row.name == "Áo A mới" and row.source == SOURCE_API
    assert row.updated_at == LATER  # before: FIRST (the name changed silently)


async def test_a_newer_catalog_post_without_a_name_keeps_the_stored_name_and_change_time(session):
    """The guard keeps a stored name the post leaves out (coalesce): that is no change."""
    shop = await _shop(session)
    await _post(
        session, shop, "item_catalog", _catalog("2026-12-23T03:00:00Z", [("1001", "Áo A")]), FIRST
    )
    await session.commit()
    blank = _catalog("2026-12-23T05:00:00Z", [("1001", "Áo A"), ("1002", "Áo B")])
    blank["rows"][0]["item_name"] = None
    await _post(session, shop, "item_catalog", blank, LATER)
    await session.commit()
    row = await _item(session, shop, "1001")
    assert row.name == "Áo A" and row.updated_at == FIRST


async def test_a_next_day_read_that_only_widens_the_seen_range_keeps_the_change_time(session):
    shop = await _shop(session)
    await _post(
        session, shop, "item_catalog", _catalog("2026-12-23T03:00:00Z", [("1001", "Áo A")]), FIRST
    )
    await session.commit()
    await _post(
        session, shop, "item_catalog", _catalog("2026-12-24T03:00:00Z", [("1001", "Áo A")]), LATER
    )
    await session.commit()
    row = await _item(session, shop, "1001")
    assert row.last_seen_on == date(2026, 12, 24)  # the seen range still widens
    assert row.updated_at == FIRST
