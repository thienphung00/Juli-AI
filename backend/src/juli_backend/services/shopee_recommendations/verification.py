"""When a card's change is confirmed: the ONE start of Đo lường (owner 2026-12-01).

The screen, the measuring job, the running Thực tế and learning all read :func:`clocks`.

=================================  =============================================  ========
executed change                    start                                          learns
=================================  =============================================  ========
kind without a read-back           "Đã làm" (the ``executed`` event)              yes
read-back kind, ``verified``       the Connector's confirming reading             yes
read-back failed (``mismatch`` /   the first later saved reading showing the      never
``not_seen``)                      new setting; none = unconfirmed
imported (``readback = False``)    the first saved Connector reading showing      yes, once
                                   the new setting; none = unconfirmed            confirmed
read-back still running            none yet                                       --
=================================  =============================================  ========

A card with several changes starts when ALL of them are confirmed (the latest). An unconfirmed
card is shown but not measured: no start, no figure, no verdict, no learning input. An import's
recorded date is never the start of a kind that can be confirmed.

**Saved readings** (:func:`resolve`; the Connector's own, source ``extension``, never a file):

=====================  ===============================================================
change kind            stored readings
=====================  ===============================================================
title, mô tả đầu       ``ingest_raw_payloads`` ``item_catalog`` posts (item row)
variations             the same posts' variation rows; price / stock from the newest
                       ``platform_item_snapshots`` row at or before the post
price, stock, cover,   ``platform_item_snapshots`` (a row per change; a SKU price is
listing status         read on its own variation)
daily budget, ROAS     ``ingest_raw_payloads`` ``ads_campaign_daily`` posts (the
target                 campaign's rows, by its id, else by the card's campaign key; a
                       change naming neither = the shop-level target row)
voucher                ``platform_promotions`` voucher rows (one per voucher per day)
=====================  ===============================================================

"Shows the new setting" is the read-back's own comparison (``card_events.verification.matches``).
The recorded date only splits "before" from "after" (a date without a time = 00:00 GMT+7).
Ambiguous, never confirmed: the newest reading before it already showed the new setting; a
cover change whose old cover is unknown or was never read before.

A voucher is a new object, so it is first identified: by its id when the change names one; else,
for a card with a start date, the voucher with these settings that starts within a day of it
(the read-back may see it before it starts, even before the recorded date); else one that did
not have these settings before. Another voucher that had them before = ambiguous; two that
fit = ambiguous. A voucher reading counts only while the voucher has not ended.

Posts that disagree with themselves show nothing. The daily job stores what it found in the
card's metadata
(``saved_readings``); a "not found yet" ads / catalogue search resumes after the last post it
read.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from functools import partial
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.card_events import (
    EVENT_EXECUTED,
    EVENT_MISMATCH,
    EVENT_NOT_SEEN,
    EVENT_VERIFIED,
    CardEvent,
)
from juli_backend.models.ingest import SOURCE_EXTENSION, IngestRawPayload
from juli_backend.models.models import ActionCard
from juli_backend.models.platform_data import PlatformItem, PlatformPromotion
from juli_backend.models.shop_proposals import STATUS_EXECUTED
from juli_backend.models.shopee_profit import PlatformItemSnapshot
from juli_backend.services.card_events import verification as readback
from juli_backend.services.ingest.mapping import SHOPEE_PROMO_TYPES, campaign_segment
from juli_backend.services.shopee_recommendations import ads_readback, isolation, store

HOW_VERIFIED = "verified"
HOW_EXECUTED = "executed_no_readback"
HOW_SAVED = "saved_reading"
HOW_WAITING = "awaiting_verification"
HOW_FAILED = "read_back_failed"
HOW_UNCONFIRMED = "no_saved_reading"
HOW_NOT_EXECUTED = "not_executed"

STATE_FOUND = "found"
STATE_AMBIGUOUS = "ambiguous"
STATE_NONE = "none"

#: ``action_cards.metadata_json`` key: ``{execution ref: {state, reason, at, cursor, rule}}``
META_KEY = "saved_readings"
#: bump to search again after the matching rule changes
RULE = 1
#: GMT+7: Seller Centre's wall clock (a recorded date, a voucher's end)
LOCAL_OFFSET = timedelta(hours=7)
CHUNK = 100
_RAW_DATASET = {
    "title": "item_catalog",
    "description_first_line": "item_catalog",
    "variations": "item_catalog",
    "daily_budget": "ads_campaign_daily",
    "roas_target": "ads_campaign_daily",
}
_SNAPSHOT_KINDS = ("price", "stock", "images", "listing_status")


@dataclass(frozen=True)
class Event:
    """The part of a card event the clock reads (``occurred_at`` naive UTC)."""

    event_type: str
    occurred_at: datetime
    dedup_key: str
    payload: Mapping[str, Any]


@dataclass(frozen=True)
class Clock:
    """A card's measurement start (naive UTC; ``None`` = unconfirmed) and why."""

    start: datetime | None
    how: str
    #: may this card feed learning (never when its read-back failed)
    learns: bool = False

    @property
    def day(self) -> date | None:
        return None if self.start is None else self.start.date()


@dataclass(frozen=True)
class SavedReading:
    """What one saved Connector reading showed of the change's target at ``at``."""

    at: datetime
    values: Mapping[str, Any]
    #: the voucher id and the day it starts (voucher readings only)
    object_id: str = ""
    starts: date | None = None
    #: voucher readings: the voucher had ended when it was read
    ended: bool = False


@dataclass(frozen=True)
class Resolution:
    state: str
    reason: str
    at: datetime | None = None
    #: raw-post kinds, "not found": the newest receipt time read (the next search resumes there)
    cursor: datetime | None = None


def _naive(value: datetime) -> datetime:
    return (
        value.replace(tzinfo=None)
        if value.tzinfo is None
        else readback.as_utc(value).replace(tzinfo=None)
    )


# ------------------------------------------------------------------------------ the clock


def confirmable(change_kind: Any) -> bool:
    """A change the Connector's readings can show (the read-back's own kind list)."""
    if change_kind == "description_first_line" and not readback.DESCRIPTION_READBACK_ACTIVE:
        return False
    return change_kind in readback.CHANGE_KINDS


def _change(e: Event) -> Mapping[str, Any]:
    change = e.payload.get("change")
    return change if isinstance(change, Mapping) else {}


def _imported(e: Event) -> bool:
    return e.payload.get(readback.NO_READBACK_FLAG) is False


def _stored_at(meta: Mapping[str, Any], ref: str) -> datetime | None:
    entry = (meta.get(META_KEY) or {}).get(ref) or {}
    if entry.get("state") != STATE_FOUND or entry.get("rule") != RULE or not entry.get("at"):
        return None
    return datetime.fromisoformat(entry["at"])


def _confirmations(
    events: Sequence[Event],
) -> tuple[list[Event], dict[str, datetime], set[str]]:
    """``(confirmable executed events, ref -> verified time, refs whose read-back failed)``.
    An outcome that names no known execution counts for a read-back execution that has none."""
    executed = sorted(
        (e for e in events if e.event_type == EVENT_EXECUTED and confirmable(_change(e).get(
            "change_kind"))),
        key=lambda e: (e.occurred_at, e.dedup_key),
    )  # fmt: skip
    refs = {e.dedup_key for e in executed}
    verified: dict[str, datetime] = {}
    failed: set[str] = set()
    spare: list[datetime] = []
    spare_failed = 0
    for e in events:
        ref = str(e.payload.get("execution_ref") or "")
        if e.event_type == EVENT_VERIFIED:
            if ref in refs and ref not in verified:
                verified[ref] = e.occurred_at
            else:
                spare.append(e.occurred_at)
        elif e.event_type in (EVENT_MISMATCH, EVENT_NOT_SEEN):
            if ref in refs:
                failed.add(ref)
            else:
                spare_failed += 1
    spare.sort()
    for e in executed:
        if spare and e.dedup_key not in verified and not _imported(e):
            verified[e.dedup_key] = spare.pop(0)
    for e in executed:
        if spare_failed and e.dedup_key not in failed and not _imported(e):
            failed.add(e.dedup_key)
            spare_failed -= 1
    return executed, verified, failed


def clock_of(events: Sequence[Event], meta: Mapping[str, Any]) -> Clock:
    """The card's clock from its events and stored saved readings (module table). Pure."""
    done = [e for e in events if e.event_type == EVENT_EXECUTED]
    if not done:
        return Clock(None, HOW_NOT_EXECUTED)
    executed, verified, failed = _confirmations(events)
    if not executed:
        return Clock(min(e.occurred_at for e in done), HOW_EXECUTED, True)
    times: list[datetime] = []
    how = HOW_VERIFIED
    for e in executed:
        ref = e.dedup_key
        if ref in verified:
            times.append(verified[ref])
            continue
        if not _imported(e) and ref not in failed:
            return Clock(None, HOW_WAITING)
        found = _stored_at(meta, ref)
        if found is None:
            return Clock(None, HOW_UNCONFIRMED if _imported(e) else HOW_FAILED)
        times.append(found)
        how = HOW_SAVED
    return Clock(max(times), how, not failed)


async def _events_of(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[Event]]:
    out: dict[uuid.UUID, list[Event]] = {}
    if not card_ids:
        return out
    rows = await session.execute(
        select(
            CardEvent.card_id,
            CardEvent.event_type,
            CardEvent.occurred_at,
            CardEvent.dedup_key,
            CardEvent.payload,
        )
        .where(
            CardEvent.shop_id == shop_id,
            CardEvent.card_id.in_(list(card_ids)),
            CardEvent.event_type.in_(
                [EVENT_EXECUTED, EVENT_VERIFIED, EVENT_MISMATCH, EVENT_NOT_SEEN]
            ),
        )
        .order_by(CardEvent.occurred_at, CardEvent.dedup_key)
    )
    for r in rows:
        out.setdefault(r.card_id, []).append(
            Event(r.event_type, _naive(r.occurred_at), r.dedup_key, r.payload or {})
        )
    return out


async def _metas(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, dict[str, Any]]:
    """Each card's metadata, in one read."""
    if not card_ids:
        return {}
    rows = await session.execute(
        select(ActionCard.id, ActionCard.metadata_json).where(
            ActionCard.shop_id == shop_id, ActionCard.id.in_(list(card_ids))
        )
    )
    return {i: json.loads(raw or "{}") for i, raw in rows.all()}


async def clocks(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Iterable[uuid.UUID | str]
) -> dict[uuid.UUID, Clock]:
    """The clock of every card id given."""
    ids = sorted({c if isinstance(c, uuid.UUID) else uuid.UUID(str(c)) for c in card_ids})
    events = await _events_of(session, shop_id, ids)
    metas = await _metas(session, shop_id, ids)
    return {i: clock_of(events.get(i, []), metas.get(i, {})) for i in ids}


# ------------------------------------------------------------------------ matching (pure)


def _readable(expected: Mapping[str, Any]) -> bool:
    """A reading can show it: some field, none of them a form mode no reader carries."""
    return bool(expected) and not {"unlimited", "roas_mode"} & set(expected)


def _cover_change(expected: Mapping[str, Any]) -> list[Any] | None:
    """The old covers of a "cover changed" expectation; ``None`` for any other change."""
    value = expected.get("image_urls")
    if isinstance(value, Mapping) and set(value) == {readback.CHANGED_FROM}:
        before = value[readback.CHANGED_FROM]
        return list(before) if isinstance(before, list | tuple) else []
    return None


def check_before(expected: Mapping[str, Any], before: SavedReading | None) -> Resolution | None:
    """Why no later reading can confirm the change, judged on the newest reading before it."""
    old = _cover_change(expected)
    if old is not None:
        if not old or not old[0]:
            return Resolution(STATE_AMBIGUOUS, "old_value_unknown")
        if before is None:
            return Resolution(STATE_AMBIGUOUS, "no_earlier_reading")
    if before is not None and readback.matches(expected, before.values):
        return Resolution(STATE_AMBIGUOUS, "matched_before")
    return None


def first_voucher(
    expected: Mapping[str, Any],
    readings: Sequence[SavedReading],
    since: datetime,
    *,
    card_starts: date | None = None,
    known: bool = False,
) -> Resolution:
    """The first reading of the card's own voucher with the new settings (module doc).
    ``known``: the readings are of the voucher the change names."""
    matching = sorted(
        (r for r in readings if readback.matches(expected, r.values)),
        key=lambda r: (r.at, r.object_id),
    )
    #: the day the card's new voucher starts (``None``: not identified by its day)
    own_day = None if known else card_starts
    dated = own_day is not None
    other_before = False
    if own_day is not None:
        tolerance = timedelta(days=ads_readback.START_TOLERANCE_DAYS)
        mine = {
            r.object_id
            for r in matching
            if r.starts is not None and abs(r.starts - own_day) <= tolerance
        }
        candidates = [r for r in matching if r.object_id in mine]
        other_before = any(r.at < since and r.object_id not in mine for r in matching)
    else:
        had = set() if known else {r.object_id for r in matching if r.at < since}
        candidates = [r for r in matching if r.at >= since and r.object_id not in had]
        other_before = bool(had)
    first: dict[str, datetime] = {}
    ended = False
    for r in candidates:
        if r.ended:
            ended = True
        else:
            first.setdefault(r.object_id, r.at)
    if not first:
        if ended:
            return Resolution(STATE_NONE, "voucher_ended")
        if other_before:
            return Resolution(STATE_AMBIGUOUS, "matched_before")
        return Resolution(STATE_NONE, "no_matching_reading")
    at = min(first.values())
    together = [seen for seen in first.values() if dated or seen <= at + readback.VERIFY_WINDOW]
    if len(together) > 1:
        return Resolution(STATE_AMBIGUOUS, "several_vouchers_match")
    return Resolution(STATE_FOUND, "reading", at)


# ------------------------------------------------------------------------ stored readings


def _of_campaign(row: Mapping[str, Any], campaign: str, key: str) -> bool:
    found = str(row.get("campaign_id") or "")
    if campaign or not key:
        return found == campaign
    return bool(found) and campaign_segment(found) == key


def _post_values(
    kind: str, target: Mapping[str, Any], rows: Sequence[Any], campaign_key: str = ""
) -> dict[str, Any] | None:
    """What one ``item_catalog`` / ``ads_campaign_daily`` post shows of the target; ``None`` =
    the post does not name it, ``{}`` = it disagrees with itself."""
    rows = [r for r in rows if isinstance(r, Mapping)]
    if kind in ("daily_budget", "roas_target"):
        campaign = str(target.get("campaign_id") or "")
        name = "daily_budget"
        if kind == "roas_target":
            name = "roi_two_target" if campaign or campaign_key else "roi_target"
        seen = [
            r[name]
            for r in rows
            if _of_campaign(r, campaign, campaign_key) and r.get(name) is not None
        ]
        if not seen:
            return None
        if any(not readback.same_value(seen[0], v) for v in seen[1:]):
            return {}
        return {kind: seen[0]}
    item = str(target.get("item_id") or "")
    name, key = (
        ("item_name", "title") if kind == "title" else ("description_first_line", "first_line")
    )
    for r in rows:
        if str(r.get("item_id")) == item and not r.get("variation_id") and r.get(name):
            return {key: r[name]}
    return None


async def _posts(
    session: AsyncSession,
    shop_id: uuid.UUID,
    dataset: str,
    *,
    first: datetime,
    before: datetime | None = None,
    received_after: datetime | None = None,
    newest_first: bool = False,
) -> AsyncIterator[Any]:
    """The Connector's saved posts of one dataset, in capture order, ``CHUNK`` at a time."""
    p = IngestRawPayload
    stmt = select(p.captured_at, p.received_at, p.payload).where(
        p.shop_id == shop_id,
        p.platform == readback.PLATFORM,
        p.dataset == dataset,
        p.source == SOURCE_EXTENSION,
        p.captured_at >= first,
    )
    if before is not None:
        stmt = stmt.where(p.captured_at < before)
    if received_after is not None:
        stmt = stmt.where(p.received_at > received_after)
    order = (p.captured_at.desc(), p.id.desc()) if newest_first else (p.captured_at, p.id)
    offset = 0
    while True:
        rows = (await session.execute(stmt.order_by(*order).offset(offset).limit(CHUNK))).all()
        for row in rows:
            yield row
        if len(rows) < CHUNK:
            return
        offset += CHUNK


async def _snapshots(
    session: AsyncSession, shop_id: uuid.UUID, item_id: str
) -> list[PlatformItemSnapshot]:
    s = PlatformItemSnapshot
    return list(
        await session.scalars(
            select(s)
            .where(
                s.shop_id == shop_id,
                s.platform == readback.PLATFORM,
                s.item_id == item_id,
                s.source == SOURCE_EXTENSION,
            )
            .order_by(s.captured_at)
        )
    )


def _variation_values(
    item_id: str, rows: Sequence[Any], snaps: Sequence[PlatformItemSnapshot], at: datetime
) -> dict[str, Any] | None:
    """The item's variations as one catalogue post lists them, priced by each one's newest
    snapshot at that time (the read-back's shape, sorted by name)."""
    listed = [
        r
        for r in rows
        if isinstance(r, Mapping) and str(r.get("item_id")) == item_id and r.get("variation_id")
    ]
    if not listed:
        return None
    latest = {s.variation_id: s for s in snaps if _naive(s.captured_at) <= at}
    out: list[dict[str, Any]] = []
    for r in listed:
        row: dict[str, Any] = {"name": r.get("variation_name") or ""}
        if r.get("seller_sku"):
            row["sku"] = r["seller_sku"]
        snap = latest.get(str(r["variation_id"]))
        if snap is not None and snap.list_price is not None:
            row["price"] = snap.list_price
        if snap is not None and snap.stock is not None:
            row["stock"] = snap.stock
        out.append(row)
    out.sort(key=lambda v: str(v["name"]).casefold())
    return {"variations": out}


async def _from_posts(
    session: AsyncSession,
    shop_id: uuid.UUID,
    kind: str,
    target: Mapping[str, Any],
    expected: Mapping[str, Any],
    since: datetime,
    cursor: datetime | None,
    campaign_key: str,
) -> Resolution:
    dataset = _RAW_DATASET[kind]
    snaps: list[PlatformItemSnapshot] = []
    if kind == "variations":
        snaps = await _snapshots(session, shop_id, str(target.get("item_id") or ""))

    def shows(post: Any) -> SavedReading | None:
        at = _naive(post.captured_at)
        rows = (post.payload or {}).get("rows") or []
        if kind == "variations":
            values = _variation_values(str(target.get("item_id") or ""), rows, snaps, at)
        else:
            values = _post_values(kind, target, rows, campaign_key)
        return None if values is None else SavedReading(at, values)

    first = since - readback.LOOKBACK
    if cursor is None:  # a resumed search has already judged the reading before
        async for post in _posts(
            session, shop_id, dataset, first=first, before=since, newest_first=True
        ):
            before = shows(post)
            if before is not None:
                stop = check_before(expected, before)
                if stop is not None:
                    return stop
                break
    newest = cursor
    async for post in _posts(session, shop_id, dataset, first=since, received_after=cursor):
        received = _naive(post.received_at)
        newest = received if newest is None else max(newest, received)
        got = shows(post)
        if got is not None and readback.matches(expected, got.values):
            return Resolution(STATE_FOUND, "reading", got.at)
    return Resolution(STATE_NONE, "no_matching_reading", cursor=newest)


async def _variation_of(
    session: AsyncSession, shop_id: uuid.UUID, item_id: str, target: Mapping[str, Any]
) -> str | None:
    """The variation a price / stock change is read on; ``None`` = its SKU cannot be placed."""
    if target.get("variation_id"):
        return str(target["variation_id"])
    sku = str(target.get("sku") or "")
    if not sku:
        return ""
    rows = list(
        await session.scalars(
            select(PlatformItem).where(
                PlatformItem.shop_id == shop_id,
                PlatformItem.platform == readback.PLATFORM,
                PlatformItem.item_id == item_id,
                PlatformItem.variation_id != "",
            )
        )
    )
    if not rows:
        return ""  # an item without variations: the SKU is the item's own
    named = [r.variation_id for r in rows if r.seller_sku == sku]
    return named[0] if len(named) == 1 else None


async def _from_snapshots(
    session: AsyncSession,
    shop_id: uuid.UUID,
    kind: str,
    target: Mapping[str, Any],
    expected: Mapping[str, Any],
    since: datetime,
) -> Resolution:
    item = str(target.get("item_id") or "")
    variation = ""
    if kind != "listing_status":
        found = await _variation_of(session, shop_id, item, target)
        if found is None:
            return Resolution(STATE_NONE, "sku_not_resolved")
        variation = found

    def values(s: PlatformItemSnapshot) -> dict[str, Any]:
        if kind == "price":
            return {"current_price": s.current_price, "list_price": s.list_price}
        if kind == "stock":
            return {"stock": s.stock}
        if kind == "images":
            return {"image_urls": list(s.image_urls or [])}
        return {"status": "unlisted" if s.status == "unlisted" else "listed"}

    readings = [
        SavedReading(_naive(s.captured_at), values(s))
        for s in await _snapshots(session, shop_id, item)
        if s.variation_id == variation
    ]
    earlier = [r for r in readings if r.at < since]
    stop = check_before(expected, earlier[-1] if earlier else None)
    if stop is not None:
        return stop
    for r in readings:
        if r.at >= since and readback.matches(expected, r.values):
            return Resolution(STATE_FOUND, "reading", r.at)
    return Resolution(STATE_NONE, "no_matching_reading")


async def _from_vouchers(
    session: AsyncSession,
    shop_id: uuid.UUID,
    target: Mapping[str, Any],
    expected: Mapping[str, Any],
    since: datetime,
    card_starts: date | None,
) -> Resolution:
    p = PlatformPromotion
    rows = await session.scalars(
        select(p).where(
            p.shop_id == shop_id,
            p.platform == readback.PLATFORM,
            p.promo_type == SHOPEE_PROMO_TYPES["Voucher"],
            p.source == SOURCE_EXTENSION,
            p.captured_at >= since - readback.LOOKBACK,
        )
    )
    wanted = str(target.get("voucher_id") or "")
    readings: list[SavedReading] = []
    for row in rows:
        extra = row.extra or {}
        vid = str(extra.get("voucher_id") or "")
        if not vid or (wanted and vid != wanted):
            continue
        seen = {n: extra[n] for n in readback.VOUCHER_FIELDS if extra.get(n) is not None}
        seen["starts_at"] = row.starts_at.isoformat()
        if row.ends_at is not None:
            seen["ends_at"] = row.ends_at.isoformat()
        at = _naive(row.captured_at)
        ended = row.ends_at is not None and at + LOCAL_OFFSET > row.ends_at
        readings.append(SavedReading(at, seen, vid, row.starts_at.date(), ended))
    return first_voucher(expected, readings, since, card_starts=card_starts, known=bool(wanted))


async def resolve(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    change_kind: str,
    target: Mapping[str, Any],
    expected: Mapping[str, Any],
    executed_at: datetime,
    imported: bool,
    card: Mapping[str, Any] | None = None,
    cursor: datetime | None = None,
) -> Resolution:
    """The first saved Connector reading that shows one change's new setting (module table).
    Reads only; ``executed_at`` of an import recorded as a date means that day from 00:00
    GMT+7. ``card``: its start date and campaign key identify a new voucher / a campaign the
    change does not name."""
    since = _naive(executed_at)
    if imported and since.time() == time.min:
        since -= LOCAL_OFFSET
    if not _readable(expected):
        return Resolution(STATE_NONE, "setting_not_readable")
    if change_kind == "voucher":
        starts = None if card is None else ads_readback.card_start(card)
        return await _from_vouchers(session, shop_id, target, expected, since, starts)
    campaign_key = str(((card or {}).get("scope") or {}).get("campaign_key") or "")
    if not target.get("item_id") and change_kind not in ("daily_budget", "roas_target"):
        return Resolution(STATE_NONE, "target_unknown")
    if change_kind in _SNAPSHOT_KINDS:
        return await _from_snapshots(session, shop_id, change_kind, target, expected, since)
    if change_kind in _RAW_DATASET:
        return await _from_posts(
            session, shop_id, change_kind, target, expected, since, cursor, campaign_key
        )
    return Resolution(STATE_NONE, "no_reader")


# ------------------------------------------------------------------------------- the job


def pending_refs(events: Sequence[Event], meta: Mapping[str, Any]) -> list[Event]:
    """The executed changes that need a saved reading and have no final answer yet: imports and
    failed read-backs. Pure."""
    executed, verified, failed = _confirmations(events)
    stored = meta.get(META_KEY) or {}
    out = []
    for e in executed:
        if e.dedup_key in verified or not (_imported(e) or e.dedup_key in failed):
            continue
        entry = stored.get(e.dedup_key) or {}
        if entry.get("rule") == RULE and entry.get("state") in (STATE_FOUND, STATE_AMBIGUOUS):
            continue
        out.append(e)
    return out


async def _confirm_card(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    card: Mapping[str, Any],
    events: Sequence[Event],
) -> int:
    meta = await store.card_meta(session, shop_id, card_id)
    stored = dict(meta.get(META_KEY) or {})
    found = 0
    todo = pending_refs(events, meta)
    for e in todo:
        change = _change(e)
        old = stored.get(e.dedup_key) or {}
        cursor = old.get("cursor") if old.get("rule") == RULE else None
        got = await resolve(
            session,
            shop_id,
            change_kind=str(change.get("change_kind")),
            target=change.get("target") or {},
            expected=change.get("expected") or {},
            executed_at=e.occurred_at,
            imported=_imported(e),
            card=card,
            cursor=None if cursor is None else datetime.fromisoformat(cursor),
        )
        found += got.state == STATE_FOUND
        stored[e.dedup_key] = {
            "state": got.state,
            "reason": got.reason,
            "at": None if got.at is None else got.at.isoformat(),
            "cursor": None if got.cursor is None else got.cursor.isoformat(),
            "rule": RULE,
        }
    if todo:
        await store.set_meta(session, shop_id, card_id, {META_KEY: stored})
        await session.flush()
    return found


async def confirm_saved_readings(
    session: AsyncSession, shop_id: uuid.UUID, failures: isolation.Failures | None = None
) -> int:
    """The daily job's step: search the saved readings for every executed, not reverted card
    that needs one, and store the answer on the card. Each card in its own SAVEPOINT. Returns
    the changes newly confirmed."""
    reverted = await store.reverted_card_ids(session, shop_id)
    cards = {
        p.id: card
        for p, card in await store.list_cards(session, shop_id, statuses=[STATUS_EXECUTED])
        if str(p.id) not in reverted
    }
    events = await _events_of(session, shop_id, list(cards))
    total = 0
    for card_id, card in cards.items():
        _, got = await isolation.isolated(
            session,
            failures,
            "confirm_saved_readings",
            partial(_confirm_card, session, shop_id, card_id, card, events.get(card_id, [])),
            shop_id=shop_id,
            item=card_id,
        )
        total += got or 0
    return total


# ------------------------------------------------------------------------------ readings


def reading_day(occurred_at: datetime, payload: Mapping[str, Any] | None) -> date | None:
    """The start day an ``impact_*`` event was read from (it occurs ``post_days`` after it);
    ``None`` when the event does not say."""
    days = (payload or {}).get("post_days")
    if not isinstance(days, int) or isinstance(days, bool):
        return None
    return (_naive(occurred_at) - timedelta(days=days)).date()


@dataclass(frozen=True)
class SetStart:
    """A change set's confirmed members: ``card id -> start day`` (unconfirmed ones left out)."""

    days: Mapping[str, date] = field(default_factory=dict)

    @property
    def start(self) -> date | None:
        """The set's start: all its confirmed cards are running (the latest of them)."""
        return max(self.days.values(), default=None)


async def set_starts(
    session: AsyncSession, shop_id: uuid.UUID, sets: Sequence[Any]
) -> dict[uuid.UUID, SetStart]:
    """The confirmed members and start of each change set."""
    got = await clocks(session, shop_id, [c for s in sets for c in s.card_ids or []])
    out: dict[uuid.UUID, SetStart] = {}
    for s in sets:
        days: dict[str, date] = {}
        for c in s.card_ids or []:
            day = got[uuid.UUID(str(c))].day
            if day is not None:
                days[str(c)] = day
        out[s.id] = SetStart(days)
    return out


__all__ = [
    "Clock",
    "Event",
    "META_KEY",
    "Resolution",
    "SavedReading",
    "SetStart",
    "clock_of",
    "clocks",
    "confirm_saved_readings",
    "confirmable",
    "reading_day",
    "resolve",
    "set_starts",
]
