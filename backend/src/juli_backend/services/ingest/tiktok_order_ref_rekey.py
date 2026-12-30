"""Re-key stored TikTok canonical rows from the raw order id to the keyed ``order_ref`` (batch 6
T6-C, B6-6b, D358).

Before batch 6 the TikTok canonical rows (``order_lines``, ``order_settlements``,
``affiliate_lines``; platform ``tiktok``) carried the platform order id in ``order_ref``. The
writer now stores ``order_ref.tiktok_order_ref`` (Shopee's keyed hash with the ``tiktok-order|``
domain), so every stored row is rewritten once to its hash. ``order_ref`` is part of each table's
unique key, so a raw row left behind while the writer stores the hashed twin would count the
order twice. Two paths make that impossible:

- **the writer's guard** (:func:`rekey_orders`, called by ``tiktok_canonical`` before every
  write): the raw-keyed rows of exactly the orders about to be written are re-keyed first, in the
  same transaction. A sync that runs before the bulk re-key therefore re-keys what it touches
  and then upserts onto the hashed key: no duplicate, whatever the order of the two;
- **the bulk re-key** (:func:`rekey_shop`, the worker task ``tiktok_order_ref_rekey_backfill``,
  queued once when a worker starts, i.e. after each deploy): every remaining raw-keyed row of
  the shop. Idempotent: a second run finds nothing and writes nothing.

Both take one transaction-scoped Postgres advisory lock per shop (:func:`lock_shop`), so the
bulk run and a sync never re-key the same shop at once.

Which ref is raw is decided by recomputation, never by its shape: the shop's KNOWN raw order ids
(``silver.orders``, the finance transactions, ``bronze.order_raw_payloads``) are hashed with the
shop key; a stored ref equal to one of those hashes is already keyed, a stored ref equal to a
known raw id is raw, anything else is an orphan (counted in the log, never rewritten: re-hashing
a ref whose raw id is gone would key it twice).

A twin (a raw row whose hashed row also exists, which only a write outside the guard can make)
is resolved by keeping the hashed row (the newer writer) and deleting the raw one; it is counted
as ``merged``. Row counts: ``after == before - merged`` per table; the log line carries the
counts. No figure changes (the ref is an opaque join key between the three tables, re-keyed
together), so no day is marked for rebuild. Logs carry counts only: no order id, no ref.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.models import BronzeOrderRawPayload, Order
from juli_backend.models.order_costs import OrderFinanceTransaction
from juli_backend.models.shopee_profit import (
    ShopeeAffiliateLine,
    ShopeeOrderIncome,
    ShopeeOrderLine,
)
from juli_backend.services.ingest.order_ref import OrderRefKeyUnavailable, tiktok_ref_fn

logger = logging.getLogger(__name__)

PLATFORM = "tiktok"
#: The advisory-lock name of one shop's re-key (``hashtext`` of it + the shop id).
LOCK_PREFIX = "tiktok-order-ref-rekey|"
#: Refs per ``IN (...)`` read / write.
CHUNK = 500

#: Each canonical table keyed by ``order_ref``, with the rest of its unique key (the twin check).
TABLES: tuple[tuple[Any, tuple[str, ...]], ...] = (
    (ShopeeOrderLine, ("line_no",)),
    (ShopeeOrderIncome, ()),
    (ShopeeAffiliateLine, ("line_no", "item_id", "variation_id")),
)

RefFn = Callable[[str], str]


def _chunks(values: Sequence[str]) -> list[list[str]]:
    return [list(values[i : i + CHUNK]) for i in range(0, len(values), CHUNK)]


def _name(model: Any) -> str:
    return str(model.__tablename__)


async def lock_shop(session: AsyncSession, shop_id: uuid.UUID) -> None:
    """Hold this shop's re-key lock until the transaction ends (Postgres; SQLite has one
    writer and no advisory locks)."""
    if session.get_bind().dialect.name != "postgresql":
        return
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"{LOCK_PREFIX}{shop_id}"}
    )


@dataclass
class TableRekey:
    rekeyed: int = 0
    merged: int = 0


async def _raw_present(session: AsyncSession, shop_id: uuid.UUID, raw_ids: Sequence[str]) -> bool:
    for model, _ in TABLES:
        for part in _chunks(raw_ids):
            found = await session.execute(
                select(model.id)
                .where(
                    model.shop_id == shop_id,
                    model.platform == PLATFORM,
                    model.order_ref.in_(part),
                )
                .limit(1)
            )
            if found.first() is not None:
                return True
    return False


async def _rekey_table(
    session: AsyncSession,
    shop_id: uuid.UUID,
    model: Any,
    extra: tuple[str, ...],
    raw_ids: Sequence[str],
    ref_of: RefFn,
) -> TableRekey:
    out = TableRekey()
    extra_cols = [getattr(model, c) for c in extra]
    for part in _chunks(raw_ids):
        rows = (
            await session.execute(
                select(model.id, model.order_ref, *extra_cols).where(
                    model.shop_id == shop_id,
                    model.platform == PLATFORM,
                    model.order_ref.in_(part),
                )
            )
        ).all()
        if not rows:
            continue
        hashed = sorted({ref_of(row[1]) for row in rows})
        twins = {
            tuple(t)
            for t in (
                await session.execute(
                    select(model.order_ref, *extra_cols).where(
                        model.shop_id == shop_id,
                        model.platform == PLATFORM,
                        model.order_ref.in_(hashed),
                    )
                )
            ).all()
        }
        drop = [row[0] for row in rows if (ref_of(row[1]), *row[2:]) in twins]
        if drop:
            await session.execute(
                delete(model).where(model.id.in_(drop)).execution_options(synchronize_session=False)
            )
            out.merged += len(drop)
        dropped = set(drop)
        # GAP-updated-at-not-bumped-by-fills: a re-keyed row changed, so its change time moves
        # (app clock in UTC: an ORM bulk UPDATE by key binds values, not a SQL now())
        moved_at = datetime.now(UTC)
        moves = [
            {"id": row[0], "order_ref": ref_of(row[1]), "updated_at": moved_at}
            for row in rows
            if row[0] not in dropped
        ]
        if moves:
            # ORM bulk UPDATE by primary key: one statement, executemany.
            await session.execute(update(model), moves)
            out.rekeyed += len(moves)
    return out


async def rekey_orders(
    session: AsyncSession,
    shop_id: uuid.UUID,
    raw_ids: Iterable[str],
    ref_of: RefFn,
) -> dict[str, TableRekey]:
    """The writer's guard: re-key the stored raw-keyed rows of these orders (raw TikTok ids)
    before their hashed rows are written. A cheap unlocked probe first (no raw row = nothing to
    do, the common case once the bulk run is done); otherwise the shop lock, then the rewrite.
    Raw rows are never created any more, so the probe cannot miss one the lock would find."""
    ids = sorted({str(i) for i in raw_ids if i})
    if not ids or not await _raw_present(session, shop_id, ids):
        return {}
    await lock_shop(session, shop_id)
    done = {
        _name(model): await _rekey_table(session, shop_id, model, extra, ids, ref_of)
        for model, extra in TABLES
    }
    logger.info(
        "tiktok_order_ref_rekey_guard",
        extra={
            "shop_id": str(shop_id),
            "orders": len(ids),
            **{f"{t}_rekeyed": r.rekeyed for t, r in done.items()},
            **{f"{t}_merged": r.merged for t, r in done.items()},
        },
    )
    return done


# -- the bulk run ----------------------------------------------------------------------------


async def known_raw_ids(session: AsyncSession, shop_id: uuid.UUID) -> set[str]:
    """Every TikTok order id this shop's raw landing holds (silver orders, finance rows, bronze
    payloads): the ids a stored raw ref can be."""
    found: set[str] = set()
    for column, shop_column in (
        (Order.tiktok_order_id, Order.shop_id),
        (OrderFinanceTransaction.tiktok_order_id, OrderFinanceTransaction.shop_id),
        (BronzeOrderRawPayload.tiktok_order_id, BronzeOrderRawPayload.shop_id),
    ):
        rows = await session.execute(
            select(column).where(shop_column == shop_id, column.is_not(None)).distinct()
        )
        found.update(str(v) for v in rows.scalars() if v)
    return found


async def stored_refs(session: AsyncSession, shop_id: uuid.UUID) -> set[str]:
    refs: set[str] = set()
    for model, _ in TABLES:
        rows = await session.execute(
            select(model.order_ref)
            .where(model.shop_id == shop_id, model.platform == PLATFORM)
            .distinct()
        )
        refs.update(str(r) for r in rows.scalars())
    return refs


async def row_counts(session: AsyncSession, shop_id: uuid.UUID) -> dict[str, int]:
    out: dict[str, int] = {}
    for model, _ in TABLES:
        out[_name(model)] = int(
            (
                await session.execute(
                    select(func.count()).where(model.shop_id == shop_id, model.platform == PLATFORM)
                )
            ).scalar_one()
        )
    return out


async def duplicate_orders(session: AsyncSession, shop_id: uuid.UUID, ref_of: RefFn) -> int:
    """Orders stored under BOTH their raw id and their hash (must be 0 after a run)."""
    raw = await known_raw_ids(session, shop_id)
    stored = await stored_refs(session, shop_id)
    return sum(1 for r in raw & stored if ref_of(r) in stored)


@dataclass
class Plan:
    """A shop's stored refs, classified by recomputation (see the module docstring)."""

    raw: list[str] = field(default_factory=list)
    hashed: int = 0
    orphans: int = 0


def classify(stored: set[str], raw_ids: set[str], ref_of: RefFn | None) -> Plan:
    """``ref_of=None`` (a dry run without the key): nothing counts as hashed, which is exact
    before the first deploy of the hashing writer (no hashed row exists yet)."""
    hashes = {ref_of(r) for r in raw_ids} if ref_of is not None else set()
    hashed = stored & hashes
    raw = (stored & raw_ids) - hashed
    return Plan(raw=sorted(raw), hashed=len(hashed), orphans=len(stored - hashed - raw))


async def plan_shop(session: AsyncSession, shop_id: uuid.UUID, ref_of: RefFn | None = None) -> Plan:
    """Read-only: what :func:`rekey_shop` would re-key (the dry-run read path)."""
    return classify(
        await stored_refs(session, shop_id), await known_raw_ids(session, shop_id), ref_of
    )


@dataclass
class RekeyResult:
    shop_id: uuid.UUID
    before: dict[str, int] = field(default_factory=dict)
    after: dict[str, int] = field(default_factory=dict)
    tables: dict[str, TableRekey] = field(default_factory=dict)
    orphans: int = 0
    hashed: int = 0

    @property
    def balanced(self) -> bool:
        """``after == before - merged`` on every table."""
        return all(
            self.after.get(t, 0) == n - (self.tables[t].merged if t in self.tables else 0)
            for t, n in self.before.items()
        )

    def as_log(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "shop_id": str(self.shop_id),
            "orphans": self.orphans,
            "already_keyed": self.hashed,
            "balanced": self.balanced,
        }
        for t, n in self.before.items():
            out[f"{t}_before"] = n
            out[f"{t}_after"] = self.after.get(t)
            if t in self.tables:
                out[f"{t}_rekeyed"] = self.tables[t].rekeyed
                out[f"{t}_merged"] = self.tables[t].merged
        return out


async def rekey_shop(
    session: AsyncSession, shop_id: uuid.UUID, *, ref_of: RefFn | None = None
) -> RekeyResult:
    """Re-key every raw-keyed TikTok canonical row of one shop (the caller scopes the shop and
    commits). Raises ``OrderRefKeyUnavailable`` without a master key (nothing written)."""
    ref = ref_of or tiktok_ref_fn(shop_id)
    await lock_shop(session, shop_id)
    result = RekeyResult(shop_id=shop_id, before=await row_counts(session, shop_id))
    plan = await plan_shop(session, shop_id, ref)
    result.orphans, result.hashed = plan.orphans, plan.hashed
    if plan.raw:
        for model, extra in TABLES:
            result.tables[_name(model)] = await _rekey_table(
                session, shop_id, model, extra, plan.raw, ref
            )
    result.after = await row_counts(session, shop_id)
    logger.info("tiktok_order_ref_rekey", extra=result.as_log())
    return result


SessionFactory = Callable[[], Any]


@dataclass(frozen=True)
class RekeyShop:
    shop_id: uuid.UUID


async def enumerate_rekey_shops(session: AsyncSession) -> list[Any]:
    """Every active TikTok shop, pollable or not (b6-gap-rekey-unpollable): an expired or
    disconnected shop keeps raw-keyed rows too. Postgres reads ids through the SECURITY DEFINER
    ``enumerate_tiktok_shop_ids()`` (migration 148); SQLite (unit tests) has no RLS. The pollable
    set is added, so the sandbox shop (a ``sandbox_write`` credential) stays covered."""
    from juli_backend.database import Shop
    from juli_backend.workers.services.polling.ingestion import enumerate_pollable_shops

    if session.get_bind().dialect.name == "postgresql":
        rows = await session.execute(
            text("SELECT out_shop_id FROM public.enumerate_tiktok_shop_ids()")
        )
        ids = {row[0] for row in rows.all()}
    else:
        listed = await session.execute(
            select(Shop.id).where(Shop.platform == PLATFORM, Shop.is_active.is_not(False))
        )
        ids = {row[0] for row in listed.all()}
    ids |= {shop.shop_id for shop in await enumerate_pollable_shops(session)}
    return [RekeyShop(shop_id) for shop_id in sorted(ids, key=str)]


async def run_rekey_fanout(
    session_factory: SessionFactory,
    *,
    enumerate_fn: Callable[[AsyncSession], Awaitable[list[Any]]] | None = None,
    rekey_fn: Callable[..., Awaitable[RekeyResult]] | None = None,
) -> int:
    """Every active TikTok shop (pollable or not), each in its own session and sticky scope; a
    failing shop is logged and the walk goes on. Returns the number of shops done. Without a
    master key the run stops before reading anything (logged once)."""
    from juli_backend.database.tenant_context import with_sticky_shop_scope

    try:
        tiktok_ref_fn(uuid.UUID(int=0))
    except OrderRefKeyUnavailable:
        logger.error("tiktok_order_ref_rekey_skipped", extra={"reason": "key_unavailable"})
        return 0
    enumerate_shops = enumerate_fn or enumerate_rekey_shops
    rekey = rekey_fn or rekey_shop
    async with session_factory() as session:
        shops = await enumerate_shops(session)
    done = 0
    for shop in shops:
        async with session_factory() as session:
            try:
                async with with_sticky_shop_scope(session, shop.shop_id):
                    await rekey(session, shop.shop_id)
                    await session.commit()
                done += 1
            except Exception as exc:
                await session.rollback()
                logger.error(
                    "tiktok_order_ref_rekey_failed",
                    extra={"shop_id": str(shop.shop_id), "error_type": type(exc).__name__},
                    exc_info=True,
                )
    logger.info("tiktok_order_ref_rekey_fanout", extra={"shops": len(shops), "done": done})
    return done


__all__ = [
    "RekeyShop",
    "enumerate_rekey_shops",
    "LOCK_PREFIX",
    "TABLES",
    "Plan",
    "RekeyResult",
    "TableRekey",
    "classify",
    "duplicate_orders",
    "known_raw_ids",
    "lock_shop",
    "plan_shop",
    "rekey_orders",
    "rekey_shop",
    "row_counts",
    "run_rekey_fanout",
    "stored_refs",
]
