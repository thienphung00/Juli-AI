#!/usr/bin/env python3
"""fasttrack/train.py — the deploy train (W52 T1, owner D359/D360, 2026-12-08).

Sessions stop at "ready". One train (.github/workflows/fasttrack-train.yml) picks every open PR
into fasttrack/optimize-product that carries the label `train:ready`, takes the first 3 (and at
most one that adds or changes a migration; TP-1), merges them onto the tip in order, runs the FULL gate once on the combined commit (fasttrack-gate.yml via workflow_call),
bisects on red (at most 3 extra rounds), fast-forwards the deploy branch to the largest green set
and pushes ONE fasttrack-deploy-* tag, so fasttrack-deploy.yml runs unchanged.

How the train learns readiness: STATE.json lives on the owner's Mac, never in CI. The label is
the bridge. `state.py ready` and `state.py autotag approve` call `sync_label` below: when the
batch has every slice ready AND the owner approved auto-tag for it, the batch PR gets the label
`train:ready`; otherwise the label is removed. fasttrack-train-label.yml removes it on every new
push to the PR (`pull_request: synchronize`), so a label always describes the PR's current head.
The train trusts a label only when the latest `labeled` event for it was made by an allowed actor
(the repository owner by default; the sessions use the owner's token).

Public repo, public Actions log: everything this prints is PR numbers, branch names, job names,
shas and counts. Never shop data.

CLI (used by the workflow; stdlib only; GitHub through curl, as state.py and gate_status.py do):
  plan   --ship-now true|false [--max-batch 3] [--batches "2401 fasttrack/batch-x"] [--stamp S] [--github-output F]
  round  --k N --state JSON --result-a R --result-b R [--stamp S] [--github-output F]
  ship   --needs JSON [--dry-run]
Env: GITHUB_REPOSITORY, GITHUB_TOKEN (reads), TRAIN_TOKEN (writes: comments, labels; the git
pushes use the checkout's credentials), GITHUB_SERVER_URL + GITHUB_RUN_ID (links in comments),
TRAIN_LABEL_ACTORS (comma list, default the repository owner).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time
import urllib.parse
from typing import Any, Callable

DEPLOY_BRANCH = "fasttrack/optimize-product"
LABEL = "train:ready"
TRAIN_BRANCH_PREFIX = "fasttrack/train-"
DEPLOY_WORKFLOW = "fasttrack-deploy.yml"
MAX_EXTRA_ROUNDS = 3
DEFAULT_MAX_BATCH = 3  # TP-1 (D769): at most this many PRs in one train, one gate0
MAX_CHAIN_DEPTH = 5  # chained re-dispatches after a train that left PRs out
MIGRATION_PREFIXES = (  # a PR touching these adds or changes a migration
    "backend/src/juli_backend/database/migrations/versions/",
    "backend/src/juli_backend/database/migrations/deferred/",
)
TAG_FORMAT = "fasttrack-deploy-%Y%m%dT%H%MZ"  # the format tag-deploy.sh uses
BOT_NAME = "Juli deploy train"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"

Api = Callable[..., Any]  # api(method, path, body=None) -> parsed JSON (None for 204)


# --------------------------------------------------------------------------------------
# GitHub access
# --------------------------------------------------------------------------------------


def curl_api(token: str) -> Api:
    """api(method, path, body=None) against api.github.com with `token` (curl: gh's Go TLS fails
    in the Mac sandbox, curl works; on a runner it is simply available)."""

    def api(method: str, path: str, body: Any = None) -> Any:
        cmd = [
            "curl", "-sS", "-f", "-X", method,
            "-H", f"Authorization: Bearer {token}",
            "-H", "Accept: application/vnd.github+json",
            "-H", "X-GitHub-Api-Version: 2022-11-28",
        ]  # fmt: skip
        data = None
        if body is not None:
            cmd += ["-H", "Content-Type: application/json", "--data-binary", "@-"]
            data = json.dumps(body)
        cmd.append(f"https://api.github.com{path}")
        out = subprocess.run(cmd, input=data, capture_output=True, text=True, timeout=60)
        if out.returncode != 0:
            raise RuntimeError(f"{method} {path}: {out.stderr.strip()[:200]}")
        return json.loads(out.stdout) if out.stdout.strip() else None

    return api


# --------------------------------------------------------------------------------------
# Label (written by state.py on the owner's Mac, read here)
# --------------------------------------------------------------------------------------


def find_batch_pr(api: Api, repo: str, branch: str, known: int | None = None) -> int | None:
    """The open PR from `branch` into the deploy branch (the recorded number first, if it is open)."""
    if known:
        pr = api("GET", f"/repos/{repo}/pulls/{known}")
        if pr and pr.get("state") == "open" and (pr.get("base") or {}).get("ref") == DEPLOY_BRANCH:
            return int(known)
    owner = repo.split("/")[0]
    q = urllib.parse.urlencode(
        {"state": "open", "head": f"{owner}:{branch}", "base": DEPLOY_BRANCH, "per_page": 5}
    )
    prs = api("GET", f"/repos/{repo}/pulls?{q}") or []
    return int(prs[0]["number"]) if prs else None


def has_label(api: Api, repo: str, pr: int) -> bool:
    labels = api("GET", f"/repos/{repo}/issues/{pr}/labels?per_page=100") or []
    return any(lb.get("name") == LABEL for lb in labels)


def add_label(api: Api, repo: str, pr: int) -> None:
    api("POST", f"/repos/{repo}/issues/{pr}/labels", {"labels": [LABEL]})


def remove_label(api: Api, repo: str, pr: int) -> bool:
    """True when it was there. A 404 (label not on the PR) is not an error."""
    if not has_label(api, repo, pr):
        return False
    api("DELETE", f"/repos/{repo}/issues/{pr}/labels/{urllib.parse.quote(LABEL, safe='')}")
    return True


def sync_label(api: Api, repo: str, pr: int, problems: list[str]) -> str:
    """The batch is train-ready iff `problems` (state.autotag_problems) is empty."""
    if problems:
        return f"label {LABEL} removed from #{pr}" if remove_label(api, repo, pr) else "no label"
    if has_label(api, repo, pr):
        return f"label {LABEL} already on #{pr}"
    add_label(api, repo, pr)
    return f"label {LABEL} added to #{pr}"


def label_actor_ok(events: list[dict[str, Any]], allowed: set[str]) -> tuple[bool, str]:
    """The latest labeled/unlabeled event for LABEL decides; it must be `labeled` by an allowed
    actor (anyone with triage access can label a PR; only the owner's sessions should)."""
    last = None
    for ev in events:
        if (
            ev.get("event") in ("labeled", "unlabeled")
            and (ev.get("label") or {}).get("name") == LABEL
        ):
            last = ev
    if last is None:
        return False, "no label event"
    if last.get("event") != "labeled":
        return False, "label was removed"
    actor = ((last.get("actor") or {}).get("login") or "").lower()
    if actor not in {a.lower() for a in allowed}:
        return False, f"labeled by {actor or 'unknown'}, not an allowed actor"
    return True, f"labeled by {actor}"


# --------------------------------------------------------------------------------------
# Candidates
# --------------------------------------------------------------------------------------


def parse_batches(raw: str | None) -> list[str]:
    return [t.lstrip("#") for t in (raw or "").replace(",", " ").split() if t.strip("#")]


def select_candidates(
    prs: list[dict[str, Any]],
    repo: str,
    batches: list[str],
    label_check: Callable[[int], tuple[bool, str]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """(candidates in merge order, one note per PR left out). A candidate is an open, non-draft
    PR from this repository into the deploy branch with the label (checked by `label_check`).
    Order: the `batches` input order when given (the owner's ledger order), else PR number
    (creation order, the ledger-order fallback: STATE.json is not readable from CI)."""
    notes: list[str] = []
    pool: list[dict[str, Any]] = []
    for pr in sorted(prs, key=lambda p: int(p["number"])):
        n = int(pr["number"])
        if (pr.get("base") or {}).get("ref") != DEPLOY_BRANCH or pr.get("state", "open") != "open":
            continue
        if LABEL not in {lb.get("name") for lb in pr.get("labels") or []}:
            continue
        if ((pr.get("head") or {}).get("repo") or {}).get("full_name") != repo:
            notes.append(f"#{n}: from a fork, never in the train")
            continue
        if pr.get("draft"):
            notes.append(f"#{n}: draft")
            continue
        ok, why = label_check(n)
        if not ok:
            notes.append(f"#{n}: label not trusted ({why})")
            continue
        pool.append(pr)
    if not batches:
        return pool, notes
    by_key: dict[str, dict[str, Any]] = {}
    for pr in pool:
        by_key[str(pr["number"])] = pr
        by_key[(pr.get("head") or {}).get("ref", "")] = pr
    out: list[dict[str, Any]] = []
    for b in batches:
        pr = by_key.get(b)
        if pr is None:
            notes.append(f"{b}: not an open train:ready PR into {DEPLOY_BRANCH}")
        elif pr not in out:
            out.append(pr)
    return out, notes


def is_migration_path(path: str) -> bool:
    return path.startswith(MIGRATION_PREFIXES)


def pr_files(api: Api, repo: str, pr: int) -> list[str]:
    """File names a PR changes (the pull files API, 100 per page)."""
    out: list[str] = []
    page = 1
    while True:
        rows = api("GET", f"/repos/{repo}/pulls/{pr}/files?per_page=100&page={page}") or []
        for r in rows:  # a file renamed out of a migration folder still touches a migration
            out += [str(r.get("filename", ""))]
            if r.get("previous_filename"):
                out.append(str(r["previous_filename"]))
        if len(rows) < 100:
            return out
        page += 1


def apply_train_limits(
    cands: list[dict[str, Any]],
    max_batch: int,
    files_of: Callable[[int], list[str]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """(the PRs this train takes, one note per PR left for the next train). In order: at most
    `max_batch` PRs (below 1 is an error) and at most ONE PR that adds or changes a
    migration; a later migration PR is noted and does not use a slot. Files are read only for PRs
    that could still fit."""
    if int(max_batch) < 1:
        raise ValueError(f"max_batch must be at least 1, got {max_batch}")
    cap = int(max_batch)
    chosen: list[dict[str, Any]] = []
    notes: list[str] = []
    has_migration = False
    for pr in cands:
        n = int(pr["number"])
        if len(chosen) >= cap:
            notes.append(f"#{n}: over the train cap of {cap}, left for the next train")
            continue
        if any(is_migration_path(f) for f in files_of(n)):
            if has_migration:
                notes.append(
                    f"#{n}: adds or changes a migration, one migration PR per train; next train"
                )
                continue
            has_migration = True
        chosen.append(pr)
    return chosen, notes


def positive_int(raw: str) -> int:
    try:
        n = int(raw)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(
            f"max_batch must be a whole number of at least 1, got {raw!r}"
        )
    return n


def deploy_busy(runs: list[dict[str, Any]]) -> list[int]:
    """Ids of fasttrack-deploy.yml runs that have not completed (queued, waiting, in progress)."""
    return [int(r["id"]) for r in runs if r.get("status") != "completed"]


def wait_for_deploy(
    read: Api,
    repo: str,
    *,
    poll_s: float = 30.0,
    bound_s: float = 2400.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> list[int]:
    """Poll the fasttrack-deploy.yml runs until none is in flight; return the ids still busy when
    `bound_s` has passed ([] = the deploy finished). Interval, bound, sleep and clock are
    injectable so the unit test runs instantly."""
    start = clock()
    while True:
        busy = deploy_busy(
            (
                read("GET", f"/repos/{repo}/actions/workflows/{DEPLOY_WORKFLOW}/runs?per_page=10")
                or {}
            ).get("workflow_runs")
            or []
        )
        if not busy or clock() - start >= bound_s:
            return busy
        print(f"waiting for deploy run {', '.join(map(str, busy))} to complete")
        sleep(poll_s)


# --------------------------------------------------------------------------------------
# Bisect (pure). Invariant at the start of every round: `good` is a tested-green set (or
# empty) and good + suspects is known red. Each round tests good+A and good+B, the two
# ordered halves of the suspects, in parallel.
# --------------------------------------------------------------------------------------


def initial_state(candidates: list[int], sha: str) -> dict[str, Any]:
    return {
        "order": list(candidates),
        "good": [],
        "good_sha": None,
        "suspects": list(candidates),
        "tested": [{"id": "0", "prs": list(candidates), "sha": sha}],
        "culprits": [],
        "deferred": [],
        "round": 0,
    }


def _ordered(state: dict[str, Any], prs: list[int]) -> list[int]:
    pos = {n: i for i, n in enumerate(state["order"])}
    return sorted(set(prs), key=lambda n: pos.get(n, 10**9))


def split_halves(suspects: list[int]) -> tuple[list[int], list[int]]:
    mid = (len(suspects) + 1) // 2
    return suspects[:mid], suspects[mid:]


def apply_results(state: dict[str, Any], results: dict[str, str]) -> dict[str, Any]:
    """Fold the gate results of the sets tested this round into good / suspects / culprits.
    A result other than success/failure (cancelled, skipped) stops the bisect: suspects deferred."""
    st = json.loads(json.dumps(state))
    tested = {t["id"]: t for t in st.get("tested") or []}
    st["tested"] = []
    if not tested:
        return st
    # A set whose build did not merge cleanly has no sha and was never gated: it counts as red.
    res = {k: (results.get(k, "") if t.get("sha") else "failure") for k, t in tested.items()}
    if any(r not in ("success", "failure") for r in res.values()):
        st["deferred"] = _ordered(st, st["deferred"] + st["suspects"])
        st["suspects"] = []
        return st
    if "0" in tested:  # round 0: everything at once
        if res["0"] == "success":
            st["good"], st["good_sha"], st["suspects"] = tested["0"]["prs"], tested["0"]["sha"], []
        return st
    good = st["good"]
    a = [n for n in tested["a"]["prs"] if n not in good]
    b = [n for n in tested["b"]["prs"] if n not in good] if "b" in tested else []
    ra, rb = res["a"], res.get("b", "failure")
    if ra == "success":
        st["good"], st["good_sha"] = _ordered(st, good + a), tested["a"]["sha"]
        st["suspects"] = b  # good+a green, good+a+b known red
    elif rb == "success":
        st["good"], st["good_sha"] = _ordered(st, good + b), tested["b"]["sha"]
        st["suspects"] = a
    else:  # both halves red on top of good: keep bisecting A, B waits for the next train
        st["suspects"] = a
        if len(b) == 1:
            st["culprits"] = _ordered(st, st["culprits"] + b)
        else:
            st["deferred"] = _ordered(st, st["deferred"] + b)
    return st


def settle(state: dict[str, Any]) -> dict[str, Any]:
    """A single suspect is the culprit (good is green, good + it is red); more than one, when no
    round is left, are deferred to the next train (label kept)."""
    st = json.loads(json.dumps(state))
    if len(st["suspects"]) == 1:
        st["culprits"] = _ordered(st, st["culprits"] + st["suspects"])
        st["suspects"] = []
    return st


def plan_round(state: dict[str, Any], k: int) -> dict[str, Any]:
    """Round k (1..MAX_EXTRA_ROUNDS): the sets to test, in st['tested'] (shas filled by the
    builder). No set when there is nothing left to bisect."""
    st = settle(state)
    st["round"] = k
    st["tested"] = []
    if not st["suspects"]:
        return st
    if k > MAX_EXTRA_ROUNDS:
        st["deferred"] = _ordered(st, st["deferred"] + st["suspects"])
        st["suspects"] = []
        return st
    a, b = split_halves(st["suspects"])
    st["tested"] = [
        {"id": "a", "prs": _ordered(st, st["good"] + a), "sha": None},
        {"id": "b", "prs": _ordered(st, st["good"] + b), "sha": None},
    ]
    return st


def finish(state: dict[str, Any]) -> dict[str, Any]:
    """After the last round's results: what ships, who is the culprit, who waits."""
    st = settle(state)
    if st["suspects"]:
        st["deferred"] = _ordered(st, st["deferred"] + st["suspects"])
        st["suspects"] = []
    return st


def final_state(needs: dict[str, Any]) -> dict[str, Any]:
    """Replay the workflow's `needs` (toJSON(needs) in the ship job): the state of the last round
    that ran, plus the results of its gate calls."""
    state = json.loads(((needs.get("plan") or {}).get("outputs") or {}).get("state") or "null")
    if not state:
        raise ValueError("plan produced no train state")
    results = {"0": (needs.get("gate0") or {}).get("result", "")}
    for k in range(1, MAX_EXTRA_ROUNDS + 1):
        rk = needs.get(f"round{k}") or {}
        raw = (rk.get("outputs") or {}).get("state")
        if rk.get("result") == "success" and raw:
            state = json.loads(raw)
            results = {
                "a": (needs.get(f"gate{k}a") or {}).get("result", ""),
                "b": (needs.get(f"gate{k}b") or {}).get("result", ""),
            }
    return finish(apply_results(state, results))


# --------------------------------------------------------------------------------------
# git (on the runner)
# --------------------------------------------------------------------------------------


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    out = subprocess.run(["git", *args], capture_output=True, text=True)
    if check and out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:3])}: {out.stderr.strip()[:300]}")
    return out


#: Files every PR regenerates (scripts/arch). Two PRs that both touch the architecture map conflict
#: here and nowhere else; the train settles that by regenerating from the merged tree (D641).
GENERATED_PREFIX = "docs/architecture/generated/"


def regenerate_architecture() -> bool:
    """Run the stdlib-only generator the architecture check runs; True when both steps passed."""
    for script in ("scripts/arch/extract.py", "scripts/arch/render.py"):
        out = subprocess.run([sys.executable, script], capture_output=True, text=True)
        if out.returncode != 0:
            print(f"::warning::{script} failed: {out.stderr.strip()[-300:]}")
            return False
    return True


def resolve_generated_conflict(regenerate: Callable[[], bool] = regenerate_architecture) -> bool:
    """In a merge that stopped on conflicts: when every conflicted path is under GENERATED_PREFIX,
    take our side, regenerate from the merged tree, and commit the merge. False (merge left for
    the caller to abort) when any other path conflicts or the generator fails."""
    unmerged = git("diff", "--name-only", "--diff-filter=U").stdout.split()
    if not unmerged or any(not path.startswith(GENERATED_PREFIX) for path in unmerged):
        return False
    git("checkout", "--ours", "--", *unmerged)
    git("add", "--", *unmerged)
    if not regenerate():
        return False
    git("add", "-A", "--", GENERATED_PREFIX)
    git("commit", "-q", "--no-edit")
    print(f"regenerated {', '.join(unmerged)} after a generated-only conflict")
    return True


def build_train(
    base: str,
    prs: list[dict[str, Any]],
    branch: str,
    repo: str,
    push: bool = True,
    regenerate: Callable[[], bool] = regenerate_architecture,
) -> tuple[str, list[int], list[int]]:
    """Merge `prs` (in order) onto `base` with --no-ff, skip any that conflicts, push `branch`.
    A conflict only in the generated architecture files is regenerated, not skipped.
    (sha, merged, skipped)."""
    git("config", "user.name", BOT_NAME)
    git("config", "user.email", BOT_EMAIL)
    git("checkout", "-q", "--detach", base)
    merged: list[int] = []
    skipped: list[int] = []
    for pr in prs:
        n = int(pr["number"])
        git("fetch", "-q", "origin", f"+refs/pull/{n}/head:refs/remotes/train-pr/{n}")
        msg = (
            f"Merge pull request #{n} from {repo.split('/')[0]}/{pr['head']['ref']} (deploy train)"
        )
        r = git(
            "merge", "--no-ff", "--no-edit", "-m", msg, f"refs/remotes/train-pr/{n}", check=False
        )
        if r.returncode == 0 or resolve_generated_conflict(regenerate):
            merged.append(n)
        else:
            git("merge", "--abort", check=False)
            skipped.append(n)
    sha = git("rev-parse", "HEAD").stdout.strip()
    if push and merged:
        git("push", "-q", "origin", f"{sha}:refs/heads/{branch}")
    return sha, merged, skipped


def stamp_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%MZ")


def tag_name(now: dt.datetime | None = None) -> str:
    return (now or dt.datetime.now(dt.timezone.utc)).strftime(TAG_FORMAT)


def run_url() -> str:
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    return f"{server}/{repo}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"


def failed_jobs(jobs: list[dict[str, Any]], prefix: str) -> list[str]:
    """Names of the failed jobs of one gate call (`<caller name> / <job>`): job names only."""
    return sorted(
        j["name"]
        for j in jobs
        if j.get("name", "").startswith(prefix) and j.get("conclusion") == "failure"
    )


def comment(api: Api, repo: str, pr: int, text: str) -> bool:
    """Best effort (D641): a refused comment (a token without issues write answers 403) is a
    warning, never the end of the run. True when posted."""
    try:
        api("POST", f"/repos/{repo}/issues/{pr}/comments", {"body": text})
    except RuntimeError as exc:
        print(f"::warning::could not comment on #{pr}: {str(exc)[:200]}")
        return False
    return True


def notify_pr(api: Api, repo: str, pr: int, text: str, *, unlabel: bool) -> bool:
    """Comment, then take the label off when `unlabel`; both best effort. True when all of it
    went through; a PR it could not reach keeps its label and is picked again next train."""
    ok = comment(api, repo, pr, text)
    if unlabel:
        try:
            remove_label(api, repo, pr)
        except RuntimeError as exc:
            print(f"::warning::could not remove {LABEL} from #{pr}: {str(exc)[:200]}")
            ok = False
    return ok


def report_unnotified(prs: list[int]) -> None:
    """Name the PRs whose notice did not go through, in the log and the step summary."""
    if not prs:
        return
    line = "PRs the train could not notify (token scope?): " + " ".join(f"#{n}" for n in prs)
    print(f"::warning::{line}")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


# --------------------------------------------------------------------------------------
# CLI steps
# --------------------------------------------------------------------------------------


def _out(path: str | None, **kv: str) -> None:
    for k, v in kv.items():
        print(f"{k}={v}")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            for k, v in kv.items():
                fh.write(f"{k}={v}\n")


def _env_api(var: str) -> Api:
    tok = os.environ.get(var, "")
    if not tok:
        raise SystemExit(f"::error::{var} is empty")
    return curl_api(tok)


def cmd_plan(a: argparse.Namespace) -> int:
    repo = os.environ["GITHUB_REPOSITORY"]
    read = _env_api("GITHUB_TOKEN")
    allowed = set(parse_batches(os.environ.get("TRAIN_LABEL_ACTORS"))) or {repo.split("/")[0]}
    busy = deploy_busy(
        (
            read("GET", f"/repos/{repo}/actions/workflows/{DEPLOY_WORKFLOW}/runs?per_page=10") or {}
        ).get("workflow_runs")
        or []
    )
    if busy and a.ship_now == "true":
        # D575/D576: a label can arrive while a deploy runs; wait (holding the train's concurrency
        # group, so still one train at a time) instead of refusing with nothing to retry.
        busy = wait_for_deploy(read, repo, poll_s=a.wait_poll_s, bound_s=a.wait_bound_s)
        if busy:
            ids = ", ".join(map(str, busy))
            print(
                f"::error::deploy run {ids} still not completed after {a.wait_bound_s:.0f} s; no train"
            )
            _out(a.github_output, go="false", sha="", state="", reason="deploy-running")
            return 1
    if busy:
        print(f"REFUSED: a deploy run is still running ({', '.join(map(str, busy))}); no train now")
        _out(a.github_output, go="false", sha="", state="", reason="deploy-running")
        return 0
    prs = read("GET", f"/repos/{repo}/pulls?state=open&base={DEPLOY_BRANCH}&per_page=100") or []

    def label_check(n: int) -> tuple[bool, str]:
        return label_actor_ok(
            read("GET", f"/repos/{repo}/issues/{n}/events?per_page=100") or [], allowed
        )

    cands, notes = select_candidates(prs, repo, parse_batches(a.batches), label_check)
    before = [int(p["number"]) for p in cands]
    cands, limit_notes = apply_train_limits(
        cands, getattr(a, "max_batch", DEFAULT_MAX_BATCH), lambda n: pr_files(read, repo, n)
    )
    for note in notes + limit_notes:
        print(f"left out {note}")
    taken = {int(p["number"]) for p in cands}
    # PRs held back by the cap or the migration rule: the workflow dispatches the next train for them
    left_out = " ".join(str(n) for n in before if n not in taken) if a.ship_now == "true" else ""
    if left_out:
        print("left for the next train: " + " ".join(f"#{n}" for n in left_out.split()))
    print("candidates: " + (" ".join(f"#{p['number']}" for p in cands) or "none"))
    if not cands or a.ship_now != "true":
        if cands:
            print("dry run (ship_now is not true): nothing merged, nothing tagged")
        _out(a.github_output, go="false", sha="", state="", reason="dry-run" if cands else "none")
        return 0
    base = git("rev-parse", f"origin/{DEPLOY_BRANCH}").stdout.strip()
    stamp = a.stamp or stamp_now()
    branch = f"{TRAIN_BRANCH_PREFIX}{stamp}"
    sha, merged, skipped = build_train(base, cands, branch, repo)
    write = _env_api("TRAIN_TOKEN")
    unnotified = [
        n
        for n in skipped
        if not notify_pr(
            write,
            repo,
            n,
            f"Deploy train {stamp}: not merged, it conflicts with the tip or an "
            f"earlier PR in this train. Merge the tip into the branch, push, and run `state.py ready` "
            f"again. {run_url()}",
            unlabel=True,
        )
    ]
    report_unnotified(unnotified)
    print(
        f"train {branch} @ {sha[:12]} on tip {base[:12]}: merged "
        + (" ".join(f"#{n}" for n in merged) or "none")
        + "; conflicts "
        + (" ".join(f"#{n}" for n in skipped) or "none")
    )
    if not merged:
        _out(
            a.github_output, go="false", sha="", state="", reason="all-conflict", left_out=left_out
        )
        return 0
    st = initial_state(merged, sha)
    st.update(base=base, stamp=stamp, conflicts=skipped)
    _out(
        a.github_output,
        go="true",
        sha=sha,
        state=json.dumps(st, separators=(",", ":")),
        left_out=left_out,
    )
    return 0


def cmd_round(a: argparse.Namespace) -> int:
    repo = os.environ["GITHUB_REPOSITORY"]
    prev = json.loads(a.state)
    # Round 1 folds in gate0 (passed as --result-a); later rounds fold in the previous a/b calls.
    st = plan_round(apply_results(prev, {"0": a.result_a, "a": a.result_a, "b": a.result_b}), a.k)
    shas = {"a": "", "b": ""}
    if st["tested"]:
        prs = {
            int(p["number"]): p
            for p in (
                _env_api("GITHUB_TOKEN")(
                    "GET", f"/repos/{repo}/pulls?state=open&base={DEPLOY_BRANCH}&per_page=100"
                )
                or []
            )
        }
        for t in st["tested"]:
            branch = f"{TRAIN_BRANCH_PREFIX}{prev['stamp']}-r{a.k}{t['id']}"
            sha, merged, skipped = build_train(
                prev["base"], [prs[n] for n in t["prs"] if n in prs], branch, repo
            )
            if skipped or len(merged) != len(t["prs"]):
                # A subset that no longer merges cleanly is not shippable: count it red.
                print(f"round {a.k}{t['id']}: subset does not merge cleanly; counted as failed")
                continue
            t["sha"] = sha
            shas[t["id"]] = sha
            print(
                f"round {a.k}{t['id']}: " + " ".join(f"#{n}" for n in t["prs"]) + f" @ {sha[:12]}"
            )
    else:
        print(f"round {a.k}: nothing left to bisect")
    more = "true" if st["tested"] and a.k < MAX_EXTRA_ROUNDS else "false"
    _out(
        a.github_output,
        state=json.dumps(st, separators=(",", ":")),
        sha_a=shas["a"],
        sha_b=shas["b"],
        more=more,
    )
    return 0


def cmd_ship(a: argparse.Namespace) -> int:
    repo = os.environ["GITHUB_REPOSITORY"]
    st = final_state(json.loads(a.needs))
    stamp = st.get("stamp", "")
    print(
        "ship: "
        + (" ".join(f"#{n}" for n in st["good"]) or "nothing")
        + "; culprits: "
        + (" ".join(f"#{n}" for n in st["culprits"]) or "none")
        + "; deferred: "
        + (" ".join(f"#{n}" for n in st["deferred"]) or "none")
    )
    if a.dry_run:
        return 0
    read, write = _env_api("GITHUB_TOKEN"), _env_api("TRAIN_TOKEN")
    jobs = (
        read(
            "GET", f"/repos/{repo}/actions/runs/{os.environ.get('GITHUB_RUN_ID')}/jobs?per_page=100"
        )
        or {}
    ).get("jobs") or []
    failing = failed_jobs(jobs, "gate")
    unnotified = [
        n
        for n in st["culprits"]
        if not notify_pr(
            write,
            repo,
            n,
            f"Deploy train {stamp}: the full gate failed when this PR was added to a "
            f"green set, so it is not shipped and `{LABEL}` is removed. Failed jobs in this train: "
            f"{', '.join(failing) or 'see the run'}. {run_url()}",
            unlabel=True,
        )
    ]
    unnotified += [
        n
        for n in st["deferred"]
        if not notify_pr(
            write,
            repo,
            n,
            f"Deploy train {stamp}: not shipped; it sat in a failing half the bisect "
            f"could not split further. It stays labeled and is gated again in the next train. {run_url()}",
            unlabel=False,
        )
    ]
    report_unnotified(unnotified)
    if not st["good"]:
        # TP-1c: a red train with nothing green is a finished run, not a failed step. Every
        # culprit/deferred PR was told above; a PR that could not be told fails the step by name.
        told = [n for n in st["culprits"] + st["deferred"] if n not in unnotified]
        if unnotified:
            print(
                "::error::nothing green to ship and these PRs were not notified: "
                + " ".join(f"#{n}" for n in unnotified)
            )
            return 1
        print("nothing green to ship; told " + (" ".join(f"#{n}" for n in told) or "no PR"))
        return 0
    busy = deploy_busy(
        (
            read("GET", f"/repos/{repo}/actions/workflows/{DEPLOY_WORKFLOW}/runs?per_page=10") or {}
        ).get("workflow_runs")
        or []
    )
    if busy:
        print(
            f"REFUSED: a deploy run started meanwhile ({busy}); the green set waits for the next train"
        )
        return 1
    sha = st["good_sha"]
    git("fetch", "-q", "origin", DEPLOY_BRANCH)
    tip = git("rev-parse", f"origin/{DEPLOY_BRANCH}").stdout.strip()
    if tip != st.get("base"):
        print(
            f"REFUSED: {DEPLOY_BRANCH} moved ({str(st.get('base'))[:12]} -> {tip[:12]}) during the train; never force"
        )
        return 1
    tag = tag_name()
    if git("ls-remote", "--tags", "origin", f"refs/tags/{tag}").stdout.strip():
        print(f"REFUSED: tag {tag} already exists")
        return 1
    # Fast-forward only (the ruleset refuses non-fast-forward anyway), then ONE tag.
    git("push", "origin", f"{sha}:refs/heads/{DEPLOY_BRANCH}")
    git("tag", tag, sha)
    git("push", "origin", f"refs/tags/{tag}")
    print(f"shipped {sha[:12]} as {tag}: " + " ".join(f"#{n}" for n in st["good"]))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(
                f"Deploy train {stamp}: tag `{tag}` at `{sha[:12]}`; shipped "
                + " ".join(f"#{n}" for n in st["good"])
                + "\n"
            )
    return 0


def decide_next_train(
    left_out: str, progressed: bool, depth: int, max_depth: int = MAX_CHAIN_DEPTH
) -> tuple[bool, str]:
    """(dispatch the next train?, reason). Only when PRs were left out, this train moved the queue
    (shipped a PR, or unlabeled conflicting ones) and fewer than `max_depth` chained trains ran."""
    if not left_out.split():
        return False, "no PR left out"
    if not progressed:
        return False, "this train shipped nothing, so the queue made no progress"
    if depth >= max_depth:
        return False, f"chain depth {depth} reached the limit of {max_depth}"
    return True, f"progress made at chain depth {depth}"


def cmd_next(a: argparse.Namespace) -> int:
    needs = json.loads(a.needs)
    plan_go = ((needs.get("plan") or {}).get("outputs") or {}).get("go") == "true"
    try:
        good = final_state(needs)["good"] if plan_go else []
    except ValueError:
        good = []
    stop = ""
    if plan_go and (needs.get("gate0") or {}).get("result") != "success":
        stop = "gate0 was red"  # even when the bisect shipped a green subset
    elif plan_go and (needs.get("ship") or {}).get("result") != "success":
        stop = "ship or deploy failed"
    if stop:
        left = " ".join(f"#{n}" for n in a.left_out.split()) or "none"
        print(f"left for the next train: {left}; chain stopped: {stop}; relabel to restart")
        _out(a.github_output, dispatch="false", depth=str(a.depth + 1))
        return 0
    # plan_go false with PRs left out = every merged PR conflicted and was unlabeled: progress too
    ok, why = decide_next_train(a.left_out, bool(good) or not plan_go, a.depth)
    left = " ".join(f"#{n}" for n in a.left_out.split()) or "none"
    print(f"left for the next train: {left}; next train: {'yes' if ok else 'no'} ({why})")
    _out(a.github_output, dispatch="true" if ok else "false", depth=str(a.depth + 1))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("plan")
    pl.add_argument("--ship-now", default="false")
    pl.add_argument("--wait-poll-s", type=float, default=30.0)
    pl.add_argument("--wait-bound-s", type=float, default=2400.0)
    pl.add_argument("--batches", default="")
    pl.add_argument("--max-batch", type=positive_int, default=DEFAULT_MAX_BATCH)
    pl.add_argument("--stamp", default="")
    pl.add_argument("--github-output")
    rd = sub.add_parser("round")
    rd.add_argument("--k", type=int, required=True)
    rd.add_argument("--state", required=True)
    rd.add_argument("--result-a", default="")
    rd.add_argument("--result-b", default="")
    rd.add_argument("--github-output")
    nx = sub.add_parser("next")
    nx.add_argument("--left-out", default="")
    nx.add_argument("--depth", type=int, default=0)
    nx.add_argument("--needs", required=True)
    nx.add_argument("--github-output")
    sh = sub.add_parser("ship")
    sh.add_argument("--needs", required=True)
    sh.add_argument("--dry-run", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    return {"plan": cmd_plan, "round": cmd_round, "ship": cmd_ship, "next": cmd_next}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
