"""ETL-D1 (D561): migration 160 takes back the UPDATE on campaigns that 058 gave juli_app.

- the revision id fits alembic (<= 32), chains on 159, the tree keeps ONE head and the deferred
  tail follows it;
- the additive deploy gate accepts it; literal SQL only;
- upgrade revokes UPDATE on campaigns only (043's SELECT / INSERT stay, no other table);
- downgrade grants exactly that UPDATE back;
- no runtime call site UPDATEs campaigns any more (the reason for the revoke).
The Postgres half (the public UPDATE surface equals the call-site registry at head) is
``tests/integration/test_migrations.py::test_no_public_table_holds_update_beyond_its_call_site``.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

from tests.support.migration_tail import deferred_tail_down_revision
from tests.unit.test_juli_app_grants_cover_mutations import GRANT_REQUIRED

REPO = Path(__file__).resolve().parents[2]
VERSIONS = REPO / "backend/src/juli_backend/database/migrations/versions"
MIGRATION = VERSIONS / "160_revoke_campaigns_update.py"
DEFERRED = MIGRATION.parents[1] / "deferred/101_write_mode_backfill.py"

#: a Python f-string opener (``f"`` / ``f'``)
F_STRING = re.compile(r"(?<![\w'])f[\"']")


def _module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _body(fn: str) -> str:
    text = MIGRATION.read_text("utf-8").split(f"def {fn}")[1].split("\ndef ")[0]
    return " ".join(text.split())


def test_160_fits_alembic_chains_on_159_and_the_tree_keeps_one_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module(MIGRATION, "m160")
    assert mig.revision == "160_revoke_campaigns_update" and len(mig.revision) <= 32
    assert mig.down_revision == "159_sapi_shopee_credentials"
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert mig.revision in {r.revision for r in script.walk_revisions()}
    assert deferred_tail_down_revision() in DEFERRED.read_text("utf-8")


def test_the_sql_is_literal():
    assert F_STRING.search(MIGRATION.read_text("utf-8")) is None


def test_the_additive_gate_accepts_160():
    gate = REPO / "infra/scripts/migration_additive_gate.py"
    done = subprocess.run(
        [sys.executable, str(gate), "--migration-file", str(MIGRATION)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "ADDITIVE-ONLY: ACCEPTED" in done.stdout


def test_upgrade_revokes_update_on_campaigns_only():
    up = _body("upgrade")
    assert "REVOKE UPDATE ON public.campaigns FROM juli_app" in up
    assert up.count("REVOKE") == 1
    assert "GRANT" not in up
    for wider in ("REVOKE ALL", "SELECT", "INSERT", "DELETE", "DROP"):
        assert wider not in up.replace("SELECT 1 FROM", ""), wider


def test_downgrade_grants_the_same_update_back():
    down = _body("downgrade")
    assert "GRANT UPDATE ON public.campaigns TO juli_app" in down
    assert down.count("GRANT") == 1
    assert "REVOKE" not in down


def test_no_registered_call_site_updates_campaigns():
    sites = [s for s in GRANT_REQUIRED if s.table == "campaigns" and s.privilege == "UPDATE"]
    assert sites == []
