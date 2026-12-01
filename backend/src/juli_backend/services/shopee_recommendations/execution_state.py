"""Thực hiện / Đo lường of Quyết định: where each approved card stands (P100 redesign round).

Nothing new is stored. The state of an approved card is derived from what the Connector and the
read-back already write:

- ``cho_dien``  approved, no fill job has been filled;
- ``da_dien``   the Connector filled the page (``shopee_fill_jobs`` ``filled`` / ``saved``) or the
                person marked "Đã làm"; waiting for the person's save / the Connector's read-back;
- ``khop``      a ``verified`` event: Seller Centre shows the card's values (the measurement clock
                starts then);
- ``lech``      a ``mismatch`` event: Seller Centre was read after the save and shows another value.

Progress is per fill job (a page of the card), not per field: the Connector reports a job status,
never "3 of 4 fields". ``derive_state`` and ``measurement_row`` are pure; the ``*_states`` functions
read the rows.

Đo lường lists every executed card that is not in Thực hiện (read-back still running) and not
reverted, so the tab's count is the rows. A card is measured only from its confirmed start
(:mod:`.verification`); an unconfirmed one is listed with no start, no figure and no verdict. A
reading or running figure stored from a day no covering card started on is not shown.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.card_events import (
    EVENT_EXECUTED,
    EVENT_IMPACT_FINAL,
    EVENT_IMPACT_PRELIMINARY,
    EVENT_MISMATCH,
    EVENT_NOT_SEEN,
    EVENT_VERIFIED,
    CardEvent,
)
from juli_backend.models.shop_proposals import STATUS_APPROVED, STATUS_EXECUTED, STATUS_MEASURED
from juli_backend.models.shopee_fill import (
    STATUS_CANCELLED,
    STATUS_CAPTURED,
    STATUS_FAILED,
    STATUS_FILLED,
    STATUS_SAVED,
    ShopeeFillJob,
)
from juli_backend.services.card_events import verification
from juli_backend.services.ingest import min_version
from juli_backend.services.ingest import status as ingest_status
from juli_backend.services.shopee_recommendations import (
    connector_state,
    fill_queue,
    job_view,
    result_store,
    running,
    service,
    store,
)
from juli_backend.services.shopee_recommendations import verification as card_clock

STATE_WAITING = "cho_dien"
STATE_FILLED = "da_dien"
STATE_MATCH = "khop"
STATE_MISMATCH = "lech"

VERDICT_RUNNING = "dang_do"
VERDICT_BELOW = "duoi_khoang"
VERDICT_INSIDE = "trong_khoang"
VERDICT_ABOVE = "vuot_khoang"
VERDICT_NONE = "chua_ket_luan"

#: What one fill job of each kind is, for "3/4 <noun> đã điền".
NOUN: dict[str, str] = {
    "title": "tiêu đề",
    "description_first_line": "mô tả",
    "voucher": "voucher",
    "ads_edit": "chiến dịch",
    "affiliate_commission": "sản phẩm",
    "combo": "combo",
}
#: card metric key -> the shared MetricKey of the screens (None: no chip).
CHIP_METRIC: dict[str, str | None] = {
    "views": "views",
    "ctr": "ctr",
    "ctor": "ctor",
    "aov": "aov",
    "orders": "orders",
    "gmv": "gmv",
    "ads_gmv": "gmv",
    "roas": None,
    "none": None,
}
_CONNECTOR_FRESH = timedelta(hours=26)


def _naive(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


def _first_difference(expected: Mapping[str, Any], observed: Mapping[str, Any]) -> dict[str, Any]:
    for name, want in expected.items():
        got = observed.get(name)
        if name not in observed or not verification.same_value(want, got):
            return {"field": name, "observed": got, "expected": want}
    return {"field": None, "observed": None, "expected": None}


def _job_filled(job: Mapping[str, Any]) -> bool:
    """A job is "filled" only when the Connector reports every field of it as filled: a status of
    ``filled`` with fields missing (``progress.filled < progress.total``) is not "Đã điền" -- the
    state never lights up on the Connector's word alone."""
    if job["status"] not in (STATUS_FILLED, STATUS_SAVED, STATUS_CAPTURED):
        return False
    prog = job.get("progress")
    return not prog or int(prog.get("filled") or 0) >= int(prog.get("total") or 0)


def derive_state(
    jobs: Sequence[Mapping[str, Any]],
    events: Iterable[tuple[str, datetime, Mapping[str, Any] | None]],
) -> dict[str, Any]:
    """The Thực hiện state of one approved card.

    ``jobs``: ``{status, kind}`` of its fill jobs; ``events``: ``(event_type, occurred_at,
    payload)``    of ``executed`` / ``verified`` / ``mismatch`` / ``not_seen``, any order.
    """
    live = [j for j in jobs if j["status"] != STATUS_CANCELLED]
    total = len(live)
    filled = sum(1 for j in live if _job_filled(j))
    saved = sum(
        1 for j in live if j["status"] in (STATUS_SAVED, STATUS_CAPTURED) and _job_filled(j)
    )
    failed = sum(1 for j in live if j["status"] == STATUS_FAILED)
    fields = {"filled": 0, "total": 0}
    for j in live:
        prog = j.get("progress")
        if prog:
            fields["filled"] += min(prog["filled"], prog["total"])
            fields["total"] += prog["total"]
        else:
            fields["filled"] += 1 if _job_filled(j) else 0
            fields["total"] += 1
    ordered = sorted(
        (
            e
            for e in events
            if e[0] in (EVENT_EXECUTED, EVENT_VERIFIED, EVENT_MISMATCH, EVENT_NOT_SEEN)
        ),
        key=lambda e: _naive(e[1]),
    )
    executed = [e for e in ordered if e[0] == EVENT_EXECUTED]
    last_exec = executed[-1] if executed else None
    outcome = next(
        (
            e
            for e in reversed(ordered)
            if e[0] != EVENT_EXECUTED
            and last_exec is not None
            and _naive(e[1]) >= _naive(last_exec[1])
        ),
        None,
    )
    kinds = {j["kind"] for j in live}
    out: dict[str, Any] = {
        "jobs": {"total": total, "filled": filled, "saved": saved, "failed": failed},
        "fields": fields,
        "noun": NOUN.get(next(iter(kinds)), "mục") if len(kinds) == 1 else "mục",
        "executed_at": None if last_exec is None else _naive(last_exec[1]).isoformat() + "Z",
        "verified_at": None,
        "mismatch": None,
        "not_seen": False,
        "bad": None,
    }
    if outcome is not None and outcome[0] == EVENT_VERIFIED:
        out.update(state=STATE_MATCH, completed=4)
        payload = outcome[2] or {}
        at = payload.get("observed_at")
        out["verified_at"] = at if isinstance(at, str) else _naive(outcome[1]).isoformat() + "Z"
    elif outcome is not None and outcome[0] == EVENT_MISMATCH:
        payload = outcome[2] or {}
        out.update(
            state=STATE_MISMATCH,
            completed=3,
            bad=3,
            mismatch=_first_difference(
                payload.get("expected") or {}, payload.get("observed") or {}
            ),
        )
    elif last_exec is not None or saved:
        out.update(
            state=STATE_FILLED, completed=3, not_seen=bool(outcome and outcome[0] == EVENT_NOT_SEEN)
        )
    elif filled or fields["filled"]:
        out.update(state=STATE_FILLED, completed=2)
    else:
        out.update(state=STATE_WAITING, completed=1)
    return out


def verdict_of(impact_pct: float | None, p10: float | None, p90: float | None) -> str:
    if impact_pct is None or p10 is None or p90 is None:
        return VERDICT_NONE
    lo, hi = min(p10, p90), max(p10, p90)
    if impact_pct < lo:
        return VERDICT_BELOW
    if impact_pct > hi:
        return VERDICT_ABOVE
    return VERDICT_INSIDE


def _unmeasured_row(card: Mapping[str, Any], days: int | None) -> dict[str, Any]:
    """An unconfirmed card: shown, not measured -- every figure unknown (a dash), no verdict."""
    nothing = {q: None for q in ("p10", "p50", "p90")}
    return {
        "started": None,
        "ends": None,
        "days": None if not days else int(days),
        "days_measured": None,
        "done": False,
        "verdict": VERDICT_NONE,
        "impact_pct": None,
        "lift": nothing,
        "band": dict(nothing),
        "estimable": bool((result_store.measured_block(card) or {}).get("estimable")),
        "actual": None,
        "metrics": [],
        "partial": False,
    }


def measurement_row(
    card: Mapping[str, Any],
    *,
    started: datetime | None,
    today: date,
    window_days: int | None,
    window_closed: bool,
    reading: Mapping[str, Any] | None,
    final: bool,
    actual_verdict: str | None = None,
) -> dict[str, Any]:
    """One Đo lường row: days measured, the card's Δ lợi nhuận band over the period against the
    reading, and the verdict. ``reading`` is the newest ``impact_*`` payload (``impact_pct`` is a
    fraction); the actual in đồng is the card's p50 profit scaled by how far the reading is from
    the predicted lift p50 (the card holds no measured profit). ``started`` None: unconfirmed.

    A ``joint`` reading (a multi-card set or a group) is the GMV change: it is labelled GMV, never
    compared with the card metric's range nor turned into đồng; its verdict is the running
    Thực tế's own (``actual_verdict``), else "Chưa kết luận"."""
    days = window_days or (card.get("measurement_plan") or {}).get("planned_days")
    if started is None:
        return _unmeasured_row(card, days)
    start = started.date()
    measured = max(0, (today - start).days)
    if days:
        measured = min(measured, int(days))
    # one card, one number: the band is the stored result's (the approval-time one when kept),
    # Δ lợi nhuận over the measured period and the card metric's relative range
    block = result_store.measured_block(card)
    band = result_store.profit_band(block, int(days) if days else None)
    metric_key = (card.get("metric") or {}).get("key") or ""
    lift = result_store.metric_band(block, metric_key) or (
        # ads metrics the result does not model: the prediction's lift, as measure.py reads it
        ((card.get("predicted") or {}).get("lift") or {}).get("lift") or {}
    )
    impact = None if reading is None else reading.get("impact_pct")
    joint = bool(reading and reading.get("joint"))
    if joint:
        lift = {}
    p50, lift50 = band["p50"], lift.get("p50")
    actual = None
    if impact is not None and p50 is not None and lift50 is not None and abs(lift50) >= 1e-6:
        actual = p50 * float(impact) / float(lift50)
    done = final or window_closed
    verdict = verdict_of(impact, lift.get("p10"), lift.get("p90")) if final else VERDICT_RUNNING
    if final and joint:
        verdict = actual_verdict or VERDICT_NONE
    if done and not final:
        verdict = VERDICT_NONE
    chip = "gmv" if joint else CHIP_METRIC.get(metric_key or "none")
    return {
        "started": start.isoformat(),
        "ends": None if not days else (start + timedelta(days=int(days))).isoformat(),
        "days": None if not days else int(days),
        "days_measured": measured,
        "done": done,
        "verdict": verdict,
        "impact_pct": impact,
        "lift": {q: lift.get(q) for q in ("p10", "p50", "p90")},
        "band": band,
        "estimable": bool((block or {}).get("estimable")),
        "actual": actual,
        "metrics": []
        if chip is None or impact is None
        else [{"metric": chip, "change_pct": impact}],
        "partial": bool(reading and reading.get("partial")),
    }


# ------------------------------------------------------------------------------------ reading


async def _events_by_card(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Sequence[uuid.UUID], types: Sequence[str]
) -> dict[uuid.UUID, list[CardEvent]]:
    out: dict[uuid.UUID, list[CardEvent]] = {}
    if not card_ids:
        return out
    rows = await session.scalars(
        select(CardEvent)
        .where(
            CardEvent.shop_id == shop_id,
            CardEvent.card_id.in_(list(card_ids)),
            CardEvent.event_type.in_(list(types)),
        )
        .order_by(CardEvent.occurred_at)
    )
    for e in rows:
        if e.card_id is not None:
            out.setdefault(e.card_id, []).append(e)
    return out


def _head(p: Any, card: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "card_id": str(p.id),
        "code": p.code,
        "title": card["title"],
        "family": card["family"],
        "family_label": card["family_label"],
        "change_kind": card["change_kind"],
        "product_id": p.item_id,
        "status": p.status,
        # F7.8: the Thực hiện row shows the same "dự kiến · hiện tại" amounts as Đề xuất
        "forecast": card.get("forecast"),
        "data_through": card.get("data_through"),
    }


def _captured_voucher_id(jobs: list[ShopeeFillJob]) -> str | None:
    """The newest voucher id the Connector captured for a card (same rule as
    ``fill_queue.captured_ref_of``), or None."""
    captured = [j for j in jobs if j.kind == "voucher" and j.captured_ref]
    if not captured:
        return None
    return max(captured, key=lambda j: j.updated_at or datetime.min).captured_ref


async def connector_status(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, now: datetime
) -> dict[str, Any]:
    """The Connector line of the Thực hiện bar, from the dataset status the extension already feeds.
    ``seller_centre_open`` comes from the Connector's poll heartbeat (None when it is stale)."""
    rows = await ingest_status.dataset_status(session, shop_id=shop_id, platform=platform)
    seen = [r for r in rows if r.get("last_ingest_at")]
    last = max((r["last_ingest_at"] for r in seen), default=None)
    versions = [r["last_source_version"] for r in seen if r.get("last_source_version")]
    newest = None
    for v in versions:
        if newest is None or ingest_status.is_newer(v, newest):
            newest = v
    fresh = False
    if last:
        fresh = (
            now - _naive(datetime.fromisoformat(last.replace("Z", "+00:00"))) <= _CONNECTOR_FRESH
        )
    beat = await connector_state.read(session, shop_id, now=now)
    return {
        "version": newest,
        "last_check_at": last,
        "connected": fresh or beat["alive"],
        "seller_centre_open": beat["seller_centre_open"],
        "reconcile_pending": beat["reconcile_pending"],
        # Connector 0.3.22: the sections the last daily run could not read (login wall / CAPTCHA).
        "reader_blocks": beat["reader_blocks"],
        # R7: the Connector minimum; the screen shows one update line when the newest is older.
        "min_version": min_version.minimum(),
        "upgrade_required": min_version.is_too_old(newest),
    }


async def execution_states(
    session: AsyncSession, shop_id: uuid.UUID, *, now: datetime, platform: str = "shopee"
) -> dict[str, Any]:
    """Thực hiện: every approved (and executed, not yet measured) card with its state."""
    rows = await store.list_cards(session, shop_id, statuses=[STATUS_APPROVED, STATUS_EXECUTED])
    ids = [p.id for p, _ in rows]
    measured = await service.measurement_states(session, shop_id, ids)
    # Same rule as the tab badge (`tabOfCard`): an executed card stays in Thực hiện only while
    # its read-back is pending; verified, mismatch, not_seen or never read back (an imported
    # card) → it is measured in Đo lường and leaves this list.
    readback = await service.verification_states(session, shop_id, ids)
    events = await _events_by_card(
        session, shop_id, ids, (EVENT_EXECUTED, EVENT_VERIFIED, EVENT_MISMATCH, EVENT_NOT_SEEN)
    )
    jobs: dict[uuid.UUID, list[ShopeeFillJob]] = {}
    if ids:
        for j in await session.scalars(
            select(ShopeeFillJob)
            .where(ShopeeFillJob.shop_id == shop_id, ShopeeFillJob.proposal_id.in_(ids))
            .order_by(ShopeeFillJob.version, ShopeeFillJob.seq)
        ):
            jobs.setdefault(j.proposal_id, []).append(j)
    cards: list[dict[str, Any]] = []
    reverted = await store.reverted_card_ids(session, shop_id)
    done = frozenset(p.id for p, _ in rows if p.status == STATUS_EXECUTED)
    views = await job_view.for_cards(session, shop_id, ids, done)  # K3 / K4
    for p, card in rows:
        if str(p.id) in reverted:  # "Đã hoàn tác": the card leaves Thực hiện (F1.4)
            continue
        if (measured.get(str(p.id)) or {}).get("window_closed"):
            continue
        if p.status == STATUS_EXECUTED and readback.get(p.id) != "pending":
            continue
        mine = [j for j in jobs.get(p.id, []) if not fill_queue.is_aux(j)]  # F3: forward only
        captured_voucher_id = _captured_voucher_id(mine)
        latest = max((j.version for j in mine), default=None)
        mine = [j for j in mine if j.version == latest]
        state = derive_state(
            [
                {"status": j.status, "kind": j.kind, "progress": (j.payload or {}).get("progress")}
                for j in mine
            ],
            [(e.event_type, e.occurred_at, e.payload) for e in events.get(p.id, [])],
        )
        window = (measured.get(str(p.id)) or {}).get("window_days") or (
            card.get("measurement_plan") or {}
        ).get("planned_days")
        open_job = next(
            (
                j
                for j in mine
                if j.status not in (STATUS_CANCELLED, STATUS_CAPTURED)
                and (j.payload or {}).get("open_path")
            ),
            None,
        )
        cards.append(
            {
                **_head(p, card),
                **state,
                "reverted": False,
                "measure_days": window,
                "measure_start": (state["verified_at"] or "")[:10] or None,
                # G14: the voucher id the Connector captured after the person saved (pre-fills
                # the "Mã voucher" field beside Đã làm); None until captured.
                "captured_voucher_id": captured_voucher_id,
                "open_job": None
                if open_job is None
                else {"id": str(open_job.id), "open_path": open_job.payload["open_path"]},
                "job": views[p.id]["job"],
                "can_mark_done": p.status == STATUS_APPROVED and views[p.id]["has_forward"],
            }
        )
    counts: dict[str, int] = {}
    for c in cards:
        counts[c["state"]] = counts.get(c["state"], 0) + 1
    return {
        "platform": platform,
        "connector": await connector_status(session, shop_id, platform, now),
        "cards": cards,
        "counts": counts,
    }


@dataclass(frozen=True)
class _Shown:
    """What of a card's change set may be shown: the start days it covers, the confirmed cards."""

    days: frozenset[date]
    cards: frozenset[str]


def _covering(
    card_id: str,
    meta: Mapping[str, Mapping[str, Any]],
    clocks: Mapping[uuid.UUID, card_clock.Clock],
) -> _Shown:
    """The confirmed cards measured with ``card_id`` (its change set and group) and their start
    days: a stored figure or reading is theirs only when read from one of those days."""
    mine = meta.get(card_id) or {}
    members = {str(m.get("card_id")) for m in (mine.get("group") or {}).get("members", [])}
    own_set = mine.get("change_set")
    together = {card_id, *members}
    together |= {c for c, m in meta.items() if own_set and m.get("change_set") == own_set}
    days: set[date] = set()
    confirmed: set[str] = set()
    for c in together:
        got = clocks.get(uuid.UUID(c))
        if got is not None and got.day is not None:
            days.add(got.day)
            confirmed.add(c)
    return _Shown(frozenset(days), frozenset(confirmed))


def _own_figures(m: Mapping[str, Any], start: date, shown: _Shown) -> dict[str, Any]:
    """The stored running figures of the card's set, only those read from a covered start and
    holding a day on or after the card's own."""
    actual = m.get("actual")
    ran_from = running.actual_start(actual)
    if actual is not None and ran_from is not None:
        if ran_from not in shown.days or str(actual.get("to") or start.isoformat()) < (
            start.isoformat()
        ):
            actual = None
    ads = m.get("ads_actual")
    if ads is not None and shown.days:
        first = min(shown.days).isoformat()
        if str(ads.get("from") or first) < first:
            ads = None
    return {"actual": actual, "ads_actual": ads}


async def measurement_states(
    session: AsyncSession, shop_id: uuid.UUID, *, now: datetime
) -> dict[str, Any]:
    """Đo lường: every executed card that is not reverted and not still being read back -- the
    tab's count. Running or finished from its confirmed start; unmeasured without one."""
    rows = await store.list_cards(session, shop_id, statuses=[STATUS_EXECUTED, STATUS_MEASURED])
    ids = [p.id for p, _ in rows]
    meta = await service.measurement_states(session, shop_id, ids)
    readback = await service.verification_states(session, shop_id, ids)
    # the cards measured with these ones may be among them only: one clock read for all
    clocks = await card_clock.clocks(session, shop_id, ids)
    events = await _events_by_card(
        session, shop_id, ids, (EVENT_IMPACT_PRELIMINARY, EVENT_IMPACT_FINAL)
    )
    codes = {str(p.id): p.code for p, _ in rows}
    cards: list[dict[str, Any]] = []
    reverted = await store.reverted_card_ids(session, shop_id)
    for p, card in rows:
        if str(p.id) in reverted:  # a reverted card is not measured (nor learned from)
            continue
        m = meta.get(str(p.id)) or {}
        closed = bool(m.get("window_closed"))
        if readback.get(p.id) == "pending" and not closed:  # still in Thực hiện (`tabOfCard`)
            continue
        clock = clocks[p.id]
        if clock.start is None:
            row = measurement_row(
                card,
                started=None,
                today=now.date(),
                window_days=m.get("window_days"),
                window_closed=False,
                reading=None,
                final=False,
            )
            extra: dict[str, Any] = {
                "label": None,
                "actual": None,
                "group": None,
                "measured_with": [],
                "clean": None,
                "ads_actual": None,
            }
        else:
            shown = _covering(str(p.id), meta, clocks)
            stored = events.get(p.id, [])
            ev = [
                e
                for e in stored
                if card_clock.reading_day(e.occurred_at, e.payload) in (None, *shown.days)
            ]
            final = [e for e in ev if e.event_type == EVENT_IMPACT_FINAL]
            prelim = [e for e in ev if e.event_type == EVENT_IMPACT_PRELIMINARY]
            newest = (final or prelim)[-1] if (final or prelim) else None
            figures = _own_figures(m, clock.start.date(), shown)
            actual = figures["actual"]
            verdict = (actual or {}).get("verdict") if (actual or {}).get("final") else None
            # a set closed on readings of another start day is open again for this card
            outdated = bool(stored) and not ev
            closed = closed and not outdated
            hidden = outdated or (m.get("actual") is not None and actual is None)
            row = measurement_row(
                card,
                started=clock.start,
                today=now.date(),
                window_days=m.get("window_days"),
                window_closed=closed,
                reading=None if newest is None else newest.payload,
                final=bool(final),
                actual_verdict=(verdict or {}).get("key"),
            )
            group = m.get("group")
            members = [
                x for x in (group or {}).get("members", []) if str(x.get("card_id")) in shown.cards
            ]
            if group is not None:
                group = None if len(members) < 2 else {**group, "members": members}
            with_ids = [
                str(x.get("card_id")) for x in members if str(x.get("card_id")) != str(p.id)
            ]
            extra = {
                # the set's label counts the days of the figure: gone with a hidden one
                "label": None if hidden else m.get("label"),
                # F7.5 / F7.6: the running Thực tế per metric, the group it is measured in
                "actual": actual,
                "group": group,
                "measured_with": [
                    code
                    for code in m.get("measured_with") or []
                    if code in {codes.get(i) for i in with_ids}
                ],
                "clean": m.get("clean"),
                # B4: an applied ads card's Thực tế vs Dự kiến on its campaign's own days
                "ads_actual": figures["ads_actual"],
            }
        cards.append({**_head(p, card), **row, **extra})
    return {"platform": "shopee", "cards": cards}


__all__ = [
    "derive_state",
    "execution_states",
    "measurement_row",
    "measurement_states",
    "verdict_of",
]
