"""ETL-V5 (V5-a): the target file, its snapshot and sync_target.py.

The snapshot docs/architecture/generated/target.snapshot.toml is the copy the extractor reads (CI
has no workspace repo), so the content checks parse the snapshot; the sync checks use temp files.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SNAPSHOT = REPO / "docs/architecture/generated/target.snapshot.toml"
HEADER = "# generated from design/architecture/target.toml, do not edit"
LEVELS = ["X", "L0", "L1", "L1b", "L2", "L3", "L4", "L5a", "L5b", "L6"]


def _load_sync():
    spec = importlib.util.spec_from_file_location(
        "arch_sync_target", REPO / "scripts/arch/sync_target.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["arch_sync_target"] = mod
    spec.loader.exec_module(mod)
    return mod


def _target() -> dict:
    return tomllib.loads(SNAPSHOT.read_text(encoding="utf-8"))


def _current_modules() -> list[str]:
    cfg = tomllib.loads((REPO / "architecture.toml").read_text(encoding="utf-8"))
    return sorted(cfg["module"])


def test_snapshot_has_the_generated_header():
    first = SNAPSHOT.read_text(encoding="utf-8").splitlines()[0]
    assert first == HEADER


def test_ten_levels_in_order():
    assert _target()["levels"] == LEVELS


def test_every_target_module_has_a_valid_level_and_spec_row():
    mods = _target()["module"]
    assert mods
    for name, body in mods.items():
        assert body["level"] in LEVELS, name
        assert body["spec"], name


def test_each_current_module_maps_to_at_least_one_target():
    t = _target()
    current = _current_modules()
    assert len(current) == 19
    for m in current:
        assert t["map"].get(m), m
    assert set(t["map"]) == set(current)


def test_map_targets_are_modules_or_pseudo_targets():
    t = _target()
    pseudo = {"archive"} | {x for v in t["map"].values() for x in v if x.startswith("repo:")}
    for cur, targets in t["map"].items():
        for x in targets:
            assert x in t["module"] or x in pseudo, (cur, x)


def test_every_table_has_exactly_one_writer_that_is_a_module_at_its_level():
    t = _target()
    assert t["table"]
    for name, body in t["table"].items():
        writer = body["writer"]
        assert isinstance(writer, str) and writer in t["module"], name
        assert body["level"] == t["module"][writer]["level"], name
        assert body["spec"], name


def test_retire_and_pending_rows_cite_a_spec_row_and_do_not_overlap_tables():
    t = _target()
    assert t["retire"] and t["pending"]
    for section in ("retire", "pending"):
        for name, body in t[section].items():
            assert body["spec"], (section, name)
    assert not set(t["table"]) & set(t["retire"])


def test_sync_writes_header_plus_body_and_check_passes(tmp_path):
    sync = _load_sync()
    src = tmp_path / "target.toml"
    dst = tmp_path / "snap.toml"
    src.write_text('levels = ["X"]\n', encoding="utf-8")
    sync.sync(src, dst)
    text = dst.read_text(encoding="utf-8")
    assert text == HEADER + "\n" + 'levels = ["X"]\n'
    assert sync.check(src, dst) == 0


def test_check_fails_when_the_snapshot_differs(tmp_path):
    sync = _load_sync()
    src = tmp_path / "target.toml"
    dst = tmp_path / "snap.toml"
    src.write_text('levels = ["X"]\n', encoding="utf-8")
    sync.sync(src, dst)
    src.write_text('levels = ["X", "L0"]\n', encoding="utf-8")
    assert sync.check(src, dst) == 1


def test_check_is_ok_with_a_note_when_the_workspace_file_is_absent(tmp_path, capsys):
    sync = _load_sync()
    assert sync.check(tmp_path / "missing.toml", tmp_path / "snap.toml") == 0
    assert "absent" in capsys.readouterr().out


def test_snapshot_matches_the_workspace_file_when_it_exists():
    sync = _load_sync()
    src = sync.find_source(REPO)
    if src is None:
        assert sync.check(REPO / "nope.toml", SNAPSHOT) == 0  # CI: nothing to compare
        return
    assert sync.check(src, SNAPSHOT) == 0


def test_cli_check_exits_zero_on_the_committed_snapshot():
    out = subprocess.run(
        [sys.executable, str(REPO / "scripts/arch/sync_target.py"), "--check"],
        capture_output=True,
        text=True,
        cwd=REPO,
    )
    assert out.returncode == 0, out.stdout + out.stderr


def test_each_module_sits_in_the_repo_its_target_names():
    """architecture.toml ``repo`` agrees with the target map (D440 split): a module mapped only to
    ``repo:<name>`` sits in that repo, one mapped only to target modules in juli-backend, one
    mapped only to ``archive`` in archive (repo-plumbing t3: exports was juli-web, the target is
    L6 backend)."""
    current = tomllib.loads((REPO / "architecture.toml").read_text("utf-8"))["module"]
    target_map = tomllib.loads(SNAPSHOT.read_text("utf-8"))["map"]
    wrong = {}
    for name, mod in current.items():
        targets = target_map[name]
        repos = {x.removeprefix("repo:") for x in targets if x.startswith("repo:")}
        modules = [x for x in targets if not x.startswith("repo:") and x != "archive"]
        if repos and modules:
            allowed = repos | {"juli-backend"}
        elif repos:
            allowed = repos
        elif modules:
            allowed = {"juli-backend"}
        else:
            allowed = {"archive"}
        if mod["repo"] not in allowed:
            wrong[name] = (mod["repo"], sorted(allowed))
    assert wrong == {}
