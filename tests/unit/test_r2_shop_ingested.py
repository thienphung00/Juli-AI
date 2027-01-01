"""ETL-R2 (R2-break-upward): ingest emits ``shop.ingested`` and calls no level above it.

Producer-side: the REAL gateway (and the TikTok canonical hook, and the rederive job) is driven
and the committed event is read from the registered dispatcher; nothing here builds an event by
hand for the code under test. Synthetic shops; SQLite.
"""

from __future__ import annotations

import ast
import importlib
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from juli_backend.services.ingest import events, gateway, read_days
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.schemas import IngestBody
from juli_backend.services.shopee_analytics import materialize
from tests.support.builders import make_tenant
from tests.support.consent import grant_service_consent

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "backend/src/juli_backend"
TODAY = date(2026, 11, 21)
DAY = date(2026, 11, 18)
SETTLED = "2026-11-19T23:40:00+00:00"
LATER = "2026-11-20T23:40:00+00:00"
NOW = datetime(2026, 11, 21, 0, 0)

#: the levels above ingest (D459): an import of one of these from ingest is an upward call
UPWARD = (
    "juli_backend.facts",
    "juli_backend.services.shopee_analytics",
    "juli_backend.services.card_events",
    "juli_backend.services.shopee_recommendations",
    "juli_backend.services.kpi_cache.data_version",
    "juli_backend.services.ops.overview",
)


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


@pytest.fixture
def received():
    # Load the chain module BEFORE installing this test's dispatcher: importing it (directly or
    # through workers.tasks.ingest_rederive) installs the production dispatcher at import time
    # (jobs/tasks/shop_chain, as api/main.py relies on). Imported later, it replaced ours and the
    # rederive test passed or failed depending on which test had imported it first.
    importlib.import_module("juli_backend.workers.tasks.shop_chain")
    got: list[events.ShopIngested] = []
    previous = events.set_dispatcher(got.extend)
    yield got
    events.set_dispatcher(previous)


async def _shop(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    return shop


def _overview(scale: int, captured: str = SETTLED) -> dict[str, Any]:
    return {
        "source": "extension",
        "source_version": "0.3.41",
        "captured_at": captured,
        "period": {"start": DAY.isoformat(), "end": DAY.isoformat(), "granularity": "day"},
        "order_type": "placed",
        "rows": [
            {
                "date": DAY.isoformat(),
                "sales": 500_000 * scale,
                "orders": 5 * scale,
                "visitors": 40 * scale,
                "buyers": 4 * scale,
                "cancelled_orders": 1 * scale,
            }
        ],
    }


async def _post(session, shop, body: dict[str, Any], dataset: str = "shop_overview"):
    return await gateway.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset=dataset,
        body=IngestBody.model_validate(body),
        token_id=None,
        now=NOW,
    )


async def test_a_committed_post_emits_one_shop_ingested_event(session, received):
    shop = await _shop(session)
    result = await _post(session, shop, _overview(1))
    assert received == []  # held until the commit
    await session.commit()
    (event,) = received
    assert (event.shop_id, event.platform, event.dataset) == (shop.id, "shopee", "shop_overview")
    assert (event.start, event.end, event.changed) == (DAY, DAY, True)
    assert event.raw_payload_id == result.raw_payload_id
    assert event.connector_read is True


async def test_a_rolled_back_post_emits_nothing(session, received):
    shop = await _shop(session)
    await session.commit()
    await _post(session, shop, _overview(1))
    await session.rollback()
    await session.commit()
    assert received == []


async def test_a_duplicate_post_emits_an_unchanged_event(session, received):
    shop = await _shop(session)
    await _post(session, shop, _overview(1))
    await session.commit()
    await _post(session, shop, _overview(1, LATER))
    await session.commit()
    assert [e.changed for e in received] == [True, False]


async def test_the_gateway_rebuilds_nothing_inline(session, received, monkeypatch):
    """A test that fails if the inline rebuild returns: the post never reaches materialize."""

    async def forbidden(*args, **kwargs):
        raise AssertionError("ingest called the gold rebuild inline")

    monkeypatch.setattr(materialize, "after_ingest", forbidden)
    monkeypatch.setattr(materialize, "rebuild_days", forbidden)
    shop = await _shop(session)
    await _post(session, shop, _overview(1))
    await session.commit()
    assert len(received) == 1


async def test_a_stock_read_is_recorded_by_the_chain_not_the_gateway(session, received):
    from sqlalchemy import func, select

    from juli_backend.domains.stock_alert.models.stock_alert import ShopeeStockHistory

    shop = await _shop(session)
    body = {
        "source": "extension",
        "source_version": "0.3.41",
        "captured_at": SETTLED,
        "period": {"start": DAY.isoformat(), "end": DAY.isoformat(), "granularity": "period"},
        "rows": [
            {"item_id": "1001", "model_id": "", "total_available_stock": 5, "sellable_stock": 3}
        ],
    }
    await _post(session, shop, body, dataset="item_snapshot")
    await session.commit()
    stored = await session.scalar(select(func.count()).select_from(ShopeeStockHistory))
    assert stored == 0  # the gateway wrote no stock history
    (event,) = received
    assert event.stock_snapshot is True and event.dataset == "item_snapshot"


def _imports(path: Path) -> list[str]:
    out = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            out += [node.module] + [f"{node.module}.{a.name}" for a in node.names]
        elif isinstance(node, ast.Import):
            out += [a.name for a in node.names]
    return out


@pytest.mark.parametrize(
    "relative",
    [
        "services/ingest/gateway.py",
        "services/ingest/tiktok_canonical.py",
        "services/ingest/read_day_claims.py",
        "services/ingest/pairing.py",
        "workers/tasks/ingest_rederive.py",
    ],
)
def test_ingest_imports_no_level_above_it(relative):
    upward = [m for m in _imports(SRC / relative) if m.startswith(UPWARD)]
    assert upward == [], upward


class _SessionFactory:
    def __init__(self, session) -> None:
        self.session = session

    def __call__(self):
        return self

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *exc):
        return False


async def test_the_rederive_job_emits_the_event_instead_of_rebuilding(
    session, received, monkeypatch
):
    """R2-rederive-break-upward: the filled days go to the shop's chain, not to an inline
    rebuild and cache bump."""
    import uuid as _uuid

    from juli_backend.models.ingest import PlatformDailyMetric
    from juli_backend.workers.tasks import ingest_rederive

    async def forbidden(*args, **kwargs):
        raise AssertionError("the rederive job rebuilt gold inline")

    monkeypatch.setattr(materialize, "after_ingest", forbidden)
    shop = await _shop(session)
    captured = datetime(2026, 11, 22, 1, 0)
    session.add(
        PlatformDailyMetric(
            id=_uuid.uuid4(),
            shop_id=shop.id,
            platform="shopee",
            dataset="item_performance",
            day=DAY,
            item_id="1001",
            stream="total",
            segment="all",
            order_type="confirmed",
            source="extension",
            source_rank=3,
            source_version="0.3.42",
            confidence="high",
            captured_at=captured,
            updated_at=captured,
            extra={"product_card_clicks": 40},
        )
    )
    await session.commit()
    out = await ingest_rederive.run_all(_SessionFactory(session))
    assert out["failed"] == 0 and out["rows_filled"] == 1
    (event,) = received
    assert (event.shop_id, event.dataset, event.start, event.end) == (
        shop.id,
        "item_performance",
        DAY,
        DAY,
    )
