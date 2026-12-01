"""batch-1201-c on real Postgres, as ``juli_app`` under the shop's RLS scope.

- R6: a multi-day post marks no day of a per-day dataset (ads per product);
- R13: payment days are judged by the settlements, not by the post dates;
- R12: the shop's seeds with no role get one by the fixed rules and the market search keywords
  are served (``services.ingest.market.shop_keywords``), with no manual step.

Synthetic tenants only; every write is rolled back with the session.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

import pytest

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.models.shop_keywords import ShopKeywordSeed
from juli_backend.services.ingest import market, read_days
from tests.integration.test_ingest_two_tenant import juli_app_session, shopee_tenants
from tests.support.postgres import requires_postgres
from tests.unit.test_connector_read_days import NOW_UTC, TODAY, _order_line, _post, _settled

pytestmark = [requires_postgres]

__all__ = ["shopee_tenants"]  # the module fixture, used below


async def test_r6_and_r13_on_postgres(shopee_tenants):
    shop_id = shopee_tenants[0].shop_id
    d = date
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            session.add_all(
                [
                    _post(shop_id, "ads_campaign_period", d(2026, 11, 12), d(2026, 11, 12)),
                    _post(shop_id, "ads_campaign_period", d(2026, 11, 13), d(2026, 11, 15)),
                    _post(shop_id, "ads_campaign_period", d(2026, 11, 10), d(2026, 11, 18)),
                    _post(shop_id, "order_income", d(2026, 11, 18), d(2026, 11, 18)),
                ]
            )
            dt = datetime
            ref_paid, ref_due = uuid.uuid4().hex * 2, uuid.uuid4().hex * 2
            session.add_all(
                [
                    _order_line(
                        shop_id, ref_due, dt(2026, 11, 10, 9), completed=dt(2026, 11, 12, 9)
                    ),
                    _order_line(
                        shop_id, ref_paid, dt(2026, 11, 11, 9), completed=dt(2026, 11, 12, 9)
                    ),
                    _settled(shop_id, ref_paid),
                ]
            )
            await session.flush()
            covered = await read_days.covered_days(session, shop_id, "shopee", TODAY, now=NOW_UTC)
            missing = read_days.missing_by_dataset(covered, TODAY)
            ads = set(missing["ads_campaign_period"]["missing"])
            assert "2026-11-12" not in ads
            assert {"2026-11-13", "2026-11-14", "2026-11-15"} <= ads
            assert missing["order_income"] == {"missing": ["2026-11-10"]}


async def test_r12_seeds_get_roles_and_keywords_are_served_on_postgres(shopee_tenants):
    shop_id = shopee_tenants[0].shop_id
    now = datetime(2026, 11, 19, 3, 0)

    def seed(keyword: str, pattern: str, items: list[str], **over) -> ShopKeywordSeed:
        return ShopKeywordSeed(
            id=uuid.uuid4(),
            shop_id=shop_id,
            platform="shopee",
            keyword=keyword,
            pattern=pattern,
            item_ids=items,
            enabled=over.get("enabled", True),
            role=over.get("role"),
            created_at=now,
            updated_at=now,
        )

    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            session.add_all(
                [
                    seed("găng tay cao su", "type_material", ["1001"]),
                    seed("mẫu găng tay", "brand_type", ["1001"]),
                    seed("găng tay bếp", "type_function", ["1001"], enabled=False),
                ]
            )
            await session.flush()
            served = await market.shop_keywords(session, shop_id)
            await session.flush()
            roles = {
                s.keyword: s.role
                for s in (
                    await session.execute(
                        ShopKeywordSeed.__table__.select().where(ShopKeywordSeed.shop_id == shop_id)
                    )
                ).all()
            }
    assert served == {"1001": ["găng tay cao su", "mẫu găng tay"]}
    assert roles == {
        "găng tay cao su": "chinh",
        "mẫu găng tay": "thuong_hieu",
        "găng tay bếp": None,
    }


@pytest.fixture(autouse=True)
def _market_switch(monkeypatch):
    monkeypatch.delenv(market.ENV_FLAG, raising=False)
    monkeypatch.delenv(market.ENV_SHOPS, raising=False)
