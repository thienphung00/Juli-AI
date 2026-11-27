"""F3 gate 4 on a real shop, READ-ONLY. PRINTS AGGREGATES ONLY (no id, name, SKU or row value).

    python scripts/f3_backtest_readonly.py --database-url "$(cat ~/.juli-prod-ro.dsn)" \\
        --shop-id UUID [--as-of 2026-11-20] [--mode product|shop|both]

For the owner to run (not run by CI or the executor). Opens one session whose transaction is
``SET TRANSACTION READ ONLY`` and is rolled back at the end, so nothing can be written even with
a read-write DSN. Loads the shop's env as the builder does (the 30-day window, the vouchers, the
catalog) plus the 90-day price responses of its top sellers, then runs the leave-one-product-out
backtest (``engine_families.backtest``). ``product`` mode holds out one product at a time (its own
outcome vs similar products / the shop); ``shop`` mode holds out one past run of the shop at a
time (a voucher, a combo run: its outcome on ALL the shop's orders vs the rest of its history).
Per driver: status ("measured" | "not_measurable" with the reason), the cases, MAE of the
step-down's middle vs "nothing changes", the low..high coverage and the levels used. Exit 0 =
no driver with >= 5 cases failed to beat "nothing changes" (a tie fails); 2 = one did.
Fewer than 5 cases: "too_few_cases" (numbers shown, no verdict).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import uuid
from datetime import date

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from juli_backend.core.config.runtime import async_database_url
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services.shopee_builder import service as builder
from juli_backend.services.shopee_builder.engine_families import backtest
from juli_backend.services.shopee_recommendations.loader import load_env


async def main(url: str, shop_id: uuid.UUID, as_of: date | None, mode: str) -> int:
    engine = create_async_engine(async_database_url(url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            async with with_shop_scope(session, shop_id):
                env = await load_env(session, shop_id, as_of=as_of)
                if env is None:
                    print("no Shopee data for this shop")
                    return 1
                _, view90, _ = await builder.load_view90(session, shop_id, env.as_of)
                await builder._responses(session, shop_id, env, view90, set())
                modes = ("product", "shop") if mode == "both" else (mode,)
                scores = [s for m in modes for s in backtest.run_all(env, m)]
            await session.rollback()
    finally:
        await engine.dispose()
    print(json.dumps({"as_of": env.as_of.isoformat(), "scores": [s.json() for s in scores]}))
    return 2 if any(s.beats_nothing is False for s in scores) else 0


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--database-url", required=True)
    p.add_argument("--shop-id", required=True, type=uuid.UUID)
    p.add_argument("--as-of", type=date.fromisoformat, default=None)
    p.add_argument("--mode", choices=("product", "shop", "both"), default="both")
    a = p.parse_args()
    raise SystemExit(asyncio.run(main(a.database_url, a.shop_id, a.as_of, a.mode)))
