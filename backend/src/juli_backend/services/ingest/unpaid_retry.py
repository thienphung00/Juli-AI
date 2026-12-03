"""batch-1201-c R2 (owner D6, changes #101): pauses between payment tries of an unpaid order.

``GET /v1/connector/shopee/read-days`` names the orders that completed with no settlement
(``unsettled_orders``, keyed refs). Before, every call named all of them, so the Connector opened
the same payment pages night after night. Now an order that was TRIED is paused: it is named again
1 day later, then 2, 4 and 7 days later, then every 7 days, until it settles or leaves the 30-day
window (never dropped inside it). The days are VN days, so a run a few minutes earlier than the
day before is not pushed back a whole day.

Limit (fix2 V2): the pause decides only which refs the SERVER names; it does not stop the
installed Connector 0.3.37 from opening an order again. Once 0.3.37 has queued a named order in its
own income queue (``incomeQueue``), it reopens that order page on its next runs with no ref from
Juli (scheduler.ts 1585-1617): an order whose page showed no final amount (page path, no answer
seen) stays queued until it leaves the Connector's 30-day queue horizon; one whose income answer
came back not final (replay path) is reopened once a day for up to 3 failed days. So the 1, 2, 4,
7-day gaps hold only for orders that are not in that computer's queue (an older order, or another
computer); for queued orders they need a Connector change (0.3.38) or an owner decision.

fix1 (F1): handing a ref out is NOT a try. A computer may be blocked, out of budget, too old to
know the refs (below :data:`REFS_VERSION`), or its list read may not reach the order; none of that
may pause the order for another computer. A hand-out is kept as an *offer* of that computer
(:func:`note_offered`). A try is counted (:func:`settle_offers`) only on evidence from what the
installed Connector already sends:

- the computer's run report after the offer (``connector-ticks``) shows its order list ran
  (``orders`` done) and its merged ``order_income`` outcome proves every order page it opened was
  read, at least one with no final amount yet (fix2 V1, the strings 0.3.37 really sends, see
  :func:`_income_read_unpaid`), from a Connector at least :data:`REFS_VERSION`;
- the order's day is covered by that computer's own complete ``order_lines`` post of that run
  (fix2 V5: a ``complete=false`` post is no evidence; 0.3.37 queues
  a ref only when its order is in its normal order-list read);
- at most :data:`REFS_PER_RUN` (the Connector's ``UNSETTLED_MAX_PER_RUN``) a run, oldest order day
  first, as the Connector picks them.

An offer with no such evidence is dropped once its computer reported: the order stays due.

fix1 (F2): the answer's cap (``read_days.UNSETTLED_REFS_MAX``) is applied after the pause filter
(:func:`due_refs`), the least-tried refs first, so the same oldest refs cannot starve the rest.

The tries live in Redis (``juli:ingest:unpaid:<shop>:<ref>`` = ``<tries>|<next VN day>``, kept
past the window); an offer is ``juli:ingest:unpaid_offer:<shop>:<token>`` (JSON). Without Redis,
or on a Redis error, nothing is paused: losing Redis costs at most one extra try per order, never a
missed one.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.ingest import SOURCE_EXTENSION, IngestRawPayload
from juli_backend.services.ingest import min_version

logger = logging.getLogger(__name__)

#: Days between tries: after the 1st try 1 day, then 2, then 4, then 7 (and 7 from then on).
RETRY_GAPS_DAYS: tuple[int, ...] = (1, 2, 4, 7)
#: A record outlives the 30-day window (the order then leaves the list by itself).
RECORD_TTL = timedelta(days=35)
#: An offer whose computer never reported is forgotten after this long.
OFFER_TTL = timedelta(days=3)
#: The first Connector that reads the ``unsettled_orders`` refs (7b); older ones ignore them.
REFS_VERSION = (0, 3, 37)
#: The Connector queues at most this many listed orders a run (``UNSETTLED_MAX_PER_RUN``).
REFS_PER_RUN = 40
#: Replay path (reader.ts ``INCOME_NOT_FINAL``): the page's income answer had no final amount.
NOT_FINAL = "income_not_final"
#: Page path (reader.ts ``INCOME_NOT_SHOWN``): ``income_final_not_shown:<rows>[:<labels>]``.
NOT_SHOWN = "income_final_not_shown"
#: The zero-row head ``jobOutcome`` gives an order page that posted no income (scheduler.ts 380).
_ZERO_ROWS = "error:order_income:0_rows:"
#: The replay path's zero-row head, always followed by :data:`NOT_FINAL` for an unpaid order.
_REPLAY_HEAD = f"{_ZERO_ROWS}no_mappable_order"
#: The Connector cuts a merged outcome at this length (scheduler.ts ``OUTCOME_MAX``).
OUTCOME_MAX = 160
_KEY_PREFIX = "juli:ingest:unpaid:"
_OFFER_PREFIX = "juli:ingest:unpaid_offer:"


def gap_after(tries: int) -> int:
    """Days to wait after the ``tries``-th try (1-based)."""
    return RETRY_GAPS_DAYS[min(max(tries, 1), len(RETRY_GAPS_DAYS)) - 1]


def _key(shop_id: uuid.UUID, ref: str) -> str:
    return f"{_KEY_PREFIX}{shop_id}:{ref}"


def _offer_key(shop_id: uuid.UUID, token: str) -> str:
    return f"{_OFFER_PREFIX}{shop_id}:{token}"


def _parse(value: Any) -> tuple[int, date] | None:
    tries, _, day = str(value or "").partition("|")
    try:
        return int(tries), date.fromisoformat(day)
    except ValueError:
        return None


def reads_refs(connector_version: str | None) -> bool:
    """True when the asking Connector knows the ``unsettled_orders`` refs."""
    parsed = min_version.parse(connector_version)
    return parsed is not None and parsed >= REFS_VERSION


class UnpaidRetryStore(Protocol):
    async def load(self, keys: list[str]) -> dict[str, str] | None:
        """key -> stored value for the keys that have one; ``None`` when the store cannot answer."""

    async def save(self, values: dict[str, str], ttl_seconds: int) -> None: ...

    async def delete(self, keys: list[str]) -> None: ...


class InMemoryUnpaidRetries:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def load(self, keys: list[str]) -> dict[str, str] | None:
        return {k: self.values[k] for k in keys if k in self.values}

    async def save(self, values: dict[str, str], ttl_seconds: int) -> None:
        self.values.update(values)

    async def delete(self, keys: list[str]) -> None:
        for key in keys:
            self.values.pop(key, None)


class RedisUnpaidRetries:
    def __init__(self, redis_client: Any) -> None:
        self._redis = redis_client

    async def load(self, keys: list[str]) -> dict[str, str] | None:
        from redis.exceptions import RedisError

        if not keys:
            return {}
        try:
            got = await self._redis.mget(keys)
        except (RedisError, OSError) as exc:
            logger.warning("unpaid_retry_unavailable", extra={"error_type": type(exc).__name__})
            return None
        return {k: v for k, v in zip(keys, got, strict=True) if v is not None}

    async def save(self, values: dict[str, str], ttl_seconds: int) -> None:
        from redis.exceptions import RedisError

        if not values:
            return
        try:
            pipe = self._redis.pipeline(transaction=False)
            for key, value in values.items():
                pipe.set(key, value, ex=ttl_seconds)
            await pipe.execute()
        except (RedisError, OSError) as exc:
            logger.warning("unpaid_retry_unavailable", extra={"error_type": type(exc).__name__})

    async def delete(self, keys: list[str]) -> None:
        from redis.exceptions import RedisError

        if not keys:
            return
        try:
            await self._redis.delete(*keys)
        except (RedisError, OSError) as exc:
            logger.warning("unpaid_retry_unavailable", extra={"error_type": type(exc).__name__})


class _DefaultStore:
    """Redis through the shared client (bound to the running loop, so fetched per call)."""

    def _store(self) -> RedisUnpaidRetries | None:
        from juli_backend.services.kpi_cache.redis_client import get_shared_redis_client

        client = get_shared_redis_client()
        return RedisUnpaidRetries(client) if client is not None else None

    async def load(self, keys: list[str]) -> dict[str, str] | None:
        store = self._store()
        return await store.load(keys) if store is not None else None

    async def save(self, values: dict[str, str], ttl_seconds: int) -> None:
        store = self._store()
        if store is not None:
            await store.save(values, ttl_seconds)

    async def delete(self, keys: list[str]) -> None:
        store = self._store()
        if store is not None:
            await store.delete(keys)


_store: UnpaidRetryStore | None = None


def set_unpaid_retry_store(store: UnpaidRetryStore | None) -> None:
    global _store
    _store = store


def get_unpaid_retry_store() -> UnpaidRetryStore:
    global _store
    if _store is None:
        _store = _DefaultStore()
    return _store


# -- pauses ---------------------------------------------------------------------------------------


async def due_refs(
    refs: Sequence[tuple[str, date]], *, shop_id: uuid.UUID, today: date
) -> list[tuple[str, date]]:
    """``(ref, order day)`` not paused on ``today`` (VN), the least-tried first, then the oldest
    order day (F2). Unchanged when the store cannot answer."""
    if not refs:
        return []
    stored = await get_unpaid_retry_store().load([_key(shop_id, r) for r, _ in refs])
    if stored is None:
        return list(refs)
    due: list[tuple[int, date, str]] = []
    for ref, day in refs:
        parsed = _parse(stored.get(_key(shop_id, ref)))
        if parsed is not None and parsed[1] > today:
            continue
        due.append((parsed[0] if parsed else 0, day, ref))
    return [(ref, day) for _tries, day, ref in sorted(due)]


async def note_tries(refs: Iterable[str], *, shop_id: uuid.UUID, day: date) -> None:
    """One more (proven) try of each ref on ``day``: its next day is ``day`` + the gap."""
    keys = [_key(shop_id, r) for r in refs]
    if not keys:
        return
    store = get_unpaid_retry_store()
    stored = await store.load(keys) or {}
    values: dict[str, str] = {}
    for key in keys:
        parsed = _parse(stored.get(key))
        tries = (parsed[0] if parsed else 0) + 1
        values[key] = f"{tries}|{(day + timedelta(days=gap_after(tries))).isoformat()}"
    await store.save(values, int(RECORD_TTL.total_seconds()))


# -- offers ---------------------------------------------------------------------------------------


async def note_offered(
    answer: Mapping[str, Any],
    *,
    shop_id: uuid.UUID,
    token_id: uuid.UUID,
    at: datetime,
    connector_version: str | None,
) -> None:
    """Keep the refs handed to this computer as its offer (merged into one it has not reported
    on yet: the earliest hand-out time stays). Not a try; nothing is paused by it."""
    refs = answer.get("unsettled_orders")
    if not isinstance(refs, dict) or not refs or not reads_refs(connector_version):
        return
    store = get_unpaid_retry_store()
    key = _offer_key(shop_id, str(token_id))
    previous = _offer(((await store.load([key])) or {}).get(key))
    moment = at.astimezone(UTC).timestamp()
    merged: dict[str, set[str]] = {}
    if previous is not None:
        moment = min(moment, previous[0])
        for day, day_refs in previous[1].items():
            merged.setdefault(day, set()).update(day_refs)
    for day, day_refs in refs.items():
        merged.setdefault(str(day), set()).update(str(r) for r in day_refs)
    value = json.dumps(
        {"at": moment, "refs": {d: sorted(r) for d, r in sorted(merged.items())}},
        separators=(",", ":"),
    )
    await store.save({key: value}, int(OFFER_TTL.total_seconds()))


def _offer(value: Any) -> tuple[float, dict[str, list[str]]] | None:
    try:
        data = json.loads(value) if value else None
        if not isinstance(data, dict):
            return None
        refs = data.get("refs")
        if not isinstance(refs, dict):
            return None
        return float(data["at"]), {str(d): [str(r) for r in rs] for d, rs in refs.items()}
    except (TypeError, ValueError, KeyError):
        return None


def _parts(outcome: Any) -> list[str]:
    return [p for p in str(outcome or "").split("|") if p]


def _shown_rows(part: str) -> int | None:
    """The row count of a page-path ``income_final_not_shown:<rows>[:<labels>]`` part (with or
    without the ``error:order_income:0_rows:`` head), else ``None``."""
    rest = part.removeprefix(_ZERO_ROWS)
    if not rest.startswith(f"{NOT_SHOWN}:"):
        return None
    rows = rest[len(NOT_SHOWN) + 1 :].split(":", 1)[0]
    return int(rows) if rows.isdigit() else None


def _income_read_unpaid(outcome: str) -> bool:
    """True when the merged ``order_income`` outcome of a 0.3.37 run proves that every order page
    it opened was read, and at least one of them showed an order with no final amount yet.

    The Connector keys its report by reader and merges one outcome per order page
    (``mergeOutcome``, scheduler.ts 1781-1786: the worst head first, every other job's outcome
    after ``|``), so each part must be one of:

    - a paid order: a ``done`` part (its income posted, scheduler.ts 390-405);
    - page path, read and not final: ``income_final_not_shown:<rows>`` with ``rows`` >= 1, the
      page drew its "Doanh thu" rows but no "Doanh Thu Đơn Hàng" (reader.ts 1444, 1473-1476).
      ``rows`` = 0 means the block never drew (the page showed its product lines only), so
      nothing says the order was read for its payment: not proof;
    - replay path, read and not final: ``income_not_final``, said only after the page's own income
      answer came back without a final amount (reader.ts 1556-1575), and the zero-row head right
      before it (``error:order_income:0_rows:no_mappable_order``, orders-map.ts 554-560).

    Anything else (``waiting_budget``, ``blocked:...``, a stop, a lines note that hides the income
    note, a refusal) means some page was not proven read: nothing counts. An outcome at the
    Connector's 160-character cap (``OUTCOME_MAX``) may have lost parts after the cut: nothing
    counts either."""
    if len(outcome) >= OUTCOME_MAX:
        return False
    parts = _parts(outcome)
    proof = False
    for index, part in enumerate(parts):
        rows = _shown_rows(part)
        if rows is not None:
            if rows < 1:
                return False
            proof = True
        elif part == NOT_FINAL:
            proof = True
        elif part == _REPLAY_HEAD:
            if index + 1 >= len(parts) or parts[index + 1] != NOT_FINAL:
                return False
        elif not (part == "done" or part.startswith("done:")):
            return False
    return proof


#: ``unpaid_tries`` results (K0 contract 6.3) that prove the order's payment page was read.
_TRIED_RESULTS = frozenset({"paid", "not_final"})


def exact_tries(after: Mapping[str, Any]) -> list[str] | None:
    """Connector 0.3.38 (owner #278): the run report's ``unpaid_tries`` names each order whose
    payment page it opened and how it ended; the refs whose page was read (``paid`` /
    ``not_final``; ``not_read`` is no try). ``None`` when the report carries no such field (a
    0.3.37 report: the outcome-string inference of :func:`read_orders` applies)."""
    entries = after.get("unpaid_tries")
    if not isinstance(entries, list):
        return None
    return [
        str(e["ref"])
        for e in entries
        if isinstance(e, dict)
        and e.get("result") in _TRIED_RESULTS
        and isinstance(e.get("ref"), str)
    ]


def read_orders(after: Mapping[str, Any]) -> bool | None:
    """From one run report: ``True`` when its order list ran and its payment pages prove a read of
    an order not final yet (:func:`_income_read_unpaid`), on a Connector that reads refs;
    ``False`` when its order jobs ran without that proof; ``None`` when the run did not plan the
    order jobs (a stock run): it says nothing either way."""
    outcomes = after.get("outcomes")
    if not isinstance(outcomes, dict) or "order_income" not in outcomes:
        return None
    if not reads_refs(str(after.get("source_version") or "")):
        return False
    orders = _parts(outcomes.get("orders"))
    if not orders or not orders[0].startswith("done"):
        return False
    return _income_read_unpaid(str(outcomes.get("order_income") or ""))


async def settle_offers(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    platform: str,
    reports: Mapping[str, Sequence[tuple[datetime, Mapping[str, Any]]]],
    today: date,
) -> None:
    """Turn the offers whose computer has reported since into tries, on evidence only (see the
    module doc). ``reports``: token -> its run reports (naive UTC time, tick body), oldest first."""
    tokens = sorted(reports)
    if not tokens:
        return
    store = get_unpaid_retry_store()
    keys = [_offer_key(shop_id, t) for t in tokens]
    stored = await store.load(keys)
    if not stored:
        return
    done: list[str] = []
    for token, key in zip(tokens, keys, strict=True):
        offer = _offer(stored.get(key))
        if offer is None:
            continue
        at, refs = offer
        verdict: tuple[datetime, Mapping[str, Any], bool] | None = None
        for moment, after in reports[token]:
            if moment.replace(tzinfo=UTC).timestamp() <= at:
                continue
            proof = read_orders(after)
            if exact_tries(after) is not None:
                proof = True  # exact evidence: the report itself names every opened page
            if proof is not None:
                verdict = (moment, after, proof)
                break
        if verdict is None:
            continue  # no run with the order jobs since the hand-out: still open
        done.append(key)
        moment, after, proof = verdict
        if not proof:
            continue
        exact = exact_tries(after)
        if exact is not None:
            # the refs this offer named, that the computer says it opened (never an un-offered one)
            offered = {r for rs in refs.values() for r in rs}
            tried = [r for r in dict.fromkeys(exact) if r in offered][:REFS_PER_RUN]
        else:
            tried = await _read_refs(
                session,
                shop_id=shop_id,
                platform=platform,
                token=token,
                since=datetime.fromtimestamp(at, UTC).replace(tzinfo=None),
                until=moment,
                refs=refs,
            )
        day = _day(after.get("day")) or today
        await note_tries(tried, shop_id=shop_id, day=day)
    if done:
        await store.delete(done)


def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


async def _read_refs(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    platform: str,
    token: str,
    since: datetime,
    until: datetime,
    refs: Mapping[str, list[str]],
) -> list[str]:
    """The offered refs whose order day the computer's own order-list posts of that run cover,
    oldest order day first, at most :data:`REFS_PER_RUN`."""
    try:
        token_id = uuid.UUID(token)
    except ValueError:
        return []
    days = sorted(d for d in (_day(k) for k in refs) if d is not None)
    if not days:
        return []
    posts = await session.execute(
        select(
            IngestRawPayload.period_start,
            IngestRawPayload.period_end,
            IngestRawPayload.payload["complete"],
        ).where(
            IngestRawPayload.shop_id == shop_id,
            IngestRawPayload.platform == platform,
            IngestRawPayload.source == SOURCE_EXTENSION,
            IngestRawPayload.dataset == "order_lines",
            IngestRawPayload.token_id == token_id,
            IngestRawPayload.received_at > since,
            IngestRawPayload.received_at <= until,
            IngestRawPayload.period_end >= days[0],
            IngestRawPayload.period_start <= days[-1],
        )
    )
    # fix2 V5: a partial order-list post (``complete=false``) is no evidence the order was listed
    spans = [(start, end) for start, end, complete in posts if complete is None or complete]
    read = [
        (day, ref)
        for day in days
        if any(start <= day <= end for start, end in spans)
        for ref in sorted(refs[day.isoformat()])
    ]
    return [ref for _day_, ref in read[:REFS_PER_RUN]]
