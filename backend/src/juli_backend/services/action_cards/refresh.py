"""Manual refresh pipeline: optional poll → scoring → persist → emission budget — ADR-021, #1289.

As of #1289, the pipeline applies the emission/surfacing budget (emission_budget.py)
immediately after persisting scoring results, on the same refresh run — matching the
continuous-trigger path (cdp_speed.decision_rules_scoring_stage). This ensures
manually-refreshed shops' cards surface properly in the public Demo API
(GET /v1/demo/decisions, which gates on surfaced_at IS NOT NULL).
"""

from __future__ import annotations

import logging
import os
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.database.tenant_context import reapply_shop_scope
from juli_backend.models.models import ActionCard
from juli_backend.services.action_cards.emission_budget import apply_emission_budget
from juli_backend.services.action_cards.persist import persist_scoring_result
from juli_backend.services.scoring.pipeline import run_daily_scoring_for_shop
from juli_backend.services.tiktok import make_binding_verifier

logger = logging.getLogger(__name__)


def _poll_env_ready() -> dict[str, str] | None:
    """Return poll env vars when client shop A poll prerequisites are configured."""
    values = {
        "app_key": os.getenv("TIKTOK_APP_KEY", "").strip(),
        "app_secret": os.getenv("TIKTOK_APP_SECRET", "").strip(),
        "redirect_uri": os.getenv("TIKTOK_REDIRECT_URI", "").strip(),
        "redis_url": os.getenv("REDIS_URL", "").strip(),
    }
    if not all(values.values()):
        return None
    return values


async def maybe_poll_tiktok_data(session: AsyncSession, shop_id: uuid.UUID) -> None:
    """Poll THIS shop's own TikTok data when TikTok + Redis env is configured.

    #1995. Before this, the function resolved one globally-configured merchant
    and returned `None` for every other shop -- so a connecting seller was
    scored over an empty database with no error anywhere. ADR-103 d.11: a seller
    who connected and got nothing is a bug, never a quiet zero.

    Two things it must not do, both of which it used to:

    - it must not compare the resolved credential's `shop_id` against
      `shop_id` and return on a mismatch. The resolver is keyed on the shop
      now, so a mismatch is not a "this is someone else's shop, skip" -- it
      cannot happen, and `_assert_pollable_read_credential` raises if it ever
      does.
    - it must not wrap the resolve in `except Exception`. That handler caught
      `NoReadCredentialForShop` and turned it back into the silent skip #1365
      exists to remove -- one line after the loud error was introduced, and
      with every test still passing. **There is no try/except here on purpose.**
      `tests/unit/test_per_shop_poll_consumer.py` pins both the behaviour
      (the error reaches the caller) and the shape (no `except` handler in this
      function's AST), because a behavioural test alone cannot see a handler
      that is added back later one layer up.

    The missing-env branch still returns, and still must: an unconfigured
    deployment has no TikTok integration at all, which is a deployment state,
    not a claim about this shop's data.
    """
    env = _poll_env_ready()
    if env is None:
        logger.info(
            "action_card_refresh_poll_skipped",
            extra={
                "shop_id": str(shop_id),
                "reason": "missing_tiktok_or_redis_env",
            },
        )
        return

    from juli_backend.services.reviewer import reviewer_work_allowed

    if not await reviewer_work_allowed(session, shop_id):
        # batch-1201 s4 (#174): a reviewer's refresh of any shop but Juli's writable sandbox
        # scores from Juli's rows; no TikTok credential is resolved or refreshed.
        logger.info(
            "action_card_refresh_poll_skipped",
            extra={"shop_id": str(shop_id), "reason": "reviewer_off_sandbox"},
        )
        return

    from juli_backend.core.security import resolve_read_credential_for_shop

    # NO try/except. `NoReadCredentialForShop` propagates to the caller.
    #
    # Resolved here rather than left entirely to `run_client_shop_a_poll_cycle` so the
    # refusal lands BEFORE a Redis connection, an OAuth service and an ETL
    # consumer are constructed for a poll that cannot happen. The cycle resolves
    # again through the same shop-keyed resolver, so the two cannot disagree
    # about whose credential is used, and `_lazy_refresh`'s freshness guard
    # means the second resolve issues no extra vendor call.
    credential = await resolve_read_credential_for_shop(session, shop_id)
    logger.info(
        "action_card_refresh_poll_credential_resolved",
        extra={
            "shop_id": str(shop_id),
            "capability": credential.capability,
        },
    )

    import redis

    from juli_backend.core.security.tiktok_oauth import TikTokOAuthService
    from juli_backend.integrations.tiktok import RateLimiter, TikTokAuth
    from juli_backend.services.etl.consumer import EtlConsumer
    from juli_backend.services.ingest_dispatch import make_etl_handoff
    from juli_backend.workers.services.polling import (
        ClientShopAPollConfig,
        run_client_shop_a_poll_cycle,
    )

    async def _dlq_handoff(channel: str, shop_key: str, payload: bytes) -> None:
        logger.error(
            "action_card_refresh_etl_dlq",
            extra={
                "shop_id": str(shop_id),
                "channel": channel,
                "shop_key": shop_key,
                "payload_bytes": len(payload),
            },
        )

    consumer = EtlConsumer(session=session, dlq_handoff=_dlq_handoff)
    handoff = make_etl_handoff(consumer)
    tiktok_auth = TikTokAuth(
        app_key=env["app_key"],
        app_secret=env["app_secret"],
        base_url=os.getenv(
            "TIKTOK_API_BASE_URL",
            "https://open-api.tiktokglobalshop.com",
        ),
    )
    oauth_service = TikTokOAuthService(
        tiktok_auth=tiktok_auth,
        session=session,
        redirect_uri=env["redirect_uri"],
        app_secret=env["app_secret"],
        binding_verifier=make_binding_verifier(
            app_key=env["app_key"], app_secret=env["app_secret"]
        ),
    )
    rate_limiter = RateLimiter(redis.from_url(env["redis_url"]))

    await run_client_shop_a_poll_cycle(
        session=session,
        config=ClientShopAPollConfig(app_key=env["app_key"], app_secret=env["app_secret"]),
        oauth_service=oauth_service,
        rate_limiter=rate_limiter,
        handoff_fn=handoff,
        # #1995: name the shop. Without it the cycle falls back to the
        # configured merchant and this shop's refresh would poll someone
        # else's data.
        shop_id=shop_id,
    )


async def run_action_card_refresh(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    poll: bool = True,
    poll_hook: Any | None = None,
) -> list[ActionCard]:
    """Execute one manual refresh cycle for a shop: poll → score → persist → emit budget.

    Applies the emission/surfacing budget immediately after persisting the candidates,
    on the same refresh run (#1289). This ensures manually-refreshed shops' cards
    surface properly in the public Demo API (list_surfaced_decisions gates on
    surfaced_at IS NOT NULL). Matches the continuous-trigger path's wiring
    (cdp_speed.decision_rules_scoring_stage).

    The persisted candidates are committed on their own durability boundary before
    the emission budget runs (dual cadence: recomputation and surfacing are
    independently gated). An emission-budget failure does not roll back the
    candidates already persisted.
    """
    if poll:
        runner = poll_hook or maybe_poll_tiktok_data
        await runner(session, shop_id)
        # The poll path can commit internally for a shop holding a read
        # credential (maybe_poll_tiktok_data -> resolve_read_credential_for_shop ->
        # _lazy_refresh -> refresh_credential), which discards the caller's
        # SET LOCAL shop GUC. Re-apply unconditionally rather than only on
        # the branches known to commit today -- the task must be correct
        # even when a collaborator commits (#1860 reopen, 2026-09-10).
        await reapply_shop_scope(session, shop_id)

    result = await run_daily_scoring_for_shop(session, shop_id)
    persisted_cards = await persist_scoring_result(session, shop_id, result)

    logger.info(
        "action_card_refresh_persisted",
        extra={
            "shop_id": str(shop_id),
            "persisted_card_count": len(persisted_cards),
        },
    )

    # Commit the persisted candidates on their own boundary, independent of
    # the emission budget below. This is the dual-cadence guarantee: a
    # recomputation must be durable even when the surfacing decision that
    # follows it fails. Matches decision_rules_scoring_stage (#716, B-4).
    await session.commit()
    # The commit above discards the caller's SET LOCAL shop GUC exactly like
    # the poll-step commit re-applied above -- and `action_cards` is a
    # shop-GUC-gated table (migration 045), so without this,
    # `apply_emission_budget`'s SELECT silently returns zero candidates
    # under RLS instead of raising: the surfacing step becomes a no-op, not
    # an error (#1860 reopen, 2026-09-10).
    await reapply_shop_scope(session, shop_id)

    try:
        outcome = await apply_emission_budget(session, shop_id)
    except Exception:
        logger.exception(
            "action_card_refresh_emission_failed",
            extra={
                "shop_id": str(shop_id),
            },
        )
        # Roll back only the emission budget's own (uncommitted) writes —
        # the candidates committed above are untouched. Re-raise: this is
        # containment of the *data*, not suppression of the *failure*.
        await session.rollback()
        raise

    logger.info(
        "action_card_refresh_emission_applied",
        extra={
            "shop_id": str(shop_id),
            "surfaced_count": len(outcome.surfaced),
            "suppressed_count": sum(len(cards) for cards in outcome.suppressed.values()),
        },
    )

    return persisted_cards
