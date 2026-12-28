"""One ETL-B15 TikTok write call's target: the sandbox, or the shop itself behind every gate.

ADR-085 amendment 2026-12-24 (W5, ETL-B15; D626). The listing edit's production leg
(``listing_handlers.optimize_product_handler``) generalised to the promotion, coupon, price and
variation kinds, step for step, so there is one path and no side door:

1. Refusals BEFORE the resolver, so no authorization is consumed for a write that could never
   be performed: a request shape the amendment does not open (``write_kinds``; always), and,
   only when the shop's writes would go live (flag AND the per-shop enable, default-on for these
   kinds), a product-level kind with no product, an activity naming a product other than the
   one the authorization names, and an execution with no workflow run (the audit row and
   ``run_write_values`` both name the run). Then the caller's ``before_resolve`` hook: a price or
   variation write reads the values it must record (and checks them) HERE, through read-only
   resources on the shop's own credential, so a write that could not be reverted is refused
   with nothing consumed (verify F3).
   Every refusal of this step on a live shop is audited as a refused attempt (ADR-085 decision
   7; verify F4), with the same row the resolver writes for its own refusals. The one it cannot
   audit is ``no_workflow_run``: the audit row's run is NOT NULL.
2. ``resolve_write_capability`` with the TOOL's own name as the mutation kind (never the
   payload's) and the call's target: sandbox resources, or the production marker (the
   authorization consumed, the allowed attempt audited), or a named ``PreconditionFailure``
   (the refusal audited). The four preconditions and the per-call kill switch are the
   resolver's, unchanged.
3. The marker becomes the shop's OWN guarded resources (``load_production_write_resources``);
   the outcome says ``write_mode: live`` and names the authorization. Sandbox resources make
   the outcome ``simulated``: nothing changed on the seller's shop.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.config import is_production_write_kill_switch_active, require_env
from juli_backend.core.security import find_write_credential_for_shop
from juli_backend.models.models import WRITE_MODE_LIVE, WRITE_MODE_SIMULATED, ProductionWriteAudit
from juli_backend.services.execution import write_kinds
from juli_backend.services.execution.production_write import (
    is_production_capability,
    load_production_read_resources,
    load_production_write_resources,
    production_write_possible,
)
from juli_backend.services.execution.production_write_resolver import (
    PreconditionFailure,
    PreconditionName,
    record_refused_attempt,
    resolve_write_capability,
)
from juli_backend.services.execution.write_kinds import (
    PRODUCT_LEVEL_KINDS,
    TARGET_NEW,
    tiktok_id_refusal,
)

#: Called after the pre-resolver refusals and before the resolver, with whether the write
#: would go live and, when it would and the caller asked for it (``read_before``), read-only
#: resources on the shop's own credential (else ``None``). It may raise its own refusal (a
#: revert of a sandbox-only record, a before-value it cannot read); a live one is audited.
BeforeResolve = Callable[[bool, Any], Awaitable[None]]


@dataclass(frozen=True)
class TikTokWriteLeg:
    """Where this call writes: ``resources`` and, when live, the resolver's marker."""

    shop_id: uuid.UUID
    run_id: uuid.UUID | None
    resources: Any
    capability: dict[str, Any] | None

    @property
    def is_live(self) -> bool:
        return self.capability is not None

    def outcome(self, result: dict[str, Any]) -> dict[str, Any]:
        """The chain's result with the write mode (and the authorization, when live)."""
        if self.capability is None:
            return {**result, "write_mode": WRITE_MODE_SIMULATED}
        return {
            **result,
            "write_mode": WRITE_MODE_LIVE,
            "authorization_id": self.capability["authorization_id"],
        }


def uuid_field(payload: dict[str, Any], key: str) -> uuid.UUID | None:
    value = payload.get(key)
    return uuid.UUID(str(value)) if value else None


def execution_shop_id(payload: dict[str, Any]) -> uuid.UUID:
    shop_id = uuid_field(payload, "_execution_shop_id")
    if shop_id is None:
        raise ValueError("Payload missing _execution_shop_id; required for resolver")
    return shop_id


def payload_product_id(payload: dict[str, Any]) -> str | None:
    """The product the call is for: named outright, or the one product an activity lists."""
    named = payload.get("tiktok_product_id") or payload.get("product_id")
    if named:
        return str(named)
    listed = listed_product_ids(payload)
    return listed[0] if len(listed) == 1 else None


def listed_product_ids(payload: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    for line in payload.get("products") or []:
        if isinstance(line, dict) and line.get("id") and str(line["id"]) not in ids:
            ids.append(str(line["id"]))
    return ids


def _refuse(precondition: PreconditionName, message: str) -> PreconditionFailure:
    return PreconditionFailure(precondition, message)


async def open_write_leg(
    session: AsyncSession,
    payload: dict[str, Any],
    *,
    tool_name: str,
    product_id: str | None,
    target_id: str | None,
    shape_refusal: str | None = None,
    touched_products: Iterable[str] = (),
    before_resolve: BeforeResolve | None = None,
    read_before: bool = False,
) -> TikTokWriteLeg:
    """Resolve this call's write target (module docstring, steps 1-3)."""
    shop_id = execution_shop_id(payload)
    run_id = uuid_field(payload, "_execution_workflow_run_id")
    live_possible = await production_write_possible(session, shop_id, mutation_kind=tool_name)
    try:
        await _refuse_before_resolver(
            session,
            shop_id=shop_id,
            run_id=run_id,
            live_possible=live_possible,
            tool_name=tool_name,
            product_id=product_id,
            target_id=target_id,
            shape_refusal=shape_refusal,
            touched_products=touched_products,
            before_resolve=before_resolve,
            read_before=read_before,
        )
    except PreconditionFailure as refused:
        if live_possible and run_id is not None:
            await record_refused_attempt(
                session,
                run_id=run_id,
                shop_id=shop_id,
                tiktok_product_id=_audited_product(tool_name, product_id),
                mutation_kind=tool_name,
                precondition=refused.precondition,
                target_id=target_id,
            )
        raise
    resolved = await resolve_write_capability(
        session,
        tool_name=tool_name,
        # Server-held: the authorization is for THIS tool and target, whatever the payload says.
        payload={
            "tiktok_product_id": product_id,
            "mutation_kind": tool_name,
            "target_id": target_id,
        },
        shop_id=shop_id,
        run_id=run_id,
    )
    if not is_production_capability(resolved):
        return TikTokWriteLeg(shop_id=shop_id, run_id=run_id, resources=resolved, capability=None)
    # R2-5: the release gate again, after the resolver: a flag flipped on between the
    # pre-resolver check (sandbox then, so the gate was skipped) and the resolver must not let
    # an unreleased kind through. The authorization is spent by now; the refusal is audited.
    if tool_name in write_kinds.KINDS_NOT_RELEASED_FOR_PRODUCTION:
        if run_id is not None:
            await record_refused_attempt(
                session,
                run_id=run_id,
                shop_id=shop_id,
                tiktok_product_id=_audited_product(tool_name, product_id),
                mutation_kind=tool_name,
                precondition=PreconditionName.KIND_NOT_RELEASED,
                target_id=target_id,
            )
        raise _refuse(
            PreconditionName.KIND_NOT_RELEASED,
            f"{tool_name} is not released for a seller's shop yet (sandbox only)",
        )
    resources = await load_production_write_resources(
        session,
        shop_id=shop_id,
        capability=resolved,
        app_key=require_env("TIKTOK_APP_KEY"),
        app_secret=require_env("TIKTOK_APP_SECRET"),
    )
    return TikTokWriteLeg(shop_id=shop_id, run_id=run_id, resources=resources, capability=resolved)


async def _refuse_before_resolver(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    run_id: uuid.UUID | None,
    live_possible: bool,
    tool_name: str,
    product_id: str | None,
    target_id: str | None,
    shape_refusal: str | None,
    touched_products: Iterable[str],
    before_resolve: BeforeResolve | None,
    read_before: bool,
) -> None:
    """Step 1: every refusal raised before the resolver (none of them consumes anything)."""
    if shape_refusal is not None:
        raise _refuse(PreconditionName.MUTATION_SHAPE_NOT_OPENED, shape_refusal)
    id_refusal = _id_refusal(product_id, target_id)
    if id_refusal is not None:
        raise _refuse(PreconditionName.MUTATION_SHAPE_NOT_OPENED, id_refusal)
    if live_possible:
        if tool_name in PRODUCT_LEVEL_KINDS and not product_id:
            raise _refuse(
                PreconditionName.PRODUCT_LEVEL_WITHOUT_PRODUCT,
                f"{tool_name} is product-level: the call must name its product",
            )
        others = sorted(set(touched_products) - {str(product_id)})
        if others:
            raise _refuse(
                PreconditionName.MUTATION_SHAPE_NOT_OPENED,
                f"{tool_name} may touch only the authorized product, not {others}",
            )
        if run_id is None:
            raise _refuse(
                PreconditionName.NO_WORKFLOW_RUN,
                "A production write must belong to a workflow run (audit + write values)",
            )
        # Read at call time, so the release is one edit of the constant (and a test can open it).
        if tool_name in write_kinds.KINDS_NOT_RELEASED_FOR_PRODUCTION:
            raise _refuse(
                PreconditionName.KIND_NOT_RELEASED,
                f"{tool_name} is not released for a seller's shop yet (sandbox only)",
            )
        # ONE check for every kind (ruling 2026-12-28 (2), R2-2): the shop's own production
        # write credential exists, read from the database only. No token refresh and no network
        # call here; the refresh stays in the post-resolver load. A shop without one (the shop
        # holding the sandbox credential, say) is refused with nothing consumed and nothing sent.
        if await find_write_credential_for_shop(session, shop_id) is None:
            raise _refuse(
                PreconditionName.NO_PRODUCTION_CREDENTIAL,
                "The shop has no production write credential of its own",
            )
    if before_resolve is None:
        return
    reader = None
    if live_possible and read_before:
        # F8: the kill switch stops the before-read too; the resolver re-checks it per call.
        if is_production_write_kill_switch_active():
            raise _refuse(
                PreconditionName.PRODUCTION_WRITE_KILL_SWITCH_ACTIVE,
                "Production write is disabled via the kill switch: no read of the shop either",
            )
        reader = await _production_reader(session, shop_id)
    await before_resolve(live_possible, reader)


async def _production_reader(session: AsyncSession, shop_id: uuid.UUID) -> Any:
    """Read-only resources on the shop's own write credential (its existence was checked
    above). Known order (R2-3b): ``resolve_write_credential_for_shop`` may refresh the token
    over the network here, before the authorization is consumed, after the kill switch."""
    return await load_production_read_resources(
        session,
        shop_id=shop_id,
        app_key=require_env("TIKTOK_APP_KEY"),
        app_secret=require_env("TIKTOK_APP_SECRET"),
    )


def _id_refusal(product_id: str | None, target_id: str | None) -> str | None:
    """Every id the call puts into a TikTok path must be ASCII digits (F6); ``new`` is a target."""
    if product_id is not None:
        refusal = tiktok_id_refusal("the product id", product_id)
        if refusal is not None:
            return refusal
    if target_id is not None and target_id != TARGET_NEW:
        return tiktok_id_refusal("the target id", target_id)
    return None


def _audited_product(tool_name: str, product_id: str | None) -> str | None:
    """The product an audit row names: a product-level row always names one (the table's
    CHECK), so a call that named none is recorded as ``""``; a shop-level row names none."""
    if tool_name in PRODUCT_LEVEL_KINDS:
        return str(product_id or "")
    return None


async def allowed_audit_id(session: AsyncSession, leg: TikTokWriteLeg) -> uuid.UUID | None:
    """The allowed audit row of this live call (the one naming its authorization)."""
    if leg.capability is None:
        return None
    found = await session.execute(
        select(ProductionWriteAudit.id).where(
            ProductionWriteAudit.authorization_id == uuid.UUID(leg.capability["authorization_id"])
        )
    )
    return found.scalars().first()


__all__ = [
    "BeforeResolve",
    "TikTokWriteLeg",
    "allowed_audit_id",
    "execution_shop_id",
    "listed_product_ids",
    "open_write_leg",
    "payload_product_id",
    "uuid_field",
]
