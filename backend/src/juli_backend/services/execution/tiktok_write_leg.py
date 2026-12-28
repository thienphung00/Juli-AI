"""One ETL-B15 TikTok write call's target: the sandbox, or the shop itself behind every gate.

ADR-085 amendment 2026-12-24 (W5, ETL-B15; D626). The listing edit's production leg
(``listing_handlers.optimize_product_handler``) generalised to the promotion, coupon, price and
variation kinds, step for step, so there is one path and no side door:

1. Refusals BEFORE the resolver, so no authorization is consumed for a write that could never
   be performed: a request shape the amendment does not open (``write_kinds``; always), and,
   only when the shop's writes would go live (flag AND the per-shop enable, default-on for these
   kinds), a product-level kind with no product, an activity naming a product other than the
   one the authorization names, and an execution with no workflow run (the audit row and
   ``run_write_values`` both name the run).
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

from juli_backend.core.config import require_env
from juli_backend.models.models import WRITE_MODE_LIVE, WRITE_MODE_SIMULATED, ProductionWriteAudit
from juli_backend.services.execution.production_write import (
    is_production_capability,
    load_production_write_resources,
    production_write_possible,
)
from juli_backend.services.execution.production_write_resolver import (
    PreconditionFailure,
    PreconditionName,
    resolve_write_capability,
)
from juli_backend.services.execution.write_kinds import PRODUCT_LEVEL_KINDS

#: Called after the pre-resolver refusals and before the resolver, with whether the write
#: would go live; it may raise its own refusal (a price revert of a sandbox-only record).
BeforeResolve = Callable[[bool], Awaitable[None]]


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
) -> TikTokWriteLeg:
    """Resolve this call's write target (module docstring, steps 1-3)."""
    if shape_refusal is not None:
        raise _refuse(PreconditionName.MUTATION_SHAPE_NOT_OPENED, shape_refusal)
    shop_id = execution_shop_id(payload)
    run_id = uuid_field(payload, "_execution_workflow_run_id")
    live_possible = await production_write_possible(session, shop_id, mutation_kind=tool_name)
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
    if before_resolve is not None:
        await before_resolve(live_possible)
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
    resources = await load_production_write_resources(
        session,
        shop_id=shop_id,
        capability=resolved,
        app_key=require_env("TIKTOK_APP_KEY"),
        app_secret=require_env("TIKTOK_APP_SECRET"),
    )
    return TikTokWriteLeg(shop_id=shop_id, run_id=run_id, resources=resources, capability=resolved)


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
