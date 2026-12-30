"""GAP-pins-source-version on a REAL Postgres (``fasttrack/bin/pg-test.sh`` only): the jsonb
``extra ->> 'source_version'`` read of ``PinnedCardsReadRepo.earlier_cards`` as ``juli_app`` under
``ops_role``, numeric compare, fixed capture preferred, fallback when none (the SQLite cases are
tests/unit/test_pinned_cards_source_version.py).
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

import pytest
from sqlalchemy import text

from juli_backend.core.ops_access import ops_role
from juli_backend.features.market.repositories.pinned_cards import PinnedCardsReadRepo
from tests.support.postgres import (
    juli_app_async_sessionmaker,
    owner_sync_engine,
    requires_postgres,
)

pytestmark = [pytest.mark.asyncio, requires_postgres]
SHOP = "pin-pg-shop"
OLD_AT = datetime(2031, 6, 10, 3)
NEW_AT = datetime(2031, 6, 14, 3)


def _keyword() -> str:
    return f"pins-{uuid.uuid4().hex[:12]}"


def _card(conn, keyword: str, at: datetime, pos: int, extra: dict[str, Any], shop: str) -> None:
    conn.execute(
        text(
            "INSERT INTO public.market_listing_snapshots (id, platform, keyword, sort, page, pos, "
            "collected_at, platform_item_id, platform_shop_id, collector, extra) VALUES (:id, "
            "'shopee', :k, 'relevancy', 1, :pos, :at, :item, :shop, 'extension', "
            "CAST(:e AS jsonb))"
        ),
        {
            "id": uuid.uuid4(),
            "k": keyword,
            "pos": pos,
            "at": at,
            "item": f"{keyword}-{pos}-{at:%d}",
            "shop": shop,
            "e": json.dumps(extra),
        },
    )


async def test_earlier_cards_prefer_a_fixed_capture_numerically_and_fall_back_on_postgres():
    mixed, only_old, fixed_elsewhere = _keyword(), _keyword(), _keyword()
    with owner_sync_engine() as engine, engine.begin() as conn:
        # "0.3.100" is newer than "0.3.56" numerically, older as a string
        _card(conn, mixed, OLD_AT, 1, {"source_version": "0.3.100"}, SHOP)
        _card(conn, mixed, NEW_AT, 1, {"source_version": "0.3.9"}, SHOP)
        _card(conn, only_old, OLD_AT, 1, {"source_version": "0.3.55"}, SHOP)
        _card(conn, only_old, NEW_AT, 1, {}, SHOP)
        # the fixed page did not carry the pin: no old card is used
        _card(conn, fixed_elsewhere, NEW_AT, 1, {"source_version": "0.3.56"}, "other-shop")
        _card(conn, fixed_elsewhere, OLD_AT, 1, {"source_version": "0.3.55"}, SHOP)
    try:
        async with juli_app_async_sessionmaker() as factory, factory() as session:
            async with ops_role(session):
                rows = await PinnedCardsReadRepo(session).earlier_cards(
                    [mixed, only_old, fixed_elsewhere],
                    platform="shopee",
                    shop_ids=[SHOP],
                    item_ids=[],
                    since=datetime(2031, 6, 1),
                )
        got = sorted((r.keyword, r.collected_at) for r in rows)
        assert got == sorted([(mixed, OLD_AT), (only_old, OLD_AT), (only_old, NEW_AT)])
    finally:
        with owner_sync_engine() as engine, engine.begin() as conn:
            conn.execute(
                text("DELETE FROM public.market_listing_snapshots WHERE keyword = ANY(:k)"),
                {"k": [mixed, only_old, fixed_elsewhere]},
            )
