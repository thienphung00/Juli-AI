"""ETL-B5 on Postgres: the signals readers as ``juli_app`` under RLS.

- ``latest_judged`` returns the newest end day that holds a ``judged`` marker (an end day with
  rows and no marker is never chosen); ``signals`` returns that day's signal rows by rank,
  optionally one item;
- under another shop's scope both read nothing (RLS), even when asked for the first shop's id;
- the read service answers the same through the real path.
Synthetic shops and figures only.
"""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import text

from juli_backend.database.tenant_context import with_shop_scope
from tests.support.postgres import juli_app_async_sessionmaker, requires_postgres

pytestmark = [requires_postgres]

OLDER, END, UNFINISHED = date(2026, 12, 18), date(2026, 12, 19), date(2026, 12, 20)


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


def _signal(item: str, metric: str, rank: int) -> dict:
    return {
        "platform": "shopee", "level": "product" if item else "shop", "item_id": item,
        "metric": metric, "status": "signal", "rank": rank, "kind": "funnel",
        "engine_version": "test", "stale": False,
    }  # fmt: skip


MARKER = {
    "platform": "shopee", "level": "shop", "item_id": "", "metric": "__judged__",
    "status": "judged", "engine_version": "test", "stale": True,
}  # fmt: skip


async def test_the_readers_under_rls_as_juli_app(owner_engine):
    from juli_backend.repositories.bottleneck_signals import BottleneckSignalsRepo
    from juli_backend.services.bottleneck_signals import read_signals

    mine, other = _shop(owner_engine), _shop(owner_engine)
    async with juli_app_async_sessionmaker() as factory:
        async with factory() as session, with_shop_scope(session, mine):
            repo = BottleneckSignalsRepo(session)
            await repo.replace(mine, 7, OLDER, [_signal("1001", "views", 1), MARKER])
            await repo.replace(
                mine, 7, END,
                [_signal("1002", "ctr", 1), _signal("", "views", 2),
                 _signal("1001", "aov", 3), MARKER],
            )  # fmt: skip
            await repo.replace(mine, 7, UNFINISHED, [_signal("", "aov", 1)])
            await session.commit()

        async with factory() as session, with_shop_scope(session, mine):
            repo = BottleneckSignalsRepo(session)
            marker = await repo.latest_judged(mine, 7)
            assert marker is not None and marker.end_day == END and marker.stale is True
            rows = await repo.signals(mine, 7, END)
            assert [(r.item_id, r.metric) for r in rows] == [
                ("1002", "ctr"), ("", "views"), ("1001", "aov"),
            ]  # fmt: skip
            assert [r.metric for r in await repo.signals(mine, 7, END, item_id="1001")] == ["aov"]
            read = await read_signals(session, mine)
            assert (read.state, read.end_day, read.top.metric) == ("judged", END, "ctr")

        async with factory() as session, with_shop_scope(session, other):
            repo = BottleneckSignalsRepo(session)
            assert await repo.latest_judged(mine, 7) is None
            assert await repo.signals(mine, 7, END) == []
            assert (await read_signals(session, mine)).state == "not_judged"
