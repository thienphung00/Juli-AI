"""B10-nightly-rebuild-warnings-x (batch-1217 W1 t2): the two NIGHTLY entry points run as
``juli_app`` on a TikTok day without A-34 blocks, the exact case that failed every night of
12-09..12-16 with ``permission denied for table source_metrics_daily``.

Batch 1216 (``test_source_daily_delete_grant_db``) proved ``rebuild_days`` itself; this proves
``rebuild_recent`` (``shop_metrics_nightly_rebuild_failed``) and ``rebuild_outdated``
(``shopee_metrics_outdated_rebuild_failed``, here on a day of the previous ``rows_v``) under the
shop's scope as the app role: each rebuilds the day, logs no failure, and leaves it at the
current version. Synthetic shops and numbers only.
"""

from __future__ import annotations

import json
import logging

from sqlalchemy import text

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services.shopee_analytics import materialize
from tests.integration.test_source_daily_delete_grant_db import (
    DAY,
    _seed_headline_without_blocks,
    _seed_stale_sources,
    _shop,
)
from tests.support.postgres import juli_app_async_sessionmaker, requires_postgres

pytestmark = [requires_postgres]

FAILED = ("shop_metrics_nightly_rebuild_failed", "shopee_metrics_outdated_rebuild_failed")


def _seeded(owner_engine):
    shop_id = _shop(owner_engine)
    _seed_stale_sources(owner_engine, shop_id)
    _seed_headline_without_blocks(owner_engine, shop_id)
    return shop_id


def _rows_v(owner_engine, shop_id) -> list[object]:
    with owner_engine.connect() as conn:
        return [
            (json.loads(r[0]) if isinstance(r[0], str) else (r[0] or {})).get(
                materialize.ROWS_VERSION_KEY
            )
            for r in conn.execute(
                text(
                    "SELECT detail FROM public.shop_metrics_daily WHERE shop_id = :s AND day = :d"
                ),
                {"s": shop_id, "d": DAY},
            )
        ]


def _set_old_version(owner_engine, shop_id) -> None:
    with owner_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE public.shop_metrics_daily "
                "SET detail = jsonb_set(detail::jsonb, '{rows_v}', '19')::json "
                "WHERE shop_id = :s AND day = :d"
            ),
            {"s": shop_id, "d": DAY},
        )


def _no_failure(caplog) -> None:
    assert not [r for r in caplog.records if r.getMessage().startswith(FAILED)]


async def test_rebuild_recent_as_juli_app_rebuilds_the_tiktok_day(owner_engine, caplog):
    shop_id = _seeded(owner_engine)
    with caplog.at_level(logging.WARNING, logger=materialize.__name__):
        async with juli_app_async_sessionmaker() as factory, factory() as session:
            async with with_shop_scope(session, shop_id):
                written = await materialize.rebuild_recent(session, shop_id, today=DAY)
                await session.commit()
    assert written == 1
    _no_failure(caplog)
    assert _rows_v(owner_engine, shop_id) == [materialize.ROWS_VERSION]


async def test_rebuild_outdated_as_juli_app_rebuilds_an_old_version_day(owner_engine, caplog):
    shop_id = _seeded(owner_engine)
    async with juli_app_async_sessionmaker() as factory, factory() as session:
        async with with_shop_scope(session, shop_id):
            await materialize.rebuild_days(session, shop_id, [DAY])
            await session.commit()
    _set_old_version(owner_engine, shop_id)
    assert _rows_v(owner_engine, shop_id) == [19]
    with caplog.at_level(logging.WARNING, logger=materialize.__name__):
        async with juli_app_async_sessionmaker() as factory, factory() as session:
            async with with_shop_scope(session, shop_id):
                written = await materialize.rebuild_outdated(session, shop_id)
                await session.commit()
    assert written == 1
    _no_failure(caplog)
    assert _rows_v(owner_engine, shop_id) == [materialize.ROWS_VERSION]
