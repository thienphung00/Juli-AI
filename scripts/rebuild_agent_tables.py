"""ETL-G4: rebuild the five agent tables of one or every shop over all its order-line days.

    python scripts/rebuild_agent_tables.py (--shop UUID [--shop UUID ...] | --all) \\
        (--database-url postgresql://... | --dsn-file PATH) [--dry-run]

System-run after deploy (D663, Q7): for each shop, deletes its agent-table rows and writes them
again from its order lines (``shopee_analytics/agent_lines.load_agent_lines`` ->
``domains/agent_tables.writer``) inside the shop's tenant scope, one transaction per shop: safe
to repeat (the same lines give the same rows). The chain's windows step keeps them current
afterwards. ``--all`` walks the active shops (a shop with no lines writes nothing; no shop found
exits 1). ``--dry-run`` computes in memory and writes
nothing: the transaction is ``READ ONLY``, rolled back, and never reads the five tables, so it
runs on the read-only DSN before migration 170. Prints counts only -- no shop id, item id or
figure; on a failure only the error type. The DSN is never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
import uuid
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from juli_backend.core.config.runtime import async_database_url
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.domains.agent_tables import writer
from juli_backend.models.platform_kernel import Shop
from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services.shopee_analytics.agent_lines import (
    AGENT_LINES_SPAN_DAYS,
    load_agent_lines,
)


async def _days(session: AsyncSession, shop_id: uuid.UUID) -> list[date]:
    """Every day from the shop's first to its newest order-line day."""
    stmt = select(func.min(ShopeeOrderLine.day), func.max(ShopeeOrderLine.day)).where(
        ShopeeOrderLine.shop_id == shop_id
    )
    first, last = (await session.execute(stmt)).one()
    if first is None or last is None:
        return []
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


async def rebuild_shop(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, *, dry_run: bool
) -> writer.AgentTablesReport:
    """One shop's agent tables over its whole line history (no commit)."""
    total = writer.AgentTablesReport()
    if not dry_run:
        await writer.clear_shop(session, shop_id)
    days = await _days(session, shop_id)
    for i in range(0, len(days), AGENT_LINES_SPAN_DAYS):
        span = days[i : i + AGENT_LINES_SPAN_DAYS]
        lines = await load_agent_lines(session, shop_id, platform, span)
        total.add(
            await writer.write_days(session, shop_id, platform, span, lines, write=not dry_run)
        )
    return total


async def _shops(session: AsyncSession, args: argparse.Namespace) -> list[tuple[uuid.UUID, str]]:
    if args.all:
        # From ``shops`` only: ``order_lines`` is under RLS, so an unscoped subquery on it sees
        # no row as juli_app and --all would write nothing. A shop with no lines writes nothing.
        stmt = select(Shop.id, Shop.platform).where(Shop.is_active.is_(True))
    else:
        stmt = select(Shop.id, Shop.platform).where(Shop.id.in_(args.shop))
    return [(sid, platform) for sid, platform in (await session.execute(stmt)).all()]


async def run(args: argparse.Namespace) -> int:
    url = args.database_url or Path(args.dsn_file).expanduser().read_text("utf-8").strip()
    engine = create_async_engine(async_database_url(url))
    started = time.perf_counter()
    grand = writer.AgentTablesReport()
    failed = 0
    try:
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as session:
            shops = await _shops(session, args)
            await session.rollback()
        if not shops:
            print("no shop found: nothing rebuilt (check the DSN's role and the shop ids)")
            return 1
        for shop_id, platform in shops:
            async with maker() as session:
                try:
                    if args.dry_run:
                        await session.execute(text("SET TRANSACTION READ ONLY"))
                    async with with_shop_scope(session, shop_id):
                        report = await rebuild_shop(
                            session, shop_id, platform, dry_run=args.dry_run
                        )
                    if args.dry_run:
                        await session.rollback()
                    else:
                        await session.commit()
                    grand.add(report)
                except (
                    SQLAlchemyError,
                    ArithmeticError,
                    LookupError,
                    TypeError,
                    ValueError,
                ) as exc:
                    await session.rollback()
                    failed += 1
                    print(f"shop FAILED ({type(exc).__name__})")
    finally:
        await engine.dispose()
    verb = "would write" if args.dry_run else "wrote"
    print(
        f"{len(shops)} shop(s), {failed} failed; {grand.days} day(s); {verb} rows "
        f"{grand.rows}; {time.perf_counter() - started:.1f}s"
    )
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--shop", action="append", type=uuid.UUID)
    which.add_argument("--all", action="store_true")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--database-url")
    source.add_argument("--dsn-file")
    parser.add_argument("--dry-run", action="store_true")
    return asyncio.run(run(parser.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
