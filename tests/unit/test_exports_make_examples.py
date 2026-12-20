"""A4: ``scripts/exports/make_examples.py`` runs to completion on the synthetic sample shop."""

from __future__ import annotations

import pytest

from scripts.exports import make_examples

# loads the whole sample shop into in-memory SQLite and builds both workbooks (~50 s)
pytestmark = pytest.mark.timeout(300)


def test_make_examples_runs_on_the_current_figures_shape(tmp_path, capsys):
    code = make_examples.main(["--out", str(tmp_path), "--end-date", "2026-11-10"])

    assert code == 0
    names = sorted(p.suffix for p in tmp_path.iterdir())
    assert names.count(".xlsx") == 2
    assert names.count(".json") == 3  # one source-numbers file per workbook + month_plan.json
    assert all(p.stat().st_size > 0 for p in tmp_path.iterdir())
    assert "tong_quan" in capsys.readouterr().out
