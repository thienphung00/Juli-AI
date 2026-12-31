#!/usr/bin/env python3
"""fasttrack/gate_status.py <tree-or-commit> [--no-ci] — is the deploy gate complete for this tree?

The gate is complete when EITHER source says so (phase 2, owner 2026-11-17; W52 train 2026-12-08):

  ci     the artifact fasttrack-gate-<tree>, uploaded by the `gate` job of the FULL gate
         (.github/workflows/fasttrack-gate.yml), which runs only when heads, frontend, static,
         unit (8 shards) and check (8 shards, throwaway Postgres) all passed on that tree, from:
           - a deploy-train run (.github/workflows/fasttrack-train.yml, schedule or
             workflow_dispatch, on fasttrack/optimize-product). The run's own conclusion is not
             used: a train that bisected concludes failure while the set it shipped passed, and
             the deploy reads the gate while the train is still finishing;
           - a dispatch of fasttrack-gate.yml on fasttrack/optimize-product (urgent single PR),
             concluded success;
           - transition: an old full fasttrack-pr.yml pull_request run, concluded success.
         Runs from forks or from another branch's copy of these workflows never count.
  local  <state dir>/predeploy/<tree>/job-<name>.json written by fasttrack/predeploy.sh:
         every gate job PASS, not --fast, from a clean tree that contained the deploy tip.

Keyed by TREE, so a merge commit whose tree equals the tested PR merge commit is covered.
--no-ci skips the GitHub lookup (predeploy.sh uses it for its local verdict).
Exit 0 = valid for a tag, 1 = not, 2 = the sha is not in this clone.

A sha this clone does not have (a PR merge commit lives only on refs/pull/N/merge) is never
used as a tree key: that looked up fasttrack-gate-<commit sha>, which never exists, and printed
a false "ci MISSING" (#2443; ETL v7 §11.2 P2-gate-status-merge-sha). With --pr N the merge ref
is fetched first; without it the sha is refused with the fetch to run.

Trust: a same-repo branch with push access can forge a gate artifact through a modified
fasttrack-pr.yml (the transition source). Train and dispatched-gate runs count only from the deploy
branch's own copy of those workflows (head_branch == fasttrack/optimize-product). Accepted, because push access can already change the deploy workflow itself;
the mitigation is owner-only branch protection / CODEOWNERS on .github/workflows.

--ci-only [--github-output FILE] is the deploy workflow's decision (W50 A9): it asks GitHub only
(the runner has no local records) with GITHUB_TOKEN (needs `permissions: actions: read`) and
writes ``gate=valid|none`` and ``tree=<tree>`` to FILE ($GITHUB_OUTPUT). ``valid`` lets the deploy
skip its test jobs; anything else, including a tree with no PR artifact (a hotfix tagged straight
from a batch branch) and any API error, is ``none`` and runs the full gate. Always exits 0.
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from github_repo import resolve_repo  # noqa: E402

GATE_JOBS = ("heads", "frontend", "static", "unit", "check")
PR_WORKFLOW = ".github/workflows/fasttrack-pr.yml"
TRAIN_WORKFLOW = ".github/workflows/fasttrack-train.yml"
GATE_WORKFLOW = ".github/workflows/fasttrack-gate.yml"
DEPLOY_BRANCH = "fasttrack/optimize-product"
ARTIFACT_PREFIX = "fasttrack-gate-"
FAST_PREFIX = "fasttrack-fast-"  # W52 T2: the fast PR check's record (state.py ready)


LANE_JOBS = ("frontend", "unit", "check")  # the lanes fasttrack/ci_lanes.py may skip
ALWAYS_JOBS = ("heads", "static", "guards", "gitleaks")  # never skipped (GAP-tp2-tree)


def lanes_verdict(record: dict[str, Any]) -> tuple[bool, str]:
    """(ok, detail) for a gate record's ``lanes``. A lane counts when it succeeded, or when it was
    skipped and the classifier decided it (decided_by == "classifier" with a reason); the reason is
    echoed so the record stays honest. Any other skip, failure or missing lane is not valid. A record
    without ``lanes`` predates lane skipping: all jobs ran (five then; eight since D816), so it stands."""
    lanes = record.get("lanes")
    if lanes is None:
        return True, "all jobs ran (no lane record)"
    skipped: list[str] = []
    for job in (*ALWAYS_JOBS, *LANE_JOBS):
        lane = lanes.get(job) or {}
        result = lane.get("result")
        if result == "success":
            continue
        if (
            job in LANE_JOBS
            and result == "skipped"
            and lane.get("decided_by") == "classifier"
            and lane.get("reason")
        ):
            skipped.append(f"{job}: {lane['reason']}")
            continue
        return (
            False,
            f"NOT valid — lane {job} is {result or 'missing'} without a classifier decision",
        )
    return True, ("skipped by scope: " + "; ".join(skipped)) if skipped else "all lanes ran"


def _github_record_reader(repo: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Reads gate.json out of an artifact zip (curl + the token; raises on any failure)."""

    def read(art: dict[str, Any]) -> dict[str, Any]:
        import io
        import zipfile

        token = (
            os.environ.get("GITHUB_TOKEN")
            or subprocess.run(
                ["gh", "auth", "token"], capture_output=True, text=True
            ).stdout.strip()
        )
        cmd = [
            "curl", "-sS", "-f", "-L", "-H", f"Authorization: Bearer {token}",
            f"https://api.github.com/repos/{repo}/actions/artifacts/{art['id']}/zip",
        ]  # fmt: skip
        out = subprocess.run(cmd, capture_output=True, timeout=120)
        if out.returncode != 0:
            raise RuntimeError(f"artifact {art.get('id')}: {out.stderr.decode()[:120]}")
        with zipfile.ZipFile(io.BytesIO(out.stdout)) as zf:
            return json.loads(zf.read("gate.json"))

    return read


GitRunner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


class UnresolvedRef(Exception):
    """The ref is not an object of this clone; the message names it and the fetch to run."""

    def __init__(self, ref: str, message: str) -> None:
        super().__init__(message)
        self.ref = ref


def _git(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], capture_output=True, text=True)


def _local_tree(ref: str, run: GitRunner) -> str | None:
    out = run(["rev-parse", "--verify", "--quiet", f"{ref}^{{tree}}"])
    tree = out.stdout.strip()
    return tree if out.returncode == 0 and tree else None


def resolve_tree(ref: str, *, pr: int | None = None, run: GitRunner | None = None) -> str:
    """The tree of a commit (or a tree) in this clone. A missing ref is fetched from
    refs/pull/<pr>/merge when the PR is known, else refused: never returned as a tree."""
    git = run or _git
    tree = _local_tree(ref, git)
    if tree:
        return tree
    if pr is None:
        raise UnresolvedRef(
            ref,
            f"{ref} is not in this clone (a PR merge commit?): run `git fetch origin "
            "refs/pull/<N>/merge` or pass --pr N; the raw sha is never used as a tree",
        )
    fetched = git(["fetch", "--quiet", "origin", f"refs/pull/{pr}/merge"])
    if fetched.returncode != 0:
        raise UnresolvedRef(
            ref,
            f"{ref} is not in this clone and `git fetch origin refs/pull/{pr}/merge` failed: "
            f"{fetched.stderr.strip()[:160]}",
        )
    tree = _local_tree(ref, git)
    if tree:
        return tree
    head = git(["rev-parse", "FETCH_HEAD"]).stdout.strip()
    raise UnresolvedRef(
        ref,
        f"PR #{pr}'s merge commit is now {head[:12]}, not {ref[:12]} (the base moved): "
        f"check {head} instead",
    )


def default_state_dir() -> Path:
    common = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"], capture_output=True, text=True
    ).stdout.strip()
    return Path(common).resolve() / "fasttrack-state"


def _actions_get(token: str) -> Callable[[str], Any]:
    """GET api.github.com with the workflow's GITHUB_TOKEN (curl, as state.py does)."""

    def get(path: str) -> Any:
        cmd = [
            "curl", "-sS", "-f", "-H", f"Authorization: Bearer {token}",
            "-H", "Accept: application/vnd.github+json", f"https://api.github.com{path}",
        ]  # fmt: skip
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if out.returncode != 0:
            raise RuntimeError(f"GET {path}: {out.stderr.strip()[:160]}")
        return json.loads(out.stdout)

    return get


def _github_get() -> Callable[[str], Any]:
    token = os.environ.get("GITHUB_TOKEN")
    if token and os.environ.get("GITHUB_ACTIONS") == "true":
        return _actions_get(token)
    spec = importlib.util.spec_from_file_location(
        "state", Path(__file__).resolve().parent / "state.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.github_get


def gate_run_kind(run: dict[str, Any]) -> str | None:
    """Which full-gate source a workflow run is: "train", "dispatch", "pr" (transition) or None."""
    path, event, branch = run.get("path"), run.get("event"), run.get("head_branch")
    if (
        path == TRAIN_WORKFLOW
        and event in ("schedule", "workflow_dispatch")
        and branch == DEPLOY_BRANCH
    ):
        return "train"
    if path == GATE_WORKFLOW and event == "workflow_dispatch" and branch == DEPLOY_BRANCH:
        return "dispatch"
    if path == PR_WORKFLOW and event == "pull_request":
        return "pr"
    return None


def _artifact_gate(
    tree: str,
    get: Callable[[str], Any],
    repo: str,
    prefix: str,
    kind_of: Callable[[dict[str, Any]], str | None],
    missing: str,
    read_record: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> tuple[bool, str]:
    arts = get(f"/repos/{repo}/actions/artifacts?name={prefix}{tree}&per_page=20")
    rejected: list[str] = []
    for art in arts.get("artifacts", []):
        if art.get("expired"):
            rejected.append("artifact expired")
            continue
        wr = art.get("workflow_run") or {}
        if not wr.get("id"):
            continue
        if wr.get("head_repository_id") != wr.get("repository_id"):
            rejected.append(f"run {wr['id']} is from a fork")
            continue
        run = get(f"/repos/{repo}/actions/runs/{wr['id']}")
        kind = kind_of(run)
        if kind is None:
            rejected.append(
                f"run {wr['id']} is not a gate source ({run.get('path')} on {run.get('event')})"
            )
            continue
        if kind != "train" and run.get("conclusion") != "success":
            # The latest qualifying run for this tree decides (artifacts come newest first):
            # an older pass must not outvote a newer failure.
            return False, f"NOT valid — run {wr['id']} concluded {run.get('conclusion')}"
        prs = ",".join(f"#{pr.get('number')}" for pr in run.get("pull_requests") or [])
        scope = ""
        if read_record is not None:
            lanes_ok, lanes_detail = lanes_verdict(read_record(art))
            if not lanes_ok:
                return False, lanes_detail
            scope = f" [{lanes_detail}]"
        return True, (
            f"PASS ({kind}) run {run['id']} {prs} {run.get('updated_at')} {run.get('html_url')}{scope}"
        )
    if rejected:
        return False, "NOT valid — " + "; ".join(rejected)
    return False, missing


def ci_gate(
    tree: str,
    get: Callable[[str], Any],
    repo: str,
    read_record: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> tuple[bool, str]:
    """(valid, detail) from GitHub: a full-gate record for this tree from a train run, a dispatch of
    fasttrack-gate.yml on the deploy branch, or (transition) an old full fasttrack-pr.yml run."""
    return _artifact_gate(
        tree, get, repo, ARTIFACT_PREFIX, gate_run_kind,
        "MISSING — no passing train / full-gate run for this tree", read_record,
    )  # fmt: skip


def fast_gate(tree: str, get: Callable[[str], Any], repo: str) -> tuple[bool, str]:
    """(green, detail): the FAST PR check (fasttrack-pr.yml) passed on this merge-commit tree.
    Enough for `state.py ready`; never enough for a deploy tag."""

    def kind_of(run: dict[str, Any]) -> str | None:
        return (
            "fast"
            if run.get("path") == PR_WORKFLOW and run.get("event") == "pull_request"
            else None
        )

    return _artifact_gate(
        tree, get, repo, FAST_PREFIX, kind_of, "MISSING — no passing fast PR check for this tree"
    )


def deploy_gate_mode(
    tree: str,
    get: Callable[[str], Any],
    repo: str,
    read_record: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> tuple[str, str]:
    """("valid" | "none", detail) for the deploy workflow. Fails closed: only a confirmed full-gate
    record for exactly this tree gives "valid"; a missing artifact or any error gives "none"."""
    try:
        ok, detail = ci_gate(tree, get, repo, read_record)
    except Exception as exc:  # network, token, permissions, bad JSON: run the full gate
        return "none", f"could not check GitHub ({str(exc)[:160]}); full gate runs"
    return ("valid" if ok else "none"), detail


def write_github_output(path: Path, mode: str, tree: str) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"gate={mode}\ntree={tree}\n")


def gate(tree: str, state_dir: Path) -> tuple[bool, list[tuple[str, str]]]:
    rows: list[tuple[str, str]] = []
    ok = True
    for job in GATE_JOBS:
        f = state_dir / "predeploy" / tree / f"job-{job}.json"
        if not f.exists():
            rows.append((job, "MISSING — not run for this tree"))
            ok = False
            continue
        r = json.loads(f.read_text())
        problems = []
        if r.get("status") != "PASS":
            problems.append(f"status {r.get('status')} (rc {r.get('rc')})")
        if r.get("mode") == "fast":
            problems.append("fast mode")
        if not r.get("clean"):
            problems.append("dirty tree")
        if not r.get("contains_tip"):
            problems.append(f"did not contain tip {str(r.get('tip'))[:8]}")
        tests = r.get("tests")
        detail = (
            f"PASS {r.get('seconds')}s"
            + (f", {tests} tests" if tests is not None else "")
            + (f", {r['runner']}" if r.get("runner") and r.get("runner") != "serial" else "")
            + f", {r.get('finished_at')}"
        )
        if problems:
            ok = False
            rows.append((job, "INVALID — " + "; ".join(problems)))
        else:
            rows.append((job, detail))
    trial = state_dir / "predeploy" / tree / "xdist-trial.txt"
    if trial.exists():
        first = trial.read_text().splitlines()[:1]
        rows.append(("trial", (first[0] if first else "empty") + " (not gating)"))
    return ok, rows


def dispatch_check(
    pr: int,
    merge_sha: str,
    get: Callable[[str], Any],
    repo: str,
    *,
    run: GitRunner | None = None,
) -> tuple[bool, str]:
    """(dispatch, why): False when a full gate for this PR merge commit's tree is already VALID or
    is queued / running (a run of this PR that started after the merge commit was made tested it).
    D778: a PR needs no full gate before ready; this stops a duplicate for the urgent single-PR
    path. An error means "not checked" and returns True (dispatching is then the owner's call)."""
    git = run or _git
    try:
        tree = resolve_tree(merge_sha, pr=pr, run=git)
        ok, detail = ci_gate(tree, get, repo)
        if ok:
            return False, f"already VALID for tree {tree[:12]}: {detail}"
        ct = git(["show", "-s", "--format=%ct", merge_sha]).stdout.strip()
        made = dt.datetime.fromtimestamp(int(ct), dt.timezone.utc)
        for status in ("in_progress", "queued"):
            runs = get(
                f"/repos/{repo}/actions/workflows/fasttrack-gate.yml/runs?status={status}&per_page=50"
            )
            for r in runs.get("workflow_runs", []):
                title = str(r.get("display_title") or r.get("name") or "")
                started = dt.datetime.fromisoformat(str(r["created_at"]).replace("Z", "+00:00"))
                if title.startswith(f"Full gate PR {pr} ") and started >= made:
                    return False, f"run {r.get('id')} ({status}) started after this merge commit"
    except Exception as exc:
        return True, f"dispatch not checked, dispatching ({str(exc)[:160]})"
    return True, f"no VALID record and no running gate for tree {tree[:12]}"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("ref", help="tree hash or any commit-ish")
    p.add_argument("--state-dir", type=Path)
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-ci", action="store_true", help="local records only, no GitHub lookup")
    p.add_argument("--ci-only", action="store_true", help="deploy decision: GitHub only, exit 0")
    p.add_argument("--github-output", type=Path, help="with --ci-only: append gate= and tree=")
    p.add_argument(
        "--pr", type=int, help="the PR whose merge commit this is: fetched when not local"
    )
    p.add_argument(
        "--dispatch-check",
        action="store_true",
        help="with --pr N and the PR merge sha: DISPATCH, or DO NOT DISPATCH when a full gate for "
        "that tree is already VALID or running (exit 1)",
    )
    p.add_argument(
        "--repo", help="GitHub owner/name (default: env JULI_GITHUB_REPO, GITHUB_REPOSITORY)"
    )
    a = p.parse_args(argv)
    try:
        repo = resolve_repo(a.repo)
    except ValueError as exc:
        print(f"gate_status: {exc}", file=sys.stderr)
        return 2
    if a.dispatch_check:
        if a.pr is None:
            print("gate_status: --dispatch-check needs --pr N", file=sys.stderr)
            return 2
        go, why = dispatch_check(a.pr, a.ref, _github_get(), repo)
        print(("DISPATCH: " if go else "DO NOT DISPATCH: ") + why)
        return 0 if go else 1
    try:
        tree = resolve_tree(a.ref, pr=a.pr)
    except UnresolvedRef as exc:
        if not a.ci_only:
            print(f"gate_status: {exc}", file=sys.stderr)
            return 2
        tree, unresolved = "", str(exc)
    else:
        unresolved = None
    if a.ci_only:
        if unresolved:  # fail closed: the full gate runs (this step always exits 0)
            mode, detail = "none", unresolved
        else:
            try:
                mode, detail = deploy_gate_mode(
                    tree, _github_get(), repo, _github_record_reader(repo)
                )
            except Exception as exc:
                mode, detail = "none", f"could not build a GitHub client ({str(exc)[:160]})"
        print(f"deploy gate for tree {tree or a.ref}: {mode} — {detail}")
        print(
            "test jobs: "
            + (
                "SKIPPED (gate is VALID for this exact tree)"
                if mode == "valid"
                else "RUN (full gate)"
            )
        )
        if a.github_output:
            write_github_output(a.github_output, mode, tree)
        return 0
    local_ok, rows = gate(tree, a.state_dir or default_state_dir())
    ci_ok, ci_detail = False, "not checked (--no-ci)"
    if not a.no_ci:
        try:
            ci_ok, ci_detail = ci_gate(tree, _github_get(), repo, _github_record_reader(repo))
        except Exception as exc:  # network / token: the local verdict still stands
            ci_detail = f"could not check GitHub: {str(exc)[:160]}"
    ok = ci_ok or local_ok
    via = "ci" if ci_ok else ("local" if local_ok else None)
    if a.json:
        print(
            json.dumps({"tree": tree, "valid": ok, "via": via, "ci": ci_detail, "jobs": dict(rows)})
        )
    else:
        print(f"gate for tree {tree[:12]}:")
        print(f"  {'ci':9} {ci_detail}")
        print("  local:")
        for job, detail in rows:
            print(f"    {job:9} {detail}")
        print(f"gate: VALID for tag (via {via})" if ok else "gate: NOT valid for tag")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
