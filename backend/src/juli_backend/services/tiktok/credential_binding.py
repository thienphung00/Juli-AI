"""Vendor-verified capability binding for TikTok credentials (issue #1200).

## What this closes

`SandboxWriteClientFactory` asserts the credential's `sandbox_write` capability — a
value read from the `tiktok_credentials` row (P61-G, D71.6: no configured merchant id).
Nothing ever asked TikTok **which
shop the token actually reaches**, so a row could be labelled `sandbox_write`,
carry the correct `merchant_authorization_id`, pass every guard, and hold a
token authorized for the *production* shop.

That is not hypothetical. On 2026-08-18 exactly that row existed: correct
label, correct auth id, and a token TikTok reported as authorized for client shop A
Vietnam Store, with the same `shop_cipher` as the `production_read` row. Had a
cipher been present on it, an agent "sandbox write" would have issued a real
price update against the live store, permitted by every check in the system.
The only thing that prevented it was an unrelated NULL.

## The two invariants, and why they need nothing hardcoded

Both derive entirely from `GET /authorization/{v}/shops` — the vendor's own
answer to "who is this token?". Neither needs a pinned shop id, which matters:
a hardcoded expectation encodes facts about the operator's merchants into the
repo and goes stale the moment a shop changes.

1. **Distinctness.** No two capabilities may resolve to the same shop. This
   alone catches the 2026-08-18 case: `sandbox_write` and `production_read`
   had byte-identical ciphers. Note what it does *not* require — knowing which
   shop is the "right" one. Two capabilities pointing at one shop is provably
   wrong regardless of which shop it is.

2. **Stability (trust-on-first-use).** Once a capability has a recorded shop,
   a later credential write for that capability must resolve to the same shop.
   A change is rejected and surfaced rather than silently accepted, because the
   legitimate reason for a capability to change merchants is rare enough to
   deserve a human decision.

## Where this is enforced, and where it is not

Enforced **on write** (owner's decision, 2026-08-19), i.e. every path that
stores or refreshes a credential. Deliberately NOT enforced at resolve time, so
a row mutated after it was written — a hand fix, a database restore, a bad
migration — is not re-checked. The guarantee holds at the door but not over
time. Resolve-time enforcement is the recorded upgrade path if that residual
risk ever matters; see ADR-068's amendment.

## No migration

Both invariants are expressible with the `shop_cipher` column that already
exists, so this slice adds no schema. That also keeps Alembic `037` free for
W4-1 (ADR-081), which is the next planned migration.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable, Mapping

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# Package-root imports: `services -> integrations` is an allowed edge
# (.importlinter.toml), but the depth-2 cap still applies, so reach the public
# package root rather than `.client` / `.resources.authorization`.
from juli_backend.core.security import (
    MultiShopBindingVerifier,
    SandboxCollisionRefused,
    VerifiedShopCipher,
    refuse_cross_shop_sandbox_collision,
)
from juli_backend.integrations.tiktok import (
    AuthorizationResource,
    TikTokCapability,
    TikTokClient,
    redact_shop_identifier,
)
from juli_backend.models.models import Shop, TikTokCredential
from juli_backend.repositories import ShopsRepo, TikTokCredentialRepo

logger = logging.getLogger(__name__)


class CredentialBindingError(Exception):
    """A credential's real merchant disagrees with the capability it is filed under.

    Deliberately not a subclass of the auth exceptions: this is not "the vendor
    rejected us", it is "we were about to store a credential that would let an
    agent act on the wrong shop".
    """


#: The capabilities these invariants govern. Both are *singleton, privileged*
#: bindings: exactly one merchant each, fixed for the deployment, and the pair
#: whose confusion causes an unintended production write.
#:
#: `seller_connect` is deliberately NOT here. It is the capability every seller
#: receives when connecting their own shop, so it is multi-shop by design --
#: multi-tenant onboarding (P13) depends on many rows sharing it. Applying
#: trust-on-first-use to it would break the second seller who ever connects, and
#: applying distinctness would reject the real current state, where
#: `seller_connect` and `sandbox_write` legitimately point at the same shop.
GOVERNED_CAPABILITIES: frozenset[str] = frozenset(
    {TikTokCapability.PRODUCTION_READ.value, TikTokCapability.SANDBOX_WRITE.value}
)


def _capability_value(capability: TikTokCapability | str | None) -> str:
    """`TikTokCredential.capability` is a nullable column, so rows really can
    carry `None`. Mapping that to `""` -- which is not in
    `GOVERNED_CAPABILITIES` -- makes a capability-less row *ungoverned*, which
    is the correct reading: there is no capability claim to verify against."""
    if capability is None:
        return ""
    return capability.value if isinstance(capability, TikTokCapability) else capability


def list_authorized_shops(*, app_key: str, app_secret: str, access_token: str) -> list[dict]:
    """Get Authorized Shops on a client with NO ``shop_cipher``.

    Authorization endpoints are not shop-scoped; a poll client carries the cipher on every
    request, which TikTok refuses here (P68: the numeric-id backfill failed on every poll).
    """
    client = TikTokClient(app_key=app_key, app_secret=app_secret, access_token=access_token)
    return AuthorizationResource(client).list_all_shops()


def resolve_authorized_shops(*, app_key: str, app_secret: str, access_token: str) -> list[dict]:
    """Every shop this access token is authorized for (P101 W2a: one grant, several shops).

    Raises `CredentialBindingError` for zero shops (nothing to bind). Each shop is bound
    separately by the connect flow; a governed capability still refuses more than one
    (:func:`verify_grant_shop`).
    """
    shops = list_authorized_shops(app_key=app_key, app_secret=app_secret, access_token=access_token)
    if not shops:
        raise CredentialBindingError(
            "TikTok reports this token is authorized for zero shops -- refusing to "
            "store a credential whose merchant cannot be established."
        )
    return shops


def resolve_authorized_shop(*, app_key: str, app_secret: str, access_token: str) -> dict:
    """Ask TikTok which shop this access token is authorized for.

    Raises `CredentialBindingError` for zero shops (nothing to bind) and for
    more than one (ambiguous — a Partner token for these merchants maps to a
    single shop, and guessing which one is exactly the class of assumption this
    module exists to remove).
    """
    shops = list_authorized_shops(app_key=app_key, app_secret=app_secret, access_token=access_token)

    if not shops:
        raise CredentialBindingError(
            "TikTok reports this token is authorized for zero shops -- refusing to "
            "store a credential whose merchant cannot be established."
        )
    if len(shops) > 1:
        raise CredentialBindingError(
            f"TikTok reports this token is authorized for {len(shops)} shops. This "
            "module will not guess which one a capability is bound to -- bind the "
            "token to a single shop, or extend the model to carry the choice."
        )
    return shops[0]


async def verify_capability_binding(
    session: AsyncSession,
    *,
    capability: TikTokCapability | str,
    shop_cipher: str,
) -> None:
    """Apply both invariants to a freshly-resolved shop, before it is stored.

    `shop_cipher` is the vendor's own per-shop identifier, taken from
    `resolve_authorized_shop` above — never from the row being written, which
    would make the check circular.
    """
    capability_value = _capability_value(capability)

    # Multi-tenant capabilities are exempt by construction -- see
    # GOVERNED_CAPABILITIES for why applying these invariants to
    # `seller_connect` would be actively wrong rather than merely noisy.
    if capability_value not in GOVERNED_CAPABILITIES:
        logger.info(
            "tiktok_credential_binding_skipped_ungoverned_capability",
            extra={"capability": capability_value},
        )
        return

    rows = [
        row
        for row in (await session.execute(select(TikTokCredential))).scalars().all()
        if _capability_value(row.capability) in GOVERNED_CAPABILITIES
    ]

    # Invariant 1 -- distinctness. Another capability already reaching this shop
    # means one of the two is mislabelled; which one is a human's call, so this
    # refuses rather than picking.
    for row in rows:
        if row.shop_cipher != shop_cipher:
            continue
        if _capability_value(row.capability) == capability_value:
            continue
        raise CredentialBindingError(
            f"Refusing to store a {capability_value!r} credential for shop "
            f"{redact_shop_identifier(shop_cipher)}: capability "
            f"{row.capability!r} is already bound to that same shop. Two "
            "capabilities reaching one shop means one of them is mislabelled -- "
            "this is the 2026-08-18 defect (a production token filed as "
            "sandbox_write), and an agent write under the wrong label reaches the "
            "wrong merchant."
        )

    # Invariant 2 -- stability (trust-on-first-use). A capability that already
    # has a shop keeps it; a change is a decision, not a silent overwrite.
    for row in rows:
        if _capability_value(row.capability) != capability_value:
            continue
        if not row.shop_cipher or row.shop_cipher == shop_cipher:
            continue
        raise CredentialBindingError(
            f"Refusing to move capability {capability_value!r} from shop "
            f"{redact_shop_identifier(row.shop_cipher)} to "
            f"{redact_shop_identifier(shop_cipher)}. A capability changing "
            "merchants is rare enough to need a human decision -- clear the "
            "existing binding deliberately if this is intended."
        )

    logger.info(
        "tiktok_credential_binding_verified",
        extra={
            "capability": capability_value,
            "shop_cipher": redact_shop_identifier(shop_cipher),
        },
    )


async def _verify_and_return_cipher(
    session: AsyncSession,
    *,
    capability: TikTokCapability | str,
    access_token: str,
    app_key: str,
    app_secret: str,
) -> str:
    authorized_shop = resolve_authorized_shop(
        app_key=app_key, app_secret=app_secret, access_token=access_token
    )
    cipher = authorized_shop.get("cipher")
    if not cipher:
        raise CredentialBindingError(
            "TikTok returned an authorized shop with no cipher -- cannot establish which "
            "merchant this credential belongs to."
        )
    await verify_capability_binding(session, capability=capability, shop_cipher=cipher)
    # P68 (E11): the same answer names the numeric shop id webhooks carry; hand it to the
    # connect flow on the cipher itself so `BindingVerifier` keeps returning a str.
    return VerifiedShopCipher(cipher, tiktok_shop_id=str(authorized_shop.get("id") or ""))


def _verified(shop: Mapping) -> VerifiedShopCipher:
    cipher = str(shop.get("cipher") or "").strip()
    if not cipher:
        raise CredentialBindingError(
            "TikTok returned an authorized shop with no cipher -- cannot establish which "
            "merchant this credential belongs to."
        )
    return VerifiedShopCipher(
        cipher,
        tiktok_shop_id=str(shop.get("id") or ""),
        shop_name=str(shop.get("name") or ""),
    )


async def verify_grant_shop(
    session: AsyncSession,
    *,
    capability: TikTokCapability | str,
    shop_cipher: str,
    shops_in_grant: int,
) -> None:
    """The #1200 invariants for one shop of a (possibly multi-shop) grant (P101 W2a).

    ``seller_connect`` is multi-shop by design. A governed capability (``production_read`` /
    ``sandbox_write``) is a singleton binding, so a token reaching several shops is refused
    for it, exactly as :func:`resolve_authorized_shop` refuses it.
    """
    if _capability_value(capability) in GOVERNED_CAPABILITIES and shops_in_grant > 1:
        raise CredentialBindingError(
            f"TikTok reports this token is authorized for {shops_in_grant} shops. A "
            f"{_capability_value(capability)!r} credential binds exactly one shop -- this "
            "module will not guess which one."
        )
    await verify_capability_binding(session, capability=capability, shop_cipher=shop_cipher)


class _GrantBindingVerifier:
    """The production :class:`MultiShopBindingVerifier` (see :func:`make_binding_verifier`)."""

    def __init__(self, *, app_key: str, app_secret: str) -> None:
        self._app_key = app_key
        self._app_secret = app_secret

    async def __call__(
        self, session: AsyncSession, *, capability: TikTokCapability | str, access_token: str
    ) -> str:
        return await _verify_and_return_cipher(
            session,
            capability=capability,
            access_token=access_token,
            app_key=self._app_key,
            app_secret=self._app_secret,
        )

    async def authorized_shops(self, *, access_token: str) -> list[VerifiedShopCipher]:
        shops = resolve_authorized_shops(
            app_key=self._app_key, app_secret=self._app_secret, access_token=access_token
        )
        verified = [_verified(shop) for shop in shops]
        if len({str(cipher) for cipher in verified}) != len(verified):
            raise CredentialBindingError("TikTok returned two authorized shops with one cipher")
        return verified

    async def verify_shop(
        self,
        session: AsyncSession,
        *,
        capability: TikTokCapability | str,
        shop_cipher: str,
        shops_in_grant: int,
    ) -> None:
        await verify_grant_shop(
            session, capability=capability, shop_cipher=shop_cipher, shops_in_grant=shops_in_grant
        )


def make_binding_verifier(*, app_key: str, app_secret: str) -> MultiShopBindingVerifier:
    """Build the verifier `TikTokOAuthService` is constructed with.

    Injected rather than imported, because `TikTokOAuthService` lives in `core`
    and `core -> integrations` is a forbidden edge (`.importlinter.toml`:
    core may reach only database/models/repositories). Passing a *callable*
    keeps the vendor dependency entirely on the `services` side of that line,
    where it is allowed, instead of adding a second grandfathered violation
    beside `tiktok_oauth.py`'s.

    Required at every construction site by design: a default would let a caller
    silently provision without verification, which is exactly the hole #1200
    closes.

    P101 W2a: the verifier also lists every shop of the grant (``authorized_shops``) and
    verifies each one's cipher (``verify_shop``), so one OAuth connect attaches all of them.
    """
    return _GrantBindingVerifier(app_key=app_key, app_secret=app_secret)


class ShopCipherUnresolvedError(CredentialBindingError):
    """A stored read credential has no ``shop_cipher`` and TikTok cannot supply one.

    Permanent until a human acts: the credential has been marked
    ``needs_reauth`` (so the fan-outs stop enqueueing the shop) and the seller
    must reconnect, which stores a verified cipher (P58-B, D67).
    """


#: ``(app_key=, app_secret=, access_token=) -> the single authorized shop``.
AuthorizedShopLookup = Callable[..., dict]

_CIPHER_NEEDS_REAUTH_MESSAGE = (
    "No shop_cipher stored for this credential and Get Authorized Shops could not "
    "supply one ({reason}). Every 202309 shop-scoped call needs it; reconnect the "
    "shop (re-run TikTok OAuth) to restore access."
)


async def backfill_shop_cipher(
    session: AsyncSession,
    credential: TikTokCredential,
    *,
    app_key: str,
    app_secret: str,
    lookup: AuthorizedShopLookup | None = None,
) -> str:
    """Return the credential's ``shop_cipher``, fetching and storing it when missing.

    TikTok's 202309 shop-scoped APIs (orders, products, promotions, ...) reject a
    request without ``shop_cipher`` (code 106013); ``TikTokClient`` only adds the
    query parameter when it has one. A read credential written before #1200 can
    have none, which made ``bootstrap_shop`` fail on every fan-out tick
    (2026-10-19). So: ask Get Authorized Shops (which needs no cipher), apply the
    same binding invariants the OAuth write applies, and persist it.

    A transient vendor failure propagates unchanged (the next tick retries). A
    definitive "no usable cipher" -- zero / several shops, a shop with no cipher,
    or a binding conflict -- marks the credential ``needs_reauth``, commits, and
    raises :class:`ShopCipherUnresolvedError`, so the shop stops being retried.
    """
    if credential.shop_cipher:
        return credential.shop_cipher
    find = lookup or resolve_authorized_shop
    repo = TikTokCredentialRepo(session)
    try:
        shop = await asyncio.to_thread(
            find, app_key=app_key, app_secret=app_secret, access_token=credential.access_token
        )
        cipher = str((shop or {}).get("cipher") or "").strip()
        if not cipher:
            raise CredentialBindingError("TikTok returned an authorized shop with no cipher")
        if credential.capability is not None:
            await verify_capability_binding(
                session, capability=credential.capability, shop_cipher=cipher
            )
    except CredentialBindingError as exc:
        reason = str(exc)[:300]
        await repo.mark_needs_reauth(
            credential.id, _CIPHER_NEEDS_REAUTH_MESSAGE.format(reason=reason)
        )
        await session.commit()
        logger.error(
            "tiktok_shop_cipher_unresolved",
            extra={
                "shop_id": str(credential.shop_id),
                "capability": credential.capability,
                "reason": reason,
            },
        )
        raise ShopCipherUnresolvedError(
            f"shop {credential.shop_id} has no shop_cipher and TikTok could not supply one; "
            "credential marked needs_reauth"
        ) from exc
    # Read before the guard: its savepoint rollback expires the ORM row.
    credential_id, credential_shop_id = credential.id, credential.shop_id
    try:
        # P61-H (D71.6a): a cipher that would collide with a sandbox_write credential of another
        # shop is refused like any other binding conflict.
        async with refuse_cross_shop_sandbox_collision(
            session,
            operation="shop_cipher_backfill",
            log_extra={
                "shop_id": str(credential_shop_id),
                "capability": credential.capability,
            },
        ):
            await repo.set_shop_cipher(credential_id, cipher)
    except SandboxCollisionRefused as exc:
        await repo.mark_needs_reauth(
            credential_id,
            _CIPHER_NEEDS_REAUTH_MESSAGE.format(reason="sandbox credential collision"),
        )
        await session.commit()
        raise ShopCipherUnresolvedError(
            f"shop {credential_shop_id} cipher collides with a sandbox credential; "
            "credential marked needs_reauth"
        ) from exc
    await session.commit()
    logger.warning(
        "tiktok_shop_cipher_backfilled",
        extra={
            "shop_id": str(credential.shop_id),
            "capability": credential.capability,
            "shop_cipher": redact_shop_identifier(cipher),
        },
    )
    return cipher


#: ``() -> the token's authorized shops`` -- ``AuthorizationResource.list_all_shops`` of the
#: run's own client (the credential's token), so the backfill builds no client of its own.
AuthorizedShopsLister = Callable[[], object]


def _log_backfill_skipped(shop_id: uuid.UUID, reason: str) -> None:
    logger.warning(
        "tiktok_numeric_shop_id_backfill_skipped shop_id=%s reason=%s",
        shop_id,
        reason,
        extra={"shop_id": str(shop_id), "reason": reason},
    )


async def backfill_tiktok_numeric_shop_id(
    session: AsyncSession,
    shop: Shop,
    credential: TikTokCredential,
    *,
    list_authorized_shops: AuthorizedShopsLister,
) -> str | None:
    """Return the shop's numeric TikTok shop id, fetching and storing it when missing (P68, E11).

    Shops connected before migration 102 have no ``tiktok_numeric_shop_id``, so every webhook
    for them (which names the shop by that id) was DLQ'd as an unknown shop. The poll calls
    this under the shop's scope: one Get Authorized Shops call while the column is empty,
    none once it is filled.

    The answer is stored only when it is unambiguous AND is this credential's shop: exactly
    one authorized shop, whose ``cipher`` equals the credential's verified ``shop_cipher``.
    Anything else -- a vendor failure included -- is logged and left for the next run; the
    poll itself never fails because of this.
    """
    if shop.tiktok_numeric_shop_id:
        return shop.tiktok_numeric_shop_id
    shop_id = shop.id
    try:
        shops = await asyncio.to_thread(list_authorized_shops)
    except Exception as exc:  # the poll must not fail over a missing webhook key
        # Reasons in the message too: the Celery journal format drops ``extra``.
        logger.warning(
            "tiktok_numeric_shop_id_backfill_failed shop_id=%s reason=%s",
            shop_id,
            type(exc).__name__,
            extra={"shop_id": str(shop_id), "reason": type(exc).__name__},
        )
        return None
    authorized = shops[0] if isinstance(shops, list) and len(shops) == 1 else None
    if not isinstance(authorized, Mapping):
        _log_backfill_skipped(shop_id, "not_exactly_one_authorized_shop")
        return None
    numeric_id = str(authorized.get("id") or "").strip()
    cipher = str(authorized.get("cipher") or "").strip()
    if not numeric_id or not credential.shop_cipher or cipher != credential.shop_cipher:
        _log_backfill_skipped(shop_id, "no_id" if not numeric_id else "cipher_mismatch")
        return None
    repo = ShopsRepo(session)
    holder = await repo.resolve_id_by_tiktok_key(numeric_id)
    if holder is not None and holder != shop_id:
        # Another shop already answers to this id: never move it (a webhook would follow).
        _log_backfill_skipped(shop_id, "held_by_other_shop")
        return None
    if not await repo.record_tiktok_numeric_shop_id(shop_id, numeric_id):
        return None
    await session.commit()
    logger.warning(
        "tiktok_numeric_shop_id_backfilled shop_id=%s tiktok_numeric_shop_id=%s",
        shop_id,
        numeric_id,
        extra={"shop_id": str(shop_id), "tiktok_numeric_shop_id": numeric_id},
    )
    return numeric_id
