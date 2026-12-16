"""R1.F7 (D469 C3): the stock-history WRITER lives in the facts library, so ingest no longer
imports the stock-alert domain. Synthetic rows; SQLite."""

from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from juli_backend.domains.stock_alert.models.stock_alert import ShopeeStockHistory
from juli_backend.domains.stock_alert.services import history as domain_history
from juli_backend.facts import stock_history
from juli_backend.services.ingest import schemas
from tests.support.builders import make_shop, make_user

REPO = Path(__file__).resolve().parents[2]


def _row(**over):
    values = {"item_id": "1001", "model_id": "", "total_available_stock": 5, "sellable_stock": 3}
    values.update(over)
    return schemas.ShopeeItemSnapshotRow.model_validate(values)


def test_the_domain_path_is_the_same_writer():
    assert domain_history.record is stock_history.record
    assert domain_history.history_values is stock_history.history_values


def test_a_model_row_takes_its_item_rows_listing_flag():
    rows = [_row(unlisted=True), _row(model_id="55", total_available_stock=2, sellable_stock=None)]
    values = stock_history.history_values(rows, {"shop_id": "s", "captured_at": "t"})
    by_variation = {v["variation_id"]: v for v in values}
    assert by_variation[""]["listing_status"] == "unlisted"
    assert by_variation["55"]["listing_status"] == "unlisted"
    assert (by_variation["55"]["sellable"], by_variation["55"]["available"]) == (None, 2)


def test_a_row_without_stock_is_skipped():
    row = _row(total_available_stock=None, sellable_stock=None)
    assert stock_history.history_values([row], {"shop_id": "s", "captured_at": "t"}) == []


async def test_the_writer_is_idempotent_for_the_same_read(session):
    user = await make_user(session)
    shop = await make_shop(session, user)
    provenance = {"shop_id": shop.id, "captured_at": datetime(2026, 10, 1, 17, 0)}
    assert await stock_history.record(session, [_row()], provenance) == 1
    assert await stock_history.record(session, [_row()], provenance) == 1  # offered, not stored
    stored = (await session.execute(select(ShopeeStockHistory))).scalars().all()
    assert len(stored) == 1 and stored[0].read_at == datetime(2026, 10, 1, 17, 0, tzinfo=UTC)


def test_ingest_gateway_does_not_import_the_stock_alert_domain():
    path = REPO / "backend/src/juli_backend/services/ingest/gateway.py"
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            assert "stock_alert" not in (node.module or ""), node.module
