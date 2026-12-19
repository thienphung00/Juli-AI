"""Shopee connect: the signed state per app, and storing a connected grant (spec v3 §6.1 row 1).

The state reuses ``core.security.oauth_state`` (same construction, TTL 10 min): it is signed with
THE APP'S partner key and its ``flow`` names the app, so the callback learns the app from the
state alone (``/v1/auth/shopee/callback`` has no ``app`` parameter) and a state minted for one
app cannot be replayed into another app's flow. ``business_id`` carries the Juli shop id (the
TikTok Business precedent): the grant is stored on that shop only, after the callback re-checks
that the user may still write it.

Two flows per app: ``shopee_connect:<app>`` (``/start`` -> ``/callback``) and
``shopee_cancel:<app>`` (``/cancel`` -> Shopee's cancel page -> ``/deauthorized``). A connect state
cannot revoke and a cancel state cannot connect.

``core`` does not import ``integrations``: the token data arrives here as a mapping.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.security.exceptions import Unauthorized
from juli_backend.core.security.oauth_state import mint_oauth_state, verify_oauth_state
from juli_backend.models.shopee_credentials import ShopeeCredential
from juli_backend.repositories._base import utc_now_naive
from juli_backend.repositories.shopee_credentials import ShopeeCredentialRepo

CONNECT = "connect"
CANCEL = "cancel"


def flow_for(kind: str, app: str) -> str:
    return f"shopee_{kind}:{app}"


@dataclass(frozen=True)
class ShopeeState:
    user_id: uuid.UUID
    shop_id: uuid.UUID
    app: str


def mint_state(
    kind: str, *, user_id: uuid.UUID, shop_id: uuid.UUID, app: str, partner_key: str
) -> str:
    return mint_oauth_state(
        user_id, secret=partner_key, flow=flow_for(kind, app), business_id=shop_id
    )


def verify_state(kind: str, state: str, *, partner_keys: Mapping[str, str]) -> ShopeeState:
    """The (user, shop, app) a state names; tried against each configured app's key and flow.

    ``Unauthorized`` when no app's key and flow accept it, or it names no shop.
    """
    for app, key in partner_keys.items():
        try:
            verified = verify_oauth_state(state, secret=key, expected_flow=flow_for(kind, app))
        except Unauthorized:
            continue
        if verified.business_id is None:
            raise Unauthorized("Shopee OAuth state names no shop")
        return ShopeeState(user_id=verified.user_id, shop_id=verified.business_id, app=app)
    raise Unauthorized("Invalid Shopee OAuth state")


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def connected_shopee_shop_id(
    token_data: Mapping[str, Any], *, shop_id: int | None, main_account_id: int | None
) -> int:
    """The Shopee shop of this grant: the callback's ``shop_id``, or the single shop a main
    account authorized. More than one shop under one main account is refused for v1."""
    if shop_id is not None:
        return shop_id
    shops = [s for s in (token_data.get("shop_id_list") or []) if _int_or_none(s) is not None]
    if main_account_id is not None and len(shops) == 1:
        return int(shops[0])
    raise ValueError("the authorization must name exactly one Shopee shop")


async def store_connected_grant(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    business_id: uuid.UUID | None,
    app: str,
    environment: str,
    token_data: Mapping[str, Any],
    shopee_shop_id: int,
    main_account_id: int | None,
) -> ShopeeCredential:
    """Store (or renew) the shop's grant of ``app`` from a ``token/get`` answer.

    Refuses an answer without both tokens or a positive ``expire_in``: no grant is better than
    one with an invented expiry. Run inside the shop's scope; the caller commits.
    """
    access = token_data.get("access_token")
    refresh_token = token_data.get("refresh_token")
    expire_in = token_data.get("expire_in")
    if not access or not refresh_token or not isinstance(expire_in, int) or expire_in <= 0:
        raise ValueError("Shopee token answer lacks a token pair or its expiry")
    merchants = token_data.get("merchant_id_list") or []
    merchant_id = _int_or_none(merchants[0]) if len(merchants) == 1 else None
    return await ShopeeCredentialRepo(session).save_grant(
        shop_id,
        app=app,
        environment=environment,
        shopee_shop_id=shopee_shop_id,
        main_account_id=main_account_id,
        merchant_id=merchant_id,
        business_id=business_id,
        access_token=str(access),
        refresh_token=str(refresh_token),
        access_expires_at=utc_now_naive() + timedelta(seconds=expire_in),
    )
