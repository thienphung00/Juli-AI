"""The TikTok card lifecycle (D418): planned start / end, the start-time write with read-back and
retries, the promotion verify-only path, the daily quá hạn / close step and the API fields.

Reuses the shared state machine ``services.shop_proposals.lifecycle`` as is (D404); no Shopee
card logic is shared (D395). See ``MODULE.md``.
"""

from juli_backend.services.tiktok_cards.compare import LANDED, NOT_LANDED, UNDECIDABLE
from juli_backend.services.tiktok_cards.facts import CardInputs, api_fields, card_facts, state
from juli_backend.services.tiktok_cards.jobs import (
    MAX_TRIES,
    RETRY_AFTER,
    SCHEDULED_REASON,
    ReadBack,
    SweepCounts,
    TickResult,
    executed_day,
    fields_by_card,
    guard_run,
    is_parked,
    mark_executed,
    on_approved,
    refresh_fields,
    run_ids_by_card,
    starts_now,
    stored_fields,
    sweep,
    tick,
)
from juli_backend.services.tiktok_cards.match import on_external_change
from juli_backend.services.tiktok_cards.plan import (
    METHOD_API,
    METHOD_VERIFY,
    PLAN_DAYS,
    Plan,
    plan_for,
    write_method,
)

__all__ = [
    "LANDED",
    "MAX_TRIES",
    "METHOD_API",
    "METHOD_VERIFY",
    "NOT_LANDED",
    "PLAN_DAYS",
    "RETRY_AFTER",
    "SCHEDULED_REASON",
    "CardInputs",
    "Plan",
    "ReadBack",
    "SweepCounts",
    "TickResult",
    "UNDECIDABLE",
    "api_fields",
    "card_facts",
    "executed_day",
    "fields_by_card",
    "guard_run",
    "is_parked",
    "mark_executed",
    "on_approved",
    "on_external_change",
    "refresh_fields",
    "run_ids_by_card",
    "stored_fields",
    "plan_for",
    "starts_now",
    "state",
    "sweep",
    "tick",
    "write_method",
]
