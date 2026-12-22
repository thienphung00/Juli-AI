"""D552: the platform lens. Every tag traces to a module ``platform`` key or an adapter glob.

Fixture git repos run the real extractor; nothing is guessed from a file, table or word name.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BE = "backend/src/juli_backend"
KINDS = ("modules", "services", "tables", "tasks", "beat", "routes")
MODELS = """
from sqlalchemy.orm import declarative_base
Base = declarative_base()


class Widget(Base):
    __tablename__ = "widgets"


class Gadget(Base):
    __tablename__ = "gadgets"


class Gizmo(Base):
    __tablename__ = "gizmos"
"""
WRITE = """
from sqlalchemy import insert

from juli_backend.models.m import {cls}


def put(s):
    s.execute(insert({cls}).values(a=1))
"""
ROUTE = """
from fastapi import APIRouter

router = APIRouter(prefix="/x")


@router.get("/ping")
def ping():
    return 1
"""
TASK = """
@app.task(name="juli.{name}")
def {name}():
    return 1
"""
CELERY = """
from celery.schedules import crontab

app.conf.beat_schedule = {
    "run-a": {"task": "juli.a_task", "schedule": crontab(hour=1, minute=5)},
    "run-b": {"task": "juli.b_task", "schedule": crontab(hour=2, minute=5)},
}
"""
TOML = """
repos = ["r"]
[platform_adapters]
tiktok = ["backend/src/juli_backend/services/ing/tiktok_*.py"]

[module.shop]
repo = "r"
platform = "shopee"
paths = [
  "backend/src/juli_backend/services/shop/**",
  "backend/src/juli_backend/api/routes/shop_r.py",
  "backend/src/juli_backend/workers/tasks/a_t.py",
]
[module.tt]
repo = "r"
platform = "tiktok"
paths = ["backend/src/juli_backend/services/tt/**", "backend/src/juli_backend/api/routes/tt_r.py"]
[module.bothmod]
repo = "r"
platform = "both"
paths = ["backend/src/juli_backend/services/bm/**"]
[module.common]
repo = "r"
paths = ["backend/**"]
exclude = [
  "backend/src/juli_backend/services/shop/**",
  "backend/src/juli_backend/services/tt/**",
  "backend/src/juli_backend/services/bm/**",
  "backend/src/juli_backend/api/routes/shop_r.py",
  "backend/src/juli_backend/api/routes/tt_r.py",
  "backend/src/juli_backend/workers/tasks/a_t.py",
]
"""


@pytest.fixture(scope="module")
def ex():
    spec = importlib.util.spec_from_file_location(
        "arch_extract_pl", REPO / "scripts/arch/extract.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["arch_extract_pl"] = mod
    spec.loader.exec_module(mod)
    return mod


def build(tmp_path: Path, files: dict[str, str], toml: str = TOML) -> Path:
    files = {f"{BE}/models/m.py": MODELS, **files}
    for rel, body in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    (tmp_path / "architecture.toml").write_text(toml, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


def by(rows: list[dict], key: str) -> dict[str, dict]:
    return {r[key]: r for r in rows}


def fixture_data(ex, tmp_path):
    root = build(
        tmp_path,
        {
            # services: one per module and one shared package holding an adapter-glob file
            f"{BE}/services/shop/w.py": WRITE.format(cls="Widget"),
            f"{BE}/services/tt/w.py": WRITE.format(cls="Gadget"),
            f"{BE}/services/bm/w.py": "x = 1\n",
            f"{BE}/services/ing/tiktok_map.py": WRITE.format(cls="Gizmo"),
            f"{BE}/services/ing/plain.py": "x = 1\n",
            # shopee_x.py in a shared module: a name, not a tag
            f"{BE}/services/other/shopee_x.py": WRITE.format(cls="Widget"),
            f"{BE}/services/other/tiktok_y.py": "x = 1\n",
            f"{BE}/api/routes/shop_r.py": ROUTE,
            f"{BE}/api/routes/tt_r.py": ROUTE,
            f"{BE}/api/routes/plain_r.py": ROUTE,
            f"{BE}/workers/celery_app.py": CELERY,
            f"{BE}/workers/tasks/a_t.py": TASK.format(name="a_task"),
            f"{BE}/workers/tasks/b_t.py": TASK.format(name="b_task"),
        },
    )
    return ex.extract(root)


def test_every_record_has_a_valid_tag(ex, tmp_path):
    data = fixture_data(ex, tmp_path)
    for kind in ("modules", "services", "tables", "tasks", "beat", "routes"):
        assert data[kind], kind
        for row in data[kind]:
            assert row["platform"] in {"shopee", "tiktok", "both", "shared"}, (kind, row)


def test_module_key_and_untagged_module(ex, tmp_path):
    mods = by(fixture_data(ex, tmp_path)["modules"], "module")
    assert mods["shop"]["platform"] == "shopee"
    assert mods["tt"]["platform"] == "tiktok"
    assert mods["bothmod"]["platform"] == "both"
    assert mods["common"]["platform"] == "shared"
    assert mods["shop"]["platform_source"] == "key"
    assert mods["common"]["platform_source"] == "none"


def test_adapter_glob_tags_a_file_inside_a_shared_module(ex, tmp_path):
    svcs = by(fixture_data(ex, tmp_path)["services"], "service")
    ing = svcs["ing"]
    assert ing["module"] == "common"
    assert ing["platform"] == "shared"  # one tagged file, one untagged: not the whole service
    assert ing["touched_by"] == ["tiktok"]
    assert ing["platform_files"] == {"tagged": 1, "total": 2}


def test_no_guessed_tag_from_a_file_name(ex, tmp_path):
    """PL-b: shopee_x.py / tiktok_y.py outside a tagged module or glob stay shared."""
    svcs = by(fixture_data(ex, tmp_path)["services"], "service")
    assert svcs["other"]["platform"] == "shared"
    assert svcs["other"]["platform_files"] == {"tagged": 0, "total": 2}


def test_service_takes_its_modules_key(ex, tmp_path):
    svcs = by(fixture_data(ex, tmp_path)["services"], "service")
    assert svcs["shop"]["platform"] == "shopee"
    assert svcs["tt"]["platform"] == "tiktok"
    assert svcs["bm"]["platform"] == "both"
    assert svcs["bm"]["touched_by"] == ["shopee", "tiktok"]


def test_table_tag_follows_write_sites(ex, tmp_path):
    tabs = by(fixture_data(ex, tmp_path)["tables"], "table")
    assert tabs["widgets"]["platform"] == "shared"  # shop (shopee) + other (untagged)
    assert tabs["widgets"]["touched_by"] == ["shopee"]
    assert tabs["widgets"]["platform_files"] == {"tagged": 1, "total": 2}
    assert tabs["gadgets"]["platform"] == "tiktok"  # every write site is tiktok
    assert tabs["gizmos"]["platform"] == "tiktok"  # written by the adapter-glob file only


def test_table_written_from_both_platforms_is_both(ex, tmp_path):
    root = build(
        tmp_path,
        {
            f"{BE}/services/shop/w.py": WRITE.format(cls="Widget"),
            f"{BE}/services/tt/w.py": WRITE.format(cls="Widget"),
        },
    )
    tabs = by(ex.extract(root)["tables"], "table")
    assert tabs["widgets"]["platform"] == "both"
    assert tabs["gadgets"]["platform"] == "shared"  # no write site at all
    assert tabs["gadgets"]["touched_by"] == []
    assert tabs["widgets"]["platform_files"] == {"tagged": 2, "total": 2}


def test_table_read_never_tags(ex, tmp_path):
    reader = (
        "from sqlalchemy import select\n\nfrom juli_backend.models.m import Gadget\n\n\n"
        "def get(s):\n    return s.execute(select(Gadget)).all()\n"
    )
    root = build(tmp_path, {f"{BE}/services/tt/r.py": reader})
    tabs = by(ex.extract(root)["tables"], "table")
    assert tabs["gadgets"]["platform"] == "shared"


def test_route_takes_the_tag_of_its_file(ex, tmp_path):
    routes = by(fixture_data(ex, tmp_path)["routes"], "file")
    assert routes["shop_r"]["platform"] == "shopee"
    assert routes["tt_r"]["platform"] == "tiktok"
    assert routes["plain_r"]["platform"] == "shared"


def test_task_and_beat_take_the_tag_of_the_task_file(ex, tmp_path):
    data = fixture_data(ex, tmp_path)
    tasks = by(data["tasks"], "task")
    assert tasks["juli.a_task"]["platform"] == "shopee"
    assert tasks["juli.b_task"]["platform"] == "shared"
    beat = by(data["beat"], "entry")
    assert beat["run-a"]["platform"] == "shopee"
    assert beat["run-b"]["platform"] == "shared"


def test_platform_view_counts_per_kind_and_platform(ex, tmp_path):
    view = fixture_data(ex, tmp_path)["platform_view"]["current"]
    assert set(view) == set(KINDS)
    for kind in KINDS:
        assert set(view[kind]) == {"shopee", "tiktok", "both", "shared"}
    assert view["modules"]["shopee"] == ["shop"]
    assert view["modules"]["tiktok"] == ["tt"]
    assert len(view["routes"]["shopee"]) == 1


def test_invalid_platform_value_is_refused(ex, tmp_path):
    bad = TOML.replace('platform = "tiktok"', 'platform = "lazada"')
    with pytest.raises(ValueError, match="platform") as excinfo:
        ex.extract(build(tmp_path, {}, bad))
    assert "platform must be one of" in str(excinfo.value)
    assert "'lazada'" in str(excinfo.value)


def test_vote_is_strict_about_untagged_files(ex):
    assert ex.vote(["shopee", "shopee"]) == ("shopee", 2, 2, ["shopee"])
    assert ex.vote(["shopee", None]) == ("shared", 1, 2, ["shopee"])
    assert ex.vote(["shopee", None, "shopee"]) == ("shared", 2, 3, ["shopee"])
    assert ex.vote(["shopee", "tiktok"]) == ("both", 2, 2, ["shopee", "tiktok"])
    assert ex.vote(["shopee", "tiktok", None]) == ("shared", 2, 3, ["shopee", "tiktok"])
    assert ex.vote([None, None]) == ("shared", 0, 2, [])
    assert ex.vote(["both"]) == ("both", 1, 1, ["shopee", "tiktok"])
    assert ex.vote([]) == ("shared", 0, 0, [])


def test_service_one_shopee_file_and_one_untagged_is_shared(ex, tmp_path):
    toml = TOML + (
        '[module.mixed]\nrepo = "r"\nplatform = "shopee"\n'
        'paths = ["backend/src/juli_backend/services/mix/shop_file.py"]\n'
    )
    toml = toml.replace(
        "exclude = [\n", 'exclude = [\n  "backend/src/juli_backend/services/mix/shop_file.py",\n', 1
    )
    root = build(
        tmp_path,
        {
            f"{BE}/services/mix/shop_file.py": "x = 1\n",
            f"{BE}/services/mix/plain.py": "x = 1\n",
            f"{BE}/services/shop/w.py": "x = 1\n",
        },
        toml,
    )
    svcs = by(ex.extract(root)["services"], "service")
    assert svcs["mix"]["platform"] == "shared"
    assert svcs["mix"]["touched_by"] == ["shopee"]
    assert svcs["mix"]["platform_files"] == {"tagged": 1, "total": 2}


def test_service_all_shopee_files_is_shopee(ex, tmp_path):
    svcs = by(fixture_data(ex, tmp_path)["services"], "service")
    assert svcs["shop"]["platform"] == "shopee"
    assert svcs["shop"]["touched_by"] == ["shopee"]


def test_table_written_by_shopee_and_tiktok_only_is_both_not_shared(ex, tmp_path):
    root = build(
        tmp_path,
        {
            f"{BE}/services/shop/w.py": WRITE.format(cls="Widget"),
            f"{BE}/services/tt/w.py": WRITE.format(cls="Widget"),
        },
    )
    tab = by(ex.extract(root)["tables"], "table")["widgets"]
    assert (tab["platform"], tab["touched_by"]) == ("both", ["shopee", "tiktok"])


# ---------------------------------------------------------------- target and render (PL-c, PL-e)


def _render():
    spec = importlib.util.spec_from_file_location("arch_render_pl", REPO / "scripts/arch/render.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["arch_render_pl"] = mod
    spec.loader.exec_module(mod)
    return mod


TARGET = {
    "levels": ["X", "L0"],
    "module": {
        "kernel": {"level": "X", "spec": "v7 s6.2"},
        "ingest/adapters/shopee_connector": {
            "level": "L0",
            "platform": "shopee",
            "spec": "v7 s6.2 connector row; v7 s6.5 Raw -> facts",
        },
        "ingest/adapters/tiktok_api": {
            "level": "L0",
            "platform": "tiktok",
            "spec": "v7 s6.5 Raw -> facts",
        },
    },
    "map": {},
    "table": {},
    "retire": {},
    "pending": {},
}


def test_target_platform_view(ex):
    tv = ex.target_platform(TARGET)
    assert tv["ingest/adapters/shopee_connector"]["platform"] == "shopee"
    assert tv["ingest/adapters/tiktok_api"]["platform"] == "tiktok"
    assert tv["kernel"]["platform"] == "shared"
    assert "s6.5" in tv["ingest/adapters/tiktok_api"]["spec"]


def test_target_platform_rejects_bad_value(ex):
    bad = {"module": {"m": {"level": "L0", "platform": "x"}}}
    with pytest.raises(ValueError, match="platform") as excinfo:
        ex.target_platform(bad)
    assert "platform must be one of" in str(excinfo.value)
    assert "'x'" in str(excinfo.value)


def _page_data() -> dict:
    cur = {
        k: {"shopee": [f"{k}-s"], "tiktok": [f"{k}-t"], "both": [], "shared": [f"{k}-x"]}
        for k in KINDS
    }
    return {
        "platform_view": {
            "current": cur,
            "target": [
                {"module": "ingest/adapters/shopee_connector", "platform": "shopee",
                 "spec": "v7 s6.5 Raw -> facts"},
                {"module": "kernel", "platform": "shared", "spec": "v7 s6.2"},
            ],
        }
    }  # fmt: skip


def test_render_two_column_section():
    html = _render().render_platform(_page_data())
    assert 'id="platform"' in html
    assert "Shopee</th>" in html and "TikTok</th>" in html
    assert "modules-s" in html and "services-t" in html and "routes-x" in html
    assert "ingest/adapters/shopee_connector" in html
    assert "v7 s6.5 Raw -&gt; facts" in html


def test_render_platform_absent_without_data():
    assert _render().render_platform({}) == ""


# ---------------------------------------------------------------- D548 and the tree (PL-d, PL-e)


def _diff_data(n_tables: int = 3) -> dict:
    return {
        "target_diff": {
            "present": True,
            "unclassified_tables": n_tables,
            "counts": dict(
                missing=1, extra=n_tables + 2, wrong_level=0, extra_writers=0, pending=0
            ),
            "missing": {"modules": ["gone_mod"], "tables": []},
            "extra": {
                "modules": ["extra_mod"],
                "tables": [f"orphan_{i}" for i in range(n_tables)],
                "retired_still_exist": ["old_raw"],
            },
            "wrong_level": [],
            "extra_writers": [],
            "pending": [],
        }
    }


def test_unclassified_bucket_is_collapsed_and_apart():
    html = _render().render_target_diff(_diff_data())
    start = html.index('<details id="td-unclassified"')
    bucket = html[start : html.index("</details>", start)]
    assert "<details" in bucket and "open" not in bucket.split(">")[0]
    assert "Not yet classified, waits for the R6 orphan list (3 tables" in bucket
    assert "orphan_0" in bucket and "orphan_2" in bucket
    outside = html[:start] + html[html.index("</details>", start) :]
    assert "orphan_0" not in outside  # the bucket is the only place the 3 tables show
    # the other lists stay visible, not inside any details
    for visible in ("gone_mod", "extra_mod", "old_raw"):
        assert visible in outside
    assert 'id="td-extra-count">5<' in html  # the extra count is unchanged (3 + 2)


def test_tree_section_does_not_depend_on_the_platform_lens():
    mod = _render()
    base = {
        "meta": {"repos": ["r"]},
        "modules": [{"module": "m", "repo": "r", "files": 1, "layer": "", "description": ""}],
        "file_modules": [["a/b.py", "m"]],
        "checks": {"backend_files_without_module": []},
    }
    with_view = {**base, "platform_view": _page_data()["platform_view"]}
    assert mod.render_tree(base) == mod.render_tree(with_view)
    assert mod.render_tree(base)  # not vacuous


def test_partly_tagged_shared_item_reads_touched_by_in_the_middle_band():
    data = _page_data()
    cur = data["platform_view"]["current"]
    cur["tables"]["shared"] = ["shops (touched by Shopee 1/6)"]
    html = _render().render_platform(data)
    assert "shops (touched by Shopee 1/6)" in html


def test_platform_view_labels_partly_tagged_shared(ex, tmp_path):
    view = fixture_data(ex, tmp_path)["platform_view"]["current"]
    assert "ing (touched by TikTok 1/2)" in view["services"]["shared"]
    assert "widgets (touched by Shopee 1/2)" in view["tables"]["shared"]
