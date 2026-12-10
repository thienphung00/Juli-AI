"""R2-4 (batch 9 round 2): the read-lease scenarios, run on SQLite (``tests/unit``) and on real
Postgres as ``juli_app`` under the shop's RLS scope (``tests/integration``). Synthetic values only.

Each scenario takes a session whose shop scope is already set and the shop id, asserts its steps,
and returns the trace of answers (``who:reads|skip[:moved]``) the calling test compares by value.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.ingest import IngestToken
from juli_backend.models.shopee_connector import ShopeeConnectorTokenState
from juli_backend.services.ingest import read_lease

#: 10:00 GMT+7 on 2026-12-12
NOW = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)
NEW = "0.3.42"
OLD = "0.3.41"


async def add_token(session: AsyncSession, shop_id: uuid.UUID, **extra: object) -> uuid.UUID:
    token_id = uuid.uuid4()
    start = NOW.replace(tzinfo=None) - timedelta(days=1)
    session.add(
        IngestToken(
            id=token_id,
            shop_id=shop_id,
            token_hash=uuid.uuid4().hex * 2,
            platform="shopee",
            created_at=start,
            expires_at=start + timedelta(days=90),
            **extra,
        )
    )
    await session.flush()
    return token_id


async def ask(
    session: AsyncSession,
    shop_id: uuid.UUID,
    token_id: uuid.UUID,
    now: datetime = NOW,
    version: str = NEW,
) -> read_lease.ReadLease | None:
    return await read_lease.read_lease(
        session, shop_id=shop_id, token_id=token_id, now=now, connector_version=version
    )


def seen(lease: read_lease.ReadLease | None, names: dict[uuid.UUID, str]) -> str:
    """One answer as ``<holder>:reads|skip[:<moved>]`` (``none``: no lease applies)."""
    if lease is None:
        return "none"
    out = f"{names.get(lease.holder, '?')}:{'reads' if lease.reads else 'skip'}"
    return f"{out}:{lease.moved}" if lease.moved else out


async def takes(session: AsyncSession, shop_id: uuid.UUID, token_id: uuid.UUID) -> uuid.UUID:
    lease = await ask(session, shop_id, token_id)
    assert lease is not None and lease.reads and lease.holder == token_id
    return lease.holder


async def two_tokens_one_lease(session: AsyncSession, shop_id: uuid.UUID) -> list[str]:
    a, b = await add_token(session, shop_id), await add_token(session, shop_id)
    names = {a: "a", b: "b"}
    first = await ask(session, shop_id, a)
    assert first is not None and first.reads and first.holder == a and first.moved is None
    second = await ask(session, shop_id, b, NOW + timedelta(minutes=5))
    assert second is not None and not second.reads and second.holder == a
    # the holder's sign of life was its ask: the day moves 3 h after it, never earlier
    assert second.moves_at == NOW + read_lease.READ_LEASE_SILENT
    again = await ask(session, shop_id, a, NOW + timedelta(hours=1))
    assert again is not None and again.reads and again.holder == a
    later = await ask(session, shop_id, b, NOW + timedelta(hours=2))
    assert later is not None and not later.reads
    assert later.moves_at == NOW + timedelta(hours=1) + read_lease.READ_LEASE_SILENT
    # an older v2 Connector never takes a held day either
    old = await ask(session, shop_id, b, NOW + timedelta(hours=2), version=OLD)
    assert old is not None and not old.reads and old.holder == a
    return [seen(x, names) for x in (first, second, again, later, old)]


async def next_vn_day_is_a_new_lease(session: AsyncSession, shop_id: uuid.UUID) -> list[str]:
    a, b = await add_token(session, shop_id), await add_token(session, shop_id)
    names = {a: "a", b: "b"}
    await takes(session, shop_id, a)
    # 17:01 UTC = 00:01 GMT+7 the next day: B asks first and takes it, A is told to skip reads
    tomorrow = datetime(2026, 12, 12, 17, 1, tzinfo=UTC)
    taken = await ask(session, shop_id, b, tomorrow)
    assert taken is not None and taken.reads and taken.holder == b and taken.moved is None
    skipped = await ask(session, shop_id, a, tomorrow + timedelta(minutes=1))
    assert skipped is not None and not skipped.reads and skipped.holder == b
    return [seen(x, names) for x in (taken, skipped)]


async def gone_holder_moves_the_lease(
    session: AsyncSession, shop_id: uuid.UUID, how: str
) -> list[str]:
    a, b = await add_token(session, shop_id), await add_token(session, shop_id)
    names = {a: "a", b: "b"}
    await takes(session, shop_id, a)
    held = await ask(session, shop_id, b, NOW + timedelta(minutes=10))
    assert held is not None and not held.reads
    token = await session.get(IngestToken, a)
    assert token is not None
    if how == "revoked":
        token.revoked_at = NOW.replace(tzinfo=None) + timedelta(minutes=20)
    else:
        token.superseded_at = NOW.replace(tzinfo=None) + timedelta(minutes=20)
    await session.flush()
    moved = await ask(session, shop_id, b, NOW + timedelta(minutes=30))
    assert moved is not None and moved.reads and moved.holder == b and moved.moved == how
    back = await ask(session, shop_id, a, NOW + timedelta(minutes=31))
    assert back is not None and not back.reads and back.holder == b
    return [seen(x, names) for x in (held, moved, back)]


async def silent_holder_moves_after_three_hours(
    session: AsyncSession, shop_id: uuid.UUID
) -> list[str]:
    a, b = await add_token(session, shop_id), await add_token(session, shop_id)
    names = {a: "a", b: "b"}
    await takes(session, shop_id, a)
    # the holder's poll beat at +2 h keeps the day for it until +5 h
    session.add(
        ShopeeConnectorTokenState(
            token_id=a, shop_id=shop_id, heartbeat_at=NOW.replace(tzinfo=None) + timedelta(hours=2)
        )
    )
    await session.flush()
    kept = await ask(session, shop_id, b, NOW + timedelta(hours=4, minutes=59))
    assert kept is not None and not kept.reads
    assert kept.moves_at == NOW + timedelta(hours=5)
    moved = await ask(session, shop_id, b, NOW + timedelta(hours=5, minutes=1))
    assert moved is not None and moved.reads and moved.holder == b and moved.moved == "silent"
    return [seen(x, names) for x in (kept, moved)]


async def old_connector_on_a_free_day_is_untouched(
    session: AsyncSession, shop_id: uuid.UUID
) -> list[str]:
    a = await add_token(session, shop_id)
    names = {a: "a"}
    return [seen(await ask(session, shop_id, a, version=v), names) for v in (OLD, "0.3.37")]
