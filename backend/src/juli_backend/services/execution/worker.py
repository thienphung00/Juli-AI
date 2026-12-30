"""Async worker-side execution logic for approved tool calls."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.models import ToolExecution
from juli_backend.repositories.repos import ToolExecutionsRepo
from juli_backend.services.execution.dispatch import mark_execution_finished
from juli_backend.services.execution.errors import classify_execution_error
from juli_backend.services.execution.outcome_port import get_workflow_outcome_recorder
from juli_backend.services.execution.runner import run_tool_async
from juli_backend.services.execution.types import ExecutionStatus

logger = logging.getLogger(__name__)


def _tool_payload(record: ToolExecution, payload: dict[str, Any]) -> dict[str, Any]:
    """Merge persisted execution metadata into the handler payload."""
    enriched = dict(payload)
    # B15 re-verify F7: the server-held execution keys come from the record only. A payload
    # naming a run would otherwise pass the no_workflow_run guard and link the consumed
    # authorization, the audit row and run_write_values to a run of its choosing.
    for key in [k for k in enriched if k.startswith("_execution_")]:
        enriched.pop(key)
    if record.idempotency_key:
        enriched["idempotency_key"] = record.idempotency_key
    # Thread shop_id so write handlers can access it for the production write resolver
    enriched["_execution_shop_id"] = str(record.shop_id)
    enriched["_execution_id"] = str(record.id)
    # P61-B: the run a production write is audited against (production_write_audit.run_id
    # and run_write_values.workflow_run_id both reference workflow_runs). Absent on
    # executions not created by a run; such an execution never reaches a seller's shop.
    if record.workflow_run_id is not None:
        enriched["_execution_workflow_run_id"] = str(record.workflow_run_id)
    return enriched


async def run_approved_tool(session: AsyncSession, execution_id: uuid.UUID) -> None:
    repo = ToolExecutionsRepo(session)
    record = await repo.get_by_id(execution_id)
    await repo.update_status(
        record.shop_id,
        record.id,
        status=ExecutionStatus.RUNNING.value,
    )
    payload = _tool_payload(record, json.loads(record.payload_json or "{}"))
    try:
        outcome = await run_tool_async(session, record.tool_name, payload)
    except Exception as exc:
        error_category, error_message = classify_execution_error(exc)
        logger.exception(
            "tool_execution_failed",
            extra={
                "execution_id": str(execution_id),
                "tool_name": record.tool_name,
                "error_category": error_category.value,
            },
        )
        await mark_execution_finished(
            session,
            record.shop_id,
            record.id,
            status=ExecutionStatus.FAILED,
            error_message=error_message,
            error_category=error_category.value,
        )
        try:
            await get_workflow_outcome_recorder().record_workflow_outcome(
                session,
                record,
                execution_status=ExecutionStatus.FAILED.value,
                error_message=error_message,
            )
        except ValueError as outcome_exc:
            logger.warning(
                "workflow_outcome_skipped",
                extra={
                    "execution_id": str(execution_id),
                    "error": str(outcome_exc),
                },
            )
        await session.commit()
        raise

    await mark_execution_finished(
        session,
        record.shop_id,
        record.id,
        status=ExecutionStatus.SUCCEEDED,
        outcome=outcome,
    )
    try:
        await get_workflow_outcome_recorder().record_workflow_outcome(
            session,
            record,
            execution_status=ExecutionStatus.SUCCEEDED.value,
        )
    except ValueError as outcome_exc:
        logger.warning(
            "workflow_outcome_skipped",
            extra={
                "execution_id": str(execution_id),
                "error": str(outcome_exc),
            },
        )
    await session.commit()
