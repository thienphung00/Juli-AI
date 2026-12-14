"""Parity producer: the ``WorkflowRunEvent`` wire contract, as the backend sees it.

Emits the Pydantic side (event types, payload field sets, status and stop-reason vocabularies, the
golden and invalid fixtures with what the backend accepts) so the contracts package's vitest can
check the TypeScript validator against it (split Phase 2, a3; ADR-074 decision 2).
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

OUTPUT = "parity/agent_events.json"
_FIXTURES = Path(__file__).resolve().parents[3] / "tests/fixtures/agent_events"

_GOLDEN = {
    "workflow.started": "workflow-started.json",
    "workflow.status": "workflow-status.json",
    "assistant.text": "assistant-text.json",
    "assistant.text.delta": "assistant-text-delta.json",
    "tool.started": "tool-started.json",
    "tool.completed": "tool-completed.json",
    "workflow.approval_required": "workflow-approval-required.json",
    "workflow.completed": "workflow-completed.json",
    "workflow.failed": "workflow-failed.json",
}


def _read(name: str) -> dict:
    return json.loads((_FIXTURES / name).read_text(encoding="utf-8"))


def build() -> dict | list:
    from pydantic import ValidationError

    from juli_backend.services.agent import events as ev
    from juli_backend.services.agent.status import (
        STOP_REASON_TO_STATUS,
        StopReason,
        WorkflowRunStatus,
    )

    payload_models = {
        "workflow.started": ev.WorkflowStartedPayload,
        "workflow.status": ev.WorkflowStatusPayload,
        "assistant.text": ev.AssistantTextPayload,
        "assistant.text.delta": ev.AssistantTextDeltaPayload,
        "tool.started": ev.ToolStartedPayload,
        "tool.completed": ev.ToolCompletedPayload,
        "workflow.approval_required": ev.WorkflowApprovalRequiredPayload,
        "workflow.completed": ev.WorkflowCompletedPayload,
        "workflow.failed": ev.WorkflowFailedPayload,
    }

    def accepts(raw: dict) -> bool:
        try:
            ev.WorkflowRunEventAdapter.validate_python(raw)
        except ValidationError:
            return False
        return True

    prose = copy.deepcopy(_read(_GOLDEN["workflow.status"]))
    prose["payload"]["status_code"]["text"] = "Chào bạn, mình đã xem lại sản phẩm."
    invalid = {
        "assistant_text_delta_missing_block_id": _read(
            "invalid/assistant-text-delta-missing-block-id.json"
        ),
        "python_only_valid_workflow_started": _read(
            "invalid/python-only-valid-workflow-started.json"
        ),
        "ts_only_valid_tool_started": _read("invalid/ts-only-valid-tool-started.json"),
        "wrong_envelope_version": _read("invalid/wrong-envelope-version.json"),
        "coded_status_with_prose": prose,
    }
    return {
        "event_types": sorted(ev.EVENT_TYPES),
        "failed_stop_reason_to_status": {
            reason.value: STOP_REASON_TO_STATUS[reason].value for reason in ev.FAILURE_STOP_REASONS
        },
        "golden": {event_type: _read(name) for event_type, name in _GOLDEN.items()},
        "invalid": {
            name: {"accepted_by_backend": accepts(raw), "event": raw}
            for name, raw in invalid.items()
        },
        "legacy_no_code": _read("workflow-status-legacy-no-code.json"),
        "legacy_no_options": _read("workflow-approval-required-legacy-no-options.json"),
        "envelope_v1_snapshot": _read("envelope-v1-snapshot.json"),
        "payload_fields": {t: sorted(m.model_fields) for t, m in payload_models.items()},
        "run_statuses": sorted(member.value for member in WorkflowRunStatus),
        "stop_reasons": sorted(member.value for member in StopReason),
    }
