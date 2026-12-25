"""GAP-tiktok-deauth-needs-reauth-w2 (D625): a deauthorization marks the credential, keeps tokens.

The webhook used to set only ``shops.is_active = False``, so the poll and the Ops summary
stopped silently and Ops kept showing the last poll date. Now the shop's TikTok credentials go
``needs_reauth`` (the status Ops disconnect uses) with a de-authorised marker, the tokens stay,
and the Ops summary reads "deauthorised". Real repository and handler, SQLite, synthetic shops.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from juli_backend.repositories.tiktok_credentials import (
    DEAUTHORISED_ERROR,
    NEEDS_REAUTH,
    TikTokCredentialRepo,
)
from juli_backend.services.ops import overview
from juli_backend.services.tiktok import webhook_handlers
from juli_backend.services.tiktok.dispatcher import TikTokWebhookDispatcher
from juli_backend.services.tiktok.schemas import TikTokWebhookPayload
from tests.support.builders import make_credential, make_tenant

pytestmark = pytest.mark.asyncio

NOW = datetime(2026, 12, 24, 6, 0)  # naive UTC, as stored
AT = NOW.replace(tzinfo=UTC)


async def _deauthorize(session, tiktok_shop_id: str) -> None:
    dispatcher = TikTokWebhookDispatcher(
        side_effects=webhook_handlers.DatabaseWebhookSideEffects(session)
    )
    await dispatcher.dispatch(
        TikTokWebhookPayload(type="SELLER_DEAUTHORIZATION", shop_id=tiktok_shop_id, data={})
    )
    await session.flush()


async def test_deauthorization_marks_every_credential_and_keeps_the_tokens(session):
    _user, shop = await make_tenant(session, is_active=True)
    _user_b, other = await make_tenant(session, is_active=True)
    first = await make_credential(
        session, shop, access_token="enc-access-1", refresh_token="enc-refresh-1"
    )
    second = await make_credential(
        session, shop, access_token="enc-access-2", refresh_token="enc-refresh-2"
    )
    untouched = await make_credential(session, other)

    await _deauthorize(session, shop.tiktok_shop_id)

    for credential in (first, second, untouched, shop, other):
        await session.refresh(credential)
    assert (first.status, second.status) == (NEEDS_REAUTH, NEEDS_REAUTH)
    assert first.last_refresh_error == DEAUTHORISED_ERROR
    assert (first.access_token, first.refresh_token) == ("enc-access-1", "enc-refresh-1")
    assert (second.access_token, second.refresh_token) == ("enc-access-2", "enc-refresh-2")
    assert shop.is_active is False
    assert untouched.status == "active" and other.is_active is True


async def test_a_redelivered_deauthorization_is_idempotent(session):
    _user, shop = await make_tenant(session, is_active=True)
    credential = await make_credential(session, shop)

    await _deauthorize(session, shop.tiktok_shop_id)
    await _deauthorize(session, shop.tiktok_shop_id)

    await session.refresh(credential)
    assert credential.status == NEEDS_REAUTH
    assert credential.last_refresh_error == DEAUTHORISED_ERROR


async def test_a_deauthorized_shop_without_a_credential_still_pauses(session):
    _user, shop = await make_tenant(session, is_active=True)

    await _deauthorize(session, shop.tiktok_shop_id)

    await session.refresh(shop)
    assert shop.is_active is False


async def test_the_repo_method_returns_how_many_credentials_it_marked(session):
    _user, shop = await make_tenant(session)
    await make_credential(session, shop)
    await make_credential(session, shop)

    marked = await TikTokCredentialRepo(session).mark_shop_needs_reauth(shop.id, "why")

    assert marked == 2


async def test_ops_summary_reads_deauthorised_not_the_last_poll_date(session):
    _user, shop = await make_tenant(session, is_active=True)
    await make_credential(
        session, shop, token_expires_at=NOW + timedelta(hours=1), scopes="seller.order.info"
    )
    live = await _row(session, shop.id)
    assert live["connection"] == overview.CONN_OK

    await _deauthorize(session, shop.tiktok_shop_id)
    row = await _row(session, shop.id)

    assert row["connection"] == overview.CONN_DEAUTHORISED
    assert row["active"] is False


async def test_an_ops_disconnect_or_expired_token_stays_expired(session):
    _user, shop = await make_tenant(session, is_active=True)
    await make_credential(
        session, shop, status=NEEDS_REAUTH, last_refresh_error="disconnected by Juli Ops"
    )

    row = await _row(session, shop.id)

    assert row["connection"] == overview.CONN_EXPIRED


async def _row(session, shop_id) -> dict:
    await overview.refresh_shop_summary(session, shop_id, now=AT)
    await session.flush()
    data = await overview.build_overview(session, now=AT)
    return {r["shop_id"]: r for r in data["shops"]}[str(shop_id)]
