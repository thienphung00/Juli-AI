"""D828 on real Postgres: the window ends at the last built day (the 12-29 case).

A3: the API equals live_check's one-GMV SQL read (``gmv_rule_rows``, Postgres SQL) for the same
window, the window ending on the one built-day rule, the anchor's last complete day
(``facts.anchor.last_complete_day``), which live_check's window end adopts (t13). Also A1, A2,
A4 and A5 of ``tests/unit/test_d828_window_ends_at_last_built_day.py`` on Postgres.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from juli_backend.core.config.runtime import async_database_url
from tests.support.postgres import requires_postgres
from tests.support.shopee_analytics import CUR_END, CUR_START
from tests.unit import test_d828_window_ends_at_last_built_day as unit
from tests.unit.test_gap_live_sparse_shop import _screen, _shop

pytestmark = [requires_postgres]

BIN = Path(__file__).resolve().parents[2] / "fasttrack" / "bin"


def _bin(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, BIN / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest_asyncio.fixture
async def pg() -> AsyncIterator[AsyncSession]:
    """One outer transaction, rolled back: nothing the test writes stays."""
    engine = create_async_engine(async_database_url(os.environ["DATABASE_URL"]))
    conn = await engine.connect()
    outer = await conn.begin()
    session = AsyncSession(
        bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
    )
    try:
        yield session
    finally:
        await session.close()
        await outer.rollback()
        await conn.close()
        await engine.dispose()


async def test_a3_the_api_equals_live_checks_rule_on_the_anchor_window(pg) -> None:
    from juli_backend.facts.anchor import last_complete_day

    _bin("smoke_deploy")
    live = _bin("live_check")
    shop_id = await _shop(pg, list(unit.BUILT), sc_days=unit.BUILT)
    asked = await live.gmv_rule_rows(pg, shop_id, "shopee", live.Window(CUR_START, CUR_END))
    assert asked["rule_gmv"] is None  # the asked 7 days are unknown by the one rule
    last_built = await last_complete_day(pg, shop_id)
    assert last_built == unit.LAST_BUILT
    ov = await unit._overview(pg, shop_id)
    assert ov["period"]["window"]["to"] == last_built.isoformat()
    rule = await live.gmv_rule_rows(pg, shop_id, "shopee", live.Window(CUR_START, last_built))
    got = await _screen(pg, shop_id)
    assert rule["rule_gmv"] == 6 * unit.DAY_GMV
    assert Decimal(str(got["gmv"])) == rule["rule_gmv"]
    assert Decimal(got["orders"]) == rule["rule_orders"]


async def test_a1_a2_a4_on_postgres_the_window_and_figures_end_at_the_last_built_day(pg) -> None:
    shop_id = await _shop(pg, list(unit.BUILT), sc_days=unit.BUILT)
    ov = await unit._overview(pg, shop_id)
    assert ov["period"]["window"] == {
        "from": CUR_START.isoformat(),
        "to": unit.LAST_BUILT.isoformat(),
        "days": 6,
    }
    got = await _screen(pg, shop_id)
    assert Decimal(str(got["gmv"])) == 6 * unit.DAY_GMV
    assert got["orders"] == 6
    assert Decimal(str(got["aov"])) == unit.DAY_GMV


async def test_a5_on_postgres_a_fully_built_window_is_unchanged(pg) -> None:
    shop_id = await _shop(pg, list(unit.ALL), sc_days=unit.ALL)
    ov = await unit._overview(pg, shop_id)
    assert ov["period"]["window"]["to"] == CUR_END.isoformat()
    got = await _screen(pg, shop_id)
    assert Decimal(str(got["gmv"])) == 7 * unit.DAY_GMV


async def test_a5_on_postgres_a_young_shops_leading_days_stay(pg) -> None:
    days = (3, 4, 5, 6)
    shop_id = await _shop(pg, list(days), sc_days=days)
    ov = await unit._overview(pg, shop_id)
    assert (ov["period"]["window"]["from"], ov["period"]["window"]["to"]) == (
        CUR_START.isoformat(),
        CUR_END.isoformat(),
    )
    got = await _screen(pg, shop_id)
    assert Decimal(str(got["gmv"])) == 4 * unit.DAY_GMV


async def test_a_month_on_postgres_ends_at_the_last_built_day(pg) -> None:
    from juli_backend.services.shopee_analytics import queries

    shop_id = await _shop(pg, list(unit.BUILT), sc_days=unit.BUILT)
    ov = await queries.overview(pg, shop_id, period="month", month="2026-10", platform="shopee")
    assert ov["period"]["window"]["to"] == unit.LAST_BUILT.isoformat()
    assert Decimal(str(ov["kpi_strip"]["gmv"]["value"])) == 6 * unit.DAY_GMV


async def test_luong_flows_past_the_last_built_day_end_there_with_the_tong_quan_headline(
    pg,
) -> None:
    """Verifier MED: the luồng flows page (Ops and seller routes, ``shopee_dashboards.flows``) asked
    a custom range past the last built day reads the same clipped window as every screen: its
    ``range`` ends on that day and its headline GMV is the Tổng quan figure."""
    from juli_backend.services.ops import shopee_dashboards as dash

    shop_id = await _shop(pg, list(unit.BUILT), sc_days=unit.BUILT)
    flows = await dash.flows(pg, shop_id, dash.DateRange(CUR_START, CUR_END))
    assert flows["range"] == {"from": CUR_START.isoformat(), "to": unit.LAST_BUILT.isoformat()}
    ov = await unit._overview(pg, shop_id)
    assert flows["metrics"] is not None
    assert Decimal(str(flows["metrics"]["gmv"])) == Decimal(str(ov["kpi_strip"]["gmv"]["value"]))
    assert Decimal(str(flows["metrics"]["gmv"])) == 6 * unit.DAY_GMV
