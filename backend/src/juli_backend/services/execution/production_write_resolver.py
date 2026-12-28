"""Production write capability resolver — issue #1336, #1337.

Five-precondition resolver that determines whether a WRITE tool call should
resolve to production resources, sandbox resources, or refuse with a named error.

The five preconditions, each with its own distinct refusal:
1. PRODUCTION_WRITE_ENABLED is on (default off)
2. A matching unconsumed, unexpired, unrevoked authorization row exists
3. The RLS boot assertion passed for this process (recorded at boot)
4. A red-team attestation is recorded for the deployed release SHA
5. The kill switch is OFF (read per call, not at boot)

All production-write attempts are recorded in production_write_audit.

ETL-B15 (ADR-085 amendment 2026-12-24, D626): the same resolver serves the TikTok promotion,
coupon, price and variation kinds (``write_kinds.B15_KINDS``). Three things are new, and none
of the five preconditions or the kill switch changes:
- a shop-level kind (coupon, shipping discount) names no product and a ``target_id``; its
  authorization is matched on shop + kind + target;
- a kind whose payload names a ``target_id`` only consumes a row for that target;
- for the B15 kinds the per-shop enable is ON by default (no ``production_write_shops`` row
  counts as on, an ``enabled = false`` row is off) -- which by itself still writes nothing.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import uuid
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.config import (
    is_production_write_enabled,
    is_production_write_kill_switch_active,
)
from juli_backend.repositories.repos import ProductionWriteAuthorizationsRepo

logger = logging.getLogger(__name__)

# Module-level flag that records whether the RLS boot check passed
_RLS_BOOT_CHECK_PASSED = False


class PreconditionName(str, Enum):
    """Names of the five preconditions, for distinct refusals."""

    PRODUCTION_WRITE_ENABLED_OFF = "production_write_enabled_off"
    NO_MATCHING_AUTHORIZATION = "no_matching_authorization"
    RLS_BOOT_CHECK_FAILED = "rls_boot_check_failed"
    NO_ATTESTATION_FOR_RELEASE_SHA = "no_attestation_for_release_sha"
    PRODUCTION_WRITE_KILL_SWITCH_ACTIVE = "production_write_kill_switch_active"
    # Fast track P61-B: refusals a write path raises BEFORE the resolver runs
    # (so no authorization is consumed) when the shop's writes would go to its
    # own shop: a mutation D13 never executes there (price, product create),
    # or an execution with no workflow run for the audit row to name.
    MUTATION_NOT_ALLOWED_IN_PRODUCTION = "mutation_not_allowed_in_production"
    NO_WORKFLOW_RUN = "no_workflow_run"
    # Fast track P61-F: refusals the AGENT run's resume leg raises before the
    # resolver runs (so, again, no authorization is consumed): the listing edit
    # would attach an image that was uploaded to the sandbox merchant (its asset
    # id does not exist on the seller's shop), or a "Hoan tac" would restore a
    # run that never touched the seller's shop onto it.
    STAGED_IMAGE_ON_SANDBOX = "staged_image_on_sandbox"
    REVERT_OF_SIMULATED_RUN = "revert_of_simulated_run"
    # Fast track P64 (D73 Q6 layer 2): a partner reviewer request never resolves
    # to a seller's own shop; refused before any authorization is looked up.
    REVIEWER_SESSION = "reviewer_session"
    # ADR-116 §6 (D76, grill D7): the shop member's approval the write must carry,
    # checked BEFORE the resolver (so nothing is consumed) by
    # ``services/agent/write_approval.verify_write_approval``, except the read-back,
    # which the executor checks immediately before the vendor call.
    NO_SHOP_MEMBER_APPROVAL = "no_shop_member_approval"
    APPROVER_NOT_SHOP_MEMBER = "approver_not_shop_member"
    APPROVAL_EXPIRED = "approval_expired"
    APPROVAL_SNAPSHOT_MISMATCH = "approval_snapshot_mismatch"
    READ_BACK_CHANGED = "read_back_changed"
    # ETL-B15 (ADR-085 amendment 2026-12-24 §3): a product-level kind with no product, and a
    # request shape the amendment does not open (a coupon display type, an activity type, an
    # activity touching a product the authorization does not name). Both are raised BEFORE the
    # resolver by ``services/execution/tiktok_write_leg.py``, so nothing is consumed.
    PRODUCT_LEVEL_WITHOUT_PRODUCT = "product_level_without_product"
    MUTATION_SHAPE_NOT_OPENED = "mutation_shape_not_opened"
    # ETL-B15 verify F3: a price write whose before-price cannot be read (SKU absent, price
    # unreadable, the read fails) or a revert with a SKU whose recorded price is missing:
    # refused before the resolver, since a write that cannot be reverted does not go out.
    BEFORE_VALUE_UNREADABLE = "before_value_unreadable"
    # B15 re-verify, ruling A(5): a kind opened by the amendment but not yet released for a
    # seller's own shop (``write_kinds.KINDS_NOT_RELEASED_FOR_PRODUCTION``); the sandbox path
    # still performs it.
    KIND_NOT_RELEASED = "kind_not_released"
    # Ruling A(3): Get Product returned a SKU field the Partial Edit builder does not carry.
    VARIATION_FIELD_NOT_CARRIED = "variation_field_not_carried"
    # Ruling B (F11): the write would go live but the shop has no production write credential
    # of its own (e.g. the shop holding the sandbox credential); refused before the resolver.
    NO_PRODUCTION_CREDENTIAL = "no_production_credential"
    # Ruling 2026-12-28 (1) / R2-1: a variation set on a SKU whose read carries a non-empty
    # ``combined_skus`` (a bundle) or ``global_listing_policy`` (GPR sync): Partial Edit cannot
    # send either back, so the write is refused instead of dropping them.
    BUNDLE_NOT_RELEASED = "bundle_not_released"
    # Ruling 2026-12-28 (docv2 + SKU rule): Partial Edit's ``skus`` is a full replacement list,
    # so a SKU left out is DELETED and cannot be restored under its id. A variation set never
    # adds or deletes: the SKU ids sent must equal the read's exactly (no missing, new, unknown
    # or duplicate id).
    SKU_SET_CHANGED = "sku_set_changed"


@dataclass
class PreconditionFailure(Exception):
    """Exception raised when a precondition is unmet."""

    precondition: PreconditionName
    message: str

    def __str__(self) -> str:
        return f"{self.precondition.value}: {self.message}"


def record_rls_boot_check_passed() -> None:
    """Record that the RLS boot check passed for this process.

    Called from #1330's boot assertion (workers/agent_runtime_boot.py check 7)
    when PRODUCTION_WRITE_ENABLED is on and preconditions are met. The resolver
    later reads this flag to validate precondition 3.

    This is set at boot time and never changes during the process lifetime.
    """
    global _RLS_BOOT_CHECK_PASSED
    _RLS_BOOT_CHECK_PASSED = True
    logger.info("RLS boot check passed; production write capability available at boot")


def get_rls_boot_check_state() -> bool:
    """Read the RLS boot check state recorded at boot.

    Precondition 3 reads this value; it is NOT a live re-query of the database.
    If the boot check never ran (process started before the capability was
    enabled, or capability is off), this returns False — fail-closed on absence.
    """
    return _RLS_BOOT_CHECK_PASSED


async def resolve_write_capability(
    session: AsyncSession,
    *,
    tool_name: str,
    payload: dict,
    shop_id,
    run_id=None,
):
    """Resolve a WRITE tool call to production or sandbox resources.

    Returns sandbox resources (when flag is off, the default) or raises
    PreconditionFailure with a distinct named reason (when any is unmet).

    When all five preconditions hold, returns a production authorization marker;
    `production_write.load_production_write_resources` turns it into the shop's
    own guarded write resources (fast track P61-B). With the flag on but no
    `production_write_shops` row for the shop, returns sandbox resources exactly
    as with the flag off.

    The five preconditions (each with a distinct refusal name):
    1. PRODUCTION_WRITE_ENABLED is on (default off)
    2. A matching unconsumed, unexpired, unrevoked authorization row exists
    3. The RLS boot assertion passed for this process (recorded at boot)
    4. A red-team attestation is recorded for the deployed release SHA
    5. The kill switch is OFF (read per call, not at boot)

    All production-write attempts are recorded in production_write_audit,
    before the refusal propagates (so refusals cannot be lost).

    Args:
        session: AsyncSession for database queries
        tool_name: the registered tool name (e.g. "listing.create_hero_product")
        payload: the tool payload dict, which should include:
            - tiktok_product_id
            - mutation_kind (tool_name, for authorization lookup)
        shop_id: UUID of the active shop (for authorization scoping)
        run_id: optional UUID to record in the authorization's consumed_by_run_id field.
                If not provided, a placeholder UUID is used (should be replaced with actual run_id)

    Returns:
        SandboxWriteResources if flag is off (default), or a dict marker with
        capability="production_write" when all five preconditions pass.

    Raises:
        PreconditionFailure: with precondition name and reason if any is unmet
    """
    # batch-1201 (#174): a partner reviewer's work writes only for Juli's sandbox shop --
    # checked first, so no other shop's reviewer write falls back to the sandbox merchant.
    await refuse_reviewer_off_sandbox(session, shop_id)

    # Precondition 1: PRODUCTION_WRITE_ENABLED is on
    if not is_production_write_enabled():
        # Default path — flag is off, which is today's configuration
        return await _sandbox_resources(session)

    # Fast track P61-B (D71.2): the global flag is necessary, not sufficient --
    # the owner turns production writes on per shop (`production_write_shops`,
    # migration 097). A shop without its row stays on the sandbox exactly as if
    # the flag were off: turning shop B on never moves shop A's writes.
    from juli_backend.services.execution.production_write import (
        is_shop_production_write_enabled,
    )
    from juli_backend.services.execution.write_kinds import SHOP_LEVEL_KINDS

    mutation_kind = payload.get("mutation_kind", tool_name)
    if not await is_shop_production_write_enabled(session, shop_id, mutation_kind=mutation_kind):
        logger.info(
            "production_write_shop_not_enabled",
            extra={"tool_name": tool_name, "shop_id": str(shop_id)},
        )
        return await _sandbox_resources(session)

    # Fast track P64 (D73 Q6 layer 2): this shop's writes would reach its own shop,
    # which a partner reviewer request must never do. Refused before the
    # authorization lookup, so nothing is consumed or audited as allowed.
    from juli_backend.integrations.tiktok import reviewer_session_active

    if reviewer_session_active():
        logger.error(
            "production_write_reviewer_refused",
            extra={"tool_name": tool_name, "shop_id": str(shop_id)},
        )
        raise PreconditionFailure(
            PreconditionName.REVIEWER_SESSION,
            "A partner reviewer request may write only to the sandbox shop",
        )

    # Precondition 1 is met; continue with remaining four
    logger.info(
        "PRODUCTION_WRITE_ENABLED is on; checking remaining four preconditions",
        extra={"tool_name": tool_name, "shop_id": str(shop_id)},
    )

    # Extract mutation details from payload. A shop-level kind names no product (ETL-B15).
    is_shop_level = mutation_kind in SHOP_LEVEL_KINDS
    tiktok_product_id = None if is_shop_level else payload.get("tiktok_product_id")
    target_id = payload.get("target_id")
    target_id = str(target_id) if target_id else None

    if not is_shop_level and not tiktok_product_id:
        raise PreconditionFailure(
            PreconditionName.NO_MATCHING_AUTHORIZATION,
            "Payload missing tiktok_product_id; cannot lookup authorization",
        )

    # Use a fallback run_id for audit recording (if not provided by caller)
    if run_id is None:
        import uuid as _uuid_module

        run_id = _uuid_module.uuid4()  # Fallback; caller should provide actual run_id

    # Get release SHA now for audit recording (both allowed and refused attempts)
    release_sha = _get_deployed_release_sha()

    try:
        if is_shop_level and not target_id:
            raise PreconditionFailure(
                PreconditionName.NO_MATCHING_AUTHORIZATION,
                f"{mutation_kind} is shop-level: its authorization is keyed by a target",
            )
        # Precondition 2: Matching authorization exists and is valid
        auth_repo = ProductionWriteAuthorizationsRepo(session)
        authorization = await auth_repo.lookup(
            shop_id, tiktok_product_id, mutation_kind, target_id=target_id
        )

        if authorization is None:
            logger.warning(
                "Precondition 2 failed: no matching authorization",
                extra={
                    "shop_id": str(shop_id),
                    "tiktok_product_id": tiktok_product_id,
                    "mutation_kind": mutation_kind,
                    "target_id": target_id,
                },
            )
            raise PreconditionFailure(
                PreconditionName.NO_MATCHING_AUTHORIZATION,
                f"No matching unconsumed, unexpired, unrevoked authorization for "
                f"{tiktok_product_id}/{mutation_kind}",
            )

        # Precondition 3: RLS boot check passed for this process
        if not get_rls_boot_check_state():
            logger.error(
                "Precondition 3 failed: RLS boot check did not pass",
                extra={
                    "shop_id": str(shop_id),
                    "tool_name": tool_name,
                },
            )
            raise PreconditionFailure(
                PreconditionName.RLS_BOOT_CHECK_FAILED,
                "RLS boot check did not pass for this process. "
                "Process may have started before capability was enabled or "
                "boot preconditions were unmet.",
            )

        # Precondition 4: Red-team attestation for deployed release SHA
        _verify_attestation_for_release_sha()

        # Precondition 5: Kill switch is OFF (read PER CALL, not at boot)
        if is_production_write_kill_switch_active():
            logger.error(
                "Precondition 5 failed: kill switch is active",
                extra={
                    "shop_id": str(shop_id),
                    "tool_name": tool_name,
                },
            )
            raise PreconditionFailure(
                PreconditionName.PRODUCTION_WRITE_KILL_SWITCH_ACTIVE,
                "Production write is temporarily disabled via kill switch (issue #1337). "
                "No deploy or restart needed to re-enable.",
            )

        logger.info(
            "All five preconditions passed; production capability authorized",
            extra={
                "shop_id": str(shop_id),
                "tool_name": tool_name,
                "authorization_id": str(authorization.id),
            },
        )

        # All five preconditions are met; consume the authorization atomically
        consumed_auth = await auth_repo.consume(authorization.id, run_id=run_id)

        # Record allowed attempt in audit
        await _record_production_write_audit(
            session,
            run_id=run_id,
            shop_id=shop_id,
            tiktok_product_id=tiktok_product_id,
            mutation_kind=mutation_kind,
            authorization_id=consumed_auth.id,
            precondition_name=None,
            release_sha=release_sha,
            target_id=target_id,
        )

        # Return a marker indicating production capability is authorized.
        # `services/execution/production_write.py::load_production_write_resources`
        # is the only thing that turns it into a client (P61-B).
        return {
            "capability": "production_write",
            "authorization_id": str(consumed_auth.id),
            "shop_id": str(shop_id),
            "mutation_kind": mutation_kind,
            "tiktok_product_id": str(tiktok_product_id) if tiktok_product_id else None,
            "target_id": target_id,
        }

    except PreconditionFailure as e:
        # Record refused attempt in audit (before re-raising)
        # This ensures refusals are recorded even on error paths
        try:
            await _record_production_write_audit(
                session,
                run_id=run_id,
                shop_id=shop_id,
                tiktok_product_id=tiktok_product_id,
                mutation_kind=mutation_kind,
                authorization_id=None,
                precondition_name=e.precondition.value,
                release_sha=release_sha,
                target_id=target_id,
            )
        except Exception as audit_error:
            # Log audit failure but don't suppress the original exception
            logger.error(
                "Failed to record production write refusal audit",
                extra={
                    "run_id": str(run_id),
                    "shop_id": str(shop_id),
                    "precondition": e.precondition.value,
                    "audit_error": str(audit_error),
                },
            )
        # Re-raise the original precondition failure
        raise


async def refuse_reviewer_off_sandbox(session: AsyncSession, shop_id) -> None:
    """Refuse a partner reviewer's work (request or queued task) for any shop but Juli's
    writable TikTok sandbox (``reviewer_session``): the sample shop never falls back to the
    sandbox merchant and no seller's shop is reached. A no-op outside a reviewer's work.
    """
    from juli_backend.services.reviewer import reviewer_work_allowed

    if await reviewer_work_allowed(session, shop_id):
        return
    logger.warning("reviewer_work_refused", extra={"shop_id": str(shop_id)})
    raise PreconditionFailure(
        PreconditionName.REVIEWER_SESSION,
        "A partner reviewer request may write only to the sandbox shop",
    )


async def record_refused_attempt(
    session: AsyncSession,
    *,
    run_id,
    shop_id,
    tiktok_product_id: str | None,
    mutation_kind: str,
    precondition: PreconditionName,
    target_id: str | None = None,
) -> None:
    """Audit a production write that a caller refused BEFORE the resolver ran.

    The same append-only row the resolver writes for its own refusals
    (``authorization_id`` NULL, ``precondition_name`` the named reason), for the
    pre-resolver refusals of fast track P61-F. Never raises: an audit failure is
    logged, because the refusal itself (the run stays on the sandbox) has already
    happened and must not turn into a crash.
    """
    try:
        await _record_production_write_audit(
            session,
            run_id=run_id,
            shop_id=shop_id,
            tiktok_product_id=tiktok_product_id,
            mutation_kind=mutation_kind,
            authorization_id=None,
            precondition_name=precondition.value,
            release_sha=_get_deployed_release_sha(),
            target_id=target_id,
        )
    except Exception:
        logger.error(
            "Failed to record production write refusal audit",
            extra={
                "run_id": str(run_id),
                "shop_id": str(shop_id),
                "precondition": precondition.value,
            },
            exc_info=True,
        )


async def _sandbox_resources(session: AsyncSession):
    """The sandbox merchant's write resources -- the path every write takes unless
    the global flag AND the shop's enable row both say otherwise."""
    from juli_backend.services.execution.sandbox_guard import (
        load_sandbox_write_resources,
    )

    app_key = os.environ.get("TIKTOK_APP_KEY", "").strip()
    app_secret = os.environ.get("TIKTOK_APP_SECRET", "").strip()
    if not app_key or not app_secret:
        raise PreconditionFailure(
            PreconditionName.PRODUCTION_WRITE_ENABLED_OFF,
            "Production write is disabled (PRODUCTION_WRITE_ENABLED off). "
            "Tool resolves to sandbox via load_sandbox_write_resources().",
        )
    # Return actual SandboxWriteResources (not wrapped in dict)
    return await load_sandbox_write_resources(
        session,
        app_key=app_key,
        app_secret=app_secret,
    )


def _verify_attestation_for_release_sha() -> None:
    """Verify that a red-team attestation exists for the deployed release SHA.

    Precondition 4. The attestation file is named {sha}.json in the attestation
    directory and contains:
    {
      "release_sha": "<sha>",
      "date": "<ISO8601>",
      "performed_by": "<operator>",
      "outcome": "pass"
    }

    Raises PreconditionFailure if no attestation for the current SHA exists.
    """
    # Get the current release SHA
    current_sha = _get_deployed_release_sha()

    # Get the attestation directory
    attestation_dir = os.environ.get("PRODUCTION_WRITE_ATTESTATION_DIR", "").strip()
    if not attestation_dir:
        # Default to committed location: docs/security/red-team-attestations/
        repo_root = Path(__file__).resolve().parents[5]
        attestation_dir = str(repo_root / "docs" / "security" / "red-team-attestations")

    attestation_file = Path(attestation_dir) / f"{current_sha}.json"

    if not attestation_file.exists():
        logger.error(
            "Precondition 4 failed: no attestation for deployed release SHA",
            extra={
                "release_sha": current_sha,
                "attestation_file": str(attestation_file),
            },
        )
        raise PreconditionFailure(
            PreconditionName.NO_ATTESTATION_FOR_RELEASE_SHA,
            f"No red-team attestation for release SHA {current_sha}. "
            f"Expected file: {attestation_file}",
        )

    # Optionally validate attestation content (check outcome is "pass")
    try:
        with open(attestation_file) as f:
            attestation_data = json.load(f)
        if attestation_data.get("outcome") != "pass":
            raise PreconditionFailure(
                PreconditionName.NO_ATTESTATION_FOR_RELEASE_SHA,
                f"Attestation for {current_sha} has outcome '{attestation_data.get('outcome')}', "
                f"not 'pass'",
            )
    except json.JSONDecodeError as e:
        logger.error(
            "Attestation file is not valid JSON",
            extra={"file": str(attestation_file), "error": str(e)},
        )
        raise PreconditionFailure(
            PreconditionName.NO_ATTESTATION_FOR_RELEASE_SHA,
            f"Attestation file corrupted: {e}",
        ) from e


async def _record_production_write_audit(
    session: AsyncSession,
    *,
    run_id,
    shop_id,
    tiktok_product_id: str | None,
    mutation_kind: str,
    authorization_id=None,
    precondition_name: str | None = None,
    release_sha: str,
    target_id: str | None = None,
) -> None:
    """Record a production write attempt in the append-only audit table.

    Called for both allowed and refused attempts:
    - Allowed: authorization_id is set, precondition_name is NULL
    - Refused: authorization_id is NULL, precondition_name names the failure

    Recorded on a path the error cannot skip (before raising exceptions).

    Args:
        session: AsyncSession for database writes
        run_id: UUID of the workflow run
        shop_id: UUID of the tenant (shop)
        tiktok_product_id: product identifier (None for a shop-level kind, ETL-B15)
        mutation_kind: operation type (e.g., "listing.create_hero_product")
        authorization_id: UUID if allowed, NULL if refused
        precondition_name: name of failing precondition if refused, NULL if allowed
        release_sha: deployed release SHA
    """
    from juli_backend.models.models import WRITE_PLATFORM_TIKTOK, ProductionWriteAudit

    audit_entry = ProductionWriteAudit(
        id=uuid.uuid4(),
        run_id=run_id,
        shop_id=shop_id,
        tiktok_product_id=tiktok_product_id,
        # ADR-116 §6 (migration 106): the old column and the per-platform pair, both.
        platform=WRITE_PLATFORM_TIKTOK,
        platform_product_id=tiktok_product_id,
        mutation_kind=mutation_kind,
        target_id=target_id,
        authorization_id=authorization_id,
        precondition_name=precondition_name,
        release_sha=release_sha,
    )
    session.add(audit_entry)
    await session.flush()
    logger.info(
        "Production write audit recorded",
        extra={
            "run_id": str(run_id),
            "shop_id": str(shop_id),
            "authorization_id": str(authorization_id) if authorization_id else "NULL",
            "precondition_name": precondition_name or "ALLOWED",
        },
    )


def _get_deployed_release_sha() -> str:
    """Get the deployed release SHA.

    In production, this reads the current git commit SHA. In tests, this can
    be overridden via environment variable or fallback to a test SHA.

    Returns the 40-character git SHA as a string.
    """
    # Check for environment override (for testing)
    if "RELEASE_SHA" in os.environ:
        return os.environ["RELEASE_SHA"].strip()

    # Try to read from git (local dev / CI)
    try:
        sha = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            text=True,
            cwd=str(Path(__file__).resolve().parent),
        ).strip()
        if len(sha) == 40:  # Valid SHA
            return sha
    except (subprocess.CalledProcessError, FileNotFoundError):
        pass

    # Fallback: read from release metadata (ADR-035) — would be set by deploy scripts
    # For now, this is not yet implemented; return an error
    raise PreconditionFailure(
        PreconditionName.NO_ATTESTATION_FOR_RELEASE_SHA,
        "Cannot determine deployed release SHA (git not available, RELEASE_SHA env var not set)",
    )
