"""D375 / D387 / D175 card lifecycle: the pure state machine (``shop_proposals.lifecycle``)."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from juli_backend.services.shop_proposals import lifecycle as lc
from juli_backend.services.shop_proposals.cycle import ProposalError

# ------------------------------------------------------------------ L1: one table per method

_CONNECTOR_PATH = [
    ("approved", "scheduled", True),
    ("scheduled", "approved", True),
    ("approved", "executed", True),
    ("executed", "live", True),
    ("live", "measuring", True),
    ("measuring", "measured", True),
    ("measured", "closed", True),
    ("approved", "overdue", True),
    ("overdue", "approved", True),  # re-plan
    ("overdue", "closed", True),  # D387 7-day close
    ("executed", "closed", True),  # unconfirmed 7 days after the window
    # refused
    ("approved", "executing", False),
    ("executed", "failed", False),
    ("closed", "approved", False),
    ("measured", "measuring", False),
    ("live", "approved", False),
    ("measuring", "overdue", False),
]


@pytest.mark.parametrize(("current", "target", "ok"), _CONNECTOR_PATH)
def test_connector_native_transitions(current, target, ok):
    method = lc.METHOD_CONNECTOR_NATIVE
    assert lc.allowed(method, current, target) is ok
    # filled any day before the start
    assert lc.allowed(method, "scheduled", "executed")


@pytest.mark.parametrize(("current", "target", "ok"), _CONNECTOR_PATH)
def test_connector_non_native_transitions(current, target, ok):
    method = lc.METHOD_CONNECTOR_NON_NATIVE
    assert lc.allowed(method, current, target) is ok
    # held until the planned start: never executed straight from scheduled
    assert not lc.allowed(method, "scheduled", "executed")


@pytest.mark.parametrize(
    ("current", "target", "ok"),
    [
        ("approved", "scheduled", True),
        ("scheduled", "executing", True),
        ("executing", "executed", True),
        ("executing", "failed", True),
        ("failed", "executing", True),  # retry
        ("failed", "overdue", True),
        ("executed", "live", True),
        ("live", "measuring", True),
        ("measuring", "measured", True),
        ("measured", "closed", True),
        ("approved", "overdue", True),
        ("overdue", "scheduled", True),
        # refused
        ("approved", "executed", False),  # an API card goes through executing
        ("scheduled", "executed", False),
        ("executed", "failed", False),
        ("closed", "executing", False),
    ],
)
def test_api_transitions(current, target, ok):
    assert lc.allowed(lc.METHOD_API, current, target) is ok


def test_an_illegal_transition_is_refused_with_409():
    with pytest.raises(ProposalError) as excinfo:
        lc.check_transition(lc.METHOD_CONNECTOR_NON_NATIVE, "closed", "approved")
    assert excinfo.value.status == 409
    assert excinfo.value.code == lc.ERROR_ILLEGAL
    with pytest.raises(ProposalError) as unknown:
        lc.check_transition("fax", "approved", "scheduled")
    assert unknown.value.status == 409


def test_every_method_table_covers_every_state_it_names():
    for method, table in lc.TRANSITIONS.items():
        for current, targets in table.items():
            assert current in lc.STATES, (method, current)
            assert targets <= set(lc.STATES), (method, current)
        assert table[lc.STATE_CLOSED] == frozenset()


# ------------------------------------------------------------------------ VN dates (L5)


def test_vn_day_at_2330_utc_is_the_next_day():
    assert lc.vn_day(datetime(2026, 12, 9, 23, 30)) == date(2026, 12, 10)
    assert lc.vn_day(datetime(2026, 12, 9, 16, 59)) == date(2026, 12, 9)
    assert lc.vn_midnight_utc(date(2026, 12, 10)) == datetime(2026, 12, 9, 17, 0)


# ------------------------------------------------------------------------------ derivation

TODAY = date(2026, 12, 10)


def _f(**kw) -> lc.CardFacts:
    return lc.CardFacts(**kw)


def test_derive_walks_the_connector_states():
    approved_at = datetime(2026, 12, 1, 3, 0)
    future = _f(status="approved", planned_start=date(2026, 12, 12), approved_at=approved_at)
    assert lc.derive(future, TODAY).state == "scheduled"
    assert lc.derive(future, TODAY).since == date(2026, 12, 1)
    due = _f(status="approved", planned_start=date(2026, 12, 10), approved_at=approved_at)
    got = lc.derive(due, TODAY)
    assert (got.state, got.since) == ("approved", date(2026, 12, 10))
    done = _f(status="executed", planned_start=TODAY, executed_at=datetime(2026, 12, 9, 23, 30))
    got = lc.derive(done, TODAY)
    assert (got.state, got.since) == ("executed", TODAY)  # 23:30 UTC = next VN day
    live = _f(status="executed", executed_at=datetime(2026, 12, 9, 3), clock_day=TODAY)
    assert lc.derive(live, TODAY).state == "live"
    measuring = _f(status="executed", clock_day=date(2026, 12, 5))
    got = lc.derive(measuring, TODAY)
    assert (got.state, got.since) == ("measuring", date(2026, 12, 6))
    measured = _f(
        status="executed",
        clock_day=date(2026, 11, 1),
        measured=True,
        measure_end=date(2026, 11, 28),
    )
    got = lc.derive(measured, TODAY)
    assert (got.state, got.since) == ("measured", date(2026, 11, 28))
    closed = _f(
        status="measured", closed_at=datetime(2026, 12, 9, 20, 0), closed_reason=lc.CLOSED_FINISHED
    )
    got = lc.derive(closed, TODAY)
    assert (got.state, got.since, got.can_replan) == ("closed", TODAY, False)


def test_a_native_card_filled_before_its_start_reads_scheduled():
    early = _f(
        status="executed", planned_start=date(2026, 12, 15), executed_at=datetime(2026, 12, 8, 2, 0)
    )
    got = lc.derive(early, TODAY, lc.METHOD_CONNECTOR_NATIVE)
    assert (got.state, got.since) == ("scheduled", date(2026, 12, 8))


def test_derive_api_executing_and_failed():
    running = _f(
        status="approved", api_state="executing", api_state_since=datetime(2026, 12, 10, 1, 0)
    )
    assert lc.derive(running, TODAY, lc.METHOD_API).state == "executing"
    failed = _f(status="approved", api_state="failed")
    assert lc.derive(failed, TODAY, lc.METHOD_API).state == "failed"
    # a Connector card ignores an api_state
    assert lc.derive(failed, TODAY).state == "approved"


# --------------------------------------------------------------------- L2 quá hạn + re-plan


def test_overdue_after_the_window_and_replan_clears_it_keeping_history():
    facts = _f(status="approved", planned_start=date(2026, 12, 1), planned_end=date(2026, 12, 7))
    assert lc.overdue_due(facts, date(2026, 12, 7)) is False
    assert lc.overdue_due(facts, date(2026, 12, 8)) is True
    meta = {"other": 1, **lc.mark_overdue({}, date(2026, 12, 8))}
    parsed = lc.facts_meta(meta)
    overdue = _f(
        status="approved",
        planned_start=date(2026, 12, 1),
        planned_end=date(2026, 12, 7),
        overdue_since=parsed["overdue_since"],
    )
    got = lc.derive(overdue, TODAY)
    assert (got.state, got.since, got.can_replan) == ("overdue", date(2026, 12, 8), True)
    assert lc.is_closed_or_overdue(meta)
    assert lc.overdue_due(overdue, TODAY) is False  # already marked: idempotent
    # re-plan: new dates, the marker goes, the history stays
    patch = lc.replan_patch(meta, planned_end=date(2026, 12, 20), now=datetime(2026, 12, 10))
    block = patch[lc.META_KEY]
    assert "overdue_since" not in block
    assert block["replanned"][0]["was_overdue_since"] == "2026-12-08"
    assert block["planned_end"] == "2026-12-20"
    replanned = _f(
        status="approved", planned_start=date(2026, 12, 15), planned_end=date(2026, 12, 20)
    )
    assert lc.derive(replanned, TODAY).state == "scheduled"
    assert not lc.is_closed_or_overdue({**meta, **patch})


def test_no_planned_window_never_goes_overdue_and_plan_days_set_the_end():
    assert lc.overdue_due(_f(status="approved"), TODAY) is False
    short = _f(status="approved", planned_start=date(2026, 12, 1), plan_days=7)
    assert lc.window_end(short) == date(2026, 12, 7)
    assert lc.overdue_due(short, date(2026, 12, 8))
    assert lc.overdue_due(_f(status="executed", planned_start=date(2026, 11, 1)), TODAY) is False


# --------------------------------------------------------------------------- L7 / L8 close


def test_unconfirmed_closes_seven_days_after_the_window_with_khong_ket_luan():
    facts = _f(
        status="approved",
        planned_start=date(2026, 11, 20),
        planned_end=date(2026, 11, 26),
        overdue_since=date(2026, 11, 27),
    )
    assert lc.close_reason_due(facts, date(2026, 12, 3)) is None  # end + 7 not passed
    assert lc.close_reason_due(facts, date(2026, 12, 4)) == lc.CLOSED_INCONCLUSIVE
    unconfirmed = _f(status="executed", executed_at=datetime(2026, 11, 1, 3), plan_days=7)
    assert lc.close_reason_due(unconfirmed, TODAY) == lc.CLOSED_INCONCLUSIVE
    confirmed = _f(
        status="executed",
        executed_at=datetime(2026, 11, 1, 3),
        plan_days=7,
        clock_day=date(2026, 11, 1),
    )
    assert lc.close_reason_due(confirmed, TODAY) is None
    patch = lc.mark_closed({}, lc.CLOSED_INCONCLUSIVE, datetime(2026, 12, 4, 2))
    assert patch[lc.META_KEY]["outcome"] == "Không kết luận"
    parsed = lc.facts_meta(patch)
    assert parsed["closed_reason"] == lc.CLOSED_INCONCLUSIVE
    closed = _f(status="approved", closed_at=parsed["closed_at"])
    assert lc.close_reason_due(closed, TODAY) is None  # idempotent


def test_finished_closes_fourteen_days_after_measurement_end_old_ones_at_once():
    facts = _f(status="executed", measured=True, measure_end=date(2026, 11, 26))
    assert lc.close_reason_due(facts, date(2026, 12, 9)) is None
    assert lc.close_reason_due(facts, date(2026, 12, 10)) == lc.CLOSED_FINISHED
    old = _f(status="measured", measure_end=date(2026, 9, 1))
    assert lc.close_reason_due(old, TODAY) == lc.CLOSED_FINISHED
    assert lc.close_reason_due(_f(status="measured"), TODAY) is None  # no end known
    with pytest.raises(ValueError, match="bogus"):
        lc.mark_closed({}, "bogus", datetime(2026, 12, 10))


def test_api_fields_for_b():
    facts = _f(
        status="measured", closed_at=datetime(2026, 12, 9, 20, 0), closed_reason=lc.CLOSED_FINISHED
    )
    fields = lc.derive(facts, TODAY).fields(facts)
    assert fields == {
        "state": "closed",
        "state_label": "Đã đóng",
        "state_since": "2026-12-10",
        "closed_at": "2026-12-09T20:00:00Z",
        "closed_reason": "finished",
        "can_replan": False,
    }
