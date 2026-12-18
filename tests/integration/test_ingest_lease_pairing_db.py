"""R0-lease-stale-token on real Postgres, as ``juli_app`` under the shop's RLS scope: a new pairing
releases the shop's D417 read lease (``read_lease.release_on_pairing``), and only that shop's.

Synthetic tenants only; every write is rolled back with the session.
"""

from __future__ import annotations

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services.ingest import read_lease
from tests.integration.test_ingest_two_tenant import juli_app_session, shopee_tenants
from tests.support import read_lease_scenarios as sc
from tests.support.postgres import requires_postgres

pytestmark = [requires_postgres]

__all__ = ["shopee_tenants"]  # the module fixture, used below


async def test_a_new_pairing_releases_the_read_lease_on_postgres(shopee_tenants):
    shop_id = shopee_tenants[0].shop_id
    async with juli_app_session() as session, with_shop_scope(session, shop_id):
        old, new = await sc.add_token(session, shop_id), await sc.add_token(session, shop_id)
        assert await sc.takes(session, shop_id, old) == old
        skipped = await sc.ask(session, shop_id, new)
        assert skipped is not None and not skipped.reads

        await read_lease.release_on_pairing(session, shop_id=shop_id, new_token_id=new)
        lease = await sc.ask(session, shop_id, new)
        assert lease is not None and lease.reads and lease.holder == new


async def test_a_pairing_in_one_shop_leaves_the_other_shops_lease_on_postgres(shopee_tenants):
    a_shop, b_shop = shopee_tenants[0].shop_id, shopee_tenants[1].shop_id
    async with juli_app_session() as session:
        async with with_shop_scope(session, b_shop):
            b_holder = await sc.add_token(session, b_shop)
            assert await sc.takes(session, b_shop, b_holder) == b_holder
        async with with_shop_scope(session, a_shop):
            a_new = await sc.add_token(session, a_shop)
            await read_lease.release_on_pairing(session, shop_id=a_shop, new_token_id=a_new)
        async with with_shop_scope(session, b_shop):
            other = await sc.add_token(session, b_shop)
            still = await sc.ask(session, b_shop, other)
            assert still is not None and not still.reads and still.holder == b_holder
