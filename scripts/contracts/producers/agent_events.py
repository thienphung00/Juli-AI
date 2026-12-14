"""``contracts/agent-events.json``: the agent event stream's envelope and payload shapes."""

from __future__ import annotations

OUTPUT = "agent-events.json"


def build() -> dict:
    from juli_backend.services.agent.events import EVENT_TYPES
    from juli_backend.services.agent.events.envelope import WorkflowRunEventAdapter

    return {
        "event_types": list(EVENT_TYPES),
        "schema": WorkflowRunEventAdapter.json_schema(),
    }
