"""`fasttrack/bin/brief_rules.py` W50 rows: DATA (A7) and REGISTRY (A14)."""

from __future__ import annotations

import importlib.util
import sys
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("brief_rules", REPO / "fasttrack/bin/brief_rules.py")
br = importlib.util.module_from_spec(_spec)
sys.modules["brief_rules"] = br
_spec.loader.exec_module(br)

GUARD = textwrap.dedent(
    """
    ALLOWED_RATIOS = (
        Allow("services/forecast/triggers.py", "clicks/views", 1, 8, "CTR by hand"),
        Allow("services/forecast/triggers.py", "gmv/orders", 2, 8, "AOV by hand"),
        Allow("services/shopee_analytics/kol.py", "orders/clicks", 1, 8, "CTOR by hand"),
    )
    """
)


def _run(tmp_path, capsys, brief: str, guard: Path | None) -> str:
    b = tmp_path / "brief.md"
    b.write_text(brief)
    mem = tmp_path / "mem"
    mem.mkdir()
    argv = [str(b), "--memory-dir", str(mem)]
    if guard is not None:
        argv += ["--registry-guard", str(guard)]
    br.main(argv)
    return capsys.readouterr().out


def test_data_row_for_a_metrics_slice(tmp_path, capsys):
    out = _run(tmp_path, capsys, "Edit backend/src/juli_backend/services/metrics/compute.py", None)
    row = next(line for line in out.splitlines() if line.startswith("| DATA "))
    assert "shape_probe.py" in row and "metric_diff.py" in row
    assert "STARTS with the probe file path" in row and "fixture" in row


def test_data_row_for_backfills_and_migrations(tmp_path, capsys):
    out = _run(tmp_path, capsys, "Add a backfill and an alembic migration", None)
    assert "| DATA |" in out


def test_no_data_row_for_a_pure_ui_brief(tmp_path, capsys):
    out = _run(tmp_path, capsys, "Change the button colour on the settings page", None)
    assert "| DATA |" not in out and "| REGISTRY |" not in out


def test_registry_row_counts_the_allowlisted_ratios(tmp_path, capsys):
    guard = tmp_path / "guard.py"
    guard.write_text(GUARD)
    out = _run(tmp_path, capsys, "Owned: services/forecast/triggers.py", guard)
    row = next(line for line in out.splitlines() if line.startswith("| REGISTRY "))
    assert "convert the 3 allowlisted ratio(s) in services/forecast/triggers.py" in row
    assert "shrink the allowlist rows" in row and "diff of the allowlist" in row
    assert "kol.py" not in row


def test_no_registry_row_without_the_allowlist_file(tmp_path, capsys):
    out = _run(tmp_path, capsys, "Owned: services/forecast/triggers.py", tmp_path / "absent.py")
    assert "| REGISTRY |" not in out


def test_no_registry_row_when_the_file_is_not_allowlisted(tmp_path, capsys):
    guard = tmp_path / "guard.py"
    guard.write_text(GUARD)
    out = _run(tmp_path, capsys, "Owned: services/other/file.py", guard)
    assert "| REGISTRY |" not in out


def test_the_real_guard_parses():
    """The parser reads the real guard and agrees with the guard's own rows: w4-r3 emptied the
    allowlist (ALLOWED_RATIOS == ()), so the parse is {} and no brief gets a REGISTRY row."""
    from tests.unit.test_registry_single_source import ALLOWED_RATIOS

    assert br.REGISTRY_GUARD.is_file()
    counts = br.allowlisted_ratios(br.REGISTRY_GUARD)
    expected: dict[str, int] = {}
    for row in ALLOWED_RATIOS:
        expected[row.file] = expected.get(row.file, 0) + row.count
    assert counts == expected
    assert all(isinstance(n, int) and n > 0 for n in counts.values())
