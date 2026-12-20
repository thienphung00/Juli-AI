"""A card's lifecycle state (D375 / D387 / D175 / D221 / D223), one state per card for the screens.

Platform-neutral and pure: the inputs are plain facts the card's own platform package reads
(Shopee: ``shopee_recommendations``), the output is one state, the VN date it began and whether
the seller may re-plan it. Nothing here touches the database.

States::

    approved -> scheduled -> executed -> live -> measuring -> measured -> closed
                                  (API write method only: executing, failed)
    quá hạn (``overdue``): the planned window ended and the card was never executed

The proposal's own ``status`` is not replaced (``approved`` / ``executed`` / ``measured`` stay what
learning, forecasts and measurement read). ``overdue`` and ``closed`` are markers the daily
lifecycle step keeps in the card's metadata; ``scheduled`` / ``live`` / ``measuring`` are derived
from the dates and the measurement clock.

Write methods (``WRITE_METHODS``):

* ``connector_native``: Seller Centre takes a future start time on the form, so the Connector may
  fill the card any day before its start (dates recomputed at fill time); a card filled before
  its start is ``scheduled`` until the start.
* ``connector_non_native``: Seller Centre cannot schedule it; the fill job is held until the
  planned start (VN), so ``scheduled -> executed`` before the start is refused.
* ``api``: a backend job runs at the start (VN) with retries: ``executing``, then ``executed`` or
  ``failed``. Shopee has no API write; TikTok cards use it (second track).

Business dates are VN dates (UTC+7, no DST). Stored timestamps are naive UTC.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from juli_backend.services.shop_proposals.cycle import ProposalError

#: Vietnam has one offset all year
VN_OFFSET = timedelta(hours=7)

METHOD_CONNECTOR_NATIVE = "connector_native"
METHOD_CONNECTOR_NON_NATIVE = "connector_non_native"
METHOD_API = "api"
WRITE_METHODS: tuple[str, ...] = (METHOD_CONNECTOR_NATIVE, METHOD_CONNECTOR_NON_NATIVE, METHOD_API)

STATE_APPROVED = "approved"
STATE_SCHEDULED = "scheduled"
STATE_EXECUTING = "executing"
STATE_FAILED = "failed"
STATE_EXECUTED = "executed"
STATE_LIVE = "live"
STATE_MEASURING = "measuring"
STATE_MEASURED = "measured"
STATE_OVERDUE = "overdue"
STATE_CLOSED = "closed"
STATES: tuple[str, ...] = (
    STATE_APPROVED,
    STATE_SCHEDULED,
    STATE_EXECUTING,
    STATE_FAILED,
    STATE_EXECUTED,
    STATE_LIVE,
    STATE_MEASURING,
    STATE_MEASURED,
    STATE_OVERDUE,
    STATE_CLOSED,
)
#: the seller-facing words (B renders them; kept here so every surface says the same)
STATE_LABELS: dict[str, str] = {
    STATE_APPROVED: "Đã duyệt",
    STATE_SCHEDULED: "Đã lên lịch",
    STATE_EXECUTING: "Đang thực hiện",
    STATE_FAILED: "Thất bại",
    STATE_EXECUTED: "Đã làm",
    STATE_LIVE: "Đang chạy",
    STATE_MEASURING: "Đang đo",
    STATE_MEASURED: "Đã đo",
    STATE_OVERDUE: "Quá hạn",
    STATE_CLOSED: "Đã đóng",
}

#: ``closed_reason`` values
CLOSED_INCONCLUSIVE = "khong_ket_luan"
CLOSED_FINISHED = "finished"
#: D524 F3 / D526: an approved card never executed, closed this many days after its approval
CLOSED_OVERDUE = "overdue"
CLOSED_REASONS: tuple[str, ...] = (CLOSED_INCONCLUSIVE, CLOSED_FINISHED, CLOSED_OVERDUE)
#: D387: the outcome a card closed unconfirmed carries
LABEL_INCONCLUSIVE = "Không kết luận"
#: the seller-facing word of the ``overdue`` close reason (the same word as the quá hạn state)
LABEL_OVERDUE = "Quá hạn"
#: D524 F3 / Q185: an approved, never executed card expires this long after its planned start
#: (the approval when it has none, or when the start is earlier)
OVERDUE_CLOSE_AFTER = timedelta(days=14)
#: D387: a card still unconfirmed this many days after its window would have ended is closed
UNCONFIRMED_CLOSE_DAYS = 7
#: D175 / D221: a finished card leaves the board this many days after its measurement ended
FINISHED_CLOSE_DAYS = 14
#: the window of a card with no planned end and no plan length
DEFAULT_PLAN_DAYS = 14

ERROR_ILLEGAL = "lifecycle_illegal_transition"

_CONNECTOR_COMMON: dict[str, frozenset[str]] = {
    STATE_APPROVED: frozenset({STATE_SCHEDULED, STATE_EXECUTED, STATE_OVERDUE, STATE_CLOSED}),
    STATE_EXECUTED: frozenset({STATE_LIVE, STATE_CLOSED}),
    STATE_LIVE: frozenset({STATE_MEASURING, STATE_MEASURED}),
    STATE_MEASURING: frozenset({STATE_MEASURED}),
    STATE_MEASURED: frozenset({STATE_CLOSED}),
    # re-plan (new dates / options), a late execution, or the 7-day close
    STATE_OVERDUE: frozenset({STATE_APPROVED, STATE_SCHEDULED, STATE_EXECUTED, STATE_CLOSED}),
    STATE_CLOSED: frozenset(),
}
TRANSITIONS: dict[str, dict[str, frozenset[str]]] = {
    METHOD_CONNECTOR_NATIVE: {
        **_CONNECTOR_COMMON,
        # filled any day before the start: Seller Centre holds it until then
        STATE_SCHEDULED: frozenset({STATE_APPROVED, STATE_EXECUTED, STATE_OVERDUE, STATE_CLOSED}),
    },
    METHOD_CONNECTOR_NON_NATIVE: {
        **_CONNECTOR_COMMON,
        # held until the planned start: it becomes ``approved`` (fillable) first
        STATE_SCHEDULED: frozenset({STATE_APPROVED, STATE_OVERDUE, STATE_CLOSED}),
    },
    METHOD_API: {
        STATE_APPROVED: frozenset({STATE_SCHEDULED, STATE_EXECUTING, STATE_OVERDUE, STATE_CLOSED}),
        STATE_SCHEDULED: frozenset({STATE_APPROVED, STATE_EXECUTING, STATE_OVERDUE, STATE_CLOSED}),
        STATE_EXECUTING: frozenset({STATE_EXECUTED, STATE_FAILED}),
        # a retry, or the window passes
        STATE_FAILED: frozenset({STATE_EXECUTING, STATE_OVERDUE, STATE_CLOSED}),
        STATE_EXECUTED: frozenset({STATE_LIVE, STATE_CLOSED}),
        STATE_LIVE: frozenset({STATE_MEASURING, STATE_MEASURED}),
        STATE_MEASURING: frozenset({STATE_MEASURED}),
        STATE_MEASURED: frozenset({STATE_CLOSED}),
        STATE_OVERDUE: frozenset({STATE_APPROVED, STATE_SCHEDULED, STATE_CLOSED}),
        STATE_CLOSED: frozenset(),
    },
}


def allowed(method: str, current: str, target: str) -> bool:
    return target in TRANSITIONS[method].get(current, frozenset())


def check_transition(method: str, current: str, target: str) -> None:
    """Refuse an illegal move (409). ``method`` must be one of :data:`WRITE_METHODS`."""
    if method not in TRANSITIONS:
        raise ProposalError(ERROR_ILLEGAL, 409, f"unknown write method {method}")
    if not allowed(method, current, target):
        raise ProposalError(ERROR_ILLEGAL, 409, f"{current} -> {target}")


# ----------------------------------------------------------------------------------- VN dates


def utc_naive(moment: datetime) -> datetime:
    return moment if moment.tzinfo is None else moment.astimezone(UTC).replace(tzinfo=None)


def vn_day(moment: datetime) -> date:
    """The VN calendar day of a moment (naive = UTC, as every stored timestamp)."""
    return (utc_naive(moment) + VN_OFFSET).date()


def vn_today(now: datetime | None = None) -> date:
    return vn_day(now if now is not None else datetime.now(UTC))


def vn_midnight_utc(day: date) -> datetime:
    """00:00 VN of ``day`` as naive UTC (17:00 UTC the day before)."""
    return datetime(day.year, day.month, day.day) - VN_OFFSET


# ------------------------------------------------------------------------------- derivation


@dataclass(frozen=True)
class CardFacts:
    """What the state is read from. Dates are VN days; timestamps naive UTC."""

    status: str
    planned_start: date | None = None
    planned_end: date | None = None
    plan_days: int | None = None
    approved_at: datetime | None = None
    executed_at: datetime | None = None
    #: the confirmed measurement start day (the clock), ``None`` while unconfirmed
    clock_day: date | None = None
    #: the measurement window closed (set done / cut) or the proposal is ``measured``
    measured: bool = False
    #: the last day the measurement covered (set end or cut day)
    measure_end: date | None = None
    overdue_since: date | None = None
    closed_at: datetime | None = None
    closed_reason: str | None = None
    #: API write method only: ``executing`` | ``failed`` while the job runs / after it gave up
    api_state: str | None = None
    api_state_since: datetime | None = None


@dataclass(frozen=True)
class CardState:
    state: str
    since: date | None
    can_replan: bool

    def fields(self, facts: CardFacts) -> dict[str, Any]:
        """The API fields B reads (L11)."""
        return {
            "state": self.state,
            "state_label": STATE_LABELS[self.state],
            "state_since": None if self.since is None else self.since.isoformat(),
            "closed_at": None if facts.closed_at is None else facts.closed_at.isoformat() + "Z",
            "closed_reason": facts.closed_reason,
            "can_replan": self.can_replan,
        }


_NOT_EXECUTED = frozenset({"approved", "planned"})


def window_end(facts: CardFacts) -> date | None:
    """The last day of the card's planned window: the planned end, else the start + plan days."""
    if facts.planned_end is not None:
        return facts.planned_end
    if facts.planned_start is None:
        return None
    return facts.planned_start + timedelta(days=int(facts.plan_days or DEFAULT_PLAN_DAYS) - 1)


def _day(moment: datetime | None) -> date | None:
    return None if moment is None else vn_day(moment)


def derive(facts: CardFacts, today: date, method: str = METHOD_CONNECTOR_NON_NATIVE) -> CardState:
    """The card's one state and the VN day it began. Statuses outside the lifecycle (draft, sent,
    withdrawn, ...) read as their own status with no ``since``."""
    if facts.closed_at is not None:
        return CardState(STATE_CLOSED, _day(facts.closed_at), False)
    if facts.measured or facts.status == "measured":
        return CardState(STATE_MEASURED, facts.measure_end, False)
    if facts.status in _NOT_EXECUTED:
        if facts.overdue_since is not None:
            return CardState(STATE_OVERDUE, facts.overdue_since, True)
        if method == METHOD_API and facts.api_state in (STATE_EXECUTING, STATE_FAILED):
            return CardState(facts.api_state, _day(facts.api_state_since), False)
        start = facts.planned_start
        if start is not None and today < start:
            return CardState(STATE_SCHEDULED, _day(facts.approved_at), False)
        since = start if start is not None else _day(facts.approved_at)
        return CardState(STATE_APPROVED, since, False)
    if facts.status == "executed":
        if facts.clock_day is None:
            start = facts.planned_start
            if start is not None and today < start:
                # filled before its start: Seller Centre holds it (native kinds)
                return CardState(STATE_SCHEDULED, _day(facts.executed_at), False)
            return CardState(STATE_EXECUTED, _day(facts.executed_at), False)
        if today <= facts.clock_day:
            return CardState(STATE_LIVE, facts.clock_day, False)
        return CardState(STATE_MEASURING, facts.clock_day + timedelta(days=1), False)
    return CardState(facts.status, None, False)


# ------------------------------------------------------------------------------- daily rules


def overdue_due(facts: CardFacts, today: date) -> bool:
    """Quá hạn: approved, never executed, its window ended before today, not yet marked."""
    if facts.status not in _NOT_EXECUTED or facts.overdue_since or facts.closed_at:
        return False
    end = window_end(facts)
    return end is not None and end < today


def close_reason_due(facts: CardFacts, today: date) -> str | None:
    """D387: still unconfirmed 7 days after its window would have ended -> ``khong_ket_luan``.
    D175 / D221: a measured card 14 days after its measurement ended -> ``finished`` (an older one
    closes on the first run). ``None`` = nothing to close."""
    if facts.closed_at is not None:
        return None
    if facts.measured or facts.status == "measured":
        if facts.measure_end is None:
            return None
        return (
            CLOSED_FINISHED if today >= facts.measure_end + timedelta(FINISHED_CLOSE_DAYS) else None
        )
    unconfirmed = facts.status in _NOT_EXECUTED or (
        facts.status == "executed" and facts.clock_day is None
    )
    if not unconfirmed:
        return None
    end = window_end(facts)
    if end is None and facts.executed_at is not None:
        end = vn_day(facts.executed_at) + timedelta(int(facts.plan_days or DEFAULT_PLAN_DAYS) - 1)
    if end is None:
        return None
    return CLOSED_INCONCLUSIVE if today > end + timedelta(UNCONFIRMED_CLOSE_DAYS) else None


def overdue_close_due(facts: CardFacts, now: datetime) -> bool:
    """D524 F3 / D526: an approved card that was never executed and is not closed expires
    :data:`OVERDUE_CLOSE_AFTER` after its planned start (Q185) and closes as ``overdue``: the
    later of the approval and 00:00 VN of the planned start, so a card scheduled far ahead never
    closes before it starts and a start before the approval counts from the approval. An executed
    or measured card keeps D221; a card with no approval time is never closed by this rule."""
    if facts.closed_at is not None or facts.status not in _NOT_EXECUTED:
        return False
    if facts.approved_at is None:
        return False
    return utc_naive(now) >= overdue_clock_start(facts.approved_at, facts.planned_start) + (
        OVERDUE_CLOSE_AFTER
    )


def overdue_clock_start(approved_at: datetime, planned_start: date | None) -> datetime:
    """Where the 14-day window of an approved card starts (naive UTC): the later of the approval
    and 00:00 VN of the planned start (Q185). The overdue close and the open-card window of the
    attribution (``tiktok_cards.match.open_card_at``) both count from here."""
    since = utc_naive(approved_at)
    if planned_start is not None:
        since = max(since, vn_midnight_utc(planned_start))
    return since


# ---------------------------------------------------------------------- metadata (persisted)

META_KEY = "lifecycle"


def facts_meta(meta: Mapping[str, Any] | None) -> dict[str, Any]:
    """The lifecycle part of a card's metadata, parsed (``{}`` when absent)."""
    raw = dict((meta or {}).get(META_KEY) or {})
    out: dict[str, Any] = {}
    for key in ("planned_end", "overdue_since"):
        if raw.get(key):
            out[key] = date.fromisoformat(str(raw[key]))
    for key in ("closed_at", "api_state_since"):
        if raw.get(key):
            out[key] = datetime.fromisoformat(str(raw[key]))
    for key in ("closed_reason", "api_state"):
        if raw.get(key):
            out[key] = str(raw[key])
    return out


def mark_overdue(meta: Mapping[str, Any] | None, today: date) -> dict[str, Any]:
    """The metadata patch that marks the card quá hạn (history kept; nothing cancelled)."""
    block = dict((meta or {}).get(META_KEY) or {})
    block["overdue_since"] = today.isoformat()
    return {META_KEY: block}


def mark_closed(meta: Mapping[str, Any] | None, reason: str, now: datetime) -> dict[str, Any]:
    if reason not in CLOSED_REASONS:
        raise ValueError(reason)
    block = dict((meta or {}).get(META_KEY) or {})
    block["closed_at"] = utc_naive(now).isoformat()
    block["closed_reason"] = reason
    if reason == CLOSED_INCONCLUSIVE:
        block["outcome"] = LABEL_INCONCLUSIVE
    return {META_KEY: block}


def replan_patch(
    meta: Mapping[str, Any] | None, *, planned_end: date | None, now: datetime
) -> dict[str, Any]:
    """Re-plan a quá hạn card: the marker goes, the history of it stays (``replanned``)."""
    block = dict((meta or {}).get(META_KEY) or {})
    since = block.pop("overdue_since", None)
    history = list(block.get("replanned") or [])
    history.append({"was_overdue_since": since, "at": utc_naive(now).isoformat()})
    block["replanned"] = history
    if planned_end is not None:
        block["planned_end"] = planned_end.isoformat()
    else:
        block.pop("planned_end", None)
    return {META_KEY: block}


#: ``LIKE`` patterns of the two stopping markers in ``action_cards.metadata_json`` (``json.dumps``
#: default separators; a ``replanned`` entry's ``was_overdue_since`` does not match)
OVERDUE_LIKE = '%"overdue_since": "%'
CLOSED_LIKE = '%"closed_at": "%'


def is_closed_or_overdue(meta: Mapping[str, Any] | None) -> bool:
    block = (meta or {}).get(META_KEY) or {}
    return bool(block.get("closed_at") or block.get("overdue_since"))
