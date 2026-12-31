"""The GitHub repo the pipeline tools talk to comes from one resolver (fasttrack/github_repo.py).

No network: the HTTP getters are replaced by recorders.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEFAULT = "thienphung00/Juli-AI"


def _load(name: str, rel: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


gh = _load("t1_github_repo", "fasttrack/github_repo.py")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("JULI_GITHUB_REPO", raising=False)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)


def test_default_is_unchanged():
    assert gh.resolve_repo() == DEFAULT == gh.DEFAULT_REPO


def test_precedence(monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/gh-env")
    assert gh.resolve_repo() == "o/gh-env"
    monkeypatch.setenv("JULI_GITHUB_REPO", "o/juli-env")
    assert gh.resolve_repo() == "o/juli-env"
    assert gh.resolve_repo("o/arg") == "o/arg"


@pytest.mark.parametrize("bad", ["x", "a/b/c", "a b/c", "/c", "a/", "a/b;rm", "a/b\n"])
def test_invalid_refused(bad, monkeypatch):
    with pytest.raises(ValueError, match="owner/name") as arg_err:
        gh.resolve_repo(bad)
    assert "--repo" in str(arg_err.value)
    monkeypatch.setenv("JULI_GITHUB_REPO", bad)
    with pytest.raises(ValueError, match="JULI_GITHUB_REPO") as env_err:
        gh.resolve_repo()
    assert "owner/name" in str(env_err.value)


def test_state_repo_resolves_at_import(monkeypatch):
    assert _load("t1_state_default", "fasttrack/state.py").REPO == DEFAULT
    monkeypatch.setenv("JULI_GITHUB_REPO", "acme/split")
    state = _load("t1_state_env", "fasttrack/state.py")
    assert state.REPO == "acme/split"
    seen: list[str] = []
    monkeypatch.setattr(
        state.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, "git@github.com:acme/split.git\n", ""),
    )
    seen.append("ok" if state.origin_is_repo() else "no")
    assert seen == ["ok"]


def _gate_status(monkeypatch):
    mod = _load("t1_gate_status", "fasttrack/gate_status.py")
    calls: dict[str, str] = {}
    monkeypatch.setattr(mod, "_github_get", lambda: lambda path: {})
    monkeypatch.setattr(mod, "resolve_tree", lambda *a, **k: "t" * 40)
    monkeypatch.setattr(mod, "gate", lambda *a, **k: (False, []))

    def ci_gate(tree, get, repo, read_record=None):
        calls["ci_gate"] = repo
        return False, "x"

    def deploy_gate_mode(tree, get, repo, read_record=None):
        calls["deploy"] = repo
        return "none", "x"

    def dispatch_check(pr, sha, get, repo, **k):
        calls["dispatch"] = repo
        return True, "x"

    monkeypatch.setattr(mod, "ci_gate", ci_gate)
    monkeypatch.setattr(mod, "deploy_gate_mode", deploy_gate_mode)
    monkeypatch.setattr(mod, "dispatch_check", dispatch_check)
    return mod, calls


def test_gate_status_repo_from_resolver(monkeypatch, capsys):
    mod, calls = _gate_status(monkeypatch)
    mod.main(["HEAD"])
    mod.main(["HEAD", "--ci-only"])
    mod.main(["HEAD", "--pr", "1", "--dispatch-check"])
    assert calls == {"ci_gate": DEFAULT, "deploy": DEFAULT, "dispatch": DEFAULT}
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/gh-env")
    mod.main(["HEAD", "--ci-only"])
    assert calls["deploy"] == "o/gh-env"
    mod.main(["HEAD", "--repo", "o/arg"])
    mod.main(["HEAD", "--pr", "1", "--dispatch-check", "--repo", "o/arg"])
    assert calls["ci_gate"] == calls["dispatch"] == "o/arg"
    capsys.readouterr()
    assert mod.main(["HEAD", "--repo", "bad"]) == 2
    assert "owner/name" in capsys.readouterr().err


def test_update_test_durations_repo_from_resolver(monkeypatch):
    mod = _load("t1_update_durations", "fasttrack/bin/update_test_durations.py")
    assert mod.REPO == DEFAULT
    urls: list[str] = []
    monkeypatch.setattr(mod, "_token", lambda: "tok")
    monkeypatch.setattr(mod, "_get", lambda url, tok: (urls.append(url), b'{"artifacts": []}')[1])
    with pytest.raises(SystemExit, match="no junit-unit"):
        mod.junit_from_run(1, Path("."))
    assert "/repos/" + DEFAULT + "/" in urls[-1]

    seen: list[str | None] = []

    def fake_run(run_id, dest, repo=None):
        seen.append(repo)
        return []

    monkeypatch.setattr(mod, "junit_from_run", fake_run)
    monkeypatch.setattr(mod, "durations_from_junit", lambda *a, **k: {})
    mod.main(["--run", "5"])
    monkeypatch.setenv("JULI_GITHUB_REPO", "acme/split")
    mod.main(["--run", "5"])
    mod.main(["--run", "5", "--repo", "o/arg"])
    assert seen == [DEFAULT, "acme/split", "o/arg"]
    with pytest.raises(SystemExit):
        mod.main(["--run", "5", "--repo", "bad"])
