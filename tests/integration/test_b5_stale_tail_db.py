"""ETL-B5 rule A on Postgres: ``MetricWindowsRepo.newest_complete_day``, as ``juli_app``.

The repository reads ``shop_metrics_daily`` under RLS: only the scoped shop's confirmed rows count
(another shop's complete days and the shop's own non-confirmed rows are never the newest
complete day).
Synthetic shops and figures only.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta

from sqlalchemy import text

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.repositories.metric_windows import MetricWindowsRepo
from tests.support.postgres import juli_app_async_sessionmaker, requires_postgres

pytestmark = [requires_postgres]

END = date(2027, 1, 1)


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


def _day(owner_engine, shop_id, back: int, orders, views, order_type="confirmed") -> None:
    with owner_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO public.shop_metrics_daily (id, shop_id, day, order_type, orders, "
                "views, sources, detail, complete, built_at) VALUES (:id, :s, :d, :t, :o, :v, "
                "'{}', '{}', true, now())"
            ),
            {
                "id": uuid.uuid4(), "s": shop_id, "d": END - timedelta(days=back),
                "t": order_type, "o": orders, "v": views,
            },
        )  # fmt: skip


async def _newest(shop_id, lookback=7) -> date | None:
    async with juli_app_async_sessionmaker() as factory, factory() as session:
        async with with_shop_scope(session, shop_id):
            return await MetricWindowsRepo(session).newest_complete_day(shop_id, END, lookback)


async def test_the_newest_complete_day_is_read_from_the_scoped_shops_confirmed_rows(owner_engine):
    mine, other = _shop(owner_engine), _shop(owner_engine)
    # mine: END and END-1 incomplete (no row; views NULL), END-2 complete, END-3 incomplete
    _day(owner_engine, mine, 1, 5, None)
    _day(owner_engine, mine, 2, 5, 100)
    _day(owner_engine, mine, 3, None, 100)
    for back in range(7):  # the other shop is complete every day: invisible under RLS
        _day(owner_engine, other, back, 5, 100)
    assert await _newest(mine) == END - timedelta(days=2)


async def test_a_non_confirmed_row_is_never_complete_and_the_lookback_bounds_the_read(owner_engine):
    shop = _shop(owner_engine)
    _day(owner_engine, shop, 0, 5, 100, order_type="placed")
    assert await _newest(shop) is None
    _day(owner_engine, shop, 5, 5, 100)
    assert await _newest(shop) == END - timedelta(days=5)
    assert await _newest(shop, 5) is None  # END-5 is the sixth day back


async def test_a_day_after_the_bound_is_not_read(owner_engine):
    shop = _shop(owner_engine)
    _day(owner_engine, shop, -1, 0, 0)  # the day after END
    assert await _newest(shop) is None
    _day(owner_engine, shop, 0, 0, 0)
    assert await _newest(shop) == END
