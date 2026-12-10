"""A TikTok card's plan (D418): its write method and its planned window, kept in the card's
``metadata_json["lifecycle"]`` block. Pure: nothing here touches the database.

* Write method per card: a promotion lever (``lever_flows.PROMOTION_LEVERS``) is verify-only (the
  seller applies it on Seller Center, Juli verifies it read-only, D13); every other lever is an
  ``api`` write (Juli writes through the TikTok API at the VN start).
* Planned start: the VN day the seller picked on Duyệt, default the approval VN day; planned
  end: start + 7 days. Stored as ISO dates (the API stays ISO; screens show dd/mm/yyyy, D415).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from juli_backend.services.shop_proposals import lifecycle
from juli_backend.services.shop_proposals.cycle import ProposalError

#: Juli writes the change through the TikTok API at the VN start (retries -> failed)
METHOD_API = lifecycle.METHOD_API
#: the seller applies it on Seller Center; Juli only verifies (never executing / failed)
METHOD_VERIFY = "verify"
METHODS: tuple[str, ...] = (METHOD_API, METHOD_VERIFY)

#: D418: planned end = planned start + 7 days
PLAN_DAYS = 7

#: the lifecycle state machine each method is judged by: a verified promotion may be seen live
#: on any day (the seller may apply it early, Q111), like a native-schedule Connector kind
TRANSITION_METHOD: dict[str, str] = {
    METHOD_API: lifecycle.METHOD_API,
    METHOD_VERIFY: lifecycle.METHOD_CONNECTOR_NATIVE,
}

ERROR_START_PAST = "planned_start_in_past"

META_KEY = lifecycle.META_KEY
#: marks a lifecycle block this module wrote (the Shopee proposals share ``action_cards``)
STACK = "tiktok"


def write_method(lever_code: str | None) -> str:
    """``verify`` for a promotion lever, ``api`` for every other lever."""
    from juli_backend.services.lever_flows.flows import is_promotion_lever

    return METHOD_VERIFY if is_promotion_lever(lever_code) else METHOD_API


@dataclass(frozen=True)
class Plan:
    start: date
    end: date
    method: str

    @property
    def iso(self) -> dict[str, str]:
        return {"planned_start": self.start.isoformat(), "planned_end": self.end.isoformat()}


def plan_for(approved_at: datetime, planned_start: date | None, lever_code: str | None) -> Plan:
    """The plan of a card approved at ``approved_at`` (naive UTC). A start before the approval
    VN day is refused (422 ``planned_start_in_past``)."""
    today = lifecycle.vn_day(approved_at)
    start = planned_start or today
    if start < today:
        raise ProposalError(ERROR_START_PAST, 422, f"{start.isoformat()} < {today.isoformat()}")
    return Plan(start, start + timedelta(days=PLAN_DAYS), write_method(lever_code))


def block(meta: Mapping[str, Any] | None) -> dict[str, Any]:
    """A copy of the card's lifecycle block (``{}`` when absent)."""
    return dict((meta or {}).get(META_KEY) or {})


def approval_patch(
    meta: Mapping[str, Any] | None, plan: Plan, approved_at: datetime, *, started: bool
) -> dict[str, Any]:
    """The metadata patch Duyệt writes: the plan, and for an ``api`` card that starts now the
    first try (``executing``)."""
    out = block(meta)
    out.update(plan.iso)
    out["stack"] = STACK
    out["write_method"] = plan.method
    if plan.method == METHOD_API and started:
        moment = lifecycle.utc_naive(approved_at).isoformat()
        out.update(started_at=moment, api_state=lifecycle.STATE_EXECUTING)
        out.update(api_state_since=moment, attempts=1)
    return {META_KEY: out}


def method_of(meta: Mapping[str, Any] | None, lever_code: str | None) -> str:
    """The stored method, else the lever's (a card approved before this module)."""
    stored = block(meta).get("write_method")
    return str(stored) if stored in METHODS else write_method(lever_code)


def planned_window(
    meta: Mapping[str, Any] | None, approved_at: datetime | None
) -> tuple[date | None, date | None]:
    """``(start, end)``: the stored plan, else (a card approved before this module) the approval
    VN day + 7 days."""
    life = block(meta)
    start = date.fromisoformat(str(life["planned_start"])) if life.get("planned_start") else None
    end = date.fromisoformat(str(life["planned_end"])) if life.get("planned_end") else None
    if start is None and approved_at is not None:
        start = lifecycle.vn_day(approved_at)
    if end is None and start is not None:
        end = start + timedelta(days=PLAN_DAYS)
    return start, end
