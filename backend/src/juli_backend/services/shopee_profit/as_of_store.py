"""The as-of list price on stored order lines (batch-1204 T1, owner #314 / #316).

The one DB-bound module of this package: the strict rule itself is ``as_of_list_price`` (pure).
Here the catalogue history is read and the answer is applied twice, by the same function:

- :func:`resolve_rows` -- in memory, read-only. ``load_order_lines`` uses it, so every screen,
  export and the stored-day rebuild see the list price of a Connector line before any job ran
  (and again after a Connector re-read overwrote the stored one).
- :func:`recompute_as_of_prices` -- the job. It writes the derived ``original_price`` (and
  ``promo_kind`` ``discount``, ``price_source`` ``as_of_snapshot``) to ``order_lines`` so the
  readers that go straight to the table (export by SKU, the recommendation measurer) and the audit
  see it. Triggered by a snapshot post (``ingest.writers.write_item_snapshots``) and the daily
  rebuild (:func:`recompute_shop`). Idempotent: a derived line has ``original != deal`` and is no
  longer eligible. It touches only Connector lines that state no list price, never a file row, and
  needs no shop id (it works on the shop it is given).

A line it cannot resolve keeps its prices and is COUNTED as unknown (never a 0 discount).
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.shopee_profit import (
    ITEM_LEVEL_VARIATION,
    PlatformItemSnapshot,
    ShopeeOrderLine,
    as_vn,
)
from juli_backend.services.metrics.registry import OFFER_PRICE_STALE_DAYS
from juli_backend.services.shopee_profit.as_of_list_price import (
    BUNDLE,
    ELIGIBLE_PROMO_KINDS,
    ELIGIBLE_SOURCE,
    Resolution,
    Snapshot,
    is_eligible,
    paid_unit_price,
    pick_snapshot,
    resolve_list_price,
)
from juli_backend.services.shopee_profit.order_profit import REFUND_STATUSES, OrderStatus

#: ``order_lines.price_source`` of a line whose list price Juli derived (migration 142).
PRICE_SOURCE = "as_of_snapshot"
#: ``order_lines.promo_kind`` of a derived non-combo line (the table's own value for a programme
#: discount; the profit service reads it as ``PromoKind.PROMOTION``). The campaign type's meaning
#: (3, 4, 8, 11) is unmapped, so it is never refined to ``flash_sale``.
DERIVED_PROMO_KIND = "discount"
_CHUNK = 400
_MAX_ITEM_FILTER = 5000


@dataclass(frozen=True)
class RecomputeResult:
    examined: int = 0
    derived: int = 0
    unknown: int = 0
    unknown_by_reason: dict[str, int] = field(default_factory=dict)
    #: derived on price equality alone (no campaign fields to confirm it)
    low_confidence: int = 0


def utc(value: datetime | None) -> datetime | None:
    """A snapshot time (stored naive UTC) as an aware UTC instant."""
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _snapshot(row: PlatformItemSnapshot) -> Snapshot:
    captured = utc(row.captured_at)
    assert captured is not None
    return Snapshot(
        captured_at=captured,
        list_price=row.list_price,
        current_price=row.current_price,
        campaign_type=row.promo_campaign_type,
        campaign_start=utc(row.promo_start),
        campaign_end=utc(row.promo_end),
        campaign_price=row.promo_campaign_price,
        campaign_count=row.promo_campaign_count,
        last_confirmed_at=utc(row.last_confirmed_at),
    )


def is_unresolved(row: ShopeeOrderLine) -> bool:
    """A Connector line that states no list price and no programme (the join's only input)."""
    return is_eligible(row.source, row.original_price, row.deal_price, row.promo_kind)


async def load_history(
    session: AsyncSession, shop_id: uuid.UUID, rows: Sequence[ShopeeOrderLine]
) -> dict[tuple[str, str, str], list[Snapshot]]:
    """The catalogue snapshots that can answer these lines: per ``(platform, item, variation)``,
    captured up to the last order and last seen (confirmed) no earlier than the stale limit before
    the first order."""
    if not rows:
        return {}
    instants = [as_vn(r.ordered_at) for r in rows]
    first = min(i for i in instants if i is not None) - timedelta(days=OFFER_PRICE_STALE_DAYS)
    last = max(i for i in instants if i is not None)
    low, high = utc(first), utc(last)
    assert low is not None and high is not None
    out: dict[tuple[str, str, str], list[Snapshot]] = defaultdict(list)
    by_platform: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        by_platform[row.platform].add(row.item_id)
    for platform, items in by_platform.items():
        ordered = sorted(items)
        for start in range(0, len(ordered), _CHUNK):
            found = await session.execute(
                select(PlatformItemSnapshot).where(
                    PlatformItemSnapshot.shop_id == shop_id,
                    PlatformItemSnapshot.platform == platform,
                    PlatformItemSnapshot.item_id.in_(ordered[start : start + _CHUNK]),
                    PlatformItemSnapshot.captured_at <= high.replace(tzinfo=None),
                    # an old snapshot a recent read confirmed can still answer
                    func.coalesce(
                        PlatformItemSnapshot.last_confirmed_at, PlatformItemSnapshot.captured_at
                    )
                    >= low.replace(tzinfo=None),
                )
            )
            for snap in found.scalars():
                out[(platform, snap.item_id, snap.variation_id)].append(_snapshot(snap))
    return out


def resolve_line(
    row: ShopeeOrderLine, history: dict[tuple[str, str, str], list[Snapshot]]
) -> Resolution:
    """The strict rule for one eligible line (see ``as_of_list_price``)."""
    ordered = as_vn(row.ordered_at)
    assert ordered is not None
    paid = paid_unit_price(row.promo_kind, row.deal_price, row.bundle_discount, row.qty)
    variation = row.variation_id or ITEM_LEVEL_VARIATION
    snapshot = pick_snapshot(history.get((row.platform, row.item_id, variation), []), ordered)
    return resolve_list_price(snapshot, ordered, paid)


def in_unknown_basis(row: ShopeeOrderLine) -> bool:
    """The line is in the Ưu đãi basis, so an unknown list price is a hole in a figure: every
    status but ``cancelled`` and the refund statuses (contract 10: an unfinished order counts in
    đơn / GMV but carries no fee or profit; a cancelled or refunded one is not a sale). The list
    price itself is derived whatever the status, it is a fact of the line."""
    return row.status != OrderStatus.CANCELLED and row.status not in REFUND_STATUSES


@dataclass(frozen=True)
class RowsResolved:
    found: dict[uuid.UUID, Resolution]
    #: reason -> lines in the basis that stay unknown (never a 0 discount)
    unknown: Counter[str]
    #: lines in the basis accepted on price equality alone
    low_confidence: int


async def resolve_rows(
    session: AsyncSession, shop_id: uuid.UUID, rows: Sequence[ShopeeOrderLine]
) -> RowsResolved:
    """Read-only: ``{line id: resolution}`` of the unresolved Connector lines, the reasons the
    unknown ones (in the Ưu đãi basis) are unknown, and how many were accepted on price alone."""
    todo = [r for r in rows if is_unresolved(r)]
    history = await load_history(session, shop_id, todo)
    found: dict[uuid.UUID, Resolution] = {}
    unknown: Counter[str] = Counter()
    low = 0
    for row in todo:
        result = resolve_line(row, history)
        found[row.id] = result
        if not in_unknown_basis(row):
            continue
        if result.list_price is None:
            unknown[result.reason or "unknown"] += 1
        elif result.low_confidence:
            low += 1
    return RowsResolved(found, unknown, low)


def derived_fields(row: ShopeeOrderLine, resolution: Resolution) -> tuple[Decimal, str]:
    """``(original_price, promo_kind)`` of a resolved line: a combo line stays a combo line."""
    assert resolution.list_price is not None
    kind = BUNDLE if row.promo_kind == BUNDLE else DERIVED_PROMO_KIND
    return resolution.list_price, kind


async def recompute_as_of_prices(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    item_ids: Collection[str] | None = None,
    platform: str | None = None,
    dry_run: bool = False,
) -> RecomputeResult:
    """Derive the list price of this shop's unresolved Connector lines (all of them, or those of
    ``item_ids``, or of one ``platform``). Writes nothing when ``dry_run``; returns what it
    derived / could not."""
    stmt = select(ShopeeOrderLine).where(
        ShopeeOrderLine.shop_id == shop_id,
        ShopeeOrderLine.source == ELIGIBLE_SOURCE,
        ShopeeOrderLine.promo_kind.in_(sorted(ELIGIBLE_PROMO_KINDS)),
        ShopeeOrderLine.original_price == ShopeeOrderLine.deal_price,
    )
    if platform is not None:
        stmt = stmt.where(ShopeeOrderLine.platform == platform)
    if item_ids is not None and len(item_ids) > _MAX_ITEM_FILTER:
        item_ids = None  # a whole-catalogue read: every unresolved line of the shop
    if item_ids is not None:
        if not item_ids:
            return RecomputeResult()
        stmt = stmt.where(ShopeeOrderLine.item_id.in_(sorted(item_ids)))
    rows = list((await session.execute(stmt)).scalars())
    resolved = await resolve_rows(session, shop_id, rows)
    found, unknown = resolved.found, resolved.unknown
    derived = 0
    now = datetime.now(UTC)
    for row in rows:
        result = found[row.id]
        if result.list_price is None:
            continue
        derived += 1
        if dry_run:
            continue
        row.original_price, row.promo_kind = derived_fields(row, result)
        row.price_source = PRICE_SOURCE
        row.updated_at = now
    if derived and not dry_run:
        await session.flush()
    return RecomputeResult(
        len(rows), derived, sum(unknown.values()), dict(unknown), resolved.low_confidence
    )


async def recompute_shop(session: AsyncSession, shop_id: uuid.UUID) -> RecomputeResult:
    """The daily rebuild's call: every unresolved Connector line of the shop (T1-6)."""
    return await recompute_as_of_prices(session, shop_id)


def known_share(rows: Iterable[ShopeeOrderLine]) -> int:
    """How many of these lines still wait for a list price (the unknown share's numerator)."""
    return sum(1 for r in rows if is_unresolved(r))


async def dry_run_read_path(session: AsyncSession) -> list[uuid.UUID]:
    """DATAJOB: the recompute's read path for ``fasttrack/bin/dryrun_job.py`` (read-only DSN).

    One shop id per line the job WOULD derive (so the dry run's row count is the number of lines
    it would write), over every Shopee shop; nothing is written (``dry_run``)."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.models.ingest import PLATFORM_SHOPEE
    from juli_backend.services.ops.overview import list_shops

    would: list[uuid.UUID] = []
    for shop in await list_shops(session):
        if shop.platform != PLATFORM_SHOPEE:
            continue
        async with with_shop_scope(session, shop.shop_id):
            result = await recompute_as_of_prices(session, shop.shop_id, dry_run=True)
        would.extend([shop.shop_id] * result.derived)
    return would
