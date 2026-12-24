"""SAPI-R2 / D555 + D559: migration 164, ``campaign_metrics_daily.platform`` NOT NULL.

Constraint-only on a table no row was ever inserted into (D551 read-only count: 0 rows, never
inserted): ``platform`` becomes NOT NULL and both 158 CHECKs keep their names with the predicate
``platform IN ('shopee', 'tiktok')`` (no NULL escape). The downgrade restores the 158 texts and
the nullability. No backfill.

- the revision id fits alembic (<= 32), chains on 160, the tree keeps ONE head, deferred 101
  chains on it; literal SQL only (no f-string, bandit B608);
- the model states the same column and CHECKs (the SQLite test schema is built from it).
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

from juli_backend.models.shopee_metrics import CampaignMetricsDaily
from tests.support.migration_tail import deferred_tail_down_revision, versions_head

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "backend/src/juli_backend"
MIGRATION = SRC / "database/migrations/versions/164_sapi_cmd_platform_not_null.py"
DEFERRED = SRC / "database/migrations/deferred/101_write_mode_backfill.py"
PLATFORMS = "platform IN ('shopee', 'tiktok')"
CHECKS = ("ck_campaign_metrics_daily_platform", "ck_campaign_metrics_daily_source_platform")
#: migration 158's texts, which the downgrade restores
OLD_PLATFORM = "platform IS NULL OR platform IN ('shopee', 'tiktok')"
OLD_SOURCE_PLATFORM = "source IS NULL OR platform IS NOT NULL"


def _module():
    spec = importlib.util.spec_from_file_location("m164", MIGRATION)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _RecordingOp:
    """Stands in for ``alembic.op``: keeps every statement the step executes."""

    def __init__(self) -> None:
        self.sql: list[str] = []

    def execute(self, sql: str) -> None:
        assert isinstance(sql, str), "literal SQL strings only"
        self.sql.append(sql)


def _executed(fn: str) -> str:
    """The SQL ``upgrade`` / ``downgrade`` runs, in order, whitespace-flattened."""
    mod = _module()
    recorder = _RecordingOp()
    mod.op = recorder
    getattr(mod, fn)()
    return " ".join(" ".join(recorder.sql).split())


def test_164_fits_alembic_chains_on_160_and_161_follows_it():
    # D613: 164 merged first; w4-market's 161 re-chains onto it (160 -> 164 -> 161 -> 163).
    mig = _module()
    assert mig.revision == "164_sapi_cmd_platform_not_null" and len(mig.revision) <= 32
    assert mig.down_revision == "160_revoke_campaigns_update"
    assert versions_head() != mig.revision


def test_deferred_101_chains_on_the_versions_head():
    text = DEFERRED.read_text("utf-8")
    assert deferred_tail_down_revision() in text
    assert f'down_revision: str | None = "{versions_head()}"' in text
    assert f"Revises: {versions_head()}" in text


def test_the_sql_is_literal():
    source = MIGRATION.read_text("utf-8")
    assert not re.search(r"\bf\"|\bf'", source), "no f-string SQL (bandit B608)"
    assert ".format(" not in source and "%" not in source


def test_upgrade_sets_not_null_and_both_checks_lose_the_null_escape():
    up = _executed("upgrade")
    assert "ALTER TABLE public.campaign_metrics_daily ALTER COLUMN platform SET NOT NULL" in up
    for name in CHECKS:
        assert f"DROP CONSTRAINT {name}, ADD CONSTRAINT {name} CHECK ({PLATFORMS})" in up
    assert "UPDATE" not in up and "INSERT" not in up and "DELETE" not in up  # no backfill


def test_downgrade_restores_the_158_texts_and_nullability():
    down = _executed("downgrade")
    assert "ALTER TABLE public.campaign_metrics_daily ALTER COLUMN platform DROP NOT NULL" in down
    assert f"ADD CONSTRAINT ck_campaign_metrics_daily_platform CHECK ({OLD_PLATFORM})" in down
    assert (
        f"ADD CONSTRAINT ck_campaign_metrics_daily_source_platform CHECK ({OLD_SOURCE_PLATFORM})"
        in down
    )


def test_the_model_states_the_migrated_schema():
    table = CampaignMetricsDaily.__table__
    assert table.c.platform.nullable is False
    checks = {c.name: str(c.sqltext) for c in table.constraints if c.name in CHECKS}
    assert checks == dict.fromkeys(CHECKS, PLATFORMS)
