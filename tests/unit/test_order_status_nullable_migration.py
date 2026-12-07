"""Batch-1204 T8-5 (owner #323 / #327): migration 143, an unknown order status stored as NULL.

- the revision id fits alembic (<= 32), chains on 142, the tree keeps ONE head (none pinned);
- literal SQL only; ``upgrade`` drops NOT NULL on order_lines.status, nothing else;
- ``downgrade`` writes the old guess back explicitly before restoring NOT NULL;
- the model is nullable, the CHECK is untouched and lets NULL through;
- the writer stores NULL for an unknown text; a lower-ranked file post then fills it and a NULL
  post never clears a stored status (SQLite here; the Postgres run is the owner's / CI's)."""

from __future__ import annotations

import importlib.util
import uuid
from datetime import UTC, datetime
from decimal import Decimal as D
from pathlib import Path

from sqlalchemy import select

from juli_backend.models.shopee_profit import ORDER_LINE_STATUSES, ShopeeOrderLine
from juli_backend.services.ingest.canonical import OrderLine
from juli_backend.services.ingest.canonical_writer import DbCanonicalWriter
from tests.support.builders import make_tenant

REPO = Path(__file__).resolve().parents[2]
MIGRATION = (
    REPO / "backend/src/juli_backend/database/migrations/versions/143_order_status_nullable.py"
)


def _module():
    spec = importlib.util.spec_from_file_location("m143", MIGRATION)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _body(fn: str) -> str:
    return MIGRATION.read_text("utf-8").split(f"def {fn}")[1].split("\ndef ")[0]


def test_143_fits_alembic_chains_on_142_and_the_tree_keeps_one_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module()
    assert mig.revision == "143_order_status_nullable" and len(mig.revision) <= 32
    assert mig.down_revision == "142_campaign_price_source"
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert mig.revision in {r.revision for r in script.walk_revisions()}


def test_upgrade_only_drops_not_null_and_is_literal_sql():
    up = _body("upgrade")
    assert 'f"' not in up and "f'" not in up  # literal SQL (bandit B608)
    assert "ALTER TABLE public.order_lines ALTER COLUMN status DROP NOT NULL" in up
    assert up.count("op.execute") == 1


def test_downgrade_backfills_the_guess_explicitly_then_restores_not_null():
    down = _body("downgrade")
    assert 'f"' not in down and "f'" not in down
    assert down.index("UPDATE public.order_lines") < down.index("SET NOT NULL")
    assert "CASE WHEN paid_at IS NOT NULL THEN 'in_transit' ELSE 'pending' END" in down
    assert "WHERE status IS NULL" in down


def test_the_model_is_nullable_and_the_check_still_lists_the_nine_statuses():
    assert ShopeeOrderLine.__table__.c.status.nullable is True
    check = next(
        c for c in ShopeeOrderLine.__table__.constraints if c.name == "ck_order_lines_status"
    )
    assert all(f"'{s}'" in str(check.sqltext) for s in ORDER_LINE_STATUSES)


def _line(shop_id: uuid.UUID, **over) -> OrderLine:
    values = {
        "shop_id": shop_id,
        "platform": "shopee",
        "order_ref": "ref-a",
        "line_no": 0,
        "ordered_at": datetime(2026, 10, 4, 20, 0, tzinfo=UTC),
        "status": "delivered",
        "item_id": "item-1",
        "variation_id": "var-1",
        "qty": 1,
        "original_price": D("100000"),
        "deal_price": D("90000"),
        "source": "extension",
        "source_version": "test",
        **over,
    }
    return OrderLine(**values)


async def _stored(session) -> ShopeeOrderLine:
    stmt = select(ShopeeOrderLine).execution_options(populate_existing=True)
    return (await session.execute(stmt)).scalars().one()


async def test_an_unknown_status_is_stored_as_null(session) -> None:
    _, shop = await make_tenant(session, platform="shopee")
    writer = DbCanonicalWriter(session)
    await writer.upsert_order_lines(shop.id, "shopee", [_line(shop.id, status="awaiting_magic")])
    assert (await _stored(session)).status is None


async def test_a_lower_ranked_file_status_fills_a_null_and_a_null_post_never_clears(
    session,
) -> None:
    _, shop = await make_tenant(session, platform="shopee")
    writer = DbCanonicalWriter(session)
    await writer.upsert_order_lines(shop.id, "shopee", [_line(shop.id, status="awaiting_magic")])
    assert (await _stored(session)).status is None

    file_post = _line(shop.id, source="file", status="delivered")
    await writer.upsert_order_lines(shop.id, "shopee", [file_post])
    filled = await _stored(session)
    # the file ranks below the Connector, so only the NULL column is filled; provenance stays
    assert (filled.status, filled.source) == ("delivered", "extension")

    await writer.upsert_order_lines(shop.id, "shopee", [_line(shop.id, status="awaiting_magic")])
    assert (await _stored(session)).status == "delivered"  # a NULL never clears a stored value
