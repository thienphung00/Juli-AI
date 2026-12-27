"""One status set and one named transition table for a decision card (ETL-R5, spec v10 §6.4 L4).

Pure: no database. ``writer`` applies these rules to ``decision_cards`` and its legacy mirror.

**Statuses** are the ten ``shop_proposals.status`` values. The derived lifecycle of
``services/shop_proposals/lifecycle.py`` (D375 / D387 / D175 / D221 / D524) keeps its shape:

* ``overdue`` (quá hạn) and ``closed`` are **markers** over the status (``overdue_since``,
  ``closed_at`` + ``closed_reason`` on the row), moved by the named marker transitions
  ``mark_overdue`` / ``replan`` / ``close``. They are not statuses: a closed measured card is
  still ``measured``, which learning, forecasts and measurement read (lifecycle.py contract).
* ``scheduled`` / ``executing`` / ``failed`` / ``live`` / ``measuring`` follow from dates and the
  measurement clock and are derived on read (``lifecycle.derive``), never stored.

Every move today's writers make is one named transition; anything else raises
:class:`IllegalTransition`.
"""

from __future__ import annotations

from collections.abc import Mapping

from juli_backend.services.capabilities import reads_seller_centre, seller_centre_platforms

DRAFT = "draft"
SENT = "sent"
APPROVED = "approved"
REJECTED = "rejected"
CHANGES_REQUESTED = "changes_requested"
EXECUTED = "executed"
MEASURED = "measured"
WITHDRAWN = "withdrawn"
SUPERSEDED = "superseded"
PLANNED = "planned"
STATUSES: tuple[str, ...] = (
    DRAFT,
    SENT,
    APPROVED,
    REJECTED,
    CHANGES_REQUESTED,
    EXECUTED,
    MEASURED,
    WITHDRAWN,
    SUPERSEDED,
    PLANNED,
)
#: a card still open for its key: the S4 duplicate rule's statuses (``store.OPEN_STATUSES``)
OPEN_STATUSES: tuple[str, ...] = (DRAFT, SENT, CHANGES_REQUESTED, PLANNED, APPROVED, EXECUTED)

#: transition -> {from status: the statuses it may reach}
TRANSITIONS: Mapping[str, Mapping[str, frozenset[str]]] = {
    "send": {DRAFT: frozenset({SENT})},
    "plan_add": {SENT: frozenset({PLANNED}), CHANGES_REQUESTED: frozenset({PLANNED})},
    # back to the status the card had before it was planned (``prior_status``)
    "plan_remove": {PLANNED: frozenset({SENT, APPROVED, CHANGES_REQUESTED})},
    "approve": {SENT: frozenset({APPROVED}), PLANNED: frozenset({APPROVED})},
    # a confirmed plan approves the cards it holds, all planned (GAP-plan-approve-no-guard)
    "plan_approve": {PLANNED: frozenset({APPROVED})},
    "reject": {SENT: frozenset({REJECTED}), CHANGES_REQUESTED: frozenset({REJECTED})},
    "request_change": {SENT: frozenset({CHANGES_REQUESTED})},
    "revise": {SENT: frozenset({SUPERSEDED}), CHANGES_REQUESTED: frozenset({SUPERSEDED})},
    "withdraw": {s: frozenset({WITHDRAWN}) for s in (DRAFT, SENT, CHANGES_REQUESTED, APPROVED)},
    # the owner's board reset (``cycle.REASON_RESET``) also withdraws planned and executed cards
    "reset": {
        s: frozenset({WITHDRAWN})
        for s in (DRAFT, SENT, CHANGES_REQUESTED, APPROVED, PLANNED, EXECUTED)
    },
    "reopen_expired": {WITHDRAWN: frozenset({SENT})},
    "execute": {APPROVED: frozenset({EXECUTED})},
    "measure": {EXECUTED: frozenset({MEASURED})},
}

#: marker transitions: the statuses each applies to (``lifecycle._NOT_EXECUTED`` and friends)
_NOT_EXECUTED = frozenset({APPROVED, PLANNED})
MARKERS: Mapping[str, frozenset[str]] = {
    "mark_overdue": _NOT_EXECUTED,
    "replan": _NOT_EXECUTED,
    "close": frozenset({APPROVED, PLANNED, EXECUTED, MEASURED}),
}


class IllegalTransition(ValueError):
    """A move the table does not allow (the routes answer 409 ``lifecycle_illegal_transition``)."""

    code = "lifecycle_illegal_transition"


class UnknownOrigin(ValueError):
    """A legacy origin with no mapping: never guessed (Q274)."""


def target(name: str, current: str, *, to: str | None = None) -> str:
    """The status ``name`` moves a ``current`` card to. ``to`` names the target when the
    transition has more than one (``plan_remove``); it must be one of them."""
    rule = TRANSITIONS.get(name)
    if rule is None:
        raise IllegalTransition(f"unknown transition {name}")
    reach = rule.get(current)
    if not reach:
        raise IllegalTransition(f"{name}: {current} -> ?")
    if to is None:
        if len(reach) != 1:
            raise IllegalTransition(f"{name}: {current} needs a target of {sorted(reach)}")
        (only,) = reach
        return only
    if to not in reach:
        raise IllegalTransition(f"{name}: {current} -> {to}")
    return to


def check_open(name: str, *, closed: bool) -> None:
    """A closed card takes no further move."""
    if closed:
        raise IllegalTransition(f"{name}: the card is closed")


def marker_allowed(name: str, status: str, *, overdue: bool, closed: bool) -> bool:
    if closed or status not in MARKERS.get(name, frozenset()):
        return False
    if name == "mark_overdue":
        return not overdue
    if name == "replan":
        return overdue
    return True


def check_marker(name: str, status: str, *, overdue: bool, closed: bool) -> None:
    if name not in MARKERS:
        raise IllegalTransition(f"unknown marker transition {name}")
    if not marker_allowed(name, status, overdue=overdue, closed=closed):
        raise IllegalTransition(f"{name}: {status} (overdue={overdue}, closed={closed})")


# ---------------------------------------------------------------------------- origin / level

ENGINE = "engine"
MANUAL = "manual"
CHAT = "chat"
ORIGINS: tuple[str, ...] = (ENGINE, MANUAL, CHAT)
#: legacy ``metadata_json.origin`` -> origin (Q274). ``None`` = an engine card (it stores none).
_ORIGIN_MAP: Mapping[str | None, str] = {
    None: ENGINE,
    ENGINE: ENGINE,
    MANUAL: MANUAL,
    "import": MANUAL,
    "external": MANUAL,
    "agent": CHAT,
    CHAT: CHAT,
}


def origin_of(raw: str | None) -> str:
    try:
        return _ORIGIN_MAP[raw]
    except KeyError:
        raise UnknownOrigin(f"no decision origin for legacy origin {raw!r}") from None


LEVEL_SHOP = "shop"
LEVEL_PRODUCT = "product"
LEVELS: tuple[str, ...] = (LEVEL_SHOP, LEVEL_PRODUCT)
_LEVEL_MAP: Mapping[str, str] = {"item": LEVEL_PRODUCT, "shop": LEVEL_SHOP, "campaign": LEVEL_SHOP}


def level_of(subject_type: str) -> str:
    try:
        return _LEVEL_MAP[subject_type]
    except KeyError:
        raise ValueError(f"no decision level for subject type {subject_type!r}") from None


def mirrors(platform: str) -> bool:
    """A proposal of this platform has a decision card: the recommendation engine's cards stand
    on the Seller Centre pages Juli reads the platform from (``services/capabilities``,
    ``reads_seller_centre``). Shopee today; TikTok (open API) none (D395)."""
    return reads_seller_centre(platform)


def mirrored_platforms() -> tuple[str, ...]:
    """The platforms :func:`mirrors` is true for (a read filter)."""
    return seller_centre_platforms()
