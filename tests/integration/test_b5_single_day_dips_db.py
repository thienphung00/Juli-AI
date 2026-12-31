"""ETL-B5 t5 (D846) on Postgres: the batched worst-day read of the (a) candidates under RLS.

- as juli_app under one shop's scope, ``MetricWindowsRepo.worst_funnel_days`` returns ONE row per
  asked item and funnel metric (the worst day of the asked days, ties to the earliest), in ONE
  statement (egress S1, D684 option B);
- under another shop's scope it returns nothing (RLS on ``product_metrics_daily``), even when
  asked for the first shop's id.
Synthetic shops and figures only.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import Engine

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.repositories.metric_windows import MetricWindowsRepo
from tests.support.postgres import juli_app_async_sessionmaker, requires_postgres

pytestmark = [requires_postgres]

START = date(2026, 9, 1)
DAYS = 20


def _shop(owner_engine) -> uuid.UUID:
    user_id, shop_id = uuid.uuid4(), uuid.uuid4()
    with owner_engine.begin() as conn:
        conn.execute(
            text("INSERT INTO public.users (id, phone) VALUES (:id, NULL)"), {"id": user_id}
        )
        conn.execute(
            text(
                "INSERT INTO public.shops (id, user_id, shop_name, platform, kind) "
                "VALUES (:id, :u, :n, 'shopee', 'real')"
            ),
            {"id": shop_id, "u": user_id, "n": f"b5 synthetic {shop_id.hex[:6]}"},
        )
    return shop_id


def _seed(owner_engine, shop_id: uuid.UUID) -> None:
    with owner_engine.begin() as conn:
        for i in range(DAYS):
            for item in ("1001", "1002", "1003", "1004"):
                flat = item == "1004"  # every day equal: every metric ties
                conn.execute(
                    text(
                        "INSERT INTO public.product_metrics_daily (id, shop_id, day, order_type, "
                        "item_id, gmv, orders, units, views, clicks, line_gmv, line_orders, "
                        "source, scaled_to_totals, built_at) VALUES (:id, :s, :d, 'confirmed', "
                        ":item, :g, :o, :o, :v, :c, :g, :o, 'order_lines', false, now())"
                    ),
                    {
                        "id": uuid.uuid4(), "s": shop_id, "d": START + timedelta(days=i),
                        "item": item, "o": 2 if flat else 1 + i % 3,
                        "g": 200_000 if flat else (1 + i % 3) * 100_000,
                        "v": 300 if flat else 300 + i, "c": 30 if flat else 30 + i,
                    },
                )  # fmt: skip


async def test_the_worst_day_read_is_one_statement_scoped_to_the_shop_under_rls(owner_engine):
    mine, other = _shop(owner_engine), _shop(owner_engine)
    _seed(owner_engine, mine)
    start, end = START + timedelta(days=13), START + timedelta(days=19)  # one 7-day window
    async with juli_app_async_sessionmaker() as factory:
        seen: list[str] = []

        def count(_conn: Any, _cur: Any, statement: str, *_a: Any) -> None:
            seen.append(statement)

        async with factory() as session, with_shop_scope(session, mine):
            repo = MetricWindowsRepo(session)
            event.listen(Engine, "before_cursor_execute", count)
            try:
                rows = await repo.worst_funnel_days(mine, ("1001", "1003", "1004"), start, end)
            finally:
                event.remove(Engine, "before_cursor_execute", count)
        assert len([s for s in seen if "product_metrics_daily" in s]) == 1
        metrics = {"views", "ctr", "ctor", "aov"}
        assert sorted((r["item_id"], r["metric"]) for r in rows) == sorted(
            (i, m) for i in ("1001", "1003", "1004") for m in metrics
        )
        assert all(start <= r["day"] <= end for r in rows)
        assert {r["day"] for r in rows if r["item_id"] == "1004"} == {start}  # ties: earliest
        # 1001: views grow by day, so the first day is the lowest (removing it raises the most)
        assert {r["day"] for r in rows if (r["item_id"], r["metric"]) == ("1001", "views")} == {
            start
        }
        assert {r["days"] for r in rows} == {7}
        async with factory() as session, with_shop_scope(session, other):
            assert (
                await MetricWindowsRepo(session).worst_funnel_days(mine, ("1001",), start, end)
                == []
            )
