"""EG-4 / EG-5 (batch-1228-egress): rotate the real shops the live check reads, and skip the live
check and screen walk when a deploy changes no metric or UI path.

Pure functions only (shop rotation, the path classifier, the skipped job parsing) plus YAML
assertions on the two workflows. Shops here are synthetic ids."""

from __future__ import annotations

import importlib.util
import io
import re
import sys
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
BIN = REPO / "fasttrack" / "bin"
DEPLOY_YML = REPO / ".github" / "workflows" / "fasttrack-deploy.yml"
DAILY_YML = REPO / ".github" / "workflows" / "fasttrack-live-daily.yml"
TAG = "fasttrack-deploy-20261229T0900Z"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


live = _load("eg45_live_check", BIN / "live_check.py")
scope = _load("eg45_live_scope", BIN / "live_scope.py")
state = _load("eg45_state", REPO / "fasttrack" / "state.py")
dw = _load("eg45_deploy_watch", BIN / "deploy_watch.py")


def _rows(real: int, *, sample: int = 1, sandbox: int = 1) -> list[dict[str, str]]:
    rows = []
    for kind, n, k in (("real", real, 1), ("sample", sample, 2), ("sandbox", sandbox, 3)):
        for i in range(n):
            rows.append({"id": f"00000000-0000-4000-8000-{k:02d}{i:010d}", "kind": kind,
                         "platform": "shopee"})  # fmt: skip
    return rows


KINDS = live.discovery_kinds(True)


# ------------------------------------------------------------------ EG-4: rotation
def test_rotation_always_keeps_sample_and_sandbox_and_two_real_shops() -> None:
    rows = _rows(5)
    for n in range(1, 12):
        kept, out = live.rotate_rows(rows, n)
        kinds = sorted(r["kind"] for r in kept)
        assert kinds == ["real", "real", "sample", "sandbox"], n
        assert len(out) == 3 and {r["kind"] for r in out} == {"real"}
        assert {r["id"] for r in kept} | {r["id"] for r in out} == {r["id"] for r in rows}


def test_rotation_covers_every_real_shop_within_ceil_r_over_two_deploys() -> None:
    for real in (3, 4, 5, 6, 7):
        rows = _rows(real)
        reals = {r["id"] for r in rows if r["kind"] == "real"}
        window = -(-real // live.DEFAULT_REAL_PER_DEPLOY)
        for start in range(1, 20):
            seen: set[str] = set()
            for n in range(start, start + window):
                seen |= {r["id"] for r in live.rotate_rows(rows, n)[0] if r["kind"] == "real"}
            assert seen == reals, (real, start)


def test_rotation_is_deterministic_and_independent_of_row_order() -> None:
    rows = _rows(5)
    a = [r["id"] for r in live.rotate_rows(rows, 7)[0]]
    b = [r["id"] for r in live.rotate_rows(list(reversed(rows)), 7)[0]]
    assert sorted(a) == sorted(b)
    assert a == [r["id"] for r in live.rotate_rows(rows, 7)[0]]


def test_rotation_none_or_few_real_shops_checks_everything() -> None:
    rows = _rows(5)
    assert live.rotate_rows(rows, None) == (rows, [])
    small = _rows(2)
    kept, out = live.rotate_rows(small, 9)
    assert len(kept) == 4 and out == []


def test_pick_shops_notes_name_the_rotation_and_what_was_rotated_out() -> None:
    shops, notes = live.pick_shops(_rows(5), KINDS, 50, rotation=3)
    assert len(shops) == 4
    assert shops[0].label.startswith("sample ")  # the screen walk reads index 0
    assert notes[0] == "discovered 7 active shop(s) of kind sample, real, sandbox"
    assert notes[1].startswith("rotation 3: checked 2 of 5 real shop(s); rotated out: ")
    rotated = notes[1].split("rotated out: ")[1].split(", ")
    assert len(rotated) == 3 and all(x.startswith("real ") for x in rotated)
    full, full_notes = live.pick_shops(_rows(5), KINDS, 50)
    assert len(full) == 7 and not any("rotation" in n for n in full_notes)


def test_cli_rotate_needs_all_shops_and_a_positive_number() -> None:
    for argv in (
        ["--shop", "a", "--rotate", "1"],
        ["--all-shops", "--rotate", "-1"],
        ["--all-shops", "--real-per-deploy", "0"],
    ):
        with pytest.raises(SystemExit) as exc:
            live.main(argv)
        assert exc.value.code == 2, argv


# ------------------------------------------------------------------ EG-5: path classifier
@pytest.mark.parametrize(
    "paths",
    [
        ["docs/architecture/x.md"],
        ["tests/unit/test_a.py", "tests/web_owned/test_b.py"],
        ["fasttrack/state.py", "fasttrack/bin/deploy_watch.py", "fasttrack/GLOSSARY.md"],
        ["README.md", "CLAUDE.md"],
    ],
)
def test_only_non_metric_paths_skip(paths: list[str]) -> None:
    run, reason = scope.classify(paths)
    assert run is False
    assert reason == f"no metric or UI path changed ({len(paths)} file(s))"


@pytest.mark.parametrize(
    "path",
    [
        "backend/src/juli_backend/services/metrics/registry.py",
        "backend/src/juli_backend/database/migrations/versions/150_x.py",
        "infra/scripts/deploy.sh",
        "pnpm-lock.yaml",
        "some/unknown/new/path.txt",  # in neither list: an allowlist runs it
        "fasttrack/bin/live_check.py",  # the check itself, though fasttrack/ is allowlisted
        "infra/scripts/live-check-vps.sh",
        "backend/src/juli_backend/README.md",  # *.md is allowlisted, backend/src always runs
        "docs/migrations/note.md",  # a migrations folder always runs
        "backend/alembic/env.py",
    ],
)
def test_any_metric_ui_or_unknown_path_runs(path: str) -> None:
    run, reason = scope.classify(["docs/a.md", path])
    assert run is True
    assert reason == f"metric or UI path changed: {path}"


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/fasttrack-deploy.yml",
        ".github/workflows/fasttrack-pr.yml",
        ".github/CODEOWNERS",
        ".github/actions/x/action.yml",
    ],
)
def test_any_github_path_runs_the_check(path: str) -> None:
    run, reason = scope.classify(["docs/a.md", path])
    assert run is True
    assert reason == f"metric or UI path changed: {path}"


def test_git_changed_sees_both_sides_of_a_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    def git(*a: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *a],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    (tmp_path / "backend/src").mkdir(parents=True)
    (tmp_path / "docs").mkdir()
    body = "".join(f"line {i}\n" for i in range(40))
    (tmp_path / "backend/src/x.py").write_text(body)
    git("add", "-A")
    git("commit", "-qm", "a")
    git("mv", "backend/src/x.py", "docs/x.py")
    git("commit", "-qm", "b")
    monkeypatch.chdir(tmp_path)
    paths = scope.git_changed("HEAD~1", "HEAD")
    assert sorted(paths) == ["backend/src/x.py", "docs/x.py"]
    run, _ = scope.classify(paths)
    assert run is True


def test_an_empty_diff_runs_the_check_because_it_cannot_prove_a_no_op() -> None:
    assert scope.classify([]) == (True, "no changed paths found: running the check")


def test_previous_tag_and_rotation_follow_tag_order() -> None:
    tags = [
        "fasttrack-deploy-20261228T1000Z",
        "fasttrack-deploy-20261228T0900Z-force-backup",
        "fasttrack-deploy-20261229T0900Z",
    ]
    assert scope.previous_tag(tags, "fasttrack-deploy-20261229T0900Z") == (
        "fasttrack-deploy-20261228T1000Z"
    )
    assert scope.previous_tag(tags, "fasttrack-deploy-20261228T0900Z-force-backup") is None
    assert scope.rotation_for(tags, "fasttrack-deploy-20261229T0900Z") == 3
    assert scope.rotation_for(tags, "dispatch-123") is None


def test_scope_main_prints_outputs_and_a_dispatch_runs_in_full(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tags = ["fasttrack-deploy-20261228T1000Z", TAG]
    monkeypatch.setattr(scope, "git_tags", lambda: tags)
    monkeypatch.setattr(scope, "git_changed", lambda base, head: ["docs/a.md", "tests/b.py"])
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(scope, "_api_get", _FakeApi({tags[0]: "success"}))
    out = tmp_path / "gh_output"
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert scope.main(["--head", "a" * 40, "--tag", TAG, "--github-output", str(out)]) == 0
    assert out.read_text().splitlines() == [
        "skip=true",
        f"reason=no metric or UI path changed (2 file(s)) since {tags[0]}",
        "rotation=2",
    ]
    out.write_text("")
    with redirect_stdout(io.StringIO()):
        scope.main(["--head", "a" * 40, "--tag", "dispatch-9", "--github-output", str(out)])
    assert out.read_text().splitlines() == [
        "skip=false",
        "reason=not a deploy tag: full check",
        "rotation=",
    ]


def test_scope_fails_open_when_git_cannot_diff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scope, "git_tags", lambda: ["fasttrack-deploy-20261228T1000Z", TAG])
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(scope, "_api_get", _FakeApi({"fasttrack-deploy-20261228T1000Z": "success"}))

    def boom(base: str, head: str) -> list[str]:
        raise RuntimeError("bad object")

    monkeypatch.setattr(scope, "git_changed", boom)
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert scope.main(["--head", "a" * 40, "--tag", TAG]) == 0
    assert buf.getvalue().splitlines()[0] == "skip=false"
    assert "could not diff" in buf.getvalue().splitlines()[1]


# ------------------------------------------------------------------ diff base = last passing tag
T_A = "fasttrack-deploy-20261228T0900Z"
T_B = "fasttrack-deploy-20261228T1000Z"
T_C = "fasttrack-deploy-20261228T1100Z"
LIVE_NAME = "Live check on the VPS (counts only)"


class _FakeApi:
    """Fake GitHub REST: tag -> live step conclusion ("success", "failure", "skipped"); a tag that
    is not in the map has no run. No network."""

    def __init__(self, live: dict[str, str], *, error: bool = False) -> None:
        self.live = live
        self.error = error
        self.paths: list[str] = []

    def __call__(self, path: str) -> dict[str, Any]:
        self.paths.append(path)
        if self.error:
            raise OSError("api down")
        m = re.search(r"workflows/fasttrack-deploy.yml/runs\?branch=([^&]+)", path)
        if m:
            tag = m.group(1)
            runs = (
                [{"id": abs(hash(tag)) % 10**6, "head_branch": tag, "status": "completed"}]
                if tag in self.live
                else []
            )
            return {"workflow_runs": runs}
        m = re.search(r"/runs/(\d+)/jobs", path)
        assert m, path
        tag = next(t for t in self.live if abs(hash(t)) % 10**6 == int(m.group(1)))
        return {
            "jobs": [
                {"name": "validate", "steps": []},
                {
                    "name": LIVE_NAME,
                    "steps": [
                        {"name": "Unchanged - skipped", "conclusion": "skipped"},
                        {"name": scope.LIVE_STEP, "conclusion": self.live[tag]},
                    ],
                },
            ]
        }


def _decide(
    monkeypatch: pytest.MonkeyPatch,
    tags: list[str],
    changed_by_base: dict[str, list[str]],
    api: Any,
    tag: str = T_B,
) -> tuple[bool, str, int | None]:
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(scope, "git_tags", lambda: tags)
    monkeypatch.setattr(scope, "git_changed", lambda base, head: changed_by_base[base])
    return scope.decide(tag, "a" * 40, api)


@pytest.mark.parametrize("a_live", ["failure", "skipped"])
def test_a_then_b_runs_because_a_backend_change_was_never_live_checked(
    monkeypatch: pytest.MonkeyPatch, a_live: str
) -> None:
    """A (backend change) failed or skipped its live check; B changes only docs/fasttrack. The
    last passing tag is the one BEFORE A, so the diff includes A's backend change: B runs."""
    tags = [T_A, T_B, "fasttrack-deploy-20261228T1200Z"]
    # T_A passed, T_B (backend, live failed/skipped), T_C: only docs
    api = _FakeApi({T_A: "success", T_B: a_live})
    skip, reason, _ = _decide(
        monkeypatch,
        tags,
        {T_A: ["backend/src/x.py", "docs/y.md", "fasttrack/z.py"]},
        api,
        tag="fasttrack-deploy-20261228T1200Z",
    )
    assert skip is False
    assert reason == f"metric or UI path changed: backend/src/x.py since {T_A}"


def test_last_passing_tag_with_only_allowlisted_changes_since_skips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tags = [T_A, T_B, T_C]
    api = _FakeApi({T_A: "success", T_B: "skipped"})
    skip, reason, rotation = _decide(
        monkeypatch, tags, {T_A: ["docs/a.md", "fasttrack/b.py", "tests/c.py"]}, api, tag=T_C
    )
    assert skip is True and rotation == 3
    assert reason.endswith(f"since {T_A}")


def test_the_previous_tag_passing_is_the_base(monkeypatch: pytest.MonkeyPatch) -> None:
    api = _FakeApi({T_A: "success", T_B: "success"})
    skip, _, _ = _decide(monkeypatch, [T_A, T_B, T_C], {T_B: ["docs/a.md"]}, api, tag=T_C)
    assert skip is True


def test_a_failed_lookup_runs_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    skip, reason, _ = _decide(
        monkeypatch, [T_A, T_B], {T_A: ["docs/a.md"]}, _FakeApi({}, error=True)
    )
    assert skip is False and "could not find the last passing live check" in reason


def test_no_passing_tag_found_runs_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    api = _FakeApi({T_A: "failure", T_B: "skipped"})
    skip, reason, _ = _decide(monkeypatch, [T_A, T_B, T_C], {}, api, tag=T_C)
    assert skip is False and "no earlier deploy with a passing live check" in reason


def test_missing_repository_or_token_runs_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    monkeypatch.setattr(scope, "git_tags", lambda: [T_A, T_B])
    monkeypatch.setattr(scope, "git_changed", lambda base, head: ["docs/a.md"])
    skip, reason, _ = scope.decide(T_B, "a" * 40, _FakeApi({T_A: "success"}))
    assert skip is False and "could not find the last passing live check" in reason


# ------------------------------------------------------------------ state: a skipped job
SKIP_LIVE = f"2026-12-29T09:30:00Z LIVE_CHECK tag={TAG} skipped=unchanged - skipped\n"
SKIP_SCREEN = f"2026-12-29T09:31:00Z SCREEN_WALK tag={TAG} skipped=unchanged - skipped\n"


def _jobs(live_c: str = "success", screen_c: str = "success") -> dict[str, Any]:
    return {
        "jobs": [
            {"id": 11, "name": "Deploy to the VPS", "conclusion": "success"},
            {"id": 12, "name": "Live check on the VPS (counts only)", "conclusion": live_c},
            {"id": 13, "name": "Screen walk on the VPS (counts only)", "conclusion": screen_c},
        ]
    }


def test_run_live_jobs_reads_a_skipped_job_as_skipped_not_as_a_pass() -> None:
    logs = {12: SKIP_LIVE, 13: SKIP_SCREEN}
    info = state.run_live_jobs(
        9,
        get_json=lambda p: _jobs(),
        get_text=lambda p: logs[int(p.split("/jobs/")[1].split("/")[0])],
    )
    assert info == {
        "deploy": "success",
        "live_job": "skipped",
        "live": None,
        "screen_job": "skipped",
        "screen": None,
    }


def test_a_real_counts_line_is_still_a_success_with_numbers() -> None:
    line = f"LIVE_CHECK tag={TAG} shops=4 metrics=16 new=0 pre_existing=1 unverifiable=2\n"
    info = state.run_live_jobs(9, get_json=lambda p: _jobs("success", "skipped"),
                               get_text=lambda p: line)  # fmt: skip
    assert info["live_job"] == "success"
    assert info["live"] == {"tag": TAG, "shops": 4, "metrics": 16, "new": 0, "pre": 1,
                            "unverifiable": 2}  # fmt: skip
    assert info["screen_job"] == "skipped"  # a job skipped by GitHub itself stays "skipped"


def test_deploy_watch_prints_a_skipped_check_as_skipped(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    info = {"deploy": "success", "live_job": "skipped", "live": None, "screen_job": "skipped",
            "screen": None}  # fmt: skip
    monkeypatch.setattr(dw.state, "run_live_jobs", lambda *a, **k: info)
    monkeypatch.setattr(dw.state, "apply_run_info", lambda st, tag, i, run: [])

    class Lock:
        def __enter__(self) -> dict[str, Any]:
            return {}

        def __exit__(self, *a: Any) -> None:
            return None

    monkeypatch.setattr(dw.state, "locked_state", lambda: Lock())
    dw.record_live(TAG, 9)
    out = capsys.readouterr().out
    assert "live-check job: skipped (unchanged - skipped, no live numbers read)" in out
    assert "screen-walk job: skipped (unchanged - skipped, no live numbers read)" in out
    assert "no LIVE_CHECK line" not in out


def _tag_rec(name: str, **extra: Any) -> dict[str, Any]:
    return {"tag": name, "sha": "a" * 40, "at": "2026-12-29T09:00:00Z", "conclusion": "success",
            "run_id": 1, "deploy_conclusion": "success", **extra}  # fmt: skip


def test_live_gate_does_not_demand_a_result_for_a_skipped_tag_and_looks_one_tag_back() -> None:
    old = "fasttrack-deploy-20261228T0900Z"
    bad = {"new": 2, "pre": 0, "metrics": 16, "run_id": 3}
    st = {"tags": [_tag_rec(old, live_job="failure", live=bad),
                   _tag_rec(TAG, live_job="skipped", live=None)]}  # fmt: skip
    problems, _notes = state.live_gate(st, now_ts=state.dt.datetime(2026, 12, 30,
                                       tzinfo=state.dt.timezone.utc))  # fmt: skip
    assert len(problems) == 1 and old in problems[0] and "2 NEW live mismatch" in problems[0]
    ok = {"tags": [_tag_rec(old, live_job="success", live={"new": 0, "pre": 0, "metrics": 16}),
                   _tag_rec(TAG, live_job="skipped", live=None)]}  # fmt: skip
    problems, notes = state.live_gate(ok, now_ts=state.dt.datetime(2026, 12, 30,
                                      tzinfo=state.dt.timezone.utc))  # fmt: skip
    assert problems == []
    assert notes == [f"live gate: {old} live result new 0 (metrics 16)"]


def test_live_gate_with_only_skipped_tags_has_no_problem() -> None:
    st = {"tags": [_tag_rec(TAG, live_job="skipped", live=None)]}
    problems, notes = state.live_gate(st, now_ts=state.dt.datetime(2026, 12, 30,
                                      tzinfo=state.dt.timezone.utc))  # fmt: skip
    assert problems == []
    assert notes == ["live gate: only skipped (unchanged) live checks in the last tags"]


# ------------------------------------------------------------------ the deploy workflow
@pytest.fixture(scope="module")
def deploy_wf() -> dict[str, Any]:
    return yaml.safe_load(DEPLOY_YML.read_text(encoding="utf-8"))


def test_scope_job_runs_the_classifier_with_full_history_after_the_deploy(
    deploy_wf: dict[str, Any],
) -> None:
    job = deploy_wf["jobs"]["live-scope"]
    assert job["needs"] == ["validate", "deploy"]
    assert job["if"] == "${{ !cancelled() && needs.deploy.result == 'success' }}"
    assert set(job["outputs"]) == {"skip", "reason", "rotation"}
    checkout = job["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["fetch-depth"] == 0 and checkout["with"]["fetch-tags"] is True
    run = next(s for s in job["steps"] if s.get("id") == "scope")["run"]
    assert "python3 fasttrack/bin/live_scope.py" in run and "--github-output" in run


@pytest.mark.parametrize(
    ("name", "mode", "word", "needs"),
    [
        ("live-check", "live", "LIVE_CHECK", ["validate", "deploy", "live-scope"]),
        (
            "screen-walk",
            "screen",
            "SCREEN_WALK",
            ["validate", "deploy", "live-check", "live-scope"],
        ),
    ],
)
def test_live_jobs_log_unchanged_skipped_and_otherwise_run_the_vps_script(
    deploy_wf: dict[str, Any], name: str, mode: str, word: str, needs: list[str]
) -> None:
    job = deploy_wf["jobs"][name]
    assert job["needs"] == needs
    assert job["if"] == "${{ !cancelled() && needs.deploy.result == 'success' }}"
    skip_step, ssh = job["steps"]
    # the skip decision: only the explicit string "true" skips; a failed scope job fails open
    assert skip_step["if"] == "${{ needs.live-scope.outputs.skip == 'true' }}"
    assert ssh["if"] == "${{ needs.live-scope.outputs.skip != 'true' }}"
    assert f'echo "{word} tag=${{TAG}} skipped=unchanged - skipped"' in skip_step["run"]
    assert ssh["uses"] == "appleboy/ssh-action@v1.2.5"
    assert ssh["with"]["envs"] == "SHA,TAG,ROTATION"
    assert ssh["env"]["ROTATION"] == "${{ needs.live-scope.outputs.rotation }}"
    assert ssh["with"]["script"] == (
        f'bash "${{HOME}}/Juli-AI-v2/infra/scripts/live-check-vps.sh" {mode} "${{TAG}}" '
        '"${SHA}" "${ROTATION}"'
    )


def test_the_skip_line_is_what_state_parses() -> None:
    wf = DEPLOY_YML.read_text(encoding="utf-8")
    for word in ("LIVE_CHECK", "SCREEN_WALK"):
        assert re.search(rf"{word} tag=.* skipped=unchanged - skipped", wf)
        assert state.parse_skipped_line(f"{word} tag={TAG} skipped=unchanged - skipped") is True
    assert state.parse_skipped_line("LIVE_CHECK tag=x shops=2 metrics=1 new=0") is False


# ------------------------------------------------------------------ the daily forced run
def test_daily_workflow_runs_the_full_check_and_walk_on_a_schedule() -> None:
    wf = yaml.safe_load(DAILY_YML.read_text(encoding="utf-8"))
    on = wf.get("on") or wf[True]  # PyYAML reads a bare `on` key as True
    assert len(on["schedule"]) == 1
    assert re.fullmatch(r"\d{1,2} \d{1,2} \* \* \*", on["schedule"][0]["cron"])  # once a day
    assert "workflow_dispatch" in on
    jobs = wf["jobs"]
    assert set(jobs) == {"live-check", "screen-walk"}
    assert jobs["screen-walk"]["needs"] == "live-check"
    assert jobs["screen-walk"]["if"] == "${{ !cancelled() }}"
    for mode, job in (("live", jobs["live-check"]), ("screen", jobs["screen-walk"])):
        assert job["environment"] == "production"
        script = job["steps"][0]["with"]["script"]
        # a full run: no rotation argument, the live release's own sha, one daily tag per day
        assert script == (
            'bash "${HOME}/Juli-AI-v2/infra/scripts/live-check-vps.sh" '
            f'{mode} "daily-$(date -u +%Y%m%d)" current'
        )
    assert wf["concurrency"]["cancel-in-progress"] is False


def test_allowlist_and_always_run_sides_are_both_explicit() -> None:
    assert scope.is_skippable("docs/a/b.txt") and scope.is_skippable("fasttrack/state.py")
    assert scope.is_skippable("tests/unit/x.py") and scope.is_skippable("design/a.md")
    assert not scope.is_skippable(".github/workflows/a.yml")
    assert not scope.is_skippable("fasttrack/bin/live_check.py")
    assert not scope.is_skippable("brand_new_dir/file.py")


# ------------------------------------------------------------------ skipped is never passed
def _state_with_ready_slice() -> dict[str, Any]:
    return {
        "tags": [_tag_rec(TAG)],
        "slices": {"b/s1": {"state": "ready"}},
        "items": [],
        "events": [],
        "batches": {},
    }


def test_a_skipped_run_records_no_live_evidence_and_leaves_ready_slices_ready() -> None:
    st = _state_with_ready_slice()
    info = {"deploy": "success", "live_job": "skipped", "live": None, "screen_job": "skipped",
            "screen": None}  # fmt: skip
    lines = state.apply_run_info(st, TAG, info, 9)
    assert lines == []
    assert st["tags"][0]["live_job"] == "skipped"
    assert st["tags"][0].get("live") is None
    assert st["slices"]["b/s1"] == {"state": "ready"}  # no live_evidence, not done


def test_done_refuses_a_tag_whose_live_check_was_skipped() -> None:
    t = _tag_rec(TAG, live_job="skipped")
    assert state.skipped_live_problem(t) == (
        f"tag {TAG} live check was skipped (unchanged - skipped): no live numbers were read, so "
        "the LIVE row cannot cite it; cite a later tag with a live result, or the daily full run"
    )
    assert state.skipped_live_problem(_tag_rec(TAG, live_job="success")) is None
    assert state.skipped_live_problem(_tag_rec(TAG)) is None


def test_the_scope_job_hands_the_api_token_and_repo_to_live_scope(
    deploy_wf: dict[str, Any],
) -> None:
    """The diff base is the last passing live-check tag (from the API), not the previous tag."""
    job = deploy_wf["jobs"]["live-scope"]
    step = next(s for s in job["steps"] if s.get("id") == "scope")
    assert step["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
    assert step["env"]["GITHUB_REPOSITORY"] == "${{ github.repository }}"
    assert deploy_wf["permissions"]["actions"] == "read"
    src = Path(scope.__file__).read_text(encoding="utf-8")
    assert "last_passing_tag(" in src and "previous_tag(tags, tag)" in src
    assert "git_changed(prev, head)" not in src


def test_live_scope_step_and_job_names_match_the_deploy_workflow(
    deploy_wf: dict[str, Any],
) -> None:
    job = deploy_wf["jobs"]["live-check"]
    assert job["name"].startswith(scope.LIVE_JOB_PREFIX)
    assert scope.LIVE_STEP in [s.get("name") for s in job["steps"]]


# ------------------------------------------------------------------ GAP-live-check-real-shop
def test_rotation_with_data_runs_over_the_real_shops_with_data_only() -> None:
    rows = _rows(7)
    real_ids = [r["id"] for r in rows if r["kind"] == "real"]
    with_data = set(real_ids[:2])  # 2 of 7 real shops have orders in the window
    for n in range(0, 9):
        kept, out = live.rotate_rows(rows, n, 2, with_data)
        assert {r["id"] for r in kept if r["kind"] == "real"} == with_data, n
        assert out == []  # no more shops with data than per: nothing rotated out
    three = set(real_ids[:3])
    seen: set[str] = set()
    for n in range(0, 2):  # ceil(3 / 2) deploys cover every shop with data
        kept, _out = live.rotate_rows(rows, n, 2, three)
        picked = {r["id"] for r in kept if r["kind"] == "real"}
        assert len(picked) == 2 and picked <= three
        seen |= picked
    assert seen == three
    assert live.rotate_rows(rows, None, 2, with_data) == (rows, [])  # manual run: every shop


def test_pick_shops_notes_the_real_shops_without_data() -> None:
    rows = _rows(3)
    real_ids = [r["id"] for r in rows if r["kind"] == "real"]
    shops, notes = live.pick_shops(rows, KINDS, 50, rotation=1, per=2, with_data={real_ids[0]})
    assert [s.kind for s in shops] == ["sample", "real", "sandbox"]
    assert notes[1].startswith("no data in window (not rotated in): real ")
    assert len(notes[1].split(": ", 1)[1].split(", ")) == 2


def test_built_end_takes_the_latest_built_day_and_refuses_a_stuck_chain() -> None:
    from datetime import date

    y = date(2026, 12, 30)
    assert live.built_end(date(2026, 12, 30), y) == y
    assert live.built_end(date(2026, 12, 29), y) == date(2026, 12, 29)  # before the chain
    assert live.built_end(date(2026, 12, 28), y) == date(2026, 12, 28)  # 2 days: still fine
    for stale in (date(2026, 12, 27), None):
        with pytest.raises(live.ChainStale, match="the chain is stuck"):
            live.built_end(stale, y)


@pytest.mark.parametrize(
    ("live_line", "error", "expected"),
    [
        ({"tag": TAG, "shops": 4, "metrics": 16, "new": 0, "pre": 0, "unverifiable": 0}, None,
         "(metrics 16 new 0 pre-existing 0 unverifiable 0)"),
        ({"tag": TAG, "shops": 4, "metrics": 16, "new": 0, "pre": 0, "unverifiable": 0,
          "real": 1}, None, "(metrics 16 new 0 pre-existing 0 unverifiable 0 real 1)"),
        (None, "no-real-shop-comparable",
         "(error=no-real-shop-comparable: no live result recorded)"),
    ],
)  # fmt: skip
def test_deploy_watch_prints_the_real_count_and_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    live_line: dict[str, Any] | None,
    error: str | None,
    expected: str,
) -> None:
    info = {"deploy": "success", "live_job": "success" if live_line else "failure",
            "live": live_line, "live_error": error, "screen_job": "success",
            "screen": None}  # fmt: skip
    monkeypatch.setattr(dw.state, "run_live_jobs", lambda *a, **k: info)
    monkeypatch.setattr(dw.state, "apply_run_info", lambda st, tag, i, run: [])

    class Lock:
        def __enter__(self) -> dict[str, Any]:
            return {}

        def __exit__(self, *a: Any) -> None:
            return None

    monkeypatch.setattr(dw.state, "locked_state", lambda: Lock())
    dw.record_live(TAG, 9)
    assert expected in capsys.readouterr().out


def test_real_counts_only_a_real_shop_with_a_compared_metric() -> None:
    """Verify F2: a real shop whose every metric is withheld / unverifiable / empty is not a
    comparison and must not satisfy real >= 1."""
    from decimal import Decimal

    def check(status: str, api: Any = None, sql: Any = None) -> Any:
        return live.Check("gmv", "GMV", api, sql, status)

    withheld = live.ShopResult(
        "real a", [check(live.WITHHELD, sql=Decimal(5)), check(live.UNVERIFIABLE)], real=True
    )
    empty = live.ShopResult("real b", [check(live.OK)], real=True)  # both empty
    skipped = live.ShopResult("real c", skipped=live.SKIPPED_NO_DATA, real=True)
    sample = live.ShopResult("sample", [check(live.OK, Decimal(1), Decimal(1))])
    assert live.counts([sample, withheld, empty, skipped])["real"] == 0
    seen = live.ShopResult("real d", [check(live.MISMATCH, Decimal(2), Decimal(1))], real=True)
    assert live.counts([sample, withheld, seen])["real"] == 1
