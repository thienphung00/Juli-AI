"""batch 9 round 2, R2-4 (D417) on real Postgres, as ``juli_app`` under the shop's RLS scope: one
reader computer per shop per GMT+7 day (``services.ingest.read_lease``, migration 151).

- two tokens of one shop on one day: one lease; the next VN day may change hands;
- a revoked or superseded holder, or one silent for 3 h, hands the day on;
- an older Connector on a day nobody holds is answered as before.

Synthetic tenants only; every write is rolled back with the session.
"""

from __future__ import annotations

import pytest

from juli_backend.database.tenant_context import with_shop_scope
from tests.integration.test_ingest_two_tenant import juli_app_session, shopee_tenants
from tests.support import read_lease_scenarios as sc
from tests.support.postgres import requires_postgres

pytestmark = [requires_postgres]

__all__ = ["shopee_tenants"]  # the module fixture, used below


async def test_r24_two_tokens_same_shop_same_day_one_lease_on_postgres(shopee_tenants):
    shop_id = shopee_tenants[0].shop_id
    async with juli_app_session() as session, with_shop_scope(session, shop_id):
        assert await sc.two_tokens_one_lease(session, shop_id) == [
            "a:reads",
            "a:skip",
            "a:reads",
            "a:skip",
            "a:skip",
        ]


async def test_r24_the_next_vn_day_is_a_new_lease_on_postgres(shopee_tenants):
    shop_id = shopee_tenants[0].shop_id
    async with juli_app_session() as session, with_shop_scope(session, shop_id):
        assert await sc.next_vn_day_is_a_new_lease(session, shop_id) == ["b:reads", "b:skip"]


@pytest.mark.parametrize("how", ["revoked", "superseded"])
async def test_r24_a_revoked_or_superseded_holder_moves_the_lease_on_postgres(shopee_tenants, how):
    shop_id = shopee_tenants[0].shop_id
    async with juli_app_session() as session, with_shop_scope(session, shop_id):
        trace = await sc.gone_holder_moves_the_lease(session, shop_id, how)
        assert trace == ["a:skip", f"b:reads:{how}", "b:skip"]


async def test_r24_a_silent_holder_moves_the_lease_on_postgres(shopee_tenants):
    shop_id = shopee_tenants[0].shop_id
    async with juli_app_session() as session, with_shop_scope(session, shop_id):
        assert await sc.silent_holder_moves_after_three_hours(session, shop_id) == [
            "a:skip",
            "b:reads:silent",
        ]


async def test_r24_the_other_shop_never_sees_the_lease_on_postgres(shopee_tenants):
    a_shop, b_shop = shopee_tenants[0].shop_id, shopee_tenants[1].shop_id
    async with juli_app_session() as session:
        async with with_shop_scope(session, a_shop):
            token = await sc.add_token(session, a_shop)
            assert await sc.takes(session, a_shop, token) == token
        async with with_shop_scope(session, b_shop):
            # shop A holds its day; shop B's first computer still finds its own day free
            other = await sc.add_token(session, b_shop)
            assert await sc.takes(session, b_shop, other) == other
