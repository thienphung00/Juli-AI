"""Batch-1204 T1 (owner #317): migration 142, campaign facts on item snapshots and the price
source on order lines.

- the revision id fits alembic (<= 32), chains on the tree's current head and the tree keeps ONE
  head (re-point ``down_revision`` when 141 lands first; the test follows the file, it pins no
  head);
- literal SQL only (no f-string, so no bandit B608), five nullable columns, no default;
- the additive gate accepts it; ``downgrade`` drops exactly the five;
- the models carry the same four columns.

The Postgres run of upgrade / downgrade is the owner's / CI's (the sandbox cannot reach it)."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

from juli_backend.models.shopee_profit import PlatformItemSnapshot, ShopeeOrderLine

REPO = Path(__file__).resolve().parents[2]
MIGRATION = (
    REPO / "backend/src/juli_backend/database/migrations/versions/142_campaign_price_source.py"
)
SNAPSHOT_COLUMNS = {
    "promo_campaign_type",
    "promo_campaign_price",
    "promo_campaign_count",
    "last_confirmed_at",
}


def _module():
    spec = importlib.util.spec_from_file_location("m142", MIGRATION)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _body(fn: str) -> str:
    return MIGRATION.read_text("utf-8").split(f"def {fn}")[1].split("\ndef ")[0]


def test_142_fits_alembic_and_the_tree_keeps_one_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module()
    assert mig.revision == "142_campaign_price_source" and len(mig.revision) <= 32
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1  # no head is pinned: later migrations may follow 142
    assert mig.revision in {r.revision for r in script.walk_revisions()}
    assert mig.down_revision in {r.revision for r in script.walk_revisions()}


def test_upgrade_is_literal_sql_adding_five_nullable_columns_without_default():
    up = _body("upgrade")
    assert 'f"' not in up and "f'" not in up  # literal SQL (bandit B608)
    added = re.findall(r"ALTER TABLE public\.(\w+) ADD COLUMN (\w+) ([\w(), ]+?)\"", up)
    assert {(t, c) for t, c, _ in added} == {
        *(("platform_item_snapshots", c) for c in SNAPSHOT_COLUMNS),
        ("order_lines", "price_source"),
    }
    assert all("NOT NULL" not in k and "DEFAULT" not in k for _, _, k in added)
    types = {c: k for _, c, k in added}
    assert types["promo_campaign_type"] == "smallint"
    assert types["promo_campaign_price"] == "numeric(18, 2)"
    assert types["price_source"] == "varchar(16)"
    assert types["last_confirmed_at"] == "timestamp"  # like captured_at: naive UTC


def test_downgrade_drops_exactly_the_five_columns():
    down = _body("downgrade")
    dropped = set(re.findall(r"ALTER TABLE public\.(\w+) DROP COLUMN (\w+)", down))
    assert dropped == {
        *(("platform_item_snapshots", c) for c in SNAPSHOT_COLUMNS),
        ("order_lines", "price_source"),
    }
    assert "CASCADE" not in down


def test_the_additive_gate_accepts_142():
    sys.path.insert(0, str(REPO / "infra/scripts"))
    from migration_additive_gate import evaluate_migration_paths

    result = evaluate_migration_paths([MIGRATION])
    assert [finding.render() for finding in result.findings] == []
    assert result.accepted is True


def test_the_models_carry_the_same_columns():
    snapshot = PlatformItemSnapshot.__table__.columns
    assert SNAPSHOT_COLUMNS <= set(snapshot.keys())
    assert all(snapshot[c].nullable for c in SNAPSHOT_COLUMNS)
    price_source = ShopeeOrderLine.__table__.columns["price_source"]
    assert price_source.nullable and price_source.type.length == 16


def test_the_only_new_update_right_is_on_last_confirmed_at_with_its_shop_policy():
    up, down = _body("upgrade"), _body("downgrade")
    grants = re.findall(r"GRANT (.*?) ON public\.(\w+) TO juli_app", up)
    assert grants == [("UPDATE (last_confirmed_at)", "platform_item_snapshots")]
    assert "FOR UPDATE USING (shop_id = app_current_shop_id())" in up
    assert "WITH CHECK (shop_id = app_current_shop_id())" in up
    assert "REVOKE UPDATE (last_confirmed_at) ON public.platform_item_snapshots" in down
    assert "DROP POLICY IF EXISTS platform_item_snapshots_update_public" in down
