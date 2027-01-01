"""B10-ingest-captured-at-grant (Q118, batch-1217 W1 t2): a duplicate Connector post of a settling
dataset moves ``captured_at`` forward on its raw payload (``gateway._advance_settled_read``). In
prod ``juli_app`` lacked UPDATE on ``ingest_raw_payloads``, so those posts answered 500. Migration
152 grants ``UPDATE (captured_at)`` (column only) with an UPDATE policy scoped to the shop.

As ``juli_app`` under one shop's scope:
- the gateway's own advance moves the shop's raw ``captured_at`` forward;
- the same UPDATE aimed at another shop's row changes nothing (RLS);
- any other column stays read-only (the grant is column-level: least privilege).

Synthetic shops and payloads only.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services.ingest import gateway
from juli_backend.services.ingest.read_days import SETTLING_DATASETS
from tests.support.postgres import juli_app_async_sessionmaker, requires_postgres

pytestmark = [requires_postgres]

FIRST = datetime(2026, 12, 10, 1, 0)
LATER = datetime(2026, 12, 11, 2, 0)
DATASET = "shop_overview"


def test_the_dataset_is_a_settling_one():
    assert DATASET in SETTLING_DATASETS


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
            {"id": shop_id, "u": user_id, "n": f"q118 synthetic {shop_id.hex[:6]}"},
        )
    return shop_id


def _raw(owner_engine, shop_id: uuid.UUID) -> uuid.UUID:
    raw_id = uuid.uuid4()
    with owner_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO public.ingest_raw_payloads (id, shop_id, platform, dataset, source, "
                "source_version, captured_at, received_at, period_start, period_end, granularity, "
                "order_type, content_hash, row_count, payload) "
                "VALUES (:id, :s, 'shopee', :ds, :src, '0.3.44', :c, :c, :d, :d, 'day', "
                "'confirmed', :h, 1, '{}'::jsonb)"
            ),
            {
                "id": raw_id,
                "s": shop_id,
                "ds": DATASET,
                "src": gateway.SOURCE_EXTENSION,
                "c": FIRST,
                "d": date(2026, 12, 9),
                "h": uuid.uuid4().hex,
            },
        )
    return raw_id


def _captured(owner_engine, raw_id: uuid.UUID) -> datetime:
    with owner_engine.connect() as conn:
        return conn.execute(
            text("SELECT captured_at FROM public.ingest_raw_payloads WHERE id = :i"), {"i": raw_id}
        ).scalar_one()


def test_juli_app_holds_update_on_captured_at_only(owner_engine):
    with owner_engine.connect() as conn:

        def can(column: str) -> bool:
            return conn.execute(
                text(
                    "SELECT has_column_privilege('juli_app', 'public.ingest_raw_payloads', :c, "
                    "'UPDATE')"
                ),
                {"c": column},
            ).scalar_one()

        assert can("captured_at") is True
        assert can("payload") is False and can("shop_id") is False


async def test_the_gateway_advance_moves_captured_at_as_juli_app(owner_engine):
    mine, other = _shop(owner_engine), _shop(owner_engine)
    raw_mine, raw_other = _raw(owner_engine, mine), _raw(owner_engine, other)
    # the attributes _advance_settled_read reads of the post body (source_version: 0.3.54 M1 stamp)
    body = SimpleNamespace(
        source=gateway.SOURCE_EXTENSION,
        captured_at=LATER.replace(tzinfo=UTC),
        source_version="0.3.54",
    )
    async with juli_app_async_sessionmaker() as factory, factory() as session:
        async with with_shop_scope(session, mine):
            await gateway._advance_settled_read(session, raw_mine, "shopee", DATASET, body, LATER)
            # under my scope, the other shop's raw row is not reachable
            done = await session.execute(
                text("UPDATE public.ingest_raw_payloads SET captured_at = :c WHERE id = :i"),
                {"c": LATER + timedelta(days=1), "i": raw_other},
            )
            await session.commit()
    assert done.rowcount == 0
    assert _captured(owner_engine, raw_mine) == LATER
    assert _captured(owner_engine, raw_other) == FIRST


async def test_another_column_stays_read_only_for_juli_app(owner_engine):
    mine = _shop(owner_engine)
    raw_mine = _raw(owner_engine, mine)
    async with juli_app_async_sessionmaker() as factory, factory() as session:
        async with with_shop_scope(session, mine):
            with pytest.raises(DBAPIError, match="permission denied"):
                await session.execute(
                    text("UPDATE public.ingest_raw_payloads SET row_count = 2 WHERE id = :i"),
                    {"i": raw_mine},
                )
        await session.rollback()
