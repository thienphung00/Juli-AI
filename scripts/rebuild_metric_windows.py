"""ETL-B18: rebuild one shop's metric windows and baselines over all its gold days (shadow).

    python scripts/rebuild_metric_windows.py --shop UUID --platform shopee|tiktok \\
        (--database-url postgresql://... | --dsn-file PATH) [--dry-run]

Deletes the shop's ``metric_windows`` / ``metric_baselines`` rows and writes them again from the
gold day rows (``jobs/metric_windows.rebuild_shop``) inside the shop's tenant scope, in one
transaction: safe to repeat (the same gold days give the same rows). The chain's windows step
keeps them current afterwards. ``--dry-run`` computes everything in memory and writes nothing:
the transaction is ``READ ONLY`` and never reads the two tables, so it runs on the read-only DSN
before migration 162. Prints counts only -- no shop id, item id or figure; on a failure only the
error type. The DSN is never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
import uuid
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from juli_backend.core.config.runtime import async_database_url
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.jobs import metric_windows


async def run(args: argparse.Namespace) -> int:
    url = args.database_url or Path(args.dsn_file).expanduser().read_text("utf-8").strip()
    engine = create_async_engine(async_database_url(url))
    started = time.perf_counter()
    try:
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as session:
            try:
                if args.dry_run:
                    await session.execute(text("SET TRANSACTION READ ONLY"))
                async with with_shop_scope(session, args.shop):
                    report = await metric_windows.rebuild_shop(
                        session, args.shop, args.platform, dry_run=args.dry_run
                    )
                if args.dry_run:
                    await session.rollback()
                else:
                    await session.commit()
            except (SQLAlchemyError, ArithmeticError, LookupError, TypeError, ValueError) as exc:
                await session.rollback()
                print(f"FAILED ({type(exc).__name__})")
                return 1
    finally:
        await engine.dispose()
    verb = "would write" if args.dry_run else "wrote"
    print(
        f"{verb} {report.windows} window row(s), {report.baselines} baseline row(s); "
        f"end days per size {report.window_end_days}; "
        f"{time.perf_counter() - started:.1f}s"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--shop", required=True, type=uuid.UUID)
    parser.add_argument("--platform", required=True, choices=("shopee", "tiktok"))
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--database-url")
    source.add_argument("--dsn-file")
    parser.add_argument("--dry-run", action="store_true")
    return asyncio.run(run(parser.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
