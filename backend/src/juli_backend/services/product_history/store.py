"""Snapshot and external-change persistence (D30.1a, D30.4).

Every function takes the caller's session and shop; nothing commits. Under
Postgres the caller holds the shop's scope, so RLS restates the ``shop_id``
filter every query here already has.

- ``latest_snapshots`` -- each product's newest snapshot, one query.
- ``record_read`` -- store a product read when its state changed since the
  latest snapshot and record what changed as ``external_changes`` rows; Juli's
  own writes are recorded with ``juli_write = true``.
- ``record_change`` -- insert one change unless its ``dedup_key`` exists.
- ``record_title_change`` -- one title change read outside a TikTok product read (the
  Shopee product list), labelled and stored the ``record_read`` way.
- ``attribute_fields`` -- per-field ``juli`` / ``seller_revert`` /
  ``seller_change`` against ``run_write_values`` hashes (ADR-107 amendment §8,
  ``attribution.py``); ``matches_juli_write`` is "every field ``juli``".
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.history import (
    ATTRIBUTION_JULI,
    ATTRIBUTION_SELLER_CHANGE,
    KIND_CONTENT,
    KIND_CREATION,
    KIND_PRICE,
    KIND_PROMOTION,
    SOURCE_BASELINE,
    ExternalChange,
    ProductSnapshot,
)
from juli_backend.models.run_changes import RunWriteValue
from juli_backend.models.shopee_fill import STATUS_CAPTURED, STATUS_SAVED, ShopeeFillJob
from juli_backend.services.product_history.attribution import (
    JULI_FIELDS,
    JULI_WRITE_LOOKAHEAD,
    JULI_WRITE_LOOKBACK,
    WriteRecord,
    all_juli,
    attribution_fields,
    label_fields,
    summarize,
    uniform_labels,
)
from juli_backend.services.product_history.normalize import (
    Change,
    NormalizedProduct,
    PreviousState,
    ProductFields,
    diff,
    epoch_to_naive_utc,
    local_day,
    plain_field_hash,
)


def previous_state(row: ProductSnapshot) -> PreviousState:
    return PreviousState(
        title=row.title,
        description_hash=row.description_hash,
        image_uris=[str(i.get("uri")) for i in row.main_images or [] if isinstance(i, Mapping)],
        attributes_hash=row.attributes_hash,
        skus=list(row.skus or []),
        category_id=row.category_id,
        status=row.status,
        content_hash=row.content_hash,
        state_hash=row.state_hash,
        tiktok_update_time=row.tiktok_update_time,
    )


async def latest_snapshots(
    session: AsyncSession, shop_id: uuid.UUID, product_ids: Sequence[str] | None = None
) -> dict[str, ProductSnapshot]:
    """``{tiktok_product_id: newest snapshot}`` for the shop (or the given products)."""
    newest = select(
        ProductSnapshot.tiktok_product_id.label("pid"),
        func.max(ProductSnapshot.taken_at).label("taken"),
    ).where(ProductSnapshot.shop_id == shop_id)
    if product_ids is not None:
        newest = newest.where(ProductSnapshot.tiktok_product_id.in_(list(product_ids)))
    sub = newest.group_by(ProductSnapshot.tiktok_product_id).subquery()
    rows = (
        await session.execute(
            select(ProductSnapshot)
            .join(
                sub,
                and_(
                    ProductSnapshot.tiktok_product_id == sub.c.pid,
                    ProductSnapshot.taken_at == sub.c.taken,
                ),
            )
            .where(ProductSnapshot.shop_id == shop_id)
            .order_by(ProductSnapshot.created_at)
        )
    ).scalars()
    return {row.tiktok_product_id: row for row in rows}


async def has_any_snapshot(session: AsyncSession, shop_id: uuid.UUID) -> bool:
    found = await session.execute(
        select(ProductSnapshot.id).where(ProductSnapshot.shop_id == shop_id).limit(1)
    )
    return found.first() is not None


async def record_change(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    tiktok_product_id: str | None,
    kind: str,
    fields: Sequence[str],
    occurred_at: datetime,
    detected_at: datetime,
    source: str,
    juli_write: bool,
    details: Mapping[str, Any] | None,
    dedup_key: str,
    field_attribution: Mapping[str, str] | None = None,
) -> ExternalChange | None:
    """Insert one change; ``None`` when ``dedup_key`` was already recorded (idempotent).

    ``field_attribution`` is the per-field labels (amendment §8); without it every
    field is ``juli`` or ``seller_change`` by ``juli_write`` (a promotion row,
    §11). A change that is not entirely Juli's also writes its ``seller_change``
    ``card_events`` row (live, never raises).
    """
    key = dedup_key[:255]
    if kind == KIND_PROMOTION and not juli_write and details and details.get("activity_id"):
        # a discount Juli created (create_product_discount): its start / update / expire
        # webhooks are Juli's own write, linked to the card
        from juli_backend.services.tiktok_cards import match

        made, made_card = await match.juli_created(
            session, shop_id, match.CREATED_DISCOUNT, str(details["activity_id"])
        )
        if not made:
            made, made_card = await match.open_creation(
                session,
                shop_id,
                match.CREATED_DISCOUNT,
                at=detected_at,
                product_ids=[
                    *(details.get("updated_products") or []),
                    *([tiktok_product_id] if tiktok_product_id else []),
                ],
            )
        if made:
            juli_write, field_attribution = True, None
            details = {**details, **({} if made_card is None else {"card_id": str(made_card)})}
    exists = await session.execute(
        select(ExternalChange.id).where(
            ExternalChange.shop_id == shop_id, ExternalChange.dedup_key == key
        )
    )
    if exists.first() is not None:
        return None
    labels = (
        dict(field_attribution)
        if field_attribution
        else uniform_labels(kind, fields, juli_write=juli_write)
    )
    row = ExternalChange(
        shop_id=shop_id,
        tiktok_product_id=tiktok_product_id,
        kind=kind,
        fields=list(fields),
        occurred_at=occurred_at,
        detected_at=detected_at,
        source=source,
        juli_write=juli_write,
        details=dict(details) if details is not None else None,
        dedup_key=key,
        attribution=summarize(labels),
        field_attribution=labels,
    )
    session.add(row)
    await session.flush()
    if not all_juli(labels):
        from juli_backend.services.card_events.natural import record_seller_change

        await record_seller_change(session, row)
    # batch 9 (D419): a change that executes an open TikTok card (never raises)
    from juli_backend.services.tiktok_cards import on_external_change

    await on_external_change(session, row)
    return row


def product_fields_of_snapshot(row: ProductSnapshot) -> ProductFields:
    """The per-field hashable state a stored snapshot holds (the backfill's "now")."""
    return ProductFields(
        title=row.title,
        description_hash=row.description_hash,
        image_uris=tuple(
            str(i.get("uri")) for i in row.main_images or [] if isinstance(i, Mapping)
        ),
        list_prices={
            str(sku.get("sku_id")): sku.get("list_price")
            for sku in row.skus or []
            if isinstance(sku, Mapping)
        },
        description=row.description,
    )


async def juli_writes(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    tiktok_product_id: str,
    fields: Iterable[str],
    until: datetime,
) -> list[WriteRecord]:
    """Juli's writes of one product and the given fields, recorded by ``until``: its
    ``run_write_values`` (TikTok) and, for ``title``, the Shopee title fill jobs the person saved
    (``shopee_fill_title_writes``)."""
    wanted = sorted(set(fields) & JULI_FIELDS)
    if not wanted:
        return []
    rows = (
        await session.execute(
            select(RunWriteValue)
            .where(
                RunWriteValue.shop_id == shop_id,
                RunWriteValue.tiktok_product_id == tiktok_product_id,
                RunWriteValue.field.in_(wanted),
                RunWriteValue.recorded_at <= until,
            )
            .order_by(RunWriteValue.recorded_at, RunWriteValue.id)
        )
    ).scalars()
    writes = [WriteRecord.of(row) for row in rows]
    if "title" in wanted:
        writes += await shopee_fill_title_writes(
            session, shop_id=shop_id, product_id=tiktok_product_id, until=until
        )
        writes.sort(key=lambda w: w.recorded_at.replace(tzinfo=None))
    return writes


#: a Shopee fill job whose save the person pressed on Shopee (the Connector saw the answer)
_FILL_SAVED = (STATUS_SAVED, STATUS_CAPTURED)
#: the undo of an executed card (``revert_fill._revert_spec``); equal to
#: ``shopee_recommendations.fill_queue.REVERT_PREFIX`` (a higher layer: pinned by a test)
FILL_REVERT_PREFIX = "revert:"


async def shopee_fill_title_writes(
    session: AsyncSession, *, shop_id: uuid.UUID, product_id: str, until: datetime
) -> list[WriteRecord]:
    """D665 (t2, verifier F1 / R2-1 / R2-3): Juli's Shopee title writes. Shopee writes no
    ``run_write_values``; the Connector types a title from a ``shopee_fill_jobs`` row and the
    person saves it:

    - an approved ``title`` card (``fill_queue.build_jobs``: ``target_key`` ``title:<item id>``);
    - its Hoàn tác (``revert_fill._revert_spec``: ``target_key`` ``revert:title:<item id>``,
      the restored title as the value).

    Both carry the typed title in ``payload.fields[key=title].value`` (the value before in
    ``payload.before_values.title``). One write per saved / captured job.

    Its time: ``fill_queue.report`` re-stamps ``updated_at`` on every report, so a ``captured``
    (or repeated ``saved``) report seconds after the save can land after the read that already
    shows the title. A job is therefore taken when ``updated_at`` is at most
    ``JULI_WRITE_LOOKAHEAD`` past ``until``, dated ``min(updated_at, until)``: the save itself
    happened before the read showed its title."""
    keys = (f"title:{product_id}", f"{FILL_REVERT_PREFIX}title:{product_id}")
    cap = until.replace(tzinfo=None)  # ``updated_at`` is naive UTC
    rows = (
        await session.execute(
            select(ShopeeFillJob)
            .where(
                ShopeeFillJob.shop_id == shop_id,
                ShopeeFillJob.kind == "title",
                ShopeeFillJob.target_key.in_(keys),
                ShopeeFillJob.status.in_(_FILL_SAVED),
                ShopeeFillJob.updated_at <= cap + JULI_WRITE_LOOKAHEAD,
            )
            .order_by(ShopeeFillJob.updated_at, ShopeeFillJob.id)
        )
    ).scalars()
    out: list[WriteRecord] = []
    for job in rows:
        payload = job.payload or {}
        value = next(
            (
                f.get("value")
                for f in payload.get("fields") or []
                if isinstance(f, Mapping) and f.get("key") == "title"
            ),
            None,
        )
        if not value:
            continue
        out.append(
            WriteRecord(
                field="title",
                recorded_at=min(job.updated_at.replace(tzinfo=None), cap),
                before_value=(payload.get("before_values") or {}).get("title"),
                after_value=value,
            )
        )
    return out


async def attribute_fields(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    tiktok_product_id: str,
    change: Change,
    new: NormalizedProduct,
    occurred_at: datetime,
    known_at: datetime | None = None,
) -> dict[str, str]:
    """``{field: juli | seller_revert | seller_change}`` for one change (amendment §8).

    See ``attribution.py``: ``juli`` when the value now on TikTok (compared as plain text for a
    description) matches a Juli write's after-value inside [occurred_at - 72 h, occurred_at +
    1 h] -- or at any age while the write's card is on its open execution -- or when a Juli
    write run of the product is still open and is sending this value (the read landed before
    its ``run_write_values`` row); ``seller_revert`` when it hashes to the most recent Juli
    write's before-value (any age); else ``seller_change`` -- also for every field Juli never
    writes.
    """
    labels, _ = await attribute_with_card(
        session,
        shop_id=shop_id,
        tiktok_product_id=tiktok_product_id,
        change=change,
        new=new,
        occurred_at=occurred_at,
        known_at=known_at,
    )
    return labels


#: the fields compared as plain text with what Juli sent until a read-back sets the reference
READ_BACK_FIELDS: tuple[str, ...] = ("description",)


async def _with_read_backs(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    tiktok_product_id: str,
    writes: list[WriteRecord],
    until: datetime | None,
) -> list[WriteRecord]:
    """``writes`` with each description write's read-back hash (D524 item 3), when it has one.

    A write's read-back is the first recorded change of the product, detected from
    ``JULI_WRITE_LOOKAHEAD`` before the write until the next write of the field (and by
    ``until``), whose description was labelled ``juli``: the raw description TikTok showed for
    Juli's write (``details.description_hash.after``, the snapshot hash). One query, only when
    the change has a description write.
    """
    mine = sorted(
        (w for w in writes if w.field in READ_BACK_FIELDS),
        key=lambda w: w.recorded_at.replace(tzinfo=None),
    )
    if not mine:
        return writes
    query = select(
        ExternalChange.detected_at, ExternalChange.field_attribution, ExternalChange.details
    ).where(
        ExternalChange.shop_id == shop_id,
        ExternalChange.tiktok_product_id == tiktok_product_id,
        ExternalChange.kind == KIND_CONTENT,
        ExternalChange.detected_at >= mine[0].recorded_at - JULI_WRITE_LOOKAHEAD,
    )
    if until is not None:
        query = query.where(ExternalChange.detected_at <= until)
    reads: list[tuple[datetime, str, str]] = []
    for detected_at, labels, details in (
        await session.execute(query.order_by(ExternalChange.detected_at, ExternalChange.id))
    ).all():
        for name in READ_BACK_FIELDS:
            after = ((details or {}).get(f"{name}_hash") or {}).get("after")
            if (labels or {}).get(name) == ATTRIBUTION_JULI and after:
                reads.append((detected_at.replace(tzinfo=None), name, str(after)))
    if not reads:
        return writes
    found: dict[int, str] = {}
    for i, write in enumerate(mine):
        start = write.recorded_at.replace(tzinfo=None) - JULI_WRITE_LOOKAHEAD
        nxt = next((w for w in mine[i + 1 :] if w.field == write.field), None)
        end = None if nxt is None else nxt.recorded_at.replace(tzinfo=None) - JULI_WRITE_LOOKAHEAD
        hit = next(
            (
                raw
                for at, name, raw in reads
                if name == write.field and at >= start and (end is None or at < end)
            ),
            None,
        )
        if hit is not None:
            found[id(write)] = hit
    return [replace(w, read_back_hash=found[id(w)]) if id(w) in found else w for w in writes]


def _open_run_sends(state: ProductFields, name: str, wanted: Mapping[str, Any], skus: Any) -> bool:
    """True when an open run's intended ``name`` is what TikTok shows now."""
    from juli_backend.services.tiktok_cards import compare

    if name not in wanted:
        return False
    if name in ("title", "description"):
        mine = plain_field_hash(name, wanted[name])
        return mine is not None and mine == state.plain_hash(name)
    return compare.field_verdict(state, name, wanted[name], skus) == compare.LANDED


async def enrich_writes(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    tiktok_product_id: str,
    writes: list[WriteRecord],
    occurred_at: datetime,
    known_at: datetime | None,
) -> list[WriteRecord]:
    """``writes`` with what the label needs beyond the row: whether its card is still on its
    open execution at ``occurred_at`` (a write past the look-back) and its description's
    read-back (D524). The live path and the backfill (``card_events.natural``) both call it, so
    a recomputed label cannot differ from the one recorded live."""
    earliest = occurred_at - JULI_WRITE_LOOKBACK
    stale = {
        w.workflow_run_id
        for w in writes
        if w.workflow_run_id is not None and w.recorded_at.replace(tzinfo=None) < earliest
    }
    if stale:
        from juli_backend.services.tiktok_cards import match

        still_open = await match.open_execution_runs(session, shop_id, stale, at=occurred_at)
        writes = [replace(w, open_execution=w.workflow_run_id in still_open) for w in writes]
    return await _with_read_backs(
        session, shop_id=shop_id, tiktok_product_id=tiktok_product_id, writes=writes, until=known_at
    )


async def attribute_with_card(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    tiktok_product_id: str,
    change: Change,
    new: NormalizedProduct,
    occurred_at: datetime,
    known_at: datetime | None = None,
) -> tuple[dict[str, str], uuid.UUID | None]:
    """:func:`attribute_fields` plus the card that wrote the ``juli`` fields (``None`` if none)."""
    from juli_backend.services.tiktok_cards import match

    names = attribution_fields(change.kind, change.fields)
    if change.kind == KIND_CREATION:
        # a product Juli created (create_product) is Juli's own write coming back (D426)
        made, made_card = await match.juli_created(
            session, shop_id, match.CREATED_PRODUCT, tiktok_product_id
        )
        if not made:  # the webhook can come before the ledger row is marked succeeded
            made, made_card = await match.open_creation(
                session,
                shop_id,
                match.CREATED_PRODUCT,
                at=known_at or occurred_at,
                title=new.title,
            )
        if made:
            return uniform_labels(change.kind, change.fields, juli_write=True), made_card
    until = occurred_at + JULI_WRITE_LOOKAHEAD
    if known_at is not None:
        until = min(until, known_at)
    writes = await juli_writes(
        session,
        shop_id=shop_id,
        tiktok_product_id=tiktok_product_id,
        fields=names,
        until=until,
    )
    writes = await enrich_writes(
        session,
        shop_id=shop_id,
        tiktok_product_id=tiktok_product_id,
        writes=writes,
        occurred_at=occurred_at,
        known_at=known_at,
    )
    state = ProductFields.of(new)
    labels = label_fields(
        change.kind, change.fields, state, writes, occurred_at=occurred_at, known_at=known_at
    )
    card_id: uuid.UUID | None = None
    pending = [n for n, label in labels.items() if label == ATTRIBUTION_SELLER_CHANGE]
    if pending and change.kind in (KIND_CONTENT, KIND_PRICE) and set(pending) <= JULI_FIELDS:
        for run in await match.open_run_writes(session, shop_id, tiktok_product_id, at=occurred_at):
            for name in list(pending):
                if _open_run_sends(state, name, run.wanted, new.skus):
                    labels[name] = ATTRIBUTION_JULI
                    pending.remove(name)
                    card_id = card_id or run.card_id
    if card_id is None and any(label == ATTRIBUTION_JULI for label in labels.values()):
        juli_fields = {n for n, label in labels.items() if label == ATTRIBUTION_JULI}
        latest = sorted(
            (w for w in writes if w.field in juli_fields and w.workflow_run_id is not None),
            key=lambda w: w.recorded_at.replace(tzinfo=None),
            reverse=True,
        )
        by_run = await match.card_ids_of_runs(
            session, shop_id, {w.workflow_run_id for w in latest if w.workflow_run_id}
        )
        card_id = next(
            (by_run[w.workflow_run_id] for w in latest if w.workflow_run_id in by_run), None
        )
    return labels, card_id


async def matches_juli_write(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    tiktok_product_id: str,
    change: Change,
    new: NormalizedProduct,
    occurred_at: datetime,
) -> bool:
    """True when every field of ``change`` is Juli's (``attribute_fields``, all ``juli``).

    A field Juli never writes (attributes, category, status) makes the change
    external. A write matches when it touched the same product and field,
    was recorded within [occurred_at - 72 h, occurred_at + 1 h], and its
    after-value hash equals what TikTok now shows (or it has no after-value).
    """
    labels = await attribute_fields(
        session,
        shop_id=shop_id,
        tiktok_product_id=tiktok_product_id,
        change=change,
        new=new,
        occurred_at=occurred_at,
    )
    return all_juli(labels)


async def record_title_change(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    product_id: str,
    before: str | None,
    after: str,
    occurred_at: datetime,
    detected_at: datetime,
    source: str,
    dedup_key: str,
) -> ExternalChange | None:
    """One title change read outside a TikTok product read (the Shopee product list, D665):
    a ``content`` change of ``title``, labelled by the functions ``record_read`` uses
    (``juli_writes`` + ``enrich_writes`` + ``label_fields``) and stored by ``record_change``
    (idempotent on ``dedup_key``; ``None`` when already recorded). ``product_id`` is the
    shop's own product id (one platform per shop)."""
    fields = ["title"]
    until = min(occurred_at + JULI_WRITE_LOOKAHEAD, detected_at)
    writes = await juli_writes(
        session, shop_id=shop_id, tiktok_product_id=product_id, fields=fields, until=until
    )
    writes = await enrich_writes(
        session,
        shop_id=shop_id,
        tiktok_product_id=product_id,
        writes=writes,
        occurred_at=occurred_at,
        known_at=detected_at,
    )
    state = ProductFields(title=after, description_hash=None, image_uris=(), list_prices={})
    labels = label_fields(
        KIND_CONTENT, fields, state, writes, occurred_at=occurred_at, known_at=detected_at
    )
    return await record_change(
        session,
        shop_id=shop_id,
        tiktok_product_id=product_id,
        kind=KIND_CONTENT,
        fields=fields,
        occurred_at=occurred_at,
        detected_at=detected_at,
        source=source,
        juli_write=all_juli(labels),
        details={"title": {"before": before, "after": after}},
        dedup_key=dedup_key,
        field_attribution=labels,
    )


@dataclass
class ReadOutcome:
    snapshot: ProductSnapshot | None
    changes: list[ExternalChange]


def _snapshot_row(
    shop_id: uuid.UUID, new: NormalizedProduct, *, now: datetime, source: str
) -> ProductSnapshot:
    return ProductSnapshot(
        shop_id=shop_id,
        tiktok_product_id=new.tiktok_product_id,
        snapshot_date=local_day(now),
        taken_at=now,
        content_hash=new.content_hash,
        state_hash=new.state_hash,
        title=new.title[:500] if new.title else new.title,
        description_hash=new.description_hash,
        description=new.description,
        main_images=list(new.main_images),
        attributes_hash=new.attributes_hash,
        skus=list(new.skus),
        category_id=new.category_id,
        status=new.status,
        tiktok_update_time=new.update_time,
        source=source,
        attribute_values=new.attribute_values,
        sku_stock=new.sku_stock,
    )


async def _same_day_state_exists(
    session: AsyncSession, shop_id: uuid.UUID, new: NormalizedProduct, now: datetime
) -> bool:
    found = await session.execute(
        select(ProductSnapshot.id).where(
            ProductSnapshot.shop_id == shop_id,
            ProductSnapshot.tiktok_product_id == new.tiktok_product_id,
            ProductSnapshot.snapshot_date == local_day(now),
            ProductSnapshot.state_hash == new.state_hash,
        )
    )
    return found.first() is not None


async def record_read(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    new: NormalizedProduct,
    previous: ProductSnapshot | None,
    source: str,
    now: datetime,
    baseline: bool = False,
    hint_fields: Iterable[str] = (),
    hint_kind: str | None = None,
) -> ReadOutcome:
    """Store ``new`` when it differs from ``previous`` and record its changes.

    - same state as ``previous`` (or already stored today) → nothing.
    - no ``previous`` and ``baseline`` → a snapshot, no change (the first full pass).
    - no ``previous`` otherwise → a snapshot and one change: ``creation`` for a
      product created after the baseline, or ``hint_kind`` with the webhook's
      ``hint_fields`` (no before-state to diff against).
    - otherwise → a snapshot and one change per kind ``diff`` reports.
    """
    if previous is not None and previous.state_hash == new.state_hash:
        return ReadOutcome(None, [])
    if await _same_day_state_exists(session, shop_id, new, now):
        return ReadOutcome(None, [])
    snapshot = _snapshot_row(
        shop_id, new, now=now, source=SOURCE_BASELINE if baseline and previous is None else source
    )
    session.add(snapshot)
    await session.flush()

    occurred_at = epoch_to_naive_utc(new.update_time) or now
    if previous is None:
        if baseline:
            return ReadOutcome(snapshot, [])
        kind = hint_kind or KIND_CREATION
        changes = [Change(kind, sorted(set(hint_fields)) or ["product"], {"first_seen": True})]
    else:
        changes = diff(previous_state(previous), new)

    recorded: list[ExternalChange] = []
    for change in changes:
        labels, card_id = await attribute_with_card(
            session,
            shop_id=shop_id,
            tiktok_product_id=new.tiktok_product_id,
            change=change,
            new=new,
            occurred_at=occurred_at,
            known_at=now,
        )
        details = dict(change.details)
        details["snapshot_id"] = str(snapshot.id)
        if card_id is not None:
            # Juli's own write, linked to the card that wrote it (D426)
            details["card_id"] = str(card_id)
        row = await record_change(
            session,
            shop_id=shop_id,
            tiktok_product_id=new.tiktok_product_id,
            kind=change.kind,
            fields=change.fields,
            occurred_at=occurred_at,
            detected_at=now,
            source=source,
            juli_write=all_juli(labels),
            details=details,
            dedup_key=f"snap:{snapshot.id}:{change.kind}",
            field_attribution=labels,
        )
        if row is not None:
            recorded.append(row)
    return ReadOutcome(snapshot, recorded)


__all__ = [
    "JULI_WRITE_LOOKAHEAD",
    "JULI_WRITE_LOOKBACK",
    "ReadOutcome",
    "attribute_fields",
    "enrich_writes",
    "has_any_snapshot",
    "juli_writes",
    "latest_snapshots",
    "matches_juli_write",
    "previous_state",
    "product_fields_of_snapshot",
    "record_change",
    "record_read",
    "record_title_change",
    "shopee_fill_title_writes",
    "FILL_REVERT_PREFIX",
]
