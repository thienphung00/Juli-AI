"""Backend half of the agent-event contract: the nine-event `WorkflowRunEvent` Pydantic union
(#1125, ADR-074 decision 2) against the golden fixtures the backend owns.

The fixtures live in `tests/fixtures/agent_events/` (byte-identical to the ones the web contracts
package held). The TypeScript half moved to that package's vitest
(`test/agent-events-parity.test.ts`), which reads `contracts/parity/agent_events.json`, emitted
by `scripts/contracts/producers/parity_agent_events.py` from these same fixtures and the union.
This file keeps every Python-side assertion: round trips, rejections, vocabularies, and that the
committed parity JSON is what the producer builds today.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from juli_backend.services.agent.events import (
    EVENT_TYPES,
    FAILURE_STOP_REASONS,
    AssistantTextDeltaPayload,
    AssistantTextPayload,
    ToolCompletedPayload,
    ToolStartedPayload,
    WorkflowApprovalRequiredPayload,
    WorkflowCompletedPayload,
    WorkflowFailedPayload,
    WorkflowRunEventAdapter,
    WorkflowStartedPayload,
    WorkflowStatusPayload,
)
from juli_backend.services.agent.status import STOP_REASON_TO_STATUS

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "agent_events"
INVALID_FIXTURES_DIR = FIXTURES_DIR / "invalid"

GOLDEN_FIXTURES: dict[str, Path] = {
    "workflow.started": FIXTURES_DIR / "workflow-started.json",
    "workflow.status": FIXTURES_DIR / "workflow-status.json",
    "assistant.text": FIXTURES_DIR / "assistant-text.json",
    "assistant.text.delta": FIXTURES_DIR / "assistant-text-delta.json",
    "tool.started": FIXTURES_DIR / "tool-started.json",
    "tool.completed": FIXTURES_DIR / "tool-completed.json",
    "workflow.approval_required": FIXTURES_DIR / "workflow-approval-required.json",
    "workflow.completed": FIXTURES_DIR / "workflow-completed.json",
    "workflow.failed": FIXTURES_DIR / "workflow-failed.json",
}

PAYLOAD_MODELS = {
    "workflow.started": WorkflowStartedPayload,
    "workflow.status": WorkflowStatusPayload,
    "assistant.text": AssistantTextPayload,
    "assistant.text.delta": AssistantTextDeltaPayload,
    "tool.started": ToolStartedPayload,
    "tool.completed": ToolCompletedPayload,
    "workflow.approval_required": WorkflowApprovalRequiredPayload,
    "workflow.completed": WorkflowCompletedPayload,
    "workflow.failed": WorkflowFailedPayload,
}


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_nine_event_types_have_a_golden_fixture_and_a_payload_model():
    assert len(EVENT_TYPES) == 9
    assert set(GOLDEN_FIXTURES) == set(EVENT_TYPES) == set(PAYLOAD_MODELS)
    assert "assistant.text.delta" in EVENT_TYPES


def test_workflow_failed_stop_reasons_are_the_thirteen_failure_class_members():
    python_mapping = {
        reason.value: STOP_REASON_TO_STATUS[reason].value for reason in FAILURE_STOP_REASONS
    }
    assert set(python_mapping) == {
        "cancelled_by_seller",
        "confirmation_expired",
        "confirmation_diverged",
        "iteration_cap_exceeded",
        "wall_clock_timeout",
        "tool_error_unrecoverable",
        "llm_error",
        "concurrency_conflict",
        "output_validation_failed",
        "worker_lost",
        "prompt_version_unrecoverable",
        # ADR-088: the model narrated instead of acting even after the one forced retry.
        # `concluded_without_changes` is deliberately absent: the honest negative maps to
        # `completed`.
        "required_steps_unfulfilled",
        # Issue #1706: the reaper's cause when an external wait ran out (`timed_out`).
        "external_wait_expired",
    }
    assert len(python_mapping) == 13


@pytest.mark.parametrize("event_type", sorted(GOLDEN_FIXTURES))
def test_golden_fixture_round_trips_byte_equal(event_type):
    raw = _read_json(GOLDEN_FIXTURES[event_type])
    event = WorkflowRunEventAdapter.validate_python(raw)
    assert event.event_type == event_type
    assert event.model_dump(mode="json") == raw


def test_envelope_v1_snapshot_fixture_pins_v_equal_1():
    raw = _read_json(FIXTURES_DIR / "envelope-v1-snapshot.json")
    assert raw["v"] == 1
    assert WorkflowRunEventAdapter.validate_python(raw).v == 1


def test_envelope_with_wrong_v_fails():
    raw = _read_json(INVALID_FIXTURES_DIR / "wrong-envelope-version.json")
    assert raw["v"] != 1
    with pytest.raises(ValidationError):
        WorkflowRunEventAdapter.validate_python(raw)


def test_assistant_text_delta_without_block_id_is_rejected_naming_it():
    raw = _read_json(INVALID_FIXTURES_DIR / "assistant-text-delta-missing-block-id.json")
    assert raw["event_type"] == "assistant.text.delta"
    assert "block_id" not in raw["payload"]
    with pytest.raises(ValidationError) as exc_info:
        WorkflowRunEventAdapter.validate_python(raw)
    assert "assistant.text.delta" in str(exc_info.value)
    assert "block_id" in str(exc_info.value)


def test_python_only_valid_fixture_is_accepted_here():
    """`sequence_number` is a numeric string in this fixture: Pydantic's lax int coercion accepts
    it (the TypeScript validator must reject it; the contracts vitest checks that)."""
    raw = _read_json(INVALID_FIXTURES_DIR / "python-only-valid-workflow-started.json")
    assert raw["event_type"] == "workflow.started"
    assert isinstance(raw["sequence_number"], str)
    assert WorkflowRunEventAdapter.validate_python(raw).sequence_number == 0


def test_ts_only_valid_fixture_is_rejected_here_naming_tool_started():
    """`timestamp` is a non-ISO string: the TypeScript validator only checks `typeof` (it accepts
    it, per the contracts vitest) while Pydantic's strict `datetime` rejects it."""
    raw = _read_json(INVALID_FIXTURES_DIR / "ts-only-valid-tool-started.json")
    assert raw["event_type"] == "tool.started"
    with pytest.raises(ValidationError) as exc_info:
        WorkflowRunEventAdapter.validate_python(raw)
    assert "tool.started" in str(exc_info.value)


def test_pre_1221_legacy_approval_required_fixture_validates_without_options():
    """`options` is additive AND OPTIONAL (ADR-075 decision 2): a row written before #1221 has no
    `options` key and must still validate on the Postgres replay authority's own adapter."""
    raw = _read_json(FIXTURES_DIR / "workflow-approval-required-legacy-no-options.json")
    assert "options" not in raw["payload"], "fixture must be the genuine pre-#1221 shape"
    event = WorkflowRunEventAdapter.validate_python(raw)
    assert event.payload.options == []
    assert event.payload.proposed_change == {"price": {"from": "199000", "to": "179000"}}


def test_status_line_without_status_code_validates_and_keeps_its_one_field_shape():
    """`status_code` is additive AND OPTIONAL (fast track P85, D78.2)."""
    raw = _read_json(FIXTURES_DIR / "workflow-status-legacy-no-code.json")
    assert "status_code" not in raw["payload"], "fixture must be the genuine pre-P85 shape"
    event = WorkflowRunEventAdapter.validate_python(raw)
    assert event.payload.status_code is None
    assert event.model_dump(mode="json") == raw


def test_coded_status_rejects_model_prose():
    raw = _read_json(GOLDEN_FIXTURES["workflow.status"])
    raw["payload"]["status_code"]["text"] = "Chào bạn, mình đã xem lại sản phẩm."
    with pytest.raises(ValidationError):
        WorkflowRunEventAdapter.validate_python(raw)
