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
        "apps/demo/src/app/page.tsx",
        "apps/landing/package.json",
        "packages/ui/src/button.tsx",
        "infra/scripts/deploy.sh",
        "pnpm-lock.yaml",
        "some/unknown/new/path.txt",  # in neither list: an allowlist runs it
        "fasttrack/bin/live_check.py",  # the check itself, though fasttrack/ is allowlisted
        "infra/scripts/live-check-vps.sh",
        "backend/src/juli_backend/README.md",  # *.md is allowlisted, backend/src always runs
        "apps/demo/README.md",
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
    out = tmp_path / "gh_output"
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert scope.main(["--head", "a" * 40, "--tag", TAG, "--github-output", str(out)]) == 0
    assert out.read_text().splitlines() == [
        "skip=true",
        "reason=no metric or UI path changed (2 file(s))",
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

    def boom(base: str, head: str) -> list[str]:
        raise RuntimeError("bad object")

    monkeypatch.setattr(scope, "git_changed", boom)
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert scope.main(["--head", "a" * 40, "--tag", TAG]) == 0
    assert buf.getvalue().splitlines()[0] == "skip=false"
    assert "could not diff" in buf.getvalue().splitlines()[1]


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
