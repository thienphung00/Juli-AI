"""The sample shop's nightly reload (b5, owner #335 option a): no CLI, no manual step.

``juli_backend.sample_shop_reload`` (beat 17:30 UTC = 00:30 GMT+7) calls
:func:`reload_sample_shop`: the 30-day window of THE sample shop moves to end yesterday (GMT+7).

1. Find the shop: the one ``kind = 'sample'`` Shopee shop whose ``shopee_shop_id`` is inside the
   reserved synthetic range, with no credential and not a forbidden id. On Postgres the owner
   function ``public.sample_shop_replace_generated`` (migration 150) finds and checks it (it takes
   no shop id); elsewhere (the unit tests' SQLite) the same rules run here. Any refusal: logged,
   ``status = "refused"``, nothing written.
2. Already current (its last FINISHED load ends yesterday: the marker ``loader.load`` writes as
   its last step, so a run that crashed midway runs again): ``status = "current"``, nothing written.
3. Otherwise :func:`loader.load` with the new end date, ``replace`` = the owner function on
   Postgres (the old window's generated rows go, for this shop only; ``juli_app`` holds no DELETE
   on them), then the same ingest / materialize / decisions path the CLI runs as ``juli_app``.
   Cards, approvals, plans and the seed's rows stay (a plain reload).

No LLM, no network.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, async_sessionmaker

from juli_backend.services.metrics import Platform
from juli_backend.services.sample_shop import loader
from juli_backend.services.sample_shop.generator import generate
from juli_backend.services.sample_shop.reset import ResetRefused

logger = logging.getLogger(__name__)

#: migration 150: SECURITY DEFINER, EXECUTE for juli_app only; takes no shop id to write, only
#: ``p_expected`` (the id its find returned), which a delete must match or it writes nothing
OWNER_FUNCTION = "public.sample_shop_replace_generated"
_CALL = text(
    "SELECT out_shop_id, out_deleted FROM "
    "public.sample_shop_replace_generated(:delete, CAST(:expected AS uuid))"
)
_REFUSED = "sample shop reload refused"
#: the whole run's session-level advisory lock (``"jl-smprn"``, used by nothing else). NOT the
#: owner function's own ``pg_advisory_xact_lock`` key (``"jl-smpfn"``, migration 150): the run
#: holds this one while the function takes its own on another connection, same key = deadlock.
RUN_LOCK_KEY = 0x6A6C2D736D70726E


@dataclass
class ReloadReport:
    #: "reloaded" | "current" | "refused" | "busy" (another run holds the lock) |
    #: "refused_after_delete" (the old window was deleted, then the load stopped: shop emptied)
    status: str
    shop_id: uuid.UUID | None
    end_date: date
    deleted: int = 0
    stored: int = 0
    duplicate: int = 0
    days_materialized: int = 0
    reason: str = ""

    def as_dict(self) -> dict[str, object]:
        out = asdict(self)
        out["shop_id"] = str(self.shop_id) if self.shop_id else None
        out["end_date"] = self.end_date.isoformat()
        return out


def target_end_date(now: datetime) -> date:
    """Yesterday in GMT+7 (``now`` is naive UTC)."""
    return (now + timedelta(hours=7)).date() - timedelta(days=1)


async def _try_run_lock(
    factory: async_sessionmaker[AsyncSession],
) -> tuple[bool, AsyncConnection | None]:
    """One reload at a time (a beat duplicate, a retry, an operator's run): a session-level
    ``pg_try_advisory_lock`` on a DEDICATED connection (the shape of
    ``core/security/credential_refresh._try_advisory_lock``: the worker's NullPool closes a
    session's connection on commit, which would drop the lock). SQLite: always acquired."""
    async with factory() as session:
        engine = session.bind
        if session.get_bind().dialect.name != "postgresql":
            return True, None
    if not isinstance(engine, AsyncEngine):
        raise RuntimeError("the sample shop reload needs a session factory bound to an engine")
    conn = await engine.connect()
    try:
        acquired = bool(
            (
                await conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": RUN_LOCK_KEY})
            ).scalar()
        )
        await conn.commit()
    except BaseException:
        await conn.close()
        raise
    if not acquired:
        await conn.close()
        return False, None
    return True, conn


async def _release_run_lock(conn: AsyncConnection | None) -> None:
    if conn is None:
        return
    try:
        await conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": RUN_LOCK_KEY})
        await conn.commit()
    finally:
        await conn.close()


async def _uses_owner_function(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Postgres (migration 150's function): the deployed database. Else the unit tests' SQLite."""
    async with factory() as session:
        return session.get_bind().dialect.name == "postgresql"


async def _call_owner_function(
    factory: async_sessionmaker[AsyncSession],
    *,
    delete: bool,
    expected: uuid.UUID | None = None,
) -> tuple[uuid.UUID, int]:
    """The owner function's (shop id, deleted rows); its refusal -> :class:`SampleShopRefused`.

    ``expected``: the shop a delete is for (the find's answer); the function refuses any other."""
    async with factory() as session:
        try:
            row = (
                await session.execute(
                    _CALL, {"delete": delete, "expected": str(expected) if expected else None}
                )
            ).one()
            await session.commit()
        except DBAPIError as exc:
            await session.rollback()
            message = str(exc.orig) if exc.orig is not None else str(exc)
            if _REFUSED in message:
                raise loader.SampleShopRefused(message.splitlines()[0]) from None
            raise
    return uuid.UUID(str(row[0])), int(row[1])


async def _find_here(factory: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    """The owner function's rules, run in Python (databases without migration 150)."""
    async with factory() as session:
        return await _find_in(session)


async def _find_in(session: AsyncSession) -> uuid.UUID:
    """:func:`_find_here` on a session the caller owns (reads only)."""
    from juli_backend.database import Shop

    rows = (
        await session.execute(
            select(Shop.id, Shop.platform, Shop.shopee_shop_id).where(
                Shop.kind == loader.SAMPLE_SHOP_KIND
            )
        )
    ).all()
    found = [
        r
        for r in rows
        if r.platform == Platform.shopee and loader.in_reserved_range(r.shopee_shop_id)
    ]
    if not found:
        raise loader.SampleShopRefused(f"{_REFUSED}: no sample shop in the reserved range")
    if len(found) > 1:
        raise loader.SampleShopRefused(
            f"{_REFUSED}: {len(found)} sample shops in the reserved range"
        )
    shop = found[0]
    loader.check_target(
        shop.id,
        platform=shop.platform,
        shopee_shop_id=shop.shopee_shop_id,
        has_credentials=await loader._has_credentials(session, shop.id),
        has_connector_data=await loader._has_connector_data(session, shop.id),
    )
    return shop.id


async def _find(factory: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    if await _uses_owner_function(factory):
        shop_id, _ = await _call_owner_function(factory, delete=False)
        if shop_id in loader.FORBIDDEN_SHOP_IDS:
            raise loader.SampleShopRefused(f"shop {shop_id} is never written by the sample loader")
        return shop_id
    return await _find_here(factory)


async def _last_day(factory: async_sessionmaker[AsyncSession], shop_id: uuid.UUID) -> date | None:
    from juli_backend.database.tenant_context import with_shop_scope

    async with factory() as session:
        async with with_shop_scope(session, shop_id):
            return await _last_day_in(session, shop_id)


async def _last_day_in(session: AsyncSession, shop_id: uuid.UUID) -> date | None:
    """The end date of the shop's last FINISHED load: the marker ``loader.load`` writes as its
    last step (the caller sets the shop scope). Not the newest stored day: a run that crashed
    after materialize already has yesterday's rows but no marker, so the next run reloads."""
    return await loader.loaded_through(session, shop_id)


@dataclass(frozen=True)
class ReloadPreview:
    """What tonight's run would do, read without writing (the dry run's read path)."""

    shop_id: uuid.UUID
    last_day: date | None
    end_date: date
    #: the window does not end yesterday (GMT+7): the run would reload
    stale: bool
    #: the shop's rows the run's delete would remove before the load
    generated_rows: int


async def preview(session: AsyncSession, *, now: datetime | None = None) -> ReloadPreview:
    """READ ONLY: find THE sample shop with the run's Python rules (a read-only role may not
    EXECUTE the owner function), its newest day and the generated rows a reload would replace.
    No lock, no write; ``fasttrack/bin/dryrun_job.py`` runs it in a read-only transaction."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.repositories import utc_now_naive
    from juli_backend.services.sample_shop.reset import count_generated

    end = target_end_date(now or utc_now_naive())
    shop_id = await _find_in(session)
    async with with_shop_scope(session, shop_id):
        last = await _last_day_in(session, shop_id)
        rows = await count_generated(session, shop_id)
    return ReloadPreview(shop_id, last, end, last is None or last < end, rows)


def _counting(replace: loader.Replace, deleted: list[int]) -> loader.Replace:
    """``replace``, recording its committed row count (read when the load stops after it)."""

    async def counted(factory: async_sessionmaker[AsyncSession], sid: uuid.UUID) -> int:
        rows = await replace(factory, sid)
        deleted.append(rows)
        return rows

    return counted


def _replace_through_owner_function(shop_id: uuid.UUID, deleted: list[int]) -> loader.Replace:
    """The owner function's delete for ``shop_id`` only. Its committed row count is recorded in
    ``deleted`` BEFORE the identity check, so a refusal after a delete still reports it."""

    async def replace(factory: async_sessionmaker[AsyncSession], sid: uuid.UUID) -> int:
        if sid != shop_id:  # the loader resolved another shop: never delete for it
            raise loader.SampleShopRefused(f"{_REFUSED}: shop {sid} is not the one found")
        found, rows = await _call_owner_function(factory, delete=True, expected=sid)
        deleted.append(rows)
        if found != sid:  # the function refuses another shop itself (p_expected); belt and braces
            raise loader.SampleShopRefused(f"{_REFUSED}: the owner function found another shop")
        return rows

    return replace


async def reload_sample_shop(
    factory: async_sessionmaker[AsyncSession], *, now: datetime | None = None
) -> ReloadReport:
    """Move the sample shop's window to end yesterday (GMT+7); idempotent per day."""
    from juli_backend.repositories import utc_now_naive

    now = now or utc_now_naive()
    end = target_end_date(now)
    acquired, lock = await _try_run_lock(factory)
    if not acquired:
        logger.info("sample_shop_reload busy: another run holds the lock")
        return ReloadReport("busy", None, end)
    try:
        return await _reload(factory, now, end)
    finally:
        await _release_run_lock(lock)


async def _reload(
    factory: async_sessionmaker[AsyncSession], now: datetime, end: date
) -> ReloadReport:
    try:
        shop_id = await _find(factory)
    except (loader.SampleShopRefused, ResetRefused) as exc:
        logger.warning("sample_shop_reload refused: %s", exc)
        return ReloadReport("refused", None, end, reason=str(exc))
    last = await _last_day(factory, shop_id)
    if last is not None and last >= end:
        logger.info("sample_shop_reload current: shop=%s ends %s", shop_id, last)
        return ReloadReport("current", shop_id, end)
    owner_function = await _uses_owner_function(factory)
    deleted: list[int] = []
    replace = (
        _replace_through_owner_function(shop_id, deleted)
        if owner_function
        else _counting(loader._replace_on_this_connection, deleted)
    )
    try:
        loaded = await loader.load(
            factory, generate(end), shop_id=shop_id, now=now, replace=replace
        )
    except (loader.SampleShopRefused, ResetRefused) as exc:
        if sum(deleted):
            # the delete committed before the load stopped: the shop is left without its window
            logger.error(
                "sample_shop_reload refused_after_delete: shop=%s end=%s deleted=%d reason=%s",
                shop_id,
                end,
                sum(deleted),
                exc,
            )
            return ReloadReport(
                "refused_after_delete", shop_id, end, deleted=sum(deleted), reason=str(exc)
            )
        logger.warning("sample_shop_reload refused: %s", exc)
        return ReloadReport("refused", shop_id, end, reason=str(exc))
    except Exception:
        if sum(deleted):
            logger.error(
                "sample_shop_reload refused_after_delete: shop=%s end=%s deleted=%d (raised)",
                shop_id,
                end,
                sum(deleted),
            )
        raise
    report = ReloadReport(
        "reloaded",
        loaded.shop_id,
        end,
        deleted=loaded.deleted,
        stored=loaded.outcome.get("stored", 0),
        duplicate=loaded.outcome.get("duplicate", 0),
        days_materialized=loaded.days_materialized,
    )
    logger.info(
        "sample_shop_reload reloaded: shop=%s end=%s deleted=%d stored=%d duplicate=%d days=%d",
        report.shop_id,
        end,
        report.deleted,
        report.stored,
        report.duplicate,
        report.days_materialized,
    )
    return report


__all__ = [
    "OWNER_FUNCTION",
    "RUN_LOCK_KEY",
    "ReloadPreview",
    "ReloadReport",
    "preview",
    "reload_sample_shop",
    "target_end_date",
]
