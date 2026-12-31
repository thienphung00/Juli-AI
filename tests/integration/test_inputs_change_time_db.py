"""GAP-inputs-change-time on Postgres: the Connector version move on shop totals and the
platform_items writers keep ``updated_at`` as the row's change time.

The unit tests (tests/unit/test_inputs_change_time.py) run on SQLite; the change guard
(``rank_guard.with_change_time``) is an ``IS DISTINCT FROM`` over the final SET, and the version
move is an UPDATE on a duplicate post, so both are proved here on the real database too.
Each test ages its rows to OLD with the owner engine first: "kept" means still OLD.
"""

from __future__ import annotations

import random
import uuid
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import insert, select, update

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.models.ingest import SOURCE_API, SOURCE_RANK, PlatformDailyMetric
from juli_backend.models.platform_data import PlatformItem
from juli_backend.services import ingest as svc
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.integration.test_ingest_two_tenant import juli_app_session
from tests.support.postgres import requires_postgres

pytestmark = [requires_postgres]

FIRST = datetime(2026, 11, 4, 3, 0)  # naive UTC write times of the posts
SECOND = datetime(2026, 11, 5, 3, 0)
OLD = datetime(2026, 1, 1, 0, 0)  # no post stamps this


@pytest.fixture(autouse=True)
def generous_gate(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


async def _post(shop_id, dataset: str, body: dict[str, Any], now: datetime):
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            result = await svc.ingest(
                session,
                shop_id=shop_id,
                platform="shopee",
                dataset=dataset,
                body=svc.IngestBody.model_validate(body),
                token_id=None,
                now=now,
            )
        await session.commit()
    return result


def _day() -> date:
    """A day no other test in the run posts (shop totals are keyed by shop and day)."""
    return date(2025, 1, 1) + timedelta(days=random.randrange(300))


def _totals(day: date, version: str, captured: str) -> dict[str, Any]:
    """A one-day shop totals post of a settled zero day: identical rows on every read."""
    return {
        "source": "extension",
        "source_version": version,
        "captured_at": captured,
        "period": {"start": day.isoformat(), "end": day.isoformat(), "granularity": "day"},
        "order_type": "confirmed",
        "rows": [{"date": day.isoformat(), "sales": 0, "orders": 0, "visitors": 0}],
    }


def _age_day(owner_engine, shop_id, day: date) -> None:
    t = PlatformDailyMetric.__table__
    with owner_engine.begin() as conn:
        conn.execute(update(t).where(t.c.shop_id == shop_id, t.c.day == day).values(updated_at=OLD))


async def _day_rows(shop_id, day: date) -> list[tuple[str, datetime]]:
    t = PlatformDailyMetric.__table__
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            got = await session.execute(
                select(t.c.source_version, t.c.updated_at).where(
                    t.c.shop_id == shop_id, t.c.day == day
                )
            )
            rows = [(v, u) for v, u in got.all()]
    assert rows
    return rows


async def test_a_newer_connector_duplicate_moves_the_version_and_the_change_time(
    shopee_tenants, owner_engine
):
    a, _b = shopee_tenants
    day = _day()
    await _post(a.shop_id, "shop_overview", _totals(day, "0.3.53", "2026-11-04T02:00:00Z"), FIRST)
    _age_day(owner_engine, a.shop_id, day)
    newer = _totals(day, "0.3.54", "2026-11-05T02:00:00Z")
    assert (await _post(a.shop_id, "shop_overview", newer, SECOND)).duplicate
    assert set(await _day_rows(a.shop_id, day)) == {("0.3.54", SECOND)}


async def test_an_older_connector_duplicate_keeps_the_change_time(shopee_tenants, owner_engine):
    a, _b = shopee_tenants
    day = _day()
    await _post(a.shop_id, "shop_overview", _totals(day, "0.3.54", "2026-11-04T02:00:00Z"), FIRST)
    _age_day(owner_engine, a.shop_id, day)
    older = _totals(day, "0.3.53", "2026-11-05T02:00:00Z")
    await _post(a.shop_id, "shop_overview", older, SECOND)
    assert set(await _day_rows(a.shop_id, day)) == {("0.3.54", OLD)}


def _item_id() -> str:
    return str(random.randrange(10**9, 10**10))


def _catalog(captured: str, items: list[tuple[str, str]]) -> dict[str, Any]:
    day = captured[:10]
    return {
        "source": "extension",
        "source_version": "0.3.54",
        "captured_at": captured,
        "period": {"start": day, "end": day, "granularity": "period"},
        "rows": [{"item_id": i, "item_name": n, "seller_sku": f"SKU-{i}"} for i, n in items],
    }


def _age_item(owner_engine, shop_id, item_id: str) -> None:
    t = PlatformItem.__table__
    with owner_engine.begin() as conn:
        conn.execute(
            update(t).where(t.c.shop_id == shop_id, t.c.item_id == item_id).values(updated_at=OLD)
        )


async def _item(shop_id, item_id: str) -> tuple[str, str, datetime]:
    t = PlatformItem.__table__
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            got = await session.execute(
                select(t.c.name, t.c.source, t.c.updated_at).where(
                    t.c.shop_id == shop_id, t.c.item_id == item_id
                )
            )
            return got.one()._tuple()


def _api_row(owner_engine, shop_id, item_id: str) -> None:
    """A stored API-ranked item row named "A", aged to OLD."""
    with owner_engine.begin() as conn:
        conn.execute(
            insert(PlatformItem.__table__).values(
                id=uuid.uuid4(),
                shop_id=shop_id,
                platform="shopee",
                item_id=item_id,
                variation_id="",
                name="A",
                seller_sku=f"SKU-{item_id}",
                first_seen_on=date(2026, 11, 4),
                last_seen_on=date(2026, 11, 4),
                source=SOURCE_API,
                source_rank=SOURCE_RANK[SOURCE_API],
                source_version="api",
                captured_at=datetime(2026, 11, 4, 2, 0),
                updated_at=OLD,
            )
        )


async def test_a_newer_catalog_post_that_changes_nothing_keeps_the_change_time(
    shopee_tenants, owner_engine
):
    a, _b = shopee_tenants
    item, other = _item_id(), _item_id()
    await _post(a.shop_id, "item_catalog", _catalog("2026-11-04T02:00:00Z", [(item, "A")]), FIRST)
    _age_item(owner_engine, a.shop_id, item)
    # same name, newer capture; a second item keeps the post from being a duplicate
    same = _catalog("2026-11-04T05:00:00Z", [(item, "A"), (other, "B")])
    assert not (await _post(a.shop_id, "item_catalog", same, SECOND)).duplicate
    assert (await _item(a.shop_id, item))[2] == OLD
    assert (await _item(a.shop_id, other))[2] == SECOND  # inserted now


async def test_a_newer_catalog_post_that_renames_moves_the_change_time(
    shopee_tenants, owner_engine
):
    a, _b = shopee_tenants
    item = _item_id()
    await _post(a.shop_id, "item_catalog", _catalog("2026-11-04T02:00:00Z", [(item, "A")]), FIRST)
    _age_item(owner_engine, a.shop_id, item)
    renamed = _catalog("2026-11-04T05:00:00Z", [(item, "A2")])
    await _post(a.shop_id, "item_catalog", renamed, SECOND)
    assert await _item(a.shop_id, item) == ("A2", "extension", SECOND)


async def test_a_product_list_rename_of_a_higher_ranked_row_moves_the_change_time(
    shopee_tenants, owner_engine
):
    a, _b = shopee_tenants
    item = _item_id()
    _api_row(owner_engine, a.shop_id, item)
    # the Connector ranks below the API: only the names_win statement may write the new name
    renamed = _catalog("2026-11-04T05:00:00Z", [(item, "A2")])
    await _post(a.shop_id, "item_catalog", renamed, SECOND)
    assert await _item(a.shop_id, item) == ("A2", SOURCE_API, SECOND)


async def test_a_product_list_post_with_the_same_name_keeps_a_higher_ranked_row(
    shopee_tenants, owner_engine
):
    a, _b = shopee_tenants
    item, other = _item_id(), _item_id()
    _api_row(owner_engine, a.shop_id, item)
    same = _catalog("2026-11-04T05:00:00Z", [(item, "A"), (other, "B")])
    await _post(a.shop_id, "item_catalog", same, SECOND)
    assert await _item(a.shop_id, item) == ("A", SOURCE_API, OLD)


async def test_a_newer_catalog_post_without_a_name_keeps_the_stored_name_and_change_time(
    shopee_tenants, owner_engine
):
    """The guard keeps a stored name the post leaves out (coalesce): that is no change."""
    a, _b = shopee_tenants
    item, other = _item_id(), _item_id()
    await _post(a.shop_id, "item_catalog", _catalog("2026-11-04T02:00:00Z", [(item, "A")]), FIRST)
    _age_item(owner_engine, a.shop_id, item)
    blank = _catalog("2026-11-04T05:00:00Z", [(item, "A"), (other, "B")])
    blank["rows"][0]["item_name"] = None
    assert not (await _post(a.shop_id, "item_catalog", blank, SECOND)).duplicate
    assert await _item(a.shop_id, item) == ("A", "extension", OLD)


async def test_a_next_day_read_that_only_widens_the_seen_range_keeps_the_change_time(
    shopee_tenants, owner_engine
):
    a, _b = shopee_tenants
    item = _item_id()
    await _post(a.shop_id, "item_catalog", _catalog("2026-11-04T02:00:00Z", [(item, "A")]), FIRST)
    _age_item(owner_engine, a.shop_id, item)
    await _post(a.shop_id, "item_catalog", _catalog("2026-11-05T02:00:00Z", [(item, "A")]), SECOND)
    t = PlatformItem.__table__
    async with juli_app_session() as session:
        async with with_shop_scope(session, a.shop_id):
            seen, changed = (
                await session.execute(
                    select(t.c.last_seen_on, t.c.updated_at).where(
                        t.c.shop_id == a.shop_id, t.c.item_id == item
                    )
                )
            ).one()
    assert seen == date(2026, 11, 5) and changed == OLD
