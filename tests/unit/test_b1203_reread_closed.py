"""b1203b-closed: closed change sets (done / cut) are read again once per rows_version, over the
card's own window; the stamp makes a stale figure visible. SQLite; made-up numbers."""

from __future__ import annotations

import copy
from datetime import datetime, timedelta
from unittest import mock

from juli_backend.services.shopee_analytics import materialize
from juli_backend.services.shopee_recommendations import (
    change_sets,
    isolation,
    measure,
    running,
    verification,
)
from tests.unit import test_shopee_reco_learning as learn
from tests.unit.test_b1201d_fix1_measurement import _card_on

STALE = {
    "metrics": {"profit": {"thuc_te": 1.0, "hien_tai": 1.0, "delta": 0.0, "days_measured": 1}},
    "days_measured": 1, "days": 3, "final": False, "label": "old",
    "verdict": {"key": "vuot_khoang", "label": "old", "band": [0, 1]},
}  # fmt: skip
# KEPT is a closed set's result without at_approval and ads_actual (both stay as stored)
KEPT = {
    "state": "measured", "label": "Đo xong", "impact_pct": 0.12,
    "measurement": {"window": {"from": "2026-10-01"}}, "group": {"change_sets": []},
    "predicted_range": [1, 2], "in_range": True, "campaign_spend": 5,
}  # fmt: skip


async def _closed(session, status, *, n=1, actual=None):
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    ids = []
    for i in range(n):
        ids.append(await _card_on(session, sid, user, datetime(2026, 10, 1 + 2 * i, 9)))
    sets = [
        cs
        for cs in await change_sets.sets_for(session, sid)
        if {str(c) for c in cs.card_ids or []} & {str(i) for i in ids}
    ]
    assert len(sets) == n
    for cs in sets:
        cs.status = status
        cs.cut_days = 2 if status == change_sets.SET_CUT else None
        cs.result = {**copy.deepcopy(KEPT), "actual": copy.deepcopy(actual or STALE)}
    await session.flush()
    return sid, sets


def _frozen(cs) -> dict:
    return {k: v for k, v in (cs.result or {}).items() if k != "actual"}


async def _expected(session, sid, cs, n):
    start = (await verification.set_starts(session, sid, [cs]))[cs.id].start
    assert start is not None
    return await running.actual_for(session, sid, product_id=cs.product_id, start=start, n=n)


async def test_a_done_set_with_a_stale_figure_is_read_again_once_and_stamped(session):
    sid, [cs] = await _closed(session, change_sets.SET_DONE)
    rest = _frozen(cs)
    want = await _expected(session, sid, cs, cs.window_days)
    assert want is not None
    assert await running.reread_closed(session, sid, learn.NOW) == 1
    got = cs.result["actual"]
    assert got["metrics"] == want["metrics"] and got["from"] == want["from"]
    assert got["metrics"]["profit"]["thuc_te"] != 1.0
    assert got["rows_version"] == materialize.ROWS_VERSION
    assert got["computed_at"] == learn.NOW.isoformat()
    assert _frozen(cs) == rest and cs.status == change_sets.SET_DONE  # nothing else moved
    again = copy.deepcopy(cs.result)
    assert await running.reread_closed(session, sid, learn.NOW) == 0  # second run: a no-op
    assert cs.result == again


async def test_a_cut_set_is_read_again_over_its_cut_days_and_stays_cut(session):
    sid, [cs] = await _closed(session, change_sets.SET_CUT)
    rest = _frozen(cs)
    want = await _expected(session, sid, cs, 2)
    assert await running.reread_closed(session, sid, learn.NOW) == 1
    assert cs.result["actual"]["metrics"] == want["metrics"]
    assert cs.result["actual"]["days"] == 2
    assert _frozen(cs) == rest and cs.status == change_sets.SET_CUT and cs.cut_days == 2


async def test_a_measuring_set_is_untouched(session):
    sid, [cs] = await _closed(session, change_sets.SET_MEASURING)
    before = copy.deepcopy(cs.result)
    assert await running.reread_closed(session, sid, learn.NOW) == 0
    assert cs.result == before and "rows_version" not in cs.result["actual"]


async def test_a_group_member_is_read_over_its_own_window_and_keeps_its_group_block(session):
    sid, sets = await _closed(session, change_sets.SET_DONE, n=2)
    late = sets[1]
    want = await _expected(session, sid, late, late.window_days)
    assert await running.reread_closed(session, sid, learn.NOW) == 2
    assert late.result["actual"]["from"] == want["from"]
    assert late.result["group"] == KEPT["group"]


async def test_the_stored_verdict_stays_while_figures_and_stamp_refresh(session):
    sid, [cs] = await _closed(session, change_sets.SET_DONE)
    want = await _expected(session, sid, cs, cs.window_days)
    assert want["verdict"] != STALE["verdict"]  # a recompute would have moved it
    assert await running.reread_closed(session, sid, learn.NOW) == 1
    got = cs.result["actual"]
    assert got["verdict"] == STALE["verdict"]
    assert got["final"] is False  # `final` stays as stored
    assert got["metrics"] == want["metrics"]
    assert got["days_measured"] == want["days_measured"]
    assert got["rows_version"] == materialize.ROWS_VERSION and got["computed_at"]
    for key in ("impact_pct", "predicted_range", "in_range", "campaign_spend", "state"):
        assert cs.result[key] == KEPT[key]
    again = copy.deepcopy(cs.result)
    assert await running.reread_closed(session, sid, learn.NOW) == 0
    assert cs.result == again


async def test_the_ads_actual_figures_refresh_with_the_stamp(session):
    sid, [cs] = await _closed(session, change_sets.SET_DONE)
    old = [{"kind": "x", "final": False, "label": "old"}]
    cs.result = {**cs.result, "ads_actual": old}
    fresh = [{"kind": "x", "final": True, "label": "new"}]
    with mock.patch.object(running, "_ads_actuals", mock.AsyncMock(return_value=fresh)):
        assert await running.reread_closed(session, sid, learn.NOW) == 1
    got = cs.result["ads_actual"]
    assert got[0]["label"] == "new" and got[0]["rows_version"] == materialize.ROWS_VERSION
    assert got[0]["computed_at"] == learn.NOW.isoformat()


async def test_a_window_on_outdated_rows_is_skipped_then_read_once_current(session):
    sid, [cs] = await _closed(session, change_sets.SET_DONE)
    start = (await verification.set_starts(session, sid, [cs]))[cs.id].start
    before = copy.deepcopy(cs.result)
    stale_day = [start]
    with mock.patch.object(materialize, "outdated_days", mock.AsyncMock(return_value=stale_day)):
        assert await running.reread_closed(session, sid, learn.NOW) == 0
    assert cs.result == before and "rows_version" not in cs.result["actual"]  # old stamp kept
    assert await running.reread_closed(session, sid, learn.NOW) == 1  # days current: read now
    assert cs.result["actual"]["rows_version"] == materialize.ROWS_VERSION


async def test_a_baseline_day_on_outdated_rows_also_skips_the_set(session):
    sid, [cs] = await _closed(session, change_sets.SET_DONE)
    start = (await verification.set_starts(session, sid, [cs]))[cs.id].start
    before = copy.deepcopy(cs.result)
    stale = [start - timedelta(days=1)]  # baseline day, the window itself is current
    with mock.patch.object(materialize, "outdated_days", mock.AsyncMock(return_value=stale)):
        assert await running.reread_closed(session, sid, learn.NOW) == 0
    assert cs.result == before
    assert await running.reread_closed(session, sid, learn.NOW) == 1


async def test_a_run_reads_at_most_the_budget_oldest_first(session):
    sid, sets = await _closed(session, change_sets.SET_DONE, n=3)
    with mock.patch.object(running, "REREAD_PER_RUN", 2):
        assert await running.reread_closed(session, sid, learn.NOW, limit=2) == 2
    stamped = [bool(cs.result["actual"].get("rows_version")) for cs in sets]
    assert stamped == [True, True, False]
    assert await running.reread_closed(session, sid, learn.NOW, limit=2) == 1
    assert await running.reread_closed(session, sid, learn.NOW, limit=2) == 0


async def test_a_failing_set_is_counted_not_stamped_and_the_others_are_written(session):
    sid, sets = await _closed(session, change_sets.SET_DONE, n=2)
    real = running.actual_for
    first = sets[0].id

    async def boom(*args, **kw):
        if kw.get("start") == (await verification.set_starts(session, sid, [sets[0]]))[first].start:
            raise RuntimeError("boom")
        return await real(*args, **kw)

    failures = isolation.Failures()
    with mock.patch.object(running, "actual_for", boom):
        assert await running.reread_closed(session, sid, learn.NOW, failures) == 1
    assert failures.by_step == {"reread_closed_actuals": 1}
    assert "rows_version" not in sets[0].result["actual"]
    assert sets[1].result["actual"]["rows_version"] == materialize.ROWS_VERSION


async def test_fewer_days_than_stored_keeps_the_stored_figure_and_marks_it_checked(session):
    rich = {**STALE, "days_measured": 99}
    sid, [cs] = await _closed(session, change_sets.SET_DONE, actual=rich)
    assert await running.reread_closed(session, sid, learn.NOW) == 0
    got = cs.result["actual"]
    assert got["metrics"] == rich["metrics"] and got["kept"] is True
    assert got["rows_version"] == materialize.ROWS_VERSION and "computed_at" not in got
    assert await running.reread_closed(session, sid, learn.NOW) == 0


async def test_the_daily_learning_job_runs_the_reread(session):
    sid, [cs] = await _closed(session, change_sets.SET_DONE)
    report = await measure.run_learning(session, sid, now=learn.NOW)
    assert not report.failures.by_step.get("reread_closed_actuals")
    assert cs.result["actual"]["rows_version"] == materialize.ROWS_VERSION


def test_a_running_figure_carries_the_stamp():
    got = running.stamped({"label": "x"}, learn.NOW)
    assert got == {
        "label": "x", "computed_at": learn.NOW.isoformat(), "rows_version": materialize.ROWS_VERSION
    }  # fmt: skip


FINAL = {**STALE, "final": True}


async def test_a_final_done_set_is_frozen_reread_leaves_figures_and_verdict(session):
    """D423 (TD-14, M4): a DONE set whose figure is final is never read again."""
    sid, [cs] = await _closed(session, change_sets.SET_DONE, actual=FINAL)
    before = copy.deepcopy(cs.result)
    assert running.is_frozen(cs)
    assert await running.reread_closed(session, sid, learn.NOW) == 0
    assert cs.result == before


async def test_a_final_done_set_is_frozen_for_the_refresh_when_the_start_differs(session):
    """M4: the refresh never overwrites a closed figure, even one read from another start."""
    sid, [cs] = await _closed(
        session, change_sets.SET_DONE, actual={**FINAL, "base_to": "2020-01-01"}
    )
    before = copy.deepcopy(cs.result)
    await running.refresh_actuals(session, sid, learn.NOW, running.Grouping([]))
    assert cs.result == before


async def test_a_frozen_figure_read_from_no_card_start_is_withdrawn(session):
    """Q139 (2): a closed figure read from a day no card started on is a data error, not a
    re-read: regroup withdraws it and the set is read again from the confirmed start."""
    sid, [cs] = await _closed(
        session, change_sets.SET_DONE, actual={**FINAL, "base_to": "2020-01-01"}
    )
    await running.regroup(session, sid, learn.NOW)
    assert cs.status == change_sets.SET_MEASURING and "actual" not in (cs.result or {})


async def test_a_done_set_not_final_is_not_frozen(session):
    sid, [cs] = await _closed(session, change_sets.SET_DONE)
    assert not running.is_frozen(cs)


async def test_a_member_confirmed_after_its_frozen_set_closed_gets_the_closed_final(session):
    """M228: a late member is never left without a final; under Q139 (2) its set is withdrawn and
    read again as a whole, so it ends on the set's newest reading."""
    from tests.unit.test_b1201d_fix1_measurement import _late_group, dl

    sid, (first, second, late) = await _late_group(session)
    await dl._run(session, sid)
    assert await dl._finals(session, late) == []  # not confirmed yet: no final
    await dl._reading(session, sid, datetime(2026, 10, 5, 4), 90_000)  # confirmed late
    await dl._run(session, sid)
    own = (await dl._finals(session, second))[-1]
    got = (await dl._finals(session, late))[-1]
    key = ("impact_pct", "post_days")
    assert [got.payload[k] for k in key] == [own.payload[k] for k in key]
    assert got.occurred_at == own.occurred_at
    again = len(await dl._finals(session, late))
    await dl._run(session, sid)  # idempotent
    assert len(await dl._finals(session, late)) == again
