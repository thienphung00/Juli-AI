"""ETL-V3 (levels, upward imports) and ETL-V4 (beat times, job timeline, read-before-write).

Each test builds a tiny git repo and runs the extractor (scripts/arch/extract.py) on it, or renders
a hand-made architecture.json, so a regression shows up as one named case, not as a count drifting
in the real tree.
"""

from __future__ import annotations

import ast
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BE = "backend/src/juli_backend"
MODELS = """
from sqlalchemy.orm import declarative_base
Base = declarative_base()


class Widget(Base):
    __tablename__ = "widgets"
"""


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def extract_mod():
    return _load("arch_extract_lv", "scripts/arch/extract.py")


@pytest.fixture(scope="module")
def render_mod():
    return _load("arch_render_lv", "scripts/arch/render.py")


def build(tmp_path: Path, files: dict[str, str], toml: str) -> Path:
    for rel, body in {f"{BE}/models/m.py": MODELS, **files}.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    (tmp_path / "architecture.toml").write_text(toml, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


LEVEL_TOML = """
[module.ingest]
repo = "r"
level = "L0"
paths = ["backend/src/juli_backend/services/ingest/**"]

[module.cards]
repo = "r"
level = "L4"
paths = ["backend/src/juli_backend/services/cards/**", "backend/src/juli_backend/facts/**"]
level_paths = { "backend/src/juli_backend/facts/**" = "L1" }

[module.rest]
repo = "r"
level = "X"
paths = ["backend/src/juli_backend/models/**"]
"""


# ---------------------------------------------------------------- ETL-V3: levels


def test_a_module_without_a_level_fails_the_check(extract_mod, tmp_path):
    toml = LEVEL_TOML + '\n[module.nolevel]\nrepo = "r"\npaths = ["docs/**"]\n'
    toml += '\n[module.badlevel]\nrepo = "r"\nlevel = "L9"\npaths = ["other/**"]\n'
    root = build(tmp_path, {f"{BE}/services/ingest/a.py": "X = 1\n"}, toml)
    data = extract_mod.extract(root)
    assert data["checks"]["modules_without_level"] == ["badlevel", "nolevel"]
    levels = {m["module"]: m["level"] for m in data["modules"]}
    assert levels["ingest"] == "L0" and levels["nolevel"] is None


def test_one_upward_import_is_listed_and_a_downward_one_is_not(extract_mod, tmp_path):
    root = build(
        tmp_path,
        {
            # L0 importing L4: upward
            f"{BE}/services/ingest/a.py": "from juli_backend.services.cards import engine\n",
            # L4 importing L0 and X: downward, never listed
            f"{BE}/services/cards/engine.py": (
                "from juli_backend.services.ingest.a import X\nfrom juli_backend.models.m import "
                "Widget\n"
            ),
        },
        LEVEL_TOML,
    )
    ups = extract_mod.extract(root)["checks"]["upward_imports"]
    assert ups == [
        dict(
            importer=f"{BE}/services/ingest/a.py",
            importer_module="ingest",
            importer_level="L0",
            imported=f"{BE}/services/cards/engine.py",
            imported_module="cards",
            imported_level="L4",
        )
    ]


def test_level_paths_override_the_module_level_for_matched_files(extract_mod, tmp_path):
    root = build(
        tmp_path,
        {
            # facts/** is L1 inside the L4 cards module: an L0 import of it is upward (L0 < L1),
            # and facts importing the cards engine (L1 -> L4) is upward inside one module
            f"{BE}/services/ingest/a.py": "from juli_backend.facts import calendar\n",
            f"{BE}/facts/__init__.py": "",
            f"{BE}/facts/calendar.py": "from ..services.cards import engine\n",
            f"{BE}/services/cards/__init__.py": "",
            f"{BE}/services/cards/engine.py": "from juli_backend.facts.calendar import X\n",
        },
        LEVEL_TOML,
    )
    ups = extract_mod.extract(root)["checks"]["upward_imports"]
    pairs = {(u["importer"].split("/")[-1], u["importer_level"], u["imported_level"]) for u in ups}
    assert pairs == {("a.py", "L0", "L1"), ("calendar.py", "L1", "L4")}


# ---------------------------------------------------------------- ETL-V4: beat times

CELERY = """
from celery.schedules import crontab

app.conf.beat_schedule = {
    "kpi-daily": {
        "task": "juli.kpi_daily",
        "schedule": crontab(hour=18, minute=29),
    },
    "rebuild": {
        "task": "juli.rebuild",
        # COMMENT_PLACEHOLDER
        "schedule": crontab(hour=22, minute=27),
    },
    "hourly-read": {
        "task": "juli.hourly_read",
        "schedule": crontab(minute="7,37"),
    },
}
"""
TASKS = """
from juli_backend.services.jobs import work


@app.task(name="juli.kpi_daily")
def kpi_daily():
    return work.read_widgets(None)


@app.task(name="juli.rebuild")
def rebuild():
    return work.write_widgets(None)


@app.task(name="juli.hourly_read")
def hourly_read():
    return work.read_widgets(None)
"""
WORK = """
from sqlalchemy import insert, select

from juli_backend.models.m import Widget


def read_widgets(s):
    return s.execute(select(Widget)).all()


def write_widgets(s):
    s.execute(insert(Widget).values(a=1))
"""
JOB_TOML = '[module.all]\nrepo = "r"\nlevel = "L2"\npaths = ["backend/**"]\n'


def _jobs_repo(tmp_path: Path, comment: str = "short") -> Path:
    return build(
        tmp_path,
        {
            f"{BE}/workers/celery_app.py": CELERY.replace("COMMENT_PLACEHOLDER", comment),
            f"{BE}/workers/tasks/jobs.py": TASKS,
            f"{BE}/services/jobs/work.py": WORK,
        },
        JOB_TOML,
    )


def test_a_crontab_with_hour_and_minute_is_read_whole(extract_mod, tmp_path):
    """The old regex cut ``crontab(hour=18, minute=29)`` at the comma."""
    beat = {b["entry"]: b for b in extract_mod.extract(_jobs_repo(tmp_path))["beat"]}
    kpi = beat["kpi-daily"]
    assert kpi["schedule"] == "crontab(hour=18, minute=29)"
    assert (kpi["first_vn"], kpi["last_vn"], kpi["vn_times"]) == ("01:29", "01:29", ["01:29"])
    assert beat["hourly-read"]["runs_per_day"] == 48


def test_an_entry_behind_a_long_comment_is_still_found(extract_mod, tmp_path):
    """The old regex looked only 240 characters past ``"task"`` (daily-impact-reader)."""
    comment = "\n        # ".join(["a long explanation of why this beat moved"] * 12)
    beat = {b["entry"]: b for b in extract_mod.extract(_jobs_repo(tmp_path, comment))["beat"]}
    assert beat["rebuild"]["schedule"] == "crontab(hour=22, minute=27)"
    assert beat["rebuild"]["first_vn"] == "05:27"


@pytest.mark.parametrize(
    ("src", "first", "runs"),
    [
        ("crontab()", "00:00", 1440),
        ("crontab(minute='*/30')", "00:00", 48),
        ("crontab(minute='6-59/10')", "00:06", 144),
        ("crontab(hour='1,7,13,19', minute=17)", "02:17", 4),
        ("crontab(hour=17, minute=30)", "00:30", 1),  # 17:30 UTC is 00:30 the next VN day
        ("timedelta(minutes=5)", "", None),
    ],
)
def test_beat_times_in_vietnam_time(extract_mod, src, first, runs):
    times = extract_mod.beat_times(ast.parse(src, mode="eval").body)
    assert (times["first_vn"], times["runs_per_day"]) == (first, runs)


def test_reads_and_writes_follow_the_task_into_its_service(extract_mod, tmp_path):
    beat = {b["entry"]: b for b in extract_mod.extract(_jobs_repo(tmp_path))["beat"]}
    assert (beat["kpi-daily"]["reads"], beat["kpi-daily"]["writes"]) == (["widgets"], [])
    assert (beat["rebuild"]["reads"], beat["rebuild"]["writes"]) == ([], ["widgets"])


def test_read_before_write_flags_a_daily_reader_before_its_writer(extract_mod, tmp_path):
    """01:29 reads what 05:27 writes: red. The half-hourly reader also runs after 05:27 the same
    day, so it is not red."""
    red = extract_mod.extract(_jobs_repo(tmp_path))["checks"]["read_before_write"]
    assert red == [
        dict(
            reader="kpi-daily",
            reader_vn="01:29",
            table="widgets",
            writer="rebuild",
            writer_vn="05:27",
            waived=False,
        )
    ]
    assert extract_mod.read_before_write_problems(
        extract_mod.extract(_jobs_repo(tmp_path))["checks"]
    ) == ["unwaived: kpi-daily (01:29) reads widgets before rebuild (05:27) writes it"]


def test_timeline_draws_the_reader_red_on_a_vn_axis(extract_mod, render_mod, tmp_path):
    data = extract_mod.extract(_jobs_repo(tmp_path))
    html = render_mod.render_timeline(data)
    assert "Vietnam time, UTC+7" in html and ">00:00<" in html and ">24:00<" in html
    red_rows = [part for part in html.split('<g class="tl') if part.startswith(' tl-red"')]
    assert len(red_rows) == 1 and ">kpi-daily<" in red_rows[0]
    assert "reads widgets" in red_rows[0]
    assert "1 read-before-write orders (1 job pairs)" in html
    assert render_mod.render_timeline({"beat": []}) == ""


WAIVER_TOML = JOB_TOML + (
    '[[read_before_write_waiver]]\nreader = "kpi-daily"\nwriter = "rebuild"\n'
    'table = "widgets"\nreason = "r"\nevidence = "e:1"\n'
)


def test_a_waived_pair_is_kept_with_its_reason_and_drawn_not_red(extract_mod, render_mod, tmp_path):
    root = _jobs_repo(tmp_path)
    (root / "architecture.toml").write_text(WAIVER_TOML, encoding="utf-8")
    data = extract_mod.extract(root)
    pair = data["checks"]["read_before_write"][0]
    assert (pair["waived"], pair["reason"], pair["evidence"]) == (True, "r", "e:1")
    assert data["checks"]["stale_waivers"] == []
    html = render_mod.render_timeline(data)
    assert "1 waived read-before-write orders" in html
    assert 'class="tl tl-red"' not in html


def test_a_waiver_matching_no_pair_is_listed_stale_and_drawn(extract_mod, render_mod, tmp_path):
    root = _jobs_repo(tmp_path)
    (root / "architecture.toml").write_text(
        WAIVER_TOML.replace('table = "widgets"', 'table = "gadgets"'), encoding="utf-8"
    )
    data = extract_mod.extract(root)
    assert [w["table"] for w in data["checks"]["stale_waivers"]] == ["gadgets"]
    assert "1 stale waivers" in render_mod.render_timeline(data)
