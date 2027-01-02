"""TikTok OAuth credentials and per-endpoint sync cursors.

Tokens are encrypted at rest (``database.token_crypto``). Every method that
hands a credential back first calls :func:`_hydrate_decrypted_tokens`, which
exposes the plaintext to the caller *without* dirtying the ORM columns -- so a
later ``flush()`` cannot accidentally write plaintext over the ciphertext.

Layering note: this module imports ``integrations.tiktok`` for
:class:`TikTokCapability`. That edge is
outside the ``repositories -> {models, database}`` matrix in
``.importlinter.toml`` and is carried in the import-boundary baseline on
purpose: the enum is the value domain of the ``capability`` column. There is
no configured merchant map any more (P61-G, D71.6): a credential's merchant is
the row's own ``merchant_authorization_id``. Moving the enum under ``models``
would retire the entry.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm.attributes import set_committed_value

from juli_backend.database.exceptions import NotFound
from juli_backend.database.token_crypto import decrypt_token, encrypt_token
from juli_backend.integrations.tiktok import TikTokCapability
from juli_backend.models.models import TikTokCredential, TikTokSyncState
from juli_backend.models.tiktok import DEAUTHORISED_ERROR as DEAUTHORISED_ERROR  # re-export
from juli_backend.repositories._base import SessionRepo, utc_now_naive

NEEDS_REAUTH = "needs_reauth"


def _hydrate_decrypted_tokens(credential: TikTokCredential) -> TikTokCredential:
    """Expose plaintext tokens to the caller without marking the columns dirty."""
    set_committed_value(credential, "access_token", decrypt_token(credential.access_token))
    set_committed_value(credential, "refresh_token", decrypt_token(credential.refresh_token))
    return credential


def _capability_value(capability: TikTokCapability | str) -> str:
    return capability.value if isinstance(capability, TikTokCapability) else capability


def parse_granted_scopes(scopes: str | None) -> frozenset[str]:
    """Parse the stored comma-separated scope list into a set of scope names.

    ``None``, ``""``, and a string of only commas/whitespace all parse to the
    empty set -- there is deliberately no distinct "unknown" value. See
    :meth:`TikTokCredentialRepo.has_scope` for why an empty set means "not
    granted" rather than "unknown".
    """
    if not scopes:
        return frozenset()
    return frozenset(scope.strip() for scope in scopes.split(",") if scope.strip())


class TikTokCredentialRepo(SessionRepo):
    async def create(
        self,
        shop_id: uuid.UUID,
        access_token: str,
        refresh_token: str,
        token_expires_at: datetime,
        scopes: str | None = None,
        *,
        merchant_authorization_id: str | None = None,
        capability: str | None = None,
        shop_cipher: str | None = None,
        grant_id: uuid.UUID | None = None,
    ) -> TikTokCredential:
        credential = TikTokCredential(
            id=uuid.uuid4(),
            shop_id=shop_id,
            merchant_authorization_id=merchant_authorization_id,
            capability=capability,
            shop_cipher=shop_cipher,
            grant_id=grant_id,
            access_token=encrypt_token(access_token),
            refresh_token=encrypt_token(refresh_token),
            token_expires_at=token_expires_at,
            scopes=scopes,
        )
        return _hydrate_decrypted_tokens(await self._add(credential))

    # -- reads (newest credential wins) -------------------------------------

    async def get_by_merchant(
        self,
        merchant_authorization_id: str,
        capability: TikTokCapability | str,
    ) -> TikTokCredential:
        """Newest credential for a merchant authorization id + capability pair.

        The pair is matched exactly on the stored columns: a merchant asked for
        under a capability its row does not carry is :class:`NotFound`, so a
        cross-capability lookup can never return a row (#1234).
        """
        capability_value = _capability_value(capability)
        missing = NotFound(
            f"No credentials for merchant {merchant_authorization_id} "
            f"with capability {capability_value}"
        )
        return await self._newest(
            TikTokCredential.merchant_authorization_id == merchant_authorization_id,
            TikTokCredential.capability == capability_value,
            missing=missing,
        )

    async def get_by_shop_and_merchant(
        self,
        shop_id: uuid.UUID,
        merchant_authorization_id: str,
        capability: TikTokCapability | str,
    ) -> TikTokCredential:
        """Newest credential of ``shop_id`` for a merchant + capability (P101 W2a).

        One grant now writes a row per authorised shop, all carrying the same merchant id, so
        the merchant + capability pair alone no longer names one row.
        """
        capability_value = _capability_value(capability)
        return await self._newest(
            TikTokCredential.shop_id == shop_id,
            TikTokCredential.merchant_authorization_id == merchant_authorization_id,
            TikTokCredential.capability == capability_value,
            missing=NotFound(
                f"No credentials for shop {shop_id}, merchant {merchant_authorization_id} "
                f"with capability {capability_value}"
            ),
        )

    async def get_by_shop_and_capability(
        self,
        shop_id: uuid.UUID,
        capability: TikTokCapability | str,
    ) -> TikTokCredential:
        capability_value = _capability_value(capability)
        return await self._newest(
            TikTokCredential.shop_id == shop_id,
            TikTokCredential.capability == capability_value,
            missing=NotFound(
                f"No credentials found for shop {shop_id} with capability {capability_value}"
            ),
        )

    async def get_by_shop(self, shop_id: uuid.UUID) -> TikTokCredential:
        return await self._newest(
            TikTokCredential.shop_id == shop_id,
            missing=NotFound(f"No credentials found for shop {shop_id}"),
        )

    async def has_scope(self, shop_id: uuid.UUID, scope: str) -> bool:
        """Whether the shop's current credential was granted ``scope``.

        Fails closed. A credential whose ``scopes`` column is empty or NULL --
        every shop that authorised before #1714 persisted the update-branch
        scope list, and any credential row a caller manages to seed without
        scope data -- reports every scope as **not granted**, never
        "unknown". The alternative (treating an absent record as a grant, or
        surfacing a third "unknown" state a caller must remember to handle)
        is exactly how a scope checker becomes worse than none at all: a
        scoped vendor call would go out with no evidence TikTok ever approved
        it, and the one caller who checked would be the one who got it wrong.
        A shop that needs to prove a scope it authorised before this landed
        re-authorises once (Partner Center enabled the scopes 2026-09-07,
        per issue #1714) and the normal update-branch write covers it from
        then on.

        Raises :class:`NotFound` when the shop has no credential row at all
        -- that is a different condition ("not connected") than "connected
        but this scope is missing", and callers that care about the
        distinction should not have it collapsed into a bare ``False``.
        """
        credential = await self.get_by_shop(shop_id)
        return scope in parse_granted_scopes(credential.scopes)

    async def _newest(self, *criteria: Any, missing: NotFound) -> TikTokCredential:
        stmt = (
            select(TikTokCredential)
            .where(*criteria)
            .order_by(TikTokCredential.created_at.desc())
            .limit(1)
        )
        credential = await self._one_or_none(stmt)
        if credential is None:
            raise missing
        return _hydrate_decrypted_tokens(credential)

    async def list_expiring_within(
        self,
        window: timedelta,
        *,
        now: datetime | None = None,
    ) -> list[TikTokCredential]:
        """Credentials whose access token expires within ``window`` of ``now``.

        This is the refresh beat's scan predicate (ADR-081 decisions 2/7/9).
        Rows already flagged ``needs_reauth`` are excluded even when inside the
        window: a terminal credential is not retried by the warm-keeping beat,
        only revived by the reactive layer.
        """
        cutoff = (now if now is not None else utc_now_naive()) + window
        stmt = (
            select(TikTokCredential)
            .where(
                TikTokCredential.token_expires_at <= cutoff,
                TikTokCredential.status != NEEDS_REAUTH,
            )
            .order_by(TikTokCredential.token_expires_at.asc())
        )
        return [_hydrate_decrypted_tokens(row) for row in await self._all(stmt)]

    # -- writes -------------------------------------------------------------

    async def update_tokens(
        self,
        credential_id: uuid.UUID,
        access_token: str,
        refresh_token: str,
        token_expires_at: datetime,
    ) -> TikTokCredential:
        credential = await self._require(credential_id)
        self._set_token_triad(credential, access_token, refresh_token, token_expires_at)
        await self._session.flush()
        return _hydrate_decrypted_tokens(credential)

    async def mark_refreshed(
        self,
        credential_id: uuid.UUID,
        access_token: str,
        refresh_token: str,
        token_expires_at: datetime,
        refresh_token_expires_at: datetime | None = None,
        scopes: str | None = None,
    ) -> TikTokCredential:
        """Persist a successful rotation and its health signal (ADR-081 decisions 4/7).

        P16 (D25.15): ``scopes`` -- the grant the refresh response reported --
        replaces the stored list when given; ``None`` leaves it untouched.

        Beyond the token triad: ``last_refreshed_at`` is stamped, ``refresh_count``
        goes up by exactly one, and ``last_refresh_error`` is cleared -- a
        credential that was flagged and has since refreshed carries no stale
        error. ``refresh_token_expires_at`` is only written when supplied; the
        vendor rarely sends it, and omitting it must not clobber a value we
        captured earlier.
        """
        credential = await self._require(credential_id)
        self._set_token_triad(credential, access_token, refresh_token, token_expires_at)
        credential.last_refreshed_at = utc_now_naive()
        credential.refresh_count = credential.refresh_count + 1
        credential.last_refresh_error = None
        if refresh_token_expires_at is not None:
            credential.refresh_token_expires_at = refresh_token_expires_at
        if scopes is not None:
            credential.scopes = scopes
        await self._session.flush()
        return _hydrate_decrypted_tokens(credential)

    async def mark_needs_reauth(self, credential_id: uuid.UUID, error: str) -> TikTokCredential:
        """Flip a credential terminal, keeping its last-known-good tokens (ADR-081).

        Only ``status`` and ``last_refresh_error`` change. The tokens stay so an
        operator can diagnose without SSH; the refresh layers simply stop
        trusting them.
        """
        credential = await self._require(credential_id)
        credential.status = NEEDS_REAUTH
        credential.last_refresh_error = error
        await self._session.flush()
        return _hydrate_decrypted_tokens(credential)

    async def mark_shop_needs_reauth(self, shop_id: uuid.UUID, error: str) -> int:
        """``mark_needs_reauth`` for every credential of the shop; returns how many.

        The deauthorization webhook names a shop, not a credential. Tokens stay (ADR-081);
        a shop with no credential row marks nothing.
        """
        credentials = await self._all(
            select(TikTokCredential).where(TikTokCredential.shop_id == shop_id)
        )
        for credential in credentials:
            await self.mark_needs_reauth(credential.id, error)
        return len(credentials)

    async def set_shop_cipher(self, credential_id: uuid.UUID, shop_cipher: str) -> None:
        """Record the vendor-verified ``shop_cipher`` (P58-B). Only that column changes."""
        credential = await self._require(credential_id)
        credential.shop_cipher = shop_cipher
        await self._session.flush()

    async def _require(self, credential_id: uuid.UUID) -> TikTokCredential:
        credential = await self._session.get(TikTokCredential, credential_id)
        if credential is None:
            raise NotFound(f"Credential {credential_id} not found")
        return credential

    @staticmethod
    def _set_token_triad(
        credential: TikTokCredential,
        access_token: str,
        refresh_token: str,
        token_expires_at: datetime,
    ) -> None:
        credential.access_token = encrypt_token(access_token)
        credential.refresh_token = encrypt_token(refresh_token)
        credential.token_expires_at = token_expires_at


# Sync-state dictionary key <-> TikTok endpoint. The dictionary shape is what
# the polling layer passes around; the endpoint name is what the table stores.
# LIVE endpoints A-26..A-29 are intentionally absent (#424).
_ENDPOINT_STATE_KEYS: dict[str, str] = {
    "orders": "orders_last_update_time",
    "products": "products_last_update_time",
    "returns": "returns_last_update_time",
    "inventory": "inventory_last_sync_at",
    "shop_sku_performance": "shop_sku_performance_last_sync_at",
    "shop_product_performance": "shop_product_performance_last_sync_at",
    "shop_performance": "shop_performance_last_sync_at",
    "shop_performance_per_hour": "shop_performance_per_hour_last_sync_at",
    "bestselling_products": "bestselling_products_last_sync_at",
    "bestselling_videos": "bestselling_videos_last_sync_at",
    "promotion_activity": "promotion_activity_last_sync_at",
    # W3: the one 90-day re-read of the A-34 channel blocks (``polling.analytics_range``);
    # the value is the ordinal of the oldest day re-read, not a timestamp.
    "shop_product_blocks_reread": "shop_product_blocks_reread_through",
    # ETL-B17 C1 (Q192 a): where the per-product A-33 read hit TikTok's look-back window
    # (``polling.analytics_range.A33_LOOKBACK_STATE_KEY``); a date ordinal, not a timestamp.
    "shop_product_detail_lookback": "shop_product_detail_lookback_ended_before",
}
_STATE_KEY_ENDPOINTS = {state_key: endpoint for endpoint, state_key in _ENDPOINT_STATE_KEYS.items()}

#: Poll-step name (`SyncOutcome.resource`) -> the endpoint row its verdict
#: describes (#1950 criterion 4).
#:
#: The four search steps each own exactly one endpoint, so the mapping is
#: identity and the verdict is precise.
#:
#: `sync_analytics` is deliberately NOT fanned out over the seven analytics
#: endpoints, and this is the second design it had. Fanning out wrote one
#: verdict to all seven, which looked like a fair over-approximation until
#: `test_repoll_is_idempotent_and_does_not_corrupt_sync_state` (integration)
#: showed what it actually does: a replay poll carries no
#: `promotion_activity_ids`, so A-25 never runs -- and the fan-out stamped
#: `promotion_activity` with `last_outcome='ok'` and a `last_success_at`.
#: A recorded success for an endpoint that never executed is precisely the
#: comfortable-looking lie this issue exists to remove, and it would have
#: poisoned the one query criterion 4 is for (`last_success_at IS NULL`).
#:
#: So the verdict is recorded at the granularity the step actually reports at:
#: one `analytics` row. `_ENDPOINT_STATE_KEYS` has no `analytics` key, so
#: `load` ignores that row and no cursor is affected. What is lost is a
#: per-endpoint answer for analytics -- which `sync_analytics` never had to
#: give, so recording one would have been invention rather than measurement.
_OUTCOME_ENDPOINTS: dict[str, tuple[str, ...]] = {
    "orders": ("orders",),
    "products": ("products",),
    "returns": ("returns",),
    "inventory": ("inventory",),
    "analytics": ("analytics",),
}

#: Every endpoint the poll cycle writes an outcome for (``record_outcomes``). Other rows of
#: ``tiktok_sync_state`` are cursor-only rows of other jobs: no outcome, no success time. The
#: Ops freshness alert judges only these (GAP-freshness-api-cursor-rows).
OUTCOME_ENDPOINTS: frozenset[str] = frozenset(
    endpoint for endpoints in _OUTCOME_ENDPOINTS.values() for endpoint in endpoints
)

OUTCOME_OK = "ok"
OUTCOME_SKIPPED = "skipped"
OUTCOME_DROPPED = "dropped"
OUTCOME_FAILED = "failed"

#: `tiktok_sync_state.last_error` is VARCHAR(500); `SyncOutcome.error` is already
#: bounded to 200 by `_describe`, and this is the column's own guard so a widened
#: bound upstream cannot turn a poll failure into a `StringDataRightTruncation`
#: raised from the code path that records poll failures.
_LAST_ERROR_LIMIT = 500


def _outcome_verdict(outcome: Any) -> str:
    """One word for what a step did, ordered most-specific first."""
    if outcome.skipped:
        return OUTCOME_SKIPPED
    if outcome.dropped_everything:
        return OUTCOME_DROPPED
    if not outcome.ok:
        return OUTCOME_FAILED
    return OUTCOME_OK


class TikTokSyncStateRepo(SessionRepo):
    """Incremental sync cursors, one row per ``(shop, endpoint)``."""

    async def load(self, shop_id: uuid.UUID) -> dict[str, Any]:
        """Return ``{state_key: last_update_time}`` for every known endpoint with a row."""
        rows = await self._all(select(TikTokSyncState).where(TikTokSyncState.shop_id == shop_id))
        state: dict[str, Any] = {}
        for row in rows:
            state_key = _ENDPOINT_STATE_KEYS.get(row.endpoint)
            if state_key is not None:
                state[state_key] = row.last_update_time
        return state

    async def save(self, shop_id: uuid.UUID, sync_state: dict[str, Any]) -> None:
        """Write the non-null cursors in ``sync_state``; unknown keys are ignored."""
        cursors = {
            _STATE_KEY_ENDPOINTS[state_key]: int(last_update_time)
            for state_key, last_update_time in sync_state.items()
            if state_key in _STATE_KEY_ENDPOINTS and last_update_time is not None
        }
        if not cursors:
            return

        existing_rows = await self._all(
            select(TikTokSyncState).where(
                TikTokSyncState.shop_id == shop_id,
                TikTokSyncState.endpoint.in_(cursors),
            )
        )
        existing = {row.endpoint: row for row in existing_rows}
        for endpoint, last_update_time in cursors.items():
            row = existing.get(endpoint)
            if row is None:
                self._session.add(
                    TikTokSyncState(
                        id=uuid.uuid4(),
                        shop_id=shop_id,
                        endpoint=endpoint,
                        last_update_time=last_update_time,
                    )
                )
            else:
                row.last_update_time = last_update_time
        await self._session.flush()

    async def record_outcomes(self, shop_id: uuid.UUID, outcomes: Sequence[Any]) -> None:
        """Write each step's last verdict onto the endpoints it covers (#1950).

        Unlike ``save``, this INSERTS a row for an endpoint that has never had a
        cursor. That is the point: the two production bugs this issue exists to
        prevent were invisible because "never succeeded" and "no row yet" were
        the same observation. A row whose ``last_outcome`` is ``failed`` and
        whose ``last_success_at`` is NULL says the first thing out loud.

        ``last_success_at`` is only ever advanced, never cleared, so the answer
        to "did this endpoint EVER work" survives the next failure.

        Takes ``Sequence[Any]`` rather than ``Sequence[SyncOutcome]`` because
        ``SyncOutcome`` lives in ``workers/services/polling`` and the repository
        layer does not import the worker layer. The attributes read here --
        ``resource``, ``fetched``, ``persisted``, ``skipped``,
        ``dropped_everything``, ``ok``, ``error`` -- are the whole contract.
        """
        recorded_at = utc_now_naive()
        per_endpoint: dict[str, Any] = {}
        for outcome in outcomes:
            for endpoint in _OUTCOME_ENDPOINTS.get(outcome.resource, ()):
                per_endpoint[endpoint] = outcome
        if not per_endpoint:
            return

        existing_rows = await self._all(
            select(TikTokSyncState).where(
                TikTokSyncState.shop_id == shop_id,
                TikTokSyncState.endpoint.in_(per_endpoint),
            )
        )
        existing = {row.endpoint: row for row in existing_rows}
        for endpoint, outcome in per_endpoint.items():
            verdict = _outcome_verdict(outcome)
            row = existing.get(endpoint)
            if row is None:
                row = TikTokSyncState(
                    id=uuid.uuid4(),
                    shop_id=shop_id,
                    endpoint=endpoint,
                    last_update_time=0,
                )
                self._session.add(row)
            row.last_outcome = verdict
            row.last_outcome_at = recorded_at
            row.last_fetched = int(outcome.fetched)
            row.last_persisted = int(outcome.persisted)
            row.last_error = (outcome.error or None) and str(outcome.error)[:_LAST_ERROR_LIMIT]
            if verdict == OUTCOME_OK:
                row.last_success_at = recorded_at
        await self._session.flush()


__all__ = [
    "NEEDS_REAUTH",
    "OUTCOME_ENDPOINTS",
    "OUTCOME_DROPPED",
    "OUTCOME_FAILED",
    "OUTCOME_OK",
    "OUTCOME_SKIPPED",
    "TikTokCredentialRepo",
    "TikTokSyncStateRepo",
    "parse_granted_scopes",
]
