"""TikTok OAuth service: authorization flow, shop provisioning, token refresh.

Orchestrates TikTokAuth (integrations/tiktok) with the persistence layer (data)
to provide a complete OAuth lifecycle for connecting TikTok Shops.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Sequence
from typing import NoReturn, Protocol, runtime_checkable

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from juli_backend.core.security.credential_refresh import (
    REFRESH_BUFFER,
    RefreshOutcome,
    RefreshStatus,
    refresh_credential,
)
from juli_backend.core.security.credential_resolver import (
    SandboxCollisionRefused,
    refuse_cross_shop_sandbox_collision,
)
from juli_backend.core.security.exceptions import Unauthorized
from juli_backend.core.security.oauth_state import (
    SELLER_CONNECT_FLOW,
    mint_oauth_state,
    verify_oauth_state,
)
from juli_backend.database.exceptions import NotFound
from juli_backend.database.tenant_context import with_shop_scope, with_user_scope
from juli_backend.integrations.tiktok import TikTokAuth, TikTokCapability
from juli_backend.models.models import Shop, TikTokCredential
from juli_backend.repositories.repos import ShopsRepo, TikTokCredentialRepo
from juli_backend.services.tiktok.token_expiry import access_token_expires_at

logger = logging.getLogger(__name__)

# Re-exported for backward compatibility: this used to be the module that
# defined REFRESH_BUFFER (30 minutes). The single source of truth is now
# core/security/credential_refresh.py (24 hours, ADR-081 decision 2), shared
# with W4-3's beat scan predicate.
__all__ = [
    "BindingVerifier",
    "MultiShopBindingVerifier",
    "REFRESH_BUFFER",
    "ShopClaimedByAnotherAccount",
    "TikTokOAuthService",
    "VerifiedShopCipher",
]


class VerifiedShopCipher(str):
    """A verified ``shop_cipher`` that also carries TikTok's numeric shop id (P68, E11).

    Get Authorized Shops answers with both ``cipher`` and ``id``; webhooks name a shop by the
    numeric ``id``. A ``str`` subclass so every :class:`BindingVerifier` that returns a plain
    cipher (and every caller that treats the result as one) keeps working unchanged; the
    connect flow reads ``tiktok_shop_id`` when it is there.
    """

    tiktok_shop_id: str | None
    #: P101 W2a: the shop's name as Get Authorized Shops reports it (a multi-shop grant names
    #: each shop; the token payload carries one ``seller_name`` only).
    shop_name: str | None

    def __new__(
        cls, cipher: str, *, tiktok_shop_id: str | None = None, shop_name: str | None = None
    ) -> VerifiedShopCipher:
        verified = super().__new__(cls, cipher)
        verified.tiktok_shop_id = (tiktok_shop_id or "").strip() or None
        verified.shop_name = (shop_name or "").strip() or None
        return verified


class BindingVerifier(Protocol):
    """Verifies which merchant a credential's token really reaches (issue #1200).

    Defined here, in `core`, rather than imported from `services`: a
    `core -> services` import is a forbidden edge, and even a `TYPE_CHECKING`
    guard does not help — the boundary checker reads the AST, not the runtime
    graph. Structural typing means the `services`-side implementation satisfies
    this without either package importing the other's concrete module.

    Returns the verified `shop_cipher` (a :class:`VerifiedShopCipher` when the vendor also
    named the numeric shop id); raises when the token's real merchant disagrees with the
    capability it is being filed under.
    """

    async def __call__(
        self,
        session: AsyncSession,
        *,
        capability: TikTokCapability | str,
        access_token: str,
    ) -> str: ...


@runtime_checkable
class MultiShopBindingVerifier(Protocol):
    """A :class:`BindingVerifier` that also knows every shop one grant reaches (P101 W2a).

    One TikTok authorisation can cover several shops of one merchant (contract §2.1). The
    connect flow asks for all of them first (``authorized_shops``: the vendor's own list, each
    a :class:`VerifiedShopCipher` with its numeric id), then, per shop and once its capability
    is known, ``verify_shop`` applies the #1200 invariants to that shop's cipher. A verifier
    without these methods (the single-shop callables) keeps the one-shop path.
    """

    async def __call__(
        self,
        session: AsyncSession,
        *,
        capability: TikTokCapability | str,
        access_token: str,
    ) -> str: ...

    async def authorized_shops(self, *, access_token: str) -> Sequence[VerifiedShopCipher]: ...

    async def verify_shop(
        self,
        session: AsyncSession,
        *,
        capability: TikTokCapability | str,
        shop_cipher: str,
        shops_in_grant: int,
    ) -> None: ...


class ShopClaimedByAnotherAccount(Unauthorized):
    """The TikTok shop is already connected to another Juli account (refused, P101 keeps it)."""


def _unwrap_for_legacy_caller(outcome: RefreshOutcome) -> TikTokCredential:
    """Translate a :class:`RefreshOutcome` back into the pre-#1231 contract.

    ``transient``/``needs_reauth`` re-raise the exact vendor exception
    ``refresh_credential`` caught, so a caller of ``refresh_tokens`` /
    ``refresh_merchant_tokens`` observes the identical failure it always did.
    ``locked`` returns whatever credential we have rather than raising: no
    caller of these two methods ever encountered lock contention before
    (there was no lock), so there is no old behaviour to preserve for that
    case, and failing the caller over a few hundred milliseconds of
    contention would itself be a regression relative to doing nothing.
    """
    if outcome.status in (RefreshStatus.TRANSIENT, RefreshStatus.NEEDS_REAUTH):
        if outcome.error is not None:
            raise outcome.error
    return outcome.credential


class TikTokOAuthService:
    """Manages TikTok OAuth lifecycle: initiate, callback, token refresh."""

    def __init__(
        self,
        tiktok_auth: TikTokAuth,
        session: AsyncSession,
        redirect_uri: str,
        app_secret: str,
        binding_verifier: BindingVerifier,
    ) -> None:
        self._tiktok_auth = tiktok_auth
        self._session = session
        self._redirect_uri = redirect_uri
        self._app_secret = app_secret
        # Issue #1200. Required, never defaulted: a default would let a caller
        # provision a credential without verifying which merchant its token
        # actually reaches, which is the hole this closes. Injected rather than
        # imported because `core -> integrations` is a forbidden edge.
        self._binding_verifier = binding_verifier

    async def initiate_oauth(self, user_id: uuid.UUID) -> str:
        """Generate TikTok authorization URL with signed state parameter."""
        state = self._build_state(user_id)
        url = self._tiktok_auth.generate_auth_url(self._redirect_uri, state)
        logger.info("tiktok_oauth_initiated", extra={"user_id": str(user_id)})
        return url

    async def handle_callback(self, code: str, state: str) -> Shop:
        """Exchange auth code for tokens, provision shop + credential.

        Verifies the HMAC-signed state, exchanges the authorization code via
        TikTokAuth, then creates (or reconnects) a Shop with its credential.
        """
        user_id = self._verify_state(state)
        token_data = await asyncio.to_thread(self._tiktok_auth.exchange_code, code)
        return await self.provision_shop_and_credentials(token_data, user_id=user_id)

    async def provision_shop_and_credentials(
        self,
        token_data: dict,
        *,
        user_id: uuid.UUID,
        capability: TikTokCapability | None = None,
        business_id: uuid.UUID | None = None,
    ) -> Shop:
        """The first shop :meth:`provision_shops_and_credentials` attached (single-shop callers)."""
        shops = await self.provision_shops_and_credentials(
            token_data, user_id=user_id, capability=capability, business_id=business_id
        )
        return shops[0]

    async def provision_shops_and_credentials(
        self,
        token_data: dict,
        *,
        user_id: uuid.UUID,
        capability: TikTokCapability | None = None,
        business_id: uuid.UUID | None = None,
    ) -> list[Shop]:
        """Provision under the write-time sandbox-collision guard (P61-H, D71.6a).

        The whole write (every shop + credential of the grant) runs in a savepoint; if it would
        give a ``sandbox_write`` credential a cross-shop collision -- another shop's non-sandbox
        credential carrying its merchant id or cipher, or a ``sandbox_write`` row reaching
        another shop's -- nothing is written and :class:`SandboxCollisionRefused` is raised.
        """
        async with refuse_cross_shop_sandbox_collision(
            self._session,
            operation="oauth_provision",
            log_extra={
                "user_id": str(user_id),
                "tiktok_shop_id": token_data.get("open_id"),
                "capability": capability.value if capability else None,
            },
        ):
            return await self._provision_shops_and_credentials(
                token_data, user_id=user_id, capability=capability, business_id=business_id
            )

    async def _provision_shops_and_credentials(
        self,
        token_data: dict,
        *,
        user_id: uuid.UUID,
        capability: TikTokCapability | None = None,
        business_id: uuid.UUID | None = None,
    ) -> list[Shop]:
        """Single write owner for ``shops`` + ``tiktok_credentials`` (Partner OAuth).

        P101 W2a (contract §2.1): one grant attaches EVERY shop it authorises -- each its own
        ``Shop`` row and its own credential row carrying that shop's ``shop_cipher`` (the same
        tokens and merchant ``open_id`` on each). New shops join ``business_id`` (resolved by the
        services-side caller); with none, the first new shop's business (the
        ``shops_default_business`` trigger names it after that shop) is the one the rest join.
        A reconnect keeps its business. A shop already connected to another account is skipped
        (logged) while the others attach; the connect is refused only when none can.

        The merchant identity is the OAuth ``open_id`` the connect flow returned (P61-G,
        D71.6: nothing configured). The capability is, in order: the one the caller asked for
        (an operator provisioning the ``sandbox_write`` credential), the capability this
        shop's existing credential for this merchant already carries (a re-authorisation
        refreshes the same row, so a reconnected sandbox shop stays ``sandbox_write``), else
        ``seller_connect`` -- what every seller who connects their own shop holds. The
        injected binding verifier then checks which shop the token really reaches.
        """
        open_id = token_data.get("open_id")
        access_token = token_data.get("access_token")
        refresh_token = token_data.get("refresh_token")
        if not open_id or not access_token or not refresh_token:
            raise Unauthorized("Incomplete TikTok token payload")

        targets: Sequence[VerifiedShopCipher | None]
        if isinstance(self._binding_verifier, MultiShopBindingVerifier):
            targets = list(await self._binding_verifier.authorized_shops(access_token=access_token))
        else:
            targets = [None]  # single-shop verifier: the shop is resolved after its capability
        several = len(targets) > 1
        # P101 W2a (migration 132): one lineage for every credential this grant writes, so a
        # refresh of any of them rotates all of them (``credential_refresh``).
        grant_id = uuid.uuid4()
        legacy_cipher = (
            await self._legacy_shop_cipher(open_id=open_id, user_id=user_id) if several else None
        )

        attached: list[Shop] = []
        for target in targets:
            try:
                shop = await self._attach_shop(
                    token_data,
                    open_id=open_id,
                    access_token=access_token,
                    refresh_token=refresh_token,
                    user_id=user_id,
                    capability=capability,
                    business_id=business_id,
                    target=target,
                    shops_in_grant=len(targets),
                    legacy_cipher=legacy_cipher,
                    grant_id=grant_id,
                )
            except ShopClaimedByAnotherAccount:
                if not several:
                    raise
                continue  # logged by `_refuse_claimed_shop`; the grant's other shops attach
            attached.append(shop)
            if business_id is None and several:
                business_id = await self._business_of(shop, user_id=user_id)
        if not attached:
            raise ShopClaimedByAnotherAccount(
                "This TikTok shop is already connected to another account"
            )

        logger.info(
            "tiktok_oauth_completed",
            extra={
                "user_id": str(user_id),
                "shop_id": str(attached[0].id),
                "shops_attached": len(attached),
                "shops_in_grant": len(targets),
            },
        )
        return attached

    async def _attach_shop(
        self,
        token_data: dict,
        *,
        open_id: str,
        access_token: str,
        refresh_token: str,
        user_id: uuid.UUID,
        capability: TikTokCapability | None,
        business_id: uuid.UUID | None,
        target: VerifiedShopCipher | None,
        shops_in_grant: int,
        legacy_cipher: str | None,
        grant_id: uuid.UUID,
    ) -> Shop:
        """One shop of the grant: claim or create it, then write its credential."""
        # A single-shop grant keeps the token's ``seller_name`` (as before); several shops each
        # take the name Get Authorized Shops gives them.
        listed_name = target.shop_name if target is not None and shops_in_grant > 1 else None
        seller_name = listed_name or token_data.get("seller_name", "TikTok Shop")
        shops_repo = ShopsRepo(self._session)
        cred_repo = TikTokCredentialRepo(self._session)

        # P61-I (owner, 2026-10-22): the callback carries no JWT, so the request session has no
        # tenant scope, and on `juli_app` (RLS enforced, ADR-086) both inserts below are refused
        # without one. The owner is the verified-state user (`resolve_seller_connect_owner`),
        # so the shop lookup/insert runs under THAT user's scope, and the credential rows under
        # the (new or existing) shop's scope -- the narrowest scope each table's policy keys on.
        async with with_user_scope(self._session, user_id):
            if target is None:
                shop = await self._claim_or_create_shop(
                    shops_repo,
                    open_id=open_id,
                    seller_name=seller_name,
                    user_id=user_id,
                    business_id=business_id,
                )
            else:
                shop = await self._claim_or_create_grant_shop(
                    shops_repo,
                    open_id=open_id,
                    seller_name=seller_name,
                    user_id=user_id,
                    business_id=business_id,
                    target=target,
                    several=shops_in_grant > 1,
                    legacy_cipher=legacy_cipher,
                )
            await self._session.flush()

        async with with_shop_scope(self._session, shop.id):
            filed_under = await self._write_credentials(
                cred_repo,
                shop,
                token_data=token_data,
                open_id=open_id,
                access_token=access_token,
                refresh_token=refresh_token,
                capability=capability,
                target=target,
                shops_in_grant=shops_in_grant,
                grant_id=grant_id,
            )

        if filed_under is TikTokCapability.SANDBOX_WRITE and shop.kind == "real":
            # P101 W2a: what a shop IS comes from the credential capability it was connected
            # under, never from a shop id. Only real -> sandbox; a sample shop is never touched.
            await self._mark_shop_sandbox(shop, user_id=user_id)
        return shop

    async def _mark_shop_sandbox(self, shop: Shop, *, user_id: uuid.UUID) -> None:
        """``shop.kind`` ``'real'`` -> ``'sandbox'``, under the connecting user's scope.

        On PostgreSQL through migration 145's ``mark_shop_sandbox`` (``juli_app`` holds no UPDATE
        on ``shops.kind``): it changes only a ``'real'`` shop that the scope's user may act on
        (the user-keyed ``shops`` UPDATE policy's predicate), and only to ``'sandbox'``. Elsewhere
        (the unit tests' SQLite) the same write through the ORM. A refusal raises: the old ORM
        UPDATE raised too when the policy matched no row.
        """
        async with with_user_scope(self._session, user_id):
            if self._session.get_bind().dialect.name != "postgresql":
                shop.kind = "sandbox"
                await self._session.flush()
                return
            changed = bool(
                (
                    await self._session.execute(
                        text("SELECT public.mark_shop_sandbox(:shop_id)"), {"shop_id": shop.id}
                    )
                ).scalar_one()
            )
        if not changed:
            raise RuntimeError(f"shop {shop.id} could not be marked sandbox")
        # The write bypassed the ORM; keep the loaded instance in step without dirtying it.
        set_committed_value(shop, "kind", "sandbox")

    async def _business_of(self, shop: Shop, *, user_id: uuid.UUID) -> uuid.UUID | None:
        """The business the first new shop got (from the Postgres trigger), for its siblings."""
        if shop.business_id is not None:
            return shop.business_id
        async with with_user_scope(self._session, user_id):
            await self._session.refresh(shop, attribute_names=["business_id"])
        return shop.business_id

    async def _legacy_shop_cipher(self, *, open_id: str, user_id: uuid.UUID) -> str | None:
        """The cipher of this user's pre-P68 shop keyed by ``open_id`` (no numeric id yet).

        A multi-shop grant can only re-claim such a row for the shop whose cipher it already
        holds -- with several shops, ``open_id`` alone no longer says which one it is.
        """
        async with with_user_scope(self._session, user_id):
            legacy = await ShopsRepo(self._session).get_by_tiktok_id(open_id)
        if (
            legacy is None
            or legacy.tiktok_shop_id != open_id
            or legacy.user_id != user_id
            or legacy.tiktok_numeric_shop_id is not None
        ):
            return None
        async with with_shop_scope(self._session, legacy.id):
            return (
                await self._session.execute(
                    select(TikTokCredential.shop_cipher)
                    .where(
                        TikTokCredential.shop_id == legacy.id,
                        TikTokCredential.shop_cipher.is_not(None),
                    )
                    .order_by(TikTokCredential.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

    async def _claim_or_create_shop(
        self,
        shops_repo: ShopsRepo,
        *,
        open_id: str,
        seller_name: str,
        user_id: uuid.UUID,
        business_id: uuid.UUID | None = None,
    ) -> Shop:
        """The connecting user's shop for ``open_id``: reconnect it, or create it.

        Runs under the owner's USER scope, where a shop owned by ANOTHER account is invisible
        (``shops_select_public`` is keyed on the user). So "already connected to another
        account" is no longer a lookup result: the insert hits the unique constraint on
        ``shops.tiktok_shop_id`` and that violation is translated back into the same error.
        """
        existing = await shops_repo.get_by_tiktok_id(open_id)
        if existing and existing.user_id == user_id:
            # P16 (D25.13): a shop paused by a deauthorization or by Juli Ops
            # "Huỷ kết nối" resumes when its seller reconnects.
            existing.is_active = True
            return existing
        if existing:
            self._refuse_claimed_shop(open_id, user_id)
        return await self._create_shop(
            shops_repo,
            key=open_id,
            seller_name=seller_name,
            user_id=user_id,
            business_id=business_id,
        )

    async def _claim_or_create_grant_shop(
        self,
        shops_repo: ShopsRepo,
        *,
        open_id: str,
        seller_name: str,
        user_id: uuid.UUID,
        business_id: uuid.UUID | None,
        target: VerifiedShopCipher,
        several: bool,
        legacy_cipher: str | None,
    ) -> Shop:
        """The user's shop for one shop of a grant, found by TikTok's numeric shop id (P101 W2a).

        Order: (1) a shop already holding the numeric id (any connect key) -- reconnect it when
        it is this user's, refuse when it is not; (2) TikTok says another, invisible account
        holds that id (the scope-free resolver) -- refuse; (3) this user's pre-P68 row keyed by
        ``open_id`` with no numeric id -- reconnect it (for several shops: only the one whose
        cipher it holds; a single-shop grant reconnects it whatever its numeric id, as before);
        (4) create. The connect key of a new shop is ``open_id`` for a
        single-shop grant (as before), else ``{open_id}:{numeric id}`` so siblings stay unique.
        """
        numeric_id = target.tiktok_shop_id
        if numeric_id:
            existing = await shops_repo.get_by_tiktok_id(numeric_id)
            if existing is not None:
                if existing.user_id != user_id:
                    self._refuse_claimed_shop(numeric_id, user_id)
                existing.is_active = True
                return existing
            if await shops_repo.resolve_id_by_tiktok_key(numeric_id) is not None:
                self._refuse_claimed_shop(numeric_id, user_id)
        elif several:
            raise Unauthorized("TikTok returned an authorized shop with no shop id")

        legacy = await shops_repo.get_by_tiktok_id(open_id)
        if legacy is not None and legacy.tiktok_shop_id != open_id:
            legacy = None
        if legacy is not None and (not several or legacy.tiktok_numeric_shop_id is None):
            # A single-shop grant keeps the pre-P101 rule: the ``open_id`` row is this shop.
            if legacy.user_id != user_id:
                self._refuse_claimed_shop(open_id, user_id)
            if not several or (legacy_cipher is not None and legacy_cipher == str(target)):
                legacy.is_active = True
                return legacy
        key = open_id if legacy is None and not several else f"{open_id}:{numeric_id}"
        return await self._create_shop(
            shops_repo,
            key=key,
            seller_name=seller_name,
            user_id=user_id,
            business_id=business_id,
        )

    async def _create_shop(
        self,
        shops_repo: ShopsRepo,
        *,
        key: str,
        seller_name: str,
        user_id: uuid.UUID,
        business_id: uuid.UUID | None,
    ) -> Shop:
        try:
            # Savepoint: the unique violation must not poison the caller's transaction.
            async with self._session.begin_nested():
                return await shops_repo.create(
                    user_id=user_id,
                    shop_name=seller_name,
                    tiktok_shop_id=key,
                    business_id=business_id,
                )
        except IntegrityError as exc:
            if "tiktok_shop_id" not in str(exc.orig):
                raise
            raced = await shops_repo.get_by_tiktok_id(key)
            if raced is not None and raced.user_id == user_id:
                raced.is_active = True
                return raced
            self._refuse_claimed_shop(key, user_id)

    @staticmethod
    def _refuse_claimed_shop(open_id: str, user_id: uuid.UUID) -> NoReturn:
        logger.warning(
            "tiktok_shop_already_claimed",
            extra={
                "tiktok_shop_id": open_id,
                "user_id": str(user_id),
            },
        )
        raise ShopClaimedByAnotherAccount(
            "This TikTok shop is already connected to another account"
        )

    async def _write_credentials(
        self,
        cred_repo: TikTokCredentialRepo,
        shop: Shop,
        *,
        token_data: dict,
        open_id: str,
        access_token: str,
        refresh_token: str,
        capability: TikTokCapability | None,
        target: VerifiedShopCipher | None = None,
        shops_in_grant: int = 1,
        grant_id: uuid.UUID | None = None,
    ) -> TikTokCapability:
        """Create or refresh the shop's credential row, under the shop's scope.

        Returns the capability the row is filed under (the shop's ``kind`` follows it).
        """
        expires_at = access_token_expires_at(token_data.get("access_token_expire_in"))
        merchant_authorization_id = open_id
        if capability is None:
            existing_capability = (
                await self._session.execute(
                    select(TikTokCredential.capability)
                    .where(
                        TikTokCredential.shop_id == shop.id,
                        TikTokCredential.merchant_authorization_id == merchant_authorization_id,
                        TikTokCredential.capability.is_not(None),
                    )
                    .order_by(TikTokCredential.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            capability = (
                TikTokCapability(existing_capability)
                if existing_capability
                else TikTokCapability.SELLER_CONNECT
            )
        if capability is not TikTokCapability.SANDBOX_WRITE:
            # D73 (owner, 2026-10-22): the sandbox shop keeps ONLY its `sandbox_write` row. A
            # seller OAuth must not mint a `seller_connect` (or any other non-sandbox)
            # credential for a shop that already holds one -- same shop included (tightens
            # P61-H). The shop's own rows are visible under its scope; the refusal is the
            # generic connect error and the surrounding savepoint leaves nothing written.
            holds_sandbox = (
                await self._session.execute(
                    select(TikTokCredential.id)
                    .where(
                        TikTokCredential.shop_id == shop.id,
                        TikTokCredential.capability == TikTokCapability.SANDBOX_WRITE.value,
                    )
                    .limit(1)
                )
            ).first()
            if holds_sandbox is not None:
                logger.warning(
                    "tiktok_oauth_refused_shop_holds_sandbox_write",
                    extra={"shop_id": str(shop.id), "capability": capability.value},
                )
                raise SandboxCollisionRefused(frozenset({shop.id}))
        scopes = token_data.get("scopes")
        if scopes is None and token_data.get("granted_scopes") is not None:
            granted = token_data.get("granted_scopes")
            if isinstance(granted, list):
                scopes = ",".join(str(scope) for scope in granted)
            else:
                scopes = str(granted)

        # Issue #1200: ask the vendor which shop this token actually reaches,
        # and refuse the write if that disagrees with the capability it is being
        # filed under. Before this, the capability was asserted by a column and
        # verified by nothing -- a production token filed as `sandbox_write`
        # passed every guard (observed 2026-08-18). Runs BEFORE any write, so a
        # mislabelled credential is never persisted even briefly.
        if target is None:
            verified: str = await self._binding_verifier(
                self._session, capability=capability, access_token=access_token
            )
        else:
            # P101 W2a: the grant's shop list was read once; each shop's cipher is checked
            # against the capability it is filed under (a governed capability reaching several
            # shops is refused, exactly as the single-shop lookup refused it).
            multi = self._binding_verifier
            if not isinstance(multi, MultiShopBindingVerifier):
                raise TypeError("a grant shop needs a multi-shop binding verifier")
            await multi.verify_shop(
                self._session,
                capability=capability,
                shop_cipher=str(target),
                shops_in_grant=shops_in_grant,
            )
            verified = target
        # Stored as a plain str; the numeric shop id (P68, E11) rides on the subclass.
        verified_cipher = str(verified)
        numeric_shop_id = (
            verified.tiktok_shop_id if isinstance(verified, VerifiedShopCipher) else None
        )

        try:
            # P101 W2a: keyed by shop too -- sibling shops of one grant share the merchant id.
            existing_cred = await cred_repo.get_by_shop_and_merchant(
                shop.id,
                merchant_authorization_id,
                capability,
            )
            await cred_repo.update_tokens(
                credential_id=existing_cred.id,
                access_token=access_token,
                refresh_token=refresh_token,
                token_expires_at=expires_at,
            )
            # The verified cipher is the binding; record it on the row so the
            # next write's distinctness/TOFU check has something to compare to.
            existing_cred.shop_cipher = verified_cipher
            # Issue #1714: a re-authorisation is exactly when the granted scope
            # list changes (the seller approved a newly requested scope, or
            # revoked one) -- the create branch below has always persisted
            # `scopes`, but this update branch dropped it, so a shop that
            # re-authorised kept whatever stale (often empty/None) scope list
            # its first `create` wrote. Assigning here, same as `shop_cipher`
            # above, relies on the caller's flush/commit to persist it.
            existing_cred.scopes = scopes
            # P16 (D25.13): fresh tokens end a "needs_reauth" state (an expired
            # authorization, or a Juli Ops disconnect) -- reconnecting resumes.
            existing_cred.status = "active"
            existing_cred.last_refresh_error = None
            # P101 W2a: the row now holds THIS grant's tokens, so it joins this grant's lineage.
            existing_cred.grant_id = grant_id
        except NotFound:
            await cred_repo.create(
                shop_id=shop.id,
                access_token=access_token,
                refresh_token=refresh_token,
                token_expires_at=expires_at,
                scopes=scopes,
                merchant_authorization_id=merchant_authorization_id,
                capability=capability.value,
                shop_cipher=verified_cipher,
                grant_id=grant_id,
            )
        await self._record_numeric_shop_id(shop, numeric_shop_id)
        return capability

    async def _record_numeric_shop_id(self, shop: Shop, numeric_shop_id: str | None) -> None:
        """Persist TikTok's numeric shop id beside the connect identifier (P68, E11).

        Webhooks name the shop by this id; without it every order webhook for the shop is
        DLQ'd as an unknown shop. Runs under the shop's scope (the caller's), so it goes
        through ``ShopsRepo.record_tiktok_numeric_shop_id``. A verifier that returned no id
        leaves the column for the poll's lazy fill.
        """
        if not numeric_shop_id:
            logger.warning(
                "tiktok_numeric_shop_id_missing_on_connect",
                extra={"shop_id": str(shop.id)},
            )
            return
        await ShopsRepo(self._session).record_tiktok_numeric_shop_id(shop.id, numeric_shop_id)

    async def refresh_tokens(self, shop_id: uuid.UUID) -> TikTokCredential:
        """Proactively refresh tokens if within REFRESH_BUFFER of expiry.

        Thin wrapper over ``credential_refresh.refresh_credential`` (ADR-081
        decision 4) -- kept exactly as ADR-081 specifies so the pre-#1231
        call sites (``orchestrate.py``, ``targeted_fetch_executor.py``) keep
        raising on refresh failure precisely as before, until W4-3 moves them
        onto the resolver directly ("nothing outside this slice breaks").
        """
        cred_repo = TikTokCredentialRepo(self._session)
        credential = await cred_repo.get_by_shop(shop_id)
        outcome = await refresh_credential(self._session, credential.id, auth=self._tiktok_auth)
        return _unwrap_for_legacy_caller(outcome)

    async def refresh_merchant_tokens(
        self,
        merchant_authorization_id: str,
        capability: TikTokCapability | str,
    ) -> TikTokCredential:
        """Refresh tokens for a merchant authorization ID + capability pair.

        Thin wrapper -- see ``refresh_tokens`` docstring.
        """
        cred_repo = TikTokCredentialRepo(self._session)
        credential = await cred_repo.get_by_merchant(merchant_authorization_id, capability)
        outcome = await refresh_credential(self._session, credential.id, auth=self._tiktok_auth)
        return _unwrap_for_legacy_caller(outcome)

    def _build_state(self, user_id: uuid.UUID) -> str:
        """Mint the signed seller-connect state (see ``core.security.oauth_state``).

        Delegates rather than re-implementing: this module and
        ``services/tiktok/oauth.py`` had two copies of the same HMAC
        construction, and #1970's TTL + flow binding had to land in both to
        mean anything.
        """
        return mint_oauth_state(
            user_id,
            secret=self._app_secret,
            flow=SELLER_CONNECT_FLOW,
        )

    def _verify_state(self, state: str) -> uuid.UUID:
        """Verify the signed state and return the user id it names."""
        return verify_oauth_state(
            state,
            secret=self._app_secret,
            expected_flow=SELLER_CONNECT_FLOW,
        ).user_id
