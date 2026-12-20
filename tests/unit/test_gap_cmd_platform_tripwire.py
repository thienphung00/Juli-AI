"""GAP-cmd-null-platform: no writer of ``campaign_metrics_daily`` leaves ``platform`` NULL.

``ck_campaign_metrics_daily_source_platform`` only forces a platform when ``source`` is set, so a
writer that forgets it would leave a row a ``platform = 'shopee'`` reader misses. Old NULL rows
wait on Q178 (backfill); this keeps new ones from appearing.
"""

from __future__ import annotations

import ast
import datetime as dt
import re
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


_MODEL = "CampaignMetricsDaily"
_TABLE = "campaign_metrics_daily"
_RAW_INSERT = re.compile(rf"insert\s+into\s+(public\.)?{_TABLE}\b", re.IGNORECASE)


def _is_model(node: ast.AST) -> bool:
    """``CampaignMetricsDaily`` or ``CampaignMetricsDaily.__table__`` (any module alias)."""
    if isinstance(node, ast.Name):
        return node.id == _MODEL
    if isinstance(node, ast.Attribute):
        if node.attr == _MODEL:
            return True
        return node.attr == "__table__" and _is_model(node.value)
    return False


def _writes_in(source: str) -> list[str]:
    """Every way the source builds, inserts or raw-SQL-inserts a campaign_metrics_daily row."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _RAW_INSERT.search(node.value):
                found.append("raw INSERT INTO")
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if _is_model(func):
            found.append("row constructor")
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        # insert(...), sa.insert(...), pg_insert(...), postgresql.insert(...), any import alias
        if name.endswith("insert") and node.args and _is_model(node.args[0]):
            found.append("insert(model)")
        # CampaignMetricsDaily.__table__.insert()
        if isinstance(func, ast.Attribute) and func.attr == "insert" and _is_model(func.value):
            found.append("__table__.insert()")
    return found


@pytest.mark.parametrize(
    "snippet",
    [
        "session.add(CampaignMetricsDaily(shop_id=s))",
        "stmt = insert(CampaignMetricsDaily).values(x=1)",
        "stmt = sa.insert(CampaignMetricsDaily).values(x=1)",
        "stmt = pg_insert(CampaignMetricsDaily).values(x=1)",
        "stmt = postgresql.insert(CampaignMetricsDaily).values(x=1)",
        "stmt = pg_insert(CampaignMetricsDaily.__table__).values(x=1)",
        "stmt = sa.insert(m.CampaignMetricsDaily.__table__)",
        "stmt = CampaignMetricsDaily.__table__.insert()",
        'conn.execute(text("INSERT INTO campaign_metrics_daily (id) VALUES (1)"))',
        'conn.execute(text("insert  into public.Campaign_Metrics_Daily (id) values (1)"))',
    ],
)
def test_the_scan_recognises_every_way_to_write_the_table(snippet: str) -> None:
    assert len(_writes_in(snippet)) >= 1, snippet


@pytest.mark.parametrize(
    "snippet",
    [
        "select(CampaignMetricsDaily).where(CampaignMetricsDaily.shop_id == s)",
        'text("DELETE FROM public.campaign_metrics_daily WHERE shop_id = :s")',
        "insert(OtherTable)",
    ],
)
def test_the_scan_ignores_reads_and_deletes(snippet: str) -> None:
    assert _writes_in(snippet) == [], snippet


def _repo_python_files() -> list[Path]:
    roots = [SRC.parents[1], SRC.parents[2] / "scripts"]
    files: list[Path] = []
    for root in roots:
        for path in root.rglob("*.py"):
            rel = path.as_posix()
            if "/database/migrations/" in rel or path == SRC / "models" / "shopee_metrics.py":
                continue
            files.append(path)
    return files


def test_every_module_that_writes_a_row_is_a_known_writer() -> None:
    """A new writer fails here until it is listed and its platform is tested."""
    found = {
        path.relative_to(SRC.parents[2]).as_posix()
        for path in _repo_python_files()
        if _writes_in(path.read_text())
    }
    known = {"backend/src/juli_backend/" + rel for rel in KNOWN_WRITERS}
    assert found == known, f"new writer of campaign_metrics_daily: {found - known}"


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
