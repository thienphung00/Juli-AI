"""JULI_WORK_DIR paths helper and the tools that read it (batch-1217 T1). No network."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


paths = _load("t1_paths", REPO / "fasttrack" / "paths.py")
capture_cache = _load("t1_capture_cache", REPO / "fasttrack" / "bin" / "capture_cache.py")
brief_rules = _load("t1_brief_rules", REPO / "fasttrack" / "bin" / "brief_rules.py")


def test_work_dir_env_set(tmp_path, monkeypatch):
    monkeypatch.setenv("JULI_WORK_DIR", str(tmp_path / "w"))
    assert paths.work_dir() == tmp_path / "w"
    assert paths.tool_dir("captures") == tmp_path / "w" / "_tools" / "captures"
    assert paths.batch_dir("fasttrack/batch-x") == tmp_path / "w" / "batch-x"
    assert paths.batch_dir("batch-y") == tmp_path / "w" / "batch-y"


def test_work_dir_env_unset_default(monkeypatch):
    monkeypatch.delenv("JULI_WORK_DIR", raising=False)
    assert paths.work_dir() == Path.home() / "Juli-AI-v2" / "work"


def test_work_dir_expands_user(monkeypatch):
    monkeypatch.setenv("JULI_WORK_DIR", "~/somewhere")
    assert paths.work_dir() == Path.home() / "somewhere"


def test_capture_cache_root_uses_work_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("JULI_CAPTURE_DIR", raising=False)
    monkeypatch.setenv("JULI_WORK_DIR", str(tmp_path))
    assert capture_cache.cache_root() == tmp_path / "_tools" / "captures"


def test_juli_capture_dir_still_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("JULI_WORK_DIR", str(tmp_path / "w"))
    monkeypatch.setenv("JULI_CAPTURE_DIR", str(tmp_path / "explicit"))
    assert capture_cache.cache_root() == tmp_path / "explicit"


def test_legacy_only_capture_still_hits(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy"
    monkeypatch.setattr(capture_cache.paths, "LEGACY_CAPTURES_DIR", legacy)
    monkeypatch.delenv("JULI_CAPTURE_DIR", raising=False)
    monkeypatch.setenv("JULI_WORK_DIR", str(tmp_path / "w"))
    src = tmp_path / "page.html"
    src.write_text("x")
    capture_cache.put("Old Key", [src], root=legacy)
    hit = capture_cache.get("Old Key")
    assert hit == legacy / "old-key"
    # a new write goes to the new folder, which then wins
    capture_cache.put("Old Key", [src])
    assert capture_cache.get("Old Key") == tmp_path / "w" / "_tools" / "captures" / "old-key"
    assert capture_cache.get("missing") is None


def test_explicit_capture_dir_gets_no_legacy_fallback(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy"
    monkeypatch.setattr(capture_cache.paths, "LEGACY_CAPTURES_DIR", legacy)
    monkeypatch.setenv("JULI_CAPTURE_DIR", str(tmp_path / "explicit"))
    src = tmp_path / "p.html"
    src.write_text("x")
    capture_cache.put("k", [src], root=legacy)
    assert capture_cache.get("k") is None


def test_shape_probe_default_out_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("JULI_WORK_DIR", str(tmp_path))
    sp = _load("t1_shape_probe", REPO / "fasttrack" / "bin" / "shape_probe.py")
    assert sp.default_out_dir() == tmp_path / "_tools" / "shape-probes"


def test_screen_row_points_at_work_dir():
    row = brief_rules.screen_row()
    assert "fasttrack-notes" not in row
    assert "work/<batch>/evidence/" in row


def test_no_hardcoded_fasttrack_notes_in_bin():
    for f in (REPO / "fasttrack" / "bin").glob("*.py"):
        for line in f.read_text().splitlines():
            if "fasttrack-notes" in line:
                assert "legacy" in line.lower(), f"{f.name}: {line}"
