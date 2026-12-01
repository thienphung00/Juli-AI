"""C5e (batch-1123-a): one computer per hole day.

``GET /v1/connector/shopee/read-days`` hands every computer of a shop the same holes, so two
Connectors running at the same time both read them. Each (shop, dataset, day) handed out is now
claimed for the asking token in Redis (``SET NX EX``) for ``READ_DAY_LEASE``; a day another token
holds is left out of the answer. A day the holder does not read becomes free when the lease ends,
and a day that was read is no longer a hole at all.

The hole list is fetched once at the start of a daily run and read during that run, one page at
a time; the lease covers that run (up to about two hours with waits) plus an hour of margin.

Never blocks reading: without Redis (``REDIS_URL`` unset) or on a Redis error the answer is
returned unfiltered, as before, and the miss is logged (``read_day_claims_unavailable``).

batch-1201-c R14: a computer that cannot read must not sit on days a healthy one could read.

- A lease ends early once its holder has sent a run report after claiming it (any report: the run
  it was claimed for is over, so what it did not read is free again). The lease value is
  ``<token>|<claim time, epoch seconds>``; the holder's last report time is the token's
  ``reader_blocks_at`` (written by every run report, ``connector_state.record_reader_blocks``).
- A computer whose last run report today (VN) ended ``budget_spent`` gets no hole day at all, and
  one whose report blocked some pages gets none of those pages' datasets; neither is leased.
- The ``unsettled_orders`` refs are leased per order day (key dataset ``order_income_unsettled``)
  whether or not the day list itself is in the answer (Connector < 0.3.38 gets refs only).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.ops import OpsAuditLog
from juli_backend.models.shopee_connector import ShopeeConnectorTokenState

logger = logging.getLogger(__name__)

READ_DAY_LEASE = timedelta(hours=3)
_KEY_PREFIX = "juli:ingest:readday:"
#: The key dataset of the ``unsettled_orders`` refs (one lease per order day).
UNSETTLED = "order_income_unsettled"
#: The run result of a Connector that stopped because its day's request budget was spent.
BUDGET_SPENT = "budget_spent"
#: The tick audit action (``connector_state.ACTION_CONNECTOR_TICK``; not imported: that module
#: imports the ingest package).
_TICK_ACTION = "system_connector_tick"
_VN = timedelta(hours=7)


def _value(holder: str, now: float) -> str:
    return f"{holder}|{now:.3f}"


def _parse(value: Any) -> tuple[str, float]:
    """``<holder>|<claimed at>``; a value written before batch-1201-c has no time (0)."""
    holder, _, at = str(value).partition("|")
    try:
        return holder, float(at)
    except ValueError:
        return holder, 0.0


def _free(value: Any, holder: str, released: Mapping[str, float]) -> bool:
    """A key held by another token is free when that token reported a run after claiming it."""
    owner, claimed_at = _parse(value)
    return owner != holder and released.get(owner, float("-inf")) > claimed_at


class ReadDayClaimStore(Protocol):
    async def claim(
        self,
        keys: list[str],
        holder: str,
        ttl_seconds: int,
        *,
        now: float,
        released: Mapping[str, float],
    ) -> set[str] | None:
        """The keys ``holder`` now holds (newly claimed, already its own, or taken over from a
        holder that has reported since: ``released`` = token -> its last report, epoch seconds);
        ``None`` when the store cannot answer."""


class InMemoryReadDayClaims:
    """For tests and single-process runs: no expiry clock beyond what the test sets."""

    def __init__(self) -> None:
        self.held: dict[str, str] = {}

    async def claim(
        self,
        keys: list[str],
        holder: str,
        ttl_seconds: int,
        *,
        now: float = 0.0,
        released: Mapping[str, float] | None = None,
    ) -> set[str] | None:
        mine: set[str] = set()
        for key in keys:
            current = self.held.get(key)
            if current is None or _free(current, holder, released or {}):
                self.held[key] = _value(holder, now)
                mine.add(key)
            elif _parse(current)[0] == holder:
                mine.add(key)
        return mine


class RedisReadDayClaims:
    def __init__(self, redis_client: Any) -> None:
        self._redis = redis_client

    async def claim(
        self,
        keys: list[str],
        holder: str,
        ttl_seconds: int,
        *,
        now: float = 0.0,
        released: Mapping[str, float] | None = None,
    ) -> set[str] | None:
        from redis.exceptions import RedisError

        if not keys:
            return set()
        gone = released or {}
        value = _value(holder, now)
        try:
            pipe = self._redis.pipeline(transaction=False)
            for key in keys:
                pipe.set(key, value, nx=True, ex=ttl_seconds)
            taken = await pipe.execute()
            rest = [k for k, ok in zip(keys, taken, strict=True) if not ok]
            owners: list[Any] = []
            if rest:
                pipe = self._redis.pipeline(transaction=False)
                for key in rest:
                    pipe.get(key)
                owners = await pipe.execute()
            # R14: a lease whose holder has reported a run since claiming it is taken over
            freed = [k for k, o in zip(rest, owners, strict=True) if _free(o, holder, gone)]
            if freed:
                pipe = self._redis.pipeline(transaction=False)
                for key in freed:
                    pipe.set(key, value, ex=ttl_seconds)
                await pipe.execute()
        except (RedisError, OSError) as exc:
            logger.warning("read_day_claims_unavailable", extra={"error_type": type(exc).__name__})
            return None
        mine = {k for k, ok in zip(keys, taken, strict=True) if ok}
        mine.update(k for k, owner in zip(rest, owners, strict=True) if _parse(owner)[0] == holder)
        mine.update(freed)
        return mine


class _DefaultStore:
    """Redis through the shared client (bound to the running loop, so fetched per call)."""

    async def claim(
        self,
        keys: list[str],
        holder: str,
        ttl_seconds: int,
        *,
        now: float = 0.0,
        released: Mapping[str, float] | None = None,
    ) -> set[str] | None:
        from juli_backend.services.kpi_cache.redis_client import get_shared_redis_client

        client = get_shared_redis_client()
        if client is None:
            logger.info("read_day_claims_unavailable", extra={"error_type": "no_redis_url"})
            return None
        return await RedisReadDayClaims(client).claim(
            keys, holder, ttl_seconds, now=now, released=released
        )


_store: ReadDayClaimStore | None = None


def set_read_day_claim_store(store: ReadDayClaimStore | None) -> None:
    global _store
    _store = store


def get_read_day_claim_store() -> ReadDayClaimStore:
    global _store
    if _store is None:
        _store = _DefaultStore()
    return _store


def _key(shop_id: uuid.UUID, dataset: str, day: str) -> str:
    return f"{_KEY_PREFIX}{shop_id}:{dataset}:{day}"


#: ``unavailable`` value: the computer can read nothing now (its run spent the day's budget).
EVERYTHING: frozenset[str] = frozenset({"*"})


@dataclass(frozen=True)
class Computers:
    """R14: what the shop's computers (ingest tokens) last reported, for the lease decision."""

    #: token -> its last run report (epoch seconds, UTC)
    released: dict[str, float] = field(default_factory=dict)
    #: token -> the datasets it cannot read now (``EVERYTHING`` when out of budget)
    unavailable: dict[str, frozenset[str]] = field(default_factory=dict)


def _vn_day(moment: datetime) -> date:
    return (moment + _VN).date()


async def computers(
    session: AsyncSession, shop_id: uuid.UUID, *, now: datetime | None = None
) -> Computers:
    """The shop's per-computer rows (``shopee_connector_token_state``) and, for a computer whose
    last run report came today (VN), whether that run spent the budget (its tick audit row, the
    one written at the same moment as ``reader_blocks_at``) or blocked pages."""
    from juli_backend.services.ingest.read_days import blocked_by_dataset
    from juli_backend.services.ops.access import ops_role
    from juli_backend.services.shopee_recommendations.connector_state import READER_DATASETS

    moment = (now or datetime.now(UTC)).astimezone(UTC).replace(tzinfo=None)
    today = _vn_day(moment)
    rows = (
        await session.execute(
            select(
                ShopeeConnectorTokenState.token_id,
                ShopeeConnectorTokenState.reader_blocks,
                ShopeeConnectorTokenState.reader_blocks_at,
            ).where(ShopeeConnectorTokenState.shop_id == shop_id)
        )
    ).all()
    released: dict[str, float] = {}
    unavailable: dict[str, frozenset[str]] = {}
    reported_today: dict[datetime, str] = {}
    for token_id, blocks, at in rows:
        if at is None:
            continue
        released[str(token_id)] = at.replace(tzinfo=UTC).timestamp()
        if _vn_day(at) != today:
            continue
        reported_today[at] = str(token_id)
        blocked = set(blocked_by_dataset(blocks, READER_DATASETS))
        if "order_income" in blocked:
            blocked.add(UNSETTLED)
        if blocked:
            unavailable[str(token_id)] = frozenset(blocked)
    if reported_today:
        async with ops_role(session):
            ticks = (
                await session.execute(
                    select(OpsAuditLog.at, OpsAuditLog.after).where(
                        OpsAuditLog.shop_id == shop_id,
                        OpsAuditLog.action == _TICK_ACTION,
                        OpsAuditLog.at.in_(list(reported_today)),
                    )
                )
            ).all()
        for at, after in ticks:
            token = reported_today.get(at)
            if token and isinstance(after, dict) and after.get("result") == BUDGET_SPENT:
                unavailable[token] = EVERYTHING
    return Computers(released=released, unavailable=unavailable)


async def claim_holes(
    answer: dict[str, Any],
    *,
    shop_id: uuid.UUID,
    token_id: uuid.UUID,
    now: datetime | None = None,
    released: Mapping[str, float] | None = None,
    unavailable: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """``answer`` (``read_days.read_days``) with only the hole days this token holds, the
    ``unsettled_orders`` refs of the order days it holds, and nothing of ``unavailable`` (the
    datasets this computer cannot read now; never leased). Unfiltered by leases when the claim
    store cannot answer."""
    datasets: dict[str, dict[str, list[str]]] = answer.get("datasets") or {}
    refs = answer.get("unsettled_orders")
    spent = unavailable == EVERYTHING

    def readable(dataset: str) -> bool:
        return not spent and dataset not in unavailable

    wanted = {ds: entry["missing"] for ds, entry in datasets.items() if readable(ds)}
    ref_days = sorted(refs) if isinstance(refs, dict) and readable(UNSETTLED) else []
    keys = [_key(shop_id, ds, day) for ds, days in wanted.items() for day in days]
    keys += [
        _key(shop_id, UNSETTLED, day) for day in ref_days if day not in wanted.get(UNSETTLED, [])
    ]
    moment = (now or datetime.now(UTC)).timestamp()
    mine = await get_read_day_claim_store().claim(
        keys,
        str(token_id),
        int(READ_DAY_LEASE.total_seconds()),
        now=moment,
        released=released or {},
    )
    if mine is None:
        mine = set(keys)  # no store: every readable day, as before
    kept: dict[str, dict[str, list[str]]] = {}
    for ds, days in wanted.items():
        held = [d for d in days if _key(shop_id, ds, d) in mine]
        if held:
            kept[ds] = {"missing": held}
    out = {**answer, "datasets": kept}
    out.pop("unsettled_orders", None)
    if isinstance(refs, dict):
        # 7b: the refs of the order days this token did not claim stay with the one that did
        held_refs = {
            d: r for d, r in refs.items() if d in ref_days and _key(shop_id, UNSETTLED, d) in mine
        }
        if held_refs:
            out["unsettled_orders"] = held_refs
    return out
