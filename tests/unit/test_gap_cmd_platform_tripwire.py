"""GAP-cmd-null-platform: no writer of ``campaign_metrics_daily`` leaves ``platform`` NULL.

``ck_campaign_metrics_daily_source_platform`` only forces a platform when ``source`` is set, so a
writer that forgets it would leave a row a ``platform = 'shopee'`` reader misses. Old NULL rows
wait on Q178 (backfill); this keeps new ones from appearing.
"""

from __future__ import annotations

import ast
import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from juli_backend.models.shopee_metrics import CampaignMetricsDaily
from juli_backend.services.ingest import tiktok_ads
from tests.support.builders import make_tenant

SRC = Path(__file__).resolve().parents[2] / "backend" / "src" / "juli_backend"
#: the only module allowed to construct or bulk-write the table's rows
KNOWN_WRITERS = {"services/ingest/tiktok_ads.py"}


@pytest.mark.asyncio
async def test_the_real_tiktok_writer_sets_platform_on_insert_and_update(engine) -> None:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    day = dt.date(2026, 3, 9)
    async with factory() as session:
        _, shop = await make_tenant(session)
        await session.commit()
        item = tiktok_ads.CampaignDay(
            campaign_id="c-1",
            day=day,
            ad_type="auction",
            spend=Decimal("10"),
            gmv=Decimal("30"),
            orders=1,
        )
        for _ in range(2):  # the second pass takes the update branch
            await tiktok_ads.upsert_campaign_days(session, shop.id, [item], business_id=None)
            await session.commit()
        rows = (
            (
                await session.execute(
                    select(CampaignMetricsDaily).where(CampaignMetricsDaily.shop_id == shop.id)
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == 1
    assert rows[0].platform == "tiktok"
    assert rows[0].source == "api"


def _writes_of_the_model(path: Path) -> list[ast.Call]:
    tree = ast.parse(path.read_text())
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id == "CampaignMetricsDaily")
            or (isinstance(node.func, ast.Name) and node.func.id == "insert")
            and node.args
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id == "CampaignMetricsDaily"
        )
    ]


def test_every_module_that_builds_a_row_is_a_known_writer() -> None:
    """A new writer fails here until it is listed and its platform is tested."""
    found = set()
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        if rel.startswith("database/migrations/") or rel == "models/shopee_metrics.py":
            continue
        if _writes_of_the_model(path):
            found.add(rel)
    assert found == KNOWN_WRITERS, f"new writer of campaign_metrics_daily: {found - KNOWN_WRITERS}"


def test_the_known_writer_passes_platform_in_its_values() -> None:
    source = (SRC / "services/ingest/tiktok_ads.py").read_text()
    tree = ast.parse(source)
    keys = {
        k.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Dict)
        for k in node.keys
        if isinstance(k, ast.Constant) and isinstance(k.value, str)
    }
    assert {"source", "platform"} <= keys
