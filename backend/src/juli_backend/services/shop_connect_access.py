"""Who may connect a platform to a shop: the OAuth callbacks' "shop writable by user" check.

Shopee and TikTok redirect the browser straight to the callback, with no Juli bearer token, so
the user and shop come from the signed state and are checked again here, before the code is
spent. One check for both platforms (it was ``services/tiktok``'s, which logged a TikTok event
for a Shopee refusal). The access rule itself is ``ShopsRepo.list_for_authorization``
(``services.shop_team``); nothing commits here.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.security.exceptions import Unauthorized
from juli_backend.database.exceptions import NotFound
from juli_backend.database.tenant_context import with_shop_scope, with_user_scope
from juli_backend.models.platform_kernel import Shop
from juli_backend.repositories.repos import ShopsRepo, UsersRepo

logger = logging.getLogger(__name__)


async def ensure_shop_writable_by(
    session: AsyncSession, *, user_id: uuid.UUID, shop_id: uuid.UUID, platform: str
) -> Shop:
    """The state's shop must be one the user may act on, and writable. Returns that shop (the
    TikTok caller reads its numeric shop id to map the advertiser's store, Q155).

    An other-shop, an unknown user, an account pending deletion or a read-only shop is refused
    with ``Unauthorized``. An other-shop refusal logs ``shop_connect_refused`` with ``platform``
    (``"shopee"`` or ``"tiktok"``, required: no default).
    """
    from juli_backend.services.privacy import deletion_pending
    from juli_backend.services.subscriptions import is_read_only

    shops = await ShopsRepo(session).list_for_authorization(user_id)
    shop = next((s for s in shops if s.id == shop_id), None)
    if shop is None:
        logger.warning(
            "shop_connect_refused",
            extra={"user_id": str(user_id), "shop_id": str(shop_id), "platform": platform},
        )
        raise Unauthorized("OAuth state names a shop this user cannot connect")
    async with with_user_scope(session, user_id):
        try:
            user = await UsersRepo(session).get(user_id)
        except NotFound:
            raise Unauthorized("OAuth state names an unknown user") from None
    if deletion_pending(user):
        raise Unauthorized("Account deletion is pending; the shop is read-only")
    async with with_shop_scope(session, shop_id):
        read_only = await is_read_only(session, shop_id)
    if read_only:
        raise Unauthorized("The shop is read-only")
    return shop
