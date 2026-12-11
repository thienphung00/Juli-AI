"""The pure facts reader (L1): a TikTok card's own facts -> ``lifecycle.CardFacts``.

The TikTok card keeps its ``action_cards.status`` (``approved`` after Duyệt, as before); its
lifecycle status is read from what happened to it:

* ``executed``: the card's run wrote the change (a ``succeeded`` write ``tool_executions`` row),
  Juli verified the promotion live on TikTok (``run_lever_flows.measurement_start``), or the
  lifecycle block carries ``executed_at`` (a write found on TikTok by the read-back, or an early
  execution, Q111);
* ``measured``: the run's 14-day final measurement exists (``run_measurement_finals``).

Measurement day 0 is the real execution day (Q111: an early execution measures from its real
date); for a promotion, the day it starts on TikTok. The clock (``clock_day``) is set from day 0
on, so the card reads ``executed`` before it, ``live`` on it and ``measuring`` after it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from juli_backend.services.shop_proposals import lifecycle
from juli_backend.services.tiktok_cards import plan as plan_module

#: the measurement window (``lever_flows.measurement.RUN_DAYS``)
MEASURE_DAYS = 14


@dataclass(frozen=True)
class CardInputs:
    """What one TikTok card's state is read from. Timestamps naive UTC, days VN."""

    method: str
    meta: Mapping[str, Any] = field(default_factory=dict)
    approved_at: datetime | None = None
    #: the first ``succeeded`` write of the card's runs
    written_at: datetime | None = None
    #: the promotion's start on TikTok, once Juli verified it (promotion runs)
    promotion_day0: date | None = None
    #: the run's final measurement exists
    measured: bool = False


def _executed_at(inputs: CardInputs) -> datetime | None:
    life = plan_module.block(inputs.meta)
    found = (
        [lifecycle.utc_naive(datetime.fromisoformat(str(life["executed_at"])))]
        if life.get("executed_at")
        else []
    )
    if inputs.written_at is not None:
        found.append(lifecycle.utc_naive(inputs.written_at))
    if inputs.promotion_day0 is not None:
        found.append(lifecycle.vn_midnight_utc(inputs.promotion_day0))
    return min(found) if found else None


def day0(inputs: CardInputs) -> date | None:
    """Measurement day 0: the promotion's start, else the real execution VN day."""
    if inputs.promotion_day0 is not None:
        return inputs.promotion_day0
    executed = _executed_at(inputs)
    return None if executed is None else lifecycle.vn_day(executed)


def card_facts(inputs: CardInputs, today: date) -> lifecycle.CardFacts:
    life = lifecycle.facts_meta(inputs.meta)
    start, end = plan_module.planned_window(inputs.meta, inputs.approved_at)
    executed_at = _executed_at(inputs)
    zero = day0(inputs)
    if inputs.measured and zero is not None:
        status = "measured"
    elif executed_at is not None:
        status = "executed"
    else:
        status = "approved"
    api = inputs.method == plan_module.METHOD_API
    return lifecycle.CardFacts(
        status=status,
        # an executed card is past its plan: an early execution reads executed, not scheduled
        planned_start=start if status == "approved" else None,
        planned_end=end,
        plan_days=plan_module.PLAN_DAYS,
        approved_at=inputs.approved_at,
        executed_at=executed_at,
        clock_day=zero if zero is not None and today >= zero else None,
        measured=status == "measured",
        measure_end=None if zero is None else zero + timedelta(days=MEASURE_DAYS),
        overdue_since=life.get("overdue_since"),
        closed_at=life.get("closed_at"),
        closed_reason=life.get("closed_reason"),
        api_state=life.get("api_state") if api else None,
        api_state_since=life.get("api_state_since") if api else None,
    )


def state(inputs: CardInputs, today: date) -> lifecycle.CardState:
    method = plan_module.TRANSITION_METHOD[inputs.method]
    return lifecycle.derive(card_facts(inputs, today), today, method)


def api_fields(inputs: CardInputs, today: date) -> dict[str, Any]:
    """The L11 fields (same names / values as ``lifecycle_sweep.api_fields``) plus the plan."""
    facts = card_facts(inputs, today)
    method = plan_module.TRANSITION_METHOD[inputs.method]
    out = lifecycle.derive(facts, today, method).fields(facts)
    start, end = plan_module.planned_window(inputs.meta, inputs.approved_at)
    out["planned_start"] = None if start is None else start.isoformat()
    out["planned_end"] = None if end is None else end.isoformat()
    out["write_method"] = inputs.method
    # the real execution moment (the first landed write, an early 'Đã làm', or a verified
    # promotion start): stored so Đo lường shows the day the change reached TikTok
    out["executed_at"] = None if facts.executed_at is None else facts.executed_at.isoformat() + "Z"
    out[OUTSIDE_KEY] = outside_changes(inputs.meta)
    return out


#: Q114 / D420 F1: seller changes on TikTok to a field an open, not-yet-started card would
#: change, stored on the card (``lifecycle.outside_changes``, ``{field: {value, at, planned}}``)
OUTSIDE_KEY = "outside_changes"
_OUTSIDE_ORDER = ("title", "description", "main_images", "price")


def outside_changes(meta: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The card's stored outside changes as API rows (``field``, ``value``, ``at``, ``planned``)."""
    stored = plan_module.block(meta).get(OUTSIDE_KEY)
    if not isinstance(stored, dict):
        return []
    order = {name: i for i, name in enumerate(_OUTSIDE_ORDER)}
    return [
        {"field": name, **row}
        for name, row in sorted(stored.items(), key=lambda kv: order.get(kv[0], len(order)))
        if isinstance(row, dict)
    ]
