"""C5e (batch-1123-a): one computer per hole day.

``GET /v1/connector/shopee/read-days`` hands every computer of a shop the same holes, so two
Connectors running at the same time both read them. Each (shop, dataset, day) handed out is now
claimed for the asking token in Redis (``SET NX EX``) for ``READ_DAY_LEASE``; a day another token
holds is left out of the answer. A day the holder does not read becomes free when the lease ends,
and a day that was read is no longer a hole at all.

The hole list is fetched once at the start of a daily run and read during that run, one page at
a time. batch-1202-a1 R14: the lease is about one hour (it was 3 hours): a run report frees it
earlier, and a computer that went quiet after claiming holds nothing past the hour. A day still
being read by a long run may then be handed to a second computer once (cost: one repeat read).

Never blocks reading: without Redis (``REDIS_URL`` unset) or on a Redis error the answer is
returned unfiltered, as before, and the miss is logged (``read_day_claims_unavailable``).

batch-1201-c R14: a computer that cannot read must not sit on days a healthy one could read.

- A lease ends early once its holder has sent a run report after claiming it (any report: the run
  it was claimed for is over, so what it did not read is free again). The lease value is
  ``<token>|<claim time, epoch seconds>``; the holder's last report time is the token's
  ``reader_blocks_at`` (written by every run report, ``connector_state.record_reader_blocks``).
- A computer with a run report ``budget_spent`` for today's run gets no hole day at all. fix1
  (F3): "today's run" is the report's own ``day`` (a run of yesterday that crossed midnight spent
  yesterday's budget, not today's), and every run report of the computer since the start of the
  VN day counts, not only its last one (a later stock report does not clear a spent budget).
- A computer whose report today blocked some pages still gets those pages' holes (its re-read
  after the block cleared needs them), but never leases them and is not handed a day another
  computer holds; so it holds nothing a healthy one could read (fix1 F3).
- The ``unsettled_orders`` refs are leased per order day (key dataset ``order_income_unsettled``)
  whether or not the day list itself is in the answer (Connector < 0.3.38 gets refs only).

A run report (tick audit row) names no computer. A report is that computer's when its time is the
computer's last report time (``reader_blocks_at``), or when it is the only computer whose last
report is that late (a computer can have reported at ``t`` only if its last report is at or after
``t``); a report that fits several computers is left out (it never starts a pause or a spent day).

fix1 (F9): a freed lease is taken over with a compare-and-set (a Lua script): a key another
computer claimed between the read and the takeover stays that computer's.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.ops import OpsAuditLog
from juli_backend.models.shopee_connector import ShopeeConnectorTokenState

logger = logging.getLogger(__name__)

READ_DAY_LEASE = timedelta(hours=1)
_KEY_PREFIX = "juli:ingest:readday:"
#: The key dataset of the ``unsettled_orders`` refs (one lease per order day).
UNSETTLED = "order_income_unsettled"
#: The run result of a Connector that stopped because its day's request budget was spent.
BUDGET_SPENT = "budget_spent"
#: Connector 0.3.55: run results that say the computer cannot read the shop's pages for the rest
#: of the day, like a spent budget: its stock lane's cap was hit (``lane_cap``) or a session that
#: answers nothing stopped it (``session_dead``). The standby takes the day over.
SESSION_DEAD = "session_dead"
LANE_CAP = "lane_cap"
CANNOT_READ = frozenset({BUDGET_SPENT, SESSION_DEAD, LANE_CAP})
#: The tick audit action (``connector_state.ACTION_CONNECTOR_TICK``; not imported: that module
#: imports the ingest package).
_TICK_ACTION = "system_connector_tick"
_VN = timedelta(hours=7)
#: Run reports older than this are not read (an unpaid-order offer lives at most this long).
REPORTS_KEPT = timedelta(days=3)
#: Compare-and-set of one lease: replace KEYS[1] by ARGV[2] (TTL ARGV[3] s) only while it still
#: holds ARGV[1], the freed value that was read.
_TAKEOVER = (
    "if redis.call('GET', KEYS[1]) == ARGV[1] then "
    "redis.call('SET', KEYS[1], ARGV[2], 'EX', tonumber(ARGV[3])) return 1 "
    "else return 0 end"
)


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

    async def holders(self, keys: list[str]) -> dict[str, str] | None:
        """key -> its lease value for the keys held; nothing is claimed. ``None`` when the store
        cannot answer."""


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

    async def holders(self, keys: list[str]) -> dict[str, str] | None:
        return {k: self.held[k] for k in keys if k in self.held}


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
            # R14: a lease whose holder has reported a run since claiming it is taken over, only
            # while it still holds the value read (F9: another computer may have taken it since)
            freed = [(k, o) for k, o in zip(rest, owners, strict=True) if _free(o, holder, gone)]
            won: list[Any] = []
            if freed:
                pipe = self._redis.pipeline(transaction=False)
                for key, old in freed:
                    pipe.eval(_TAKEOVER, 1, key, old, value, ttl_seconds)
                won = await pipe.execute()
        except (RedisError, OSError) as exc:
            logger.warning("read_day_claims_unavailable", extra={"error_type": type(exc).__name__})
            return None
        mine = {k for k, ok in zip(keys, taken, strict=True) if ok}
        mine.update(k for k, owner in zip(rest, owners, strict=True) if _parse(owner)[0] == holder)
        mine.update(k for (k, _old), ok in zip(freed, won, strict=True) if ok)
        return mine

    async def holders(self, keys: list[str]) -> dict[str, str] | None:
        from redis.exceptions import RedisError

        if not keys:
            return {}
        try:
            pipe = self._redis.pipeline(transaction=False)
            for key in keys:
                pipe.get(key)
            got = await pipe.execute()
        except (RedisError, OSError) as exc:
            logger.warning("read_day_claims_unavailable", extra={"error_type": type(exc).__name__})
            return None
        return {k: v for k, v in zip(keys, got, strict=True) if v is not None}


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

    async def holders(self, keys: list[str]) -> dict[str, str] | None:
        from juli_backend.services.kpi_cache.redis_client import get_shared_redis_client

        client = get_shared_redis_client()
        if client is None:
            return None
        return await RedisReadDayClaims(client).holders(keys)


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
    #: token -> its run reports of the last :data:`REPORTS_KEPT` (naive UTC time, tick body),
    #: oldest first (F1: the evidence of an unpaid order's try)
    reports: dict[str, list[tuple[datetime, dict[str, Any]]]] = field(default_factory=dict)


def _vn_day(moment: datetime) -> date:
    return (moment + _VN).date()


def _owner(at: datetime, after: dict[str, Any], last: dict[str, datetime]) -> str | None:
    """The computer that sent the run report at ``at`` (see the module doc), or ``None``."""
    named = after.get("token_id")
    if isinstance(named, str) and named in last:
        return named
    exact = [t for t, when in last.items() if when == at]
    if len(exact) == 1:
        return exact[0]
    later = [t for t, when in last.items() if when >= at]
    return later[0] if len(later) == 1 else None


async def computers(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    now: datetime | None = None,
    today: date | None = None,
) -> Computers:
    """The shop's per-computer rows (``shopee_connector_token_state``), each computer's run reports
    (tick audit rows) of the last :data:`REPORTS_KEPT`, and from them which computer spent the
    budget of today's run (``today``: VN, the run day the Connector names) or has pages blocked by
    a report of today."""
    from juli_backend.services.ingest.connector_readers import READER_DATASETS
    from juli_backend.services.ingest.read_days import blocked_by_dataset
    from juli_backend.services.ops.access import ops_role

    moment = (now or datetime.now(UTC)).astimezone(UTC).replace(tzinfo=None)
    run_day = (today or _vn_day(moment)).isoformat()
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
    last: dict[str, datetime] = {}
    for token_id, blocks, at in rows:
        if at is None:
            continue
        token = str(token_id)
        released[token] = at.replace(tzinfo=UTC).timestamp()
        last[token] = at
        if _vn_day(at) != _vn_day(moment):
            continue
        blocked = set(blocked_by_dataset(blocks, READER_DATASETS))
        if "order_income" in blocked:
            blocked.add(UNSETTLED)
        if blocked:
            unavailable[token] = frozenset(blocked)
    reports: dict[str, list[tuple[datetime, dict[str, Any]]]] = {}
    if last:
        async with ops_role(session):
            ticks = (
                await session.execute(
                    select(OpsAuditLog.at, OpsAuditLog.after)
                    .where(
                        OpsAuditLog.shop_id == shop_id,
                        OpsAuditLog.action == _TICK_ACTION,
                        OpsAuditLog.at >= moment - REPORTS_KEPT,
                    )
                    .order_by(OpsAuditLog.at)
                )
            ).all()
        for at, after in ticks:
            if not isinstance(after, dict) or after.get("kind") != "run":
                continue
            owner = _owner(at, after, last)
            if owner is None:
                continue
            reports.setdefault(owner, []).append((at, after))
            if after.get("result") in CANNOT_READ and after.get("day") == run_day:
                unavailable[owner] = EVERYTHING
    return Computers(released=released, unavailable=unavailable, reports=reports)


async def claim_holes(
    answer: dict[str, Any],
    *,
    shop_id: uuid.UUID,
    token_id: uuid.UUID,
    now: datetime | None = None,
    released: Mapping[str, float] | None = None,
    unavailable: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """``answer`` (``read_days.read_days``) with only the hole days this token holds and the
    ``unsettled_orders`` refs of the order days it holds. ``unavailable``: the datasets whose pages
    this computer had blocked today (``EVERYTHING``: its budget is spent, nothing at all); their
    days are handed out unleased, minus the days another computer holds. Unfiltered by leases
    when the claim store cannot answer."""
    datasets: dict[str, dict[str, list[str]]] = answer.get("datasets") or {}
    refs = answer.get("unsettled_orders")
    if unavailable == EVERYTHING:
        out = {**answer, "datasets": {}}
        out.pop("unsettled_orders", None)
        return out
    holder = str(token_id)
    gone = released or {}
    wanted = {ds: entry["missing"] for ds, entry in datasets.items()}
    ref_days = sorted(refs) if isinstance(refs, dict) else []
    keys = [_key(shop_id, ds, day) for ds, days in wanted.items() for day in days]
    keys += [
        _key(shop_id, UNSETTLED, day) for day in ref_days if day not in wanted.get(UNSETTLED, [])
    ]
    blocked = {
        _key(shop_id, ds, day) for ds, days in wanted.items() if ds in unavailable for day in days
    }
    if UNSETTLED in unavailable:
        blocked |= {_key(shop_id, UNSETTLED, day) for day in ref_days}
    store = get_read_day_claim_store()
    moment = (now or datetime.now(UTC)).timestamp()
    mine = await store.claim(
        [k for k in keys if k not in blocked],
        holder,
        int(READ_DAY_LEASE.total_seconds()),
        now=moment,
        released=gone,
    )
    if mine is None:
        mine = set(keys)  # no store: every day, as before
    elif blocked:
        held = await store.holders(sorted(blocked))
        if held is None:
            mine |= blocked
        else:
            mine |= {
                k
                for k in blocked
                if k not in held or _parse(held[k])[0] == holder or _free(held[k], holder, gone)
            }
    kept: dict[str, dict[str, list[str]]] = {}
    for ds, days in wanted.items():
        mine_days = [d for d in days if _key(shop_id, ds, d) in mine]
        if mine_days:
            kept[ds] = {"missing": mine_days}
    out = {**answer, "datasets": kept}
    out.pop("unsettled_orders", None)
    if isinstance(refs, dict):
        # 7b: the refs of the order days this token did not claim stay with the one that did
        held_refs = {d: r for d, r in refs.items() if _key(shop_id, UNSETTLED, d) in mine}
        if held_refs:
            out["unsettled_orders"] = held_refs
    return out


# -- primary and standby (batch-1203 K3, K0 contract 2.4, decision D5) ----------------------
#
# One computer of the shop is its *primary* (Redis ``juli:ingest:primary:<shop>`` =
# ``<token>|<since epoch>``, TTL 7 days). Only tokens at Connector >= 0.3.38 take part; an older
# one reads as before. Every other computer is a *standby* until the daily takeover time (09:30
# VN), then an *acting primary* only when the primary has not reported today's main run, or
# reported it ``budget_spent`` / blocked. Without Redis every caller is primary.
#
# Hand-over (contract 2.4 as amended by D401 / Q110): a primary silent for 3 h
# (:data:`PRIMARY_HANDOFF`) hands the day to a caller with Seller Centre open and a fresher
# heartbeat; 48 h of silence (:data:`PRIMARY_SILENT`) stays the unconditional fallback. The day's
# read lease (D417, ``read_lease.READ_LEASE_SILENT``) moves after the same 3 h.

TAKEOVER_TIME = time(9, 30)  # VN, a daily rule
PRIMARY_TTL = timedelta(days=7)
PRIMARY_SILENT = timedelta(hours=48)
#: batch 8 (A5): a primary whose heartbeat is older than this hands off to a caller that has Seller
#: Centre open and beat more recently. The Connector beats every ~3 min while its browser runs, so
#: 3 h of silence means the computer sleeps or the browser is closed; a primary that went to sleep
#: in the evening (last beat ~01:00 VN) is ~5 h silent at the 06:35 VN main pass, so 3 h hands the
#: day to the live computer before the main pass instead of after 09:30 VN (owner decision D401,
#: amends contract K0 2.4). PRIMARY_SILENT stays the unconditional fallback.
PRIMARY_HANDOFF = timedelta(hours=3)
ROLE_PRIMARY = "primary"
ROLE_STANDBY = "standby"
ROLE_ACTING = "acting_primary"
_PRIMARY_PREFIX = "juli:ingest:primary:"
_DAILY = "daily"


@dataclass(frozen=True)
class RoleDecision:
    role: str
    takeover_at: datetime | None = None  # aware UTC
    #: ``acting_primary`` only for these datasets (the primary's blocked pages); ``None`` = all
    only_datasets: frozenset[str] | None = None
    #: this caller must be written as the primary
    set_primary: bool = False
    #: D379 (Connector >= 0.3.39): the readers the primary already read today; this caller skips
    #: them (``skip_readers``), so a page is read by one computer per day. ``None``: no list.
    skip_readers: frozenset[str] | None = None


class PrimaryStore(Protocol):
    async def get(self, key: str) -> tuple[bool, str | None]:
        """``(available, value)``; ``available`` is False when the store cannot answer."""

    async def set(self, key: str, value: str, ttl_seconds: int, *, only_if_absent: bool) -> bool:
        """Write the value; ``only_if_absent`` makes it a SET NX. True when written."""


class InMemoryPrimaryStore:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get(self, key: str) -> tuple[bool, str | None]:
        return True, self.values.get(key)

    async def set(self, key: str, value: str, ttl_seconds: int, *, only_if_absent: bool) -> bool:
        if only_if_absent and key in self.values:
            return False
        self.values[key] = value
        return True


class _DefaultPrimaryStore:
    async def get(self, key: str) -> tuple[bool, str | None]:
        from redis.exceptions import RedisError

        from juli_backend.services.kpi_cache.redis_client import get_shared_redis_client

        client = get_shared_redis_client()
        if client is None:
            return False, None
        try:
            value = await client.get(key)
        except (RedisError, OSError) as exc:
            logger.warning("primary_role_unavailable", extra={"error_type": type(exc).__name__})
            return False, None
        return True, None if value is None else str(value)

    async def set(self, key: str, value: str, ttl_seconds: int, *, only_if_absent: bool) -> bool:
        from redis.exceptions import RedisError

        from juli_backend.services.kpi_cache.redis_client import get_shared_redis_client

        client = get_shared_redis_client()
        if client is None:
            return False
        try:
            return bool(await client.set(key, value, nx=only_if_absent, ex=ttl_seconds))
        except (RedisError, OSError) as exc:
            logger.warning("primary_role_unavailable", extra={"error_type": type(exc).__name__})
            return False


_primary_store: PrimaryStore | None = None


def set_primary_store(store: PrimaryStore | None) -> None:
    global _primary_store
    _primary_store = store


def get_primary_store() -> PrimaryStore:
    global _primary_store
    if _primary_store is None:
        _primary_store = _DefaultPrimaryStore()
    return _primary_store


def _takeover(day: date) -> datetime:
    """09:30 VN of ``day`` as an aware UTC moment."""
    return (datetime.combine(day, TAKEOVER_TIME) - _VN).replace(tzinfo=UTC)


def decide_role(
    *,
    caller: str,
    primary: str | None,
    primary_heartbeat: datetime | None,
    primary_version: str | None,
    primary_reports: list[tuple[datetime, dict[str, Any]]],
    primary_blocked: frozenset[str],
    now: datetime,
    caller_heartbeat: datetime | None = None,
    caller_seller_centre_open: bool | None = None,
) -> RoleDecision:
    """The role of ``caller`` (a token at >= 0.3.38) by the contract's 2.4 table. ``now`` is aware
    UTC; ``primary_heartbeat`` / ``caller_heartbeat`` naive UTC; ``primary_blocked`` the datasets
    the primary's pages are blocked for today (``EVERYTHING`` when its budget is spent). Batch 8:
    a caller with Seller Centre open and a fresher heartbeat takes over a primary silent for
    :data:`PRIMARY_HANDOFF`."""
    from juli_backend.services.ingest import min_version

    naive = now.astimezone(UTC).replace(tzinfo=None)
    today = _vn_day(naive)
    gone = (
        primary is None
        or not min_version.at_least(primary_version, min_version.VERSION_0_3_38)
        or primary_heartbeat is None
        or naive - primary_heartbeat > PRIMARY_SILENT
    )
    if gone:
        return RoleDecision(ROLE_PRIMARY, set_primary=True)
    handoff = (
        primary != caller
        and caller_seller_centre_open is True
        and caller_heartbeat is not None
        and primary_heartbeat is not None
        and naive - primary_heartbeat > PRIMARY_HANDOFF
        and caller_heartbeat > primary_heartbeat
    )
    if handoff:
        return RoleDecision(ROLE_PRIMARY, set_primary=True)
    if primary == caller:
        return RoleDecision(ROLE_PRIMARY)
    if now < _takeover(today):
        return RoleDecision(ROLE_STANDBY, takeover_at=_takeover(today))
    run_day = today.isoformat()
    today_runs = [
        after
        for _at, after in primary_reports
        if after.get("kind") == "run"
        and after.get("trigger") == _DAILY
        and after.get("day") == run_day
    ]
    if not today_runs:
        return RoleDecision(ROLE_ACTING)
    result = str(today_runs[-1].get("result") or "")
    if result in CANNOT_READ or result.startswith("blocked:") or primary_blocked == EVERYTHING:
        return RoleDecision(ROLE_ACTING)
    tomorrow = _takeover(today + timedelta(days=1))
    if primary_blocked:
        return RoleDecision(ROLE_ACTING, takeover_at=tomorrow, only_datasets=primary_blocked)
    return RoleDecision(ROLE_STANDBY, takeover_at=tomorrow)


#: Outcomes that end a reader for the day (the Connector's ``finalOutcome``): it read its page, or
#: the page had nothing to read, or this account may not open it.
_READ_HEADS = ("done",)
_READ_FINAL = frozenset(
    {
        "no_orders",
        "no_new_orders",
        "no_items",
        "no_campaigns",
        "no_group_campaigns",
        "blocked:no_permission",
    }
)


def read_readers(reports: list[tuple[datetime, dict[str, Any]]], day: str) -> frozenset[str]:
    """D379: the readers whose NEWEST outcome in ``reports`` (one computer's, oldest first) of the
    run day ``day`` (VN) says the page was read. A reader that failed, waited for budget or data,
    was blocked or never ran is not in it."""
    newest: dict[str, str] = {}
    for _at, after in reports:
        if after.get("day") != day or not isinstance(after.get("outcomes"), dict):
            continue
        for reader, outcome in after["outcomes"].items():
            newest[str(reader)] = str(outcome)
    return frozenset(
        r for r, o in newest.items() if o.startswith(_READ_HEADS) or o.split("|")[0] in _READ_FINAL
    )


def _assigned_readers(
    decision: RoleDecision,
    *,
    caller: str,
    primary: str | None,
    reports: dict[str, list[tuple[datetime, dict[str, Any]]]],
    now: datetime,
    connector_version: str | None,
) -> RoleDecision:
    """D379 (owner 2026-12-08): one computer per page and day, for a caller at Connector >= 0.3.39
    (older ones keep the 0.3.38 rule).

    - The primary skips the readers ANOTHER computer read today (a standby that acted for it).
    - A computer that is not the primary skips the readers the primary read today. After the
      takeover time it also acts for the primary's FAILED readers (named in the primary's run
      reports of today, not read: did not open, error, waiting for budget or data, blocked), even
      when the primary's run finished: for those readers' hole days only."""
    from juli_backend.services.ingest import min_version
    from juli_backend.services.ingest.connector_readers import READER_DATASETS

    if not min_version.at_least(connector_version, min_version.VERSION_0_3_39):
        return decision
    naive = now.astimezone(UTC).replace(tzinfo=None)
    day = _vn_day(naive).isoformat()
    if decision.role == ROLE_PRIMARY:
        others = frozenset().union(
            *(read_readers(r, day) for token, r in reports.items() if token != caller)
        )
        return replace(decision, skip_readers=others)
    primary_reports = reports.get(primary or "", [])
    done = read_readers(primary_reports, day)
    if decision.role == ROLE_ACTING:
        return replace(decision, skip_readers=done)
    if decision.role != ROLE_STANDBY or now < _takeover(_vn_day(naive)):
        return decision
    tried: set[str] = set()
    for _at, after in primary_reports:
        if after.get("day") == day and isinstance(after.get("outcomes"), dict):
            tried.update(str(r) for r in after["outcomes"] if str(r) in READER_DATASETS)
    failed = tried - done
    if not failed:
        return decision
    datasets = {d for r in failed for d in READER_DATASETS[r]}
    if "order_income" in datasets:
        datasets.add(UNSETTLED)
    # it reads the failed pages only: every other page is the primary's (read, or still to come)
    return RoleDecision(
        ROLE_ACTING,
        takeover_at=decision.takeover_at,
        only_datasets=frozenset(datasets),
        skip_readers=frozenset(READER_DATASETS) - failed,
    )


async def assign_role(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    token_id: uuid.UUID,
    comps: Computers,
    now: datetime,
    connector_version: str | None = None,
    force_primary: bool = False,
) -> RoleDecision:
    """Read the shop's primary, decide this caller's role and (when it becomes primary) write it.
    No Redis (or an error): everyone is primary. ``force_primary`` (R2-4): the caller holds the
    day's read lease (``read_lease``), so it is the primary, written for the older computers."""
    store = get_primary_store()
    key = f"{_PRIMARY_PREFIX}{shop_id}"
    caller = str(token_id)
    if force_primary:
        ttl = int(PRIMARY_TTL.total_seconds())
        await store.set(key, _value(caller, now.timestamp()), ttl, only_if_absent=False)
        return RoleDecision(ROLE_PRIMARY)
    ok, value = await store.get(key)
    if not ok:
        return RoleDecision(ROLE_PRIMARY)
    primary = _parse(value)[0] if value else None
    heartbeat: datetime | None = None
    version: str | None = None
    if primary:
        row = None
        try:
            row = await session.get(ShopeeConnectorTokenState, uuid.UUID(primary))
        except ValueError:
            row = None
        if row is not None:
            heartbeat, version = row.heartbeat_at, row.connector_version
    caller_row = await session.get(ShopeeConnectorTokenState, token_id) if primary else None
    blocked = comps.unavailable.get(primary or "", frozenset())
    decision = decide_role(
        caller=caller,
        primary=primary,
        primary_heartbeat=heartbeat,
        primary_version=version,
        primary_reports=comps.reports.get(primary or "", []),
        primary_blocked=blocked,
        now=now,
        caller_heartbeat=caller_row.heartbeat_at if caller_row is not None else None,
        caller_seller_centre_open=caller_row.seller_centre_open if caller_row is not None else None,
    )
    decision = _assigned_readers(
        decision,
        caller=caller,
        primary=primary,
        reports=comps.reports,
        now=now,
        connector_version=connector_version,
    )
    if decision.set_primary:
        ttl = int(PRIMARY_TTL.total_seconds())
        entry = _value(caller, now.timestamp())
        if primary is None:
            if not await store.set(key, entry, ttl, only_if_absent=True):
                # another computer asked first: re-read and decide again against it
                return await assign_role(
                    session,
                    shop_id=shop_id,
                    token_id=token_id,
                    comps=comps,
                    now=now,
                    connector_version=connector_version,
                )
        else:
            await store.set(key, entry, ttl, only_if_absent=False)
    return decision


def restrict(answer: dict[str, Any], decision: RoleDecision) -> dict[str, Any]:
    """The answer for a caller that is not the full primary: a standby before takeover gets no day
    and no ref; an acting primary for the primary's blocked datasets only gets those (and the refs
    when ``order_income`` is among them). ``role`` / ``takeover_at`` are added here."""
    out = dict(answer)
    out["role"] = decision.role
    out["takeover_at"] = (
        decision.takeover_at.isoformat()
        if decision.role == ROLE_STANDBY and decision.takeover_at
        else None
    )
    if decision.skip_readers is not None:
        out["skip_readers"] = sorted(decision.skip_readers)
    if decision.role == ROLE_STANDBY:
        out["datasets"] = {}
        out.pop("unsettled_orders", None)
    elif decision.only_datasets is not None:
        only = decision.only_datasets
        out["datasets"] = {k: v for k, v in (answer.get("datasets") or {}).items() if k in only}
        if UNSETTLED not in only:
            out.pop("unsettled_orders", None)
    if decision.skip_readers and decision.role != ROLE_STANDBY:
        # D379: a page another computer reads today is not opened for its hole days either
        skipped = skipped_datasets(decision.skip_readers)
        out["datasets"] = {k: v for k, v in (out.get("datasets") or {}).items() if k not in skipped}
        if "order_income" in decision.skip_readers:
            out.pop("unsettled_orders", None)
    return out


def skipped_datasets(skip_readers: frozenset[str]) -> frozenset[str]:
    """The datasets only skipped readers read (a dataset another, unskipped reader also reads is
    kept)."""
    from juli_backend.services.ingest.connector_readers import READER_DATASETS

    kept = {
        dataset
        for reader, datasets in READER_DATASETS.items()
        if reader not in skip_readers
        for dataset in datasets
    }
    return frozenset(
        dataset
        for reader in skip_readers
        for dataset in READER_DATASETS.get(reader, ())
        if dataset not in kept
    )


#: Contract 2.3: below this many requests left (fill reserve 60 + one page) a computer reads
#: nothing more today, so it leases nothing a healthy one could read.
MIN_BUDGET_LEFT = 70
_QUERY_SECTIONS = ("seller_centre", "datacenter")


def query_unavailable(budget_left: int | None, blocked: str | None) -> frozenset[str]:
    """The datasets this computer says it cannot read now (read-days query ``budget_left`` /
    ``blocked``, contract 2.3): ``EVERYTHING`` when no request is left, else the datasets of every
    reader whose own section is in ``blocked`` (``seller_centre`` or ``datacenter``), and
    ``EVERYTHING`` when the budget is under :data:`MIN_BUDGET_LEFT`. Unknown names are ignored."""
    from juli_backend.services.ingest.connector_readers import (
        DATACENTER_READERS,
        READER_DATASETS,
    )

    if budget_left is not None and budget_left < MIN_BUDGET_LEFT:
        return EVERYTHING
    sections = {s for s in (blocked or "").split(",") if s in _QUERY_SECTIONS}
    out: set[str] = set()
    for reader, datasets in READER_DATASETS.items():
        section = "datacenter" if reader in DATACENTER_READERS else "seller_centre"
        if section in sections:
            out.update(datasets)
    if "order_income" in out:
        out.add(UNSETTLED)
    return frozenset(out)
