"""Parity producer: the field and code sets of the P10 wire models.

The web's P10 types (``p10-types``, ``reasons``) and the runs-list mirror in the contracts
package must name exactly these fields and codes; a vitest file in the demo app compares them
(split Phase 2, a3).
"""

from __future__ import annotations

OUTPUT = "parity/p10_wire.json"


def build() -> dict | list:
    from juli_backend.api.routes.agent_runs import WorkflowRunListItem
    from juli_backend.api.routes.demo_decisions import DemoDecisionCard, DemoDecisionCardKpi
    from juli_backend.api.routes.demo_execution import DecisionRejectResponse
    from juli_backend.api.routes.demo_run_changes import RunDeclineResponse
    from juli_backend.api.routes.demo_run_flows import (
        InstructionsResponse,
        PhotoCheckItem,
        RunDetail,
    )
    from juli_backend.models.decision_reasons import ACTION_DECLINE, ACTION_REJECT, ACTION_REVERT
    from juli_backend.services.decision_reasons.reasons import REASON_LABELS_VI
    from juli_backend.services.lever_flows.flows import AWAITING_VALUES

    def fields(model: type) -> list[str]:
        return sorted(model.model_fields)  # type: ignore[attr-defined]

    return {
        "awaiting_values": sorted(AWAITING_VALUES),
        "card_kpi_fields": fields(DemoDecisionCardKpi),
        "card_payload_fields": fields(DemoDecisionCard),
        "cooldown_response_fields": {
            "decision_reject": fields(DecisionRejectResponse),
            "run_decline": fields(RunDeclineResponse),
        },
        "instructions_fields": fields(InstructionsResponse),
        "photo_check_fields": fields(PhotoCheckItem),
        "reason_codes": {
            "DECLINE_REASONS": list(REASON_LABELS_VI[ACTION_DECLINE]),
            "REJECT_REASONS": list(REASON_LABELS_VI[ACTION_REJECT]),
            "REVERT_REASONS": list(REASON_LABELS_VI[ACTION_REVERT]),
        },
        "run_detail_fields": fields(RunDetail),
        "workflow_run_list_item_fields": fields(WorkflowRunListItem),
    }
