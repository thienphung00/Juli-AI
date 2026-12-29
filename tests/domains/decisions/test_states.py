"""ETL-R5 A2: one status set and one named transition table for a decision card.

- every ``shop_proposals.status`` value (the CHECK of migration 109/117) is a decision status;
- every move today's writers make (cycle, plans, measurement, service) is a named transition,
  and every other (status, transition) pair raises ``IllegalTransition``;
- the lifecycle markers (quá hạn, closed) are named transitions over the status, never a status
  that erases ``approved`` / ``executed`` / ``measured`` (learning reads those);
- origin and level map from the legacy rows, and an unknown origin fails loudly (Q274).
"""

from __future__ import annotations

import itertools

import pytest

from juli_backend.domains.decisions import states
from juli_backend.models import shop_proposals as legacy


def test_every_legacy_status_is_a_decision_status():
    assert set(states.STATUSES) == set(legacy.STATUSES)
    assert len(states.STATUSES) == 10


# (transition, from, to) for every move a writer makes today; file:line in the comment
TODAY: tuple[tuple[str, str, str], ...] = (
    ("send", "draft", "sent"),  # cycle.send
    ("plan_add", "sent", "planned"),  # plans.py ADDABLE
    ("plan_add", "changes_requested", "planned"),
    ("plan_remove", "planned", "sent"),  # plans.py prior_status / service._detach_from_plan
    ("plan_remove", "planned", "approved"),  # prior_status approved (probe: 11 rows)
    ("plan_remove", "planned", "changes_requested"),
    ("approve", "sent", "approved"),  # cycle.record_approval
    ("approve", "planned", "approved"),  # a planned card's own approval
    ("plan_approve", "planned", "approved"),  # cycle.plan_approve (a confirmed plan)
    ("reject", "sent", "rejected"),
    ("reject", "changes_requested", "rejected"),  # service.reject: from_states sent/changes
    ("request_change", "sent", "changes_requested"),
    ("revise", "sent", "superseded"),  # cycle.revise
    ("revise", "changes_requested", "superseded"),
    ("withdraw", "draft", "withdrawn"),
    ("withdraw", "sent", "withdrawn"),
    ("withdraw", "changes_requested", "withdrawn"),
    ("withdraw", "approved", "withdrawn"),
    # cycle REASON_RESET: _RESETTABLE = _WITHDRAWABLE | {planned, executed}
    *(("reset", s, "withdrawn") for s in ("draft", "sent", "changes_requested", "approved")),
    ("reset", "planned", "withdrawn"),
    ("reset", "executed", "withdrawn"),
    ("reopen_expired", "withdrawn", "sent"),  # service.reopen_expired
    ("execute", "approved", "executed"),  # cycle.record_execution
    ("measure", "executed", "measured"),  # measurement.py
)


@pytest.mark.parametrize(("name", "src", "dst"), TODAY)
def test_every_move_made_today_is_named_and_allowed(name, src, dst):
    assert states.target(name, src, to=dst) == dst


def test_every_other_status_move_raises():
    allowed = {(n, s, d) for n, s, d in TODAY}
    refused = 0
    for name, rule in states.TRANSITIONS.items():
        for src, dst in itertools.product(states.STATUSES, states.STATUSES):
            if (name, src, dst) in allowed:
                continue
            with pytest.raises(states.IllegalTransition) as excinfo:
                states.target(name, src, to=dst)
            assert excinfo.value.code == "lifecycle_illegal_transition"
            refused += 1
    every = len(states.TRANSITIONS) * len(states.STATUSES) ** 2
    assert refused == every - len(allowed)


def test_an_unknown_transition_raises():
    with pytest.raises(states.IllegalTransition) as excinfo:
        states.target("teleport", "draft")
    assert "teleport" in str(excinfo.value)


def test_a_one_target_transition_needs_no_to():
    assert states.target("send", "draft") == "sent"
    # plan_remove goes back to the prior status: it must be named
    with pytest.raises(states.IllegalTransition):
        states.target("plan_remove", "planned")


def _allowing(name: str, *, overdue: bool, closed: bool) -> set[str]:
    """Every stored status the marker ``name`` is allowed from, for one marker state."""
    return {
        s for s in states.STATUSES if states.marker_allowed(name, s, overdue=overdue, closed=closed)
    }


def test_overdue_marks_only_a_card_never_executed():
    assert _allowing("mark_overdue", overdue=False, closed=False) == {"approved", "planned"}
    assert _allowing("mark_overdue", overdue=True, closed=False) == set()
    assert _allowing("mark_overdue", overdue=False, closed=True) == set()


def test_overdue_refuses_other_statuses():
    refused = set(states.STATUSES) - _allowing("mark_overdue", overdue=False, closed=False)
    assert {"draft", "sent", "executed", "measured", "withdrawn"} <= refused


def test_replan_only_from_overdue_and_close_is_final():
    assert _allowing("replan", overdue=True, closed=False) == {"approved", "planned"}
    assert _allowing("replan", overdue=False, closed=False) == set()
    closable = _allowing("close", overdue=False, closed=False)
    assert closable == {"approved", "planned", "executed", "measured"}
    assert _allowing("close", overdue=False, closed=True) == set()
    for status in ("draft", "sent", "withdrawn", "superseded", "rejected"):
        assert not states.marker_allowed("close", status, overdue=False, closed=False)


def test_a_closed_card_takes_no_further_status_move():
    with pytest.raises(states.IllegalTransition) as excinfo:
        states.check_open("execute", closed=True)
    assert "execute" in str(excinfo.value)
    states.check_open("execute", closed=False)  # an open card: no raise


def test_late_execution_of_an_overdue_card_is_allowed():
    # quá hạn stays an approved card: execute moves it like any approved card
    assert states.target("execute", "approved") == "executed"


def test_open_statuses_are_the_duplicate_rule_statuses():
    from juli_backend.services.shopee_recommendations import store

    assert set(states.OPEN_STATUSES) == set(store.OPEN_STATUSES)


@pytest.mark.parametrize(
    ("raw", "origin"),
    [
        (None, "engine"),
        ("engine", "engine"),
        ("manual", "manual"),
        ("import", "manual"),
        ("external", "manual"),
        ("agent", "chat"),
        ("chat", "chat"),
    ],
)
def test_origin_maps_from_the_legacy_value(raw, origin):
    assert states.origin_of(raw) == origin


def test_an_unknown_origin_fails_loudly():
    with pytest.raises(states.UnknownOrigin) as excinfo:
        states.origin_of("tiktok_agent")
    assert "tiktok_agent" in str(excinfo.value)


@pytest.mark.parametrize(
    ("subject_type", "level"), [("item", "product"), ("shop", "shop"), ("campaign", "shop")]
)
def test_level_maps_from_the_subject_type(subject_type, level):
    assert states.level_of(subject_type) == level


def test_an_unknown_subject_type_fails_loudly():
    with pytest.raises(ValueError) as excinfo:
        states.level_of("order")
    assert "order" in str(excinfo.value)


@pytest.mark.parametrize(
    "src", ["draft", "sent", "changes_requested", "approved", "executed", "withdrawn"]
)
def test_a_plan_approves_only_a_planned_card(src):
    """GAP-plan-approve-no-guard: the plan confirm approves the cards it holds, all planned."""
    with pytest.raises(states.IllegalTransition) as excinfo:
        states.target("plan_approve", src)
    assert f"plan_approve: {src}" in str(excinfo.value)


def test_the_mirrored_platforms_come_from_the_capability_registry():
    """D395: a decision card mirrors a recommendation-engine proposal, and those stand on the
    Seller Centre pages a platform is read from (``can(platform, "read_orders")`` connector):
    Shopee today, TikTok (open API) none. No platform name is compared in the domain."""
    from juli_backend.services.capabilities import seller_centre_platforms

    assert states.mirrored_platforms() == seller_centre_platforms() == ("shopee",)
    assert [states.mirrors(p) for p in ("shopee", "tiktok", "")] == [True, False, False]
