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


def _fixture():
    from datetime import date
    from types import SimpleNamespace

    from juli_backend.domains.exports.services.tong_quan_xlsx import DayRow, Figures

    raw = {"organic": 60.0, "ads": 30.0, "affiliate": 10.0}
    day = DayRow(
        date(2026, 11, 1), dict(raw), {k: 1.0 for k in raw}, total_gmv=100.0, total_orders=3.0
    )
    from juli_backend.domains.exports.services.tong_quan_xlsx import Channel

    now = Figures(channels={k: Channel(gmv=v) for k, v in raw.items()}, gmv=100.0)
    tq = SimpleNamespace(days=[day], now=now)
    sources = {"period": dict(raw), "days": {day.day: dict(raw)}}
    return tq, sources


def test_channel_check_passes_and_catches_a_split_error_that_nets_to_zero():
    tq, sources = _fixture()
    make_examples._verify_channels(tq, sources)

    day = tq.days[0]
    day.gmv["organic"] -= 5.0  # organic -5, ads +5: the pair still adds up
    day.gmv["ads"] += 5.0
    with pytest.raises(AssertionError) as caught:
        make_examples._verify_channels(tq, sources)
    assert caught.value.args[0][0] == day.day  # the per-day check catches it, not the totals
