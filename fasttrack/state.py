#!/usr/bin/env python3
"""fasttrack/state.py — one shared, machine-readable state for parallel fast-track sessions.

Why: the 2026-11-16 pipeline baseline (pipeline-eval/BASELINE-2026-11-16.md) found the
shared state (deploy-branch tip, batch branches, migration numbers, deploy tags and
their results, env facts, open owner asks) living in chat — 173 cross-session messages
a week, >= 6 collisions. Every session reads and writes THIS file instead.

Storage: <git common dir>/fasttrack-state/STATE.json (shared by every worktree of the
clone, never committed, never pushed) + events.jsonl (append-only history, read by
pipeline-eval for metrics). Override with JULI_FASTTRACK_STATE_DIR.

Commands (all print a short human summary; --json for machine output):
  show                                   current state, stale entries flagged
  refresh                                re-read the deploy-branch tip, batch merge status,
                                         and pending deploy-tag conclusions (GitHub API)
  check --session S [--branch B]         refresh, then list BLOCKERS for S; exit 1 if any.
                                         Run before rebase / push / "ready" / tag.
  session S --role R [--owns a,b]        register or update a session
  batch B --session S [--status X] [--pr N] [--note TEXT] [--later-track T[,T2]]
                                         register/update a batch branch (head/base from git)
  claim-migration N --session S --name NAME --branch B [--transfer-from S0 --approved-by WHO]
                                         a claim held by S0 moves to S only with both flags
  migration N --status merged|live|released
  tag-record TAG SHA --session S         record a deploy tag (tag-deploy.sh does this)
  tag-result TAG --conclusion C [--run-id ID]
  fact KEY VALUE --session S             env/infra fact (prod DB host, prod migration head, ...)
  ask --session S TEXT                   open question for the owner
  answer ID TEXT                         close it
  ab-assign BATCH SLICE --session S      A/B arm for an executor slice (balanced per batch)
  ab-result SLICE --field value ...      record slice outcome metrics
  decide --session S TEXT                record an OWNER decision; every other session's next
                                         `check` prints it once (no relays, W47 OWNER_RELAY)
  handover --from S0 --to S --approved-by WHO
                                         move S0's open batches + migration claims to S and mark
                                         S0 inactive (W47: a stale claim blocked a push)
  autotag approve B --approved-by "owner <date>" --quote "<owner words>"
                                         the ONLY way to approve auto-tag (a decide never does)
  autotag check B                        OK only if approved and every slice of B has a ready line
                                         (used by tag-deploy.sh --auto); judged for the batch's
                                         current PR: a track of a LATER PR is skipped only when
                                         recorded with `batch B --later-track T` (cleared by T's own
                                         ready); the approval covers the PR it was given for
                                         (AUTOTAG_APPROVAL_SCOPE)
  train-label B                          W52: put `train:ready` on B's PR when `autotag check B` is
                                         OK, else remove it (`ready` and `autotag approve` do this
                                         too); the deploy train merges only labeled PRs
  ready SLICE --report P (--pr N | --sha MERGE_SHA) [--batch B] [--branch BR] [--session S]
                                         record the slice "ready" ONLY if the PR's merge commit tree has
                                         a green FAST PR check (W52) or a VALID full gate, and every row of the report's
                                         `## Acceptance` table has evidence (LIVE excepted); a PLATFORM
                                         row needs an existing capture older than the slice's first
                                         commit (or "waived: <reason>"). Exit 1 and say why otherwise.
  done SLICE --report P --tag TAG        record "done": needs "ready" recorded, TAG's tag-result =
                                         success, and the LIVE row filled. Only these two lines may be
                                         quoted to the owner as ready / done; otherwise "in progress".
  suite-lock acquire|release --session S [--what TEXT]
                                         one full test suite on this Mac at a time (W47: two
                                         suites at once cost ~4 h); `check` reports the holder

W50 batch ledger (grill 2026-12-07 G1/G2/G3/G7): ownership is by BATCH, `--session` is
optional everywhere (old forms keep working; session-keyed claims are still honoured).
  item add BATCH ID --track SLICE --text T [--decision D<n>] [--severity critical|normal]
  item set ID --status todo|doing|waiting|done [--evidence E] [--batch B]
  drop ID --approved-by "owner <date>" (--successor ITEM | --decision D<n>) [--batch B]
                                         a drop names the item that replaces it, or the decision
                                         that retires it (stored on the item); never a silent move
                                         items gate `ready`/`done` of their track (slice)
  ask TEXT --batch B --rec R [--scope]   prints Q<n>; a near-duplicate exits 3 with the
                                         earlier answer ("duplicate of Q<n>: ...") or
                                         "already open as Q<n>"
  answer Q<n> TEXT                       (the old integer id still works)
  decide TEXT [--batch B] [--items I1,I2] [--rules-out T] [--supersedes D<n>]
                                         supersede marks the old decision's items re-brief
  ledger [--batch B] [--max-chars N]     the batch ledger (the SessionStart hook and the
                                         fasttrack-handoff skill print it); no batch = one
                                         line per active batch
  claim-migration N --batch B ...        claim for a batch; `check --batch B` compares
                                         batch-to-batch (migrations, `batch --owns` paths)

W50b (grill 2026-12-07 G9/G10; components + rules from fasttrack/components.py, else warnings):
  ask TEXT --batch B --rec R [--checked "p1,p2"] [--rules R1,R2] [--not-answered WHY]
                                         searches the batch's component docs, GLOSSARY.md,
                                         DECISIONS.md, pipeline-grill-*.md and decisions first:
                                         a strong match prints "answered by <file>:<line>: ..."
                                         and exits 4 (--not-answered records it anyway); weak
                                         matches (top 3) are attached to the recorded ask
  decide TEXT --batch B [--consistent | --overrides RULE --reason WHY]
                                         exits 5 when the text overlaps RULES.toml terms of the
                                         batch's components, unless one of the flags is given
  batch B --component c1,c2              ADDS to the batch's list (--component-set c1,c2 replaces
                                         it); `check --batch B` blocks paths of other components in
                                         the batch's diff vs the deploy tip (item add / claim-
                                         migration take --component, default the batch's)
  batch B --owner S|''  / --take-over    an owned batch keeps its owner (a note or --session never
                                         changes it); --owner sets it ('' clears), --take-over
                                         makes --session the owner
  msg TO TEXT [--batch B] [--session S]  message to a component or session (ledger + hook show
  msg --read (--batch B | --to X)        unread ones); --read marks them read

G-1217-workspace v3 §3b L1-L5 (batch-1217-workspace-tools):
  item add|set ... [--spec G-<MMDD>-<slug>@v<N> --row ROW] [--wave N] [--depends a,b]
                                         link an item to a spec row (item set can backfill it
                                         without --status); ledger shows [spec row] wN after a,b
  item set ID --status review            built, under review
  item set ID --status verified --report P
                                         the ONLY route to verified: from review, with an
                                         existing reviewer report (path stored on the item).
                                         verified (or done) items no longer hold ready/done
  spec-check G-<MMDD>-<slug>@v<N> [--batch B]
                                         rows of the spec's §10/§11 tables with no item, items of
                                         the spec whose row is not in it; exit 1 if any, 2 if the
                                         spec ($JULI_DESIGN_DIR/grills/<id>/v<N>.md) is missing
  spec-carry SPEC@vOLD SPEC@vNEW [--apply]
                                         PS-4: relink every non-dropped item of OLD whose row is
                                         in NEW (dry run unless --apply); prints the rows new in
                                         NEW (need items) and the rows removed (decide)
  ready ... --spec-waive D<n>            PS-2: ready refuses while spec-check --batch is not clean
                                         for a spec the batch's items name; D<n> waives that
  live-dupes                             PS-3: LIVE ids with more than one open row (read-only)
  next --batch B                         todo items whose --depends are all verified or done,
                                         by wave then id
  (stale) a doing/review item with no event for 24 h is [STALE] in `ledger` and a BLOCKED
                                         line in `check --batch`
  migrate-dir DEST                       copy STATE.json + events.jsonl to DEST (refused if DEST
                                         has a STATE.json), compare counts, print the export
                                         line; never deletes the source

W52 live results (owner D359/D360; the deploy workflow's live-check / screen-walk jobs):
  live-result TAG --new N --pre M --metrics K --run-id R [--unverifiable Z] [--disk P]
              [--screens S --screen-mismatches X --screen-failed F]
                                         record the tag's live result (deploy_watch.py does it
                                         from the job logs); new 0 auto-fills `done` for every
                                         ready slice of every batch the tag contains; new > 0
                                         adds a critical item LIVE-<time> to the tag's batches
  live-waive TAG --approved-by "owner <date>" --reason R
  live-gate [--no-fetch]                 exit 1 while the last deployed tag has a NEW live
                                         mismatch without a waiver, or no live result 60 min
                                         after it was tagged (tag-deploy.sh, the train)
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.parse
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from github_repo import resolve_repo  # noqa: E402

DEPLOY_BRANCH = "fasttrack/optimize-product"
REPO = resolve_repo()  # resolved once at import (env JULI_GITHUB_REPO / GITHUB_REPOSITORY)
STALE_HOURS = 24
MIGRATIONS_DIR = "backend/src/juli_backend/database/migrations/versions"
BATCH_STATUSES = ("building", "ready", "pr-open", "merged", "abandoned")
MIGRATION_STATUSES = ("claimed", "merged", "live", "released")
SLICE_STATES = ("in progress", "ready", "done")
SUITE_LOCK_STALE_HOURS = 6
ACTIVE_BATCH = ("building", "ready", "pr-open")
# the other BATCH_STATUSES: every status that occurs in code and in a real STATE.json is one of
# these five, so "not active" is exactly merged/abandoned (no "done"/"closed" batch status exists)
INACTIVE_BATCH = ("merged", "abandoned")
ITEM_STATUSES = ("todo", "doing", "review", "verified", "waiting", "done")
ITEM_CLOSED = ("done", "dropped")
# G-1217-workspace v3 §3b L2: a verified item no longer holds back its slice's ready/done
# (old items are never verified, so they keep today's rule: done or dropped).
ITEM_PASSES_SLICE = (*ITEM_CLOSED, "verified")
OPEN_ITEM_STATUSES = ("todo", "doing", "waiting", "review")  # not yet done, verified or dropped
ITEM_STALE_STATUSES = ("doing", "review")  # L3: no event for STALE_HOURS = a blocker
DEPS_MET = ("verified", "done")  # L4: `next` dispatches an item once these hold for its depends
SPEC_REF_RE = re.compile(r"G-\d{4}-[a-z0-9-]+@v\d+")
LEDGER_MAX_CHARS = 12000
LEDGER_MAX_FACTS = 10
LEDGER_FACT_DAYS = 7
HOOK_SESSION_KEEP_DAYS = 14
AB_FIELDS = (
    "owner_defects",
    "done_disproved",
    "evidence_rows",
    "evidence_total",
    "test_runs",
    "test_failures",
    "gate",
    "tokens",
    "wall_minutes",
)


# --------------------------------------------------------------------------------------
# storage
# --------------------------------------------------------------------------------------


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def git(*args: str, cwd: str | None = None, check: bool = True) -> str:
    out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {out.stderr.strip()}")
    return out.stdout.strip()


def state_dir() -> Path:
    env = os.environ.get("JULI_FASTTRACK_STATE_DIR")
    if env:
        return Path(env)
    common = Path(git("rev-parse", "--git-common-dir"))
    if not common.is_absolute():
        common = Path.cwd() / common
    return common.resolve() / "fasttrack-state"


def empty_state() -> dict[str, Any]:
    return {
        "version": 1,
        "updated_at": None,
        "deploy_branch": {"name": DEPLOY_BRANCH, "tip": None, "checked_at": None},
        "sessions": {},
        "batches": {},
        "migrations": {},
        "tags": [],
        "facts": {},
        "asks": [],
        "ab": {},
        "decisions": [],
        "suite_lock": None,
        "slices": {},
        "items": [],
        "messages": [],
    }


#: A writer holds the state lock for milliseconds. A holder that is frozen (the Mac slept with a
#: session mid-write) or slow used to block every other session without a word
#: (GAP-deploy-watch-holds-state-lock: 3.5 h on 2026-12-25). A caller that gives no wait now
#: says who holds the lock after LOCK_NOTICE_S and stops after LOCK_MAX_WAIT_S.
LOCK_NOTICE_S = 10.0
LOCK_MAX_WAIT_S = 120.0
LOCK_HOLDER_FILE = "STATE.lock.holder"


def _lock_max_wait() -> float:
    raw = os.environ.get("JULI_STATE_LOCK_WAIT_S", "")
    try:
        return float(raw) if raw else LOCK_MAX_WAIT_S
    except ValueError:
        return LOCK_MAX_WAIT_S


def _write_holder(d: Path) -> None:
    """Best effort: who holds the lock and since when, for a waiter's message."""
    try:
        (d / LOCK_HOLDER_FILE).write_text(
            json.dumps({"pid": os.getpid(), "at": time.time(), "cmd": " ".join(sys.argv[:4])})
        )
    except OSError:
        pass


def _clear_holder(d: Path) -> None:
    try:
        (d / LOCK_HOLDER_FILE).unlink()
    except OSError:
        pass


def lock_holder(d: Path) -> str:
    """`pid 123 (state.py item set), held 42 s`, or what is known when the note is missing."""
    try:
        note = json.loads((d / LOCK_HOLDER_FILE).read_text())
        age = max(0, int(time.time() - float(note["at"])))
        return f"pid {int(note['pid'])} ({note.get('cmd') or '?'}), held {age} s"
    except (OSError, ValueError, KeyError, TypeError):
        return "an unknown process (no holder note; it may run an older state.py)"


def _lock(lock: Any, wait_s: float | None, d: Path | None = None) -> None:
    """Take the state lock. With `wait_s`: give up after it (TimeoutError), silently, as the
    SessionStart hook needs. Without: name the holder after LOCK_NOTICE_S and stop after
    JULI_STATE_LOCK_WAIT_S (default LOCK_MAX_WAIT_S) with a message, never hang for good."""
    quiet = wait_s is not None
    limit = wait_s if wait_s is not None else _lock_max_wait()
    start = time.monotonic()
    noticed = False
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            waited = time.monotonic() - start
            if waited >= limit:
                if quiet or d is None:
                    raise TimeoutError("state lock busy") from None
                raise SystemExit(
                    f"state.py: the state lock is held by {lock_holder(d)}; gave up after "
                    f"{int(waited)} s. This step wrote nothing; an earlier step of the same "
                    "command may already be recorded, and running the command again is safe. "
                    "If that process is frozen (the Mac slept), wake it or end it first. "
                    "JULI_STATE_LOCK_WAIT_S changes the wait."
                ) from None
            if not quiet and d is not None and not noticed and waited >= LOCK_NOTICE_S:
                noticed = True
                print(
                    f"state.py: waiting for the state lock, held by {lock_holder(d)}",
                    file=sys.stderr,
                )
            time.sleep(0.01)


def read_state() -> dict[str, Any]:
    """Unlocked read (STATE.json is replaced atomically), defaults filled in."""
    path = state_dir() / "STATE.json"
    st = json.loads(path.read_text()) if path.exists() else empty_state()
    for k, v in empty_state().items():
        st.setdefault(k, v)
    return st


@contextlib.contextmanager
def locked_state(write: bool = True, wait_s: float | None = None):
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "STATE.lock", "w") as lock:
        _lock(lock, wait_s, d)
        _write_holder(d)
        try:
            path = d / "STATE.json"
            st = json.loads(path.read_text()) if path.exists() else empty_state()
            for k, v in empty_state().items():
                st.setdefault(k, v)
            yield st
            if write:
                st["updated_at"] = now()
                fd, tmp = tempfile.mkstemp(dir=d, prefix=".STATE.", suffix=".json")
                with os.fdopen(fd, "w") as f:
                    f.write(dump_state(st))
                os.replace(tmp, path)
        finally:
            _clear_holder(d)


def dump_state(st: dict[str, Any]) -> str:
    """One top-level key per line, each value compact. The C JSON encoder is used only
    without `indent`; `indent=2` cost ~100 ms per write on a 350 kB state, which the
    SessionStart hook pays on every start (W50b D3: hook budget 300 ms)."""
    body = ",\n".join(
        f"{json.dumps(k)}: {json.dumps(st[k], ensure_ascii=False, sort_keys=True)}"
        for k in sorted(st)
    )
    return "{\n" + body + "\n}\n"


def event(kind: str, **data: Any) -> None:
    """Append one event. Each event carries the writing Claude Code session's id when the
    environment has one (CLAUDE_CODE_SESSION_ID), so pipeline-eval can tie spend to items.
    The field is optional: events from older copies of this file, cron and hand runs have none,
    and every reader must accept both (batch-1221-ledger-cost)."""
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID", "").strip()
    if sid and "session_id" not in data:
        data["session_id"] = sid
    with open(d / "events.jsonl", "a") as f:
        f.write(json.dumps({"at": now(), "kind": kind, **data}, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------------------
# remote reads (all best-effort: a failure is reported, never silently treated as fresh)
# --------------------------------------------------------------------------------------


def remote_tip() -> str | None:
    out = subprocess.run(
        ["git", "ls-remote", "origin", f"refs/heads/{DEPLOY_BRANCH}"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if out.returncode != 0 or not out.stdout.strip():
        return None
    return out.stdout.split()[0]


def github_token() -> str | None:
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if tok:
        return tok
    out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True)
    return out.stdout.strip() or None


def github_get(path: str) -> Any:
    """GET api.github.com via curl (gh's Go TLS fails in the sandbox; curl works)."""
    tok = github_token()
    if not tok:
        raise RuntimeError("no GitHub token (gh auth token is empty)")
    cmd = [
        "curl",
        "-sS",
        "-f",
        "-H",
        f"Authorization: Bearer {tok}",
        "-H",
        "Accept: application/vnd.github+json",
        f"https://api.github.com{path}",
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(f"GET {path}: {out.stderr.strip()[:200]}")
    return json.loads(out.stdout)


def deploy_run_for_tag(tag: str) -> dict[str, Any] | None:
    q = urllib.parse.quote(tag)
    data = github_get(
        f"/repos/{REPO}/actions/workflows/fasttrack-deploy.yml/runs?branch={q}&per_page=5"
    )
    runs = data.get("workflow_runs") or []
    return runs[0] if runs else None


def remote_head(branch: str) -> str | None:
    """The sha of origin's `branch`, or None when it is not pushed (or origin is unreadable)."""
    try:
        out = subprocess.run(
            ["git", "ls-remote", "origin", f"refs/heads/{branch}"],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    return out.stdout.split()[0]


def current_head(name: str, b: dict[str, Any]) -> str | None:
    """The batch branch's head from git now; the stored head only when git has no such ref."""
    return git("rev-parse", "--verify", "-q", f"{name}^{{commit}}", check=False) or b.get("head")


def batch_landed(name: str, b: dict[str, Any], tip: str) -> bool:
    """True when the batch's current head is on the tip.

    A batch registered before anything was built has head == base (often == tip); that is
    not a merge (2026-11-17: batch-1117a was marked merged 3 commits ahead of the tip).
    """
    head = current_head(name, b)
    if head:
        b["head"] = head
    if not head or head == b.get("base"):
        return False
    return is_ancestor(head, tip)


def is_ancestor(a: str, b: str) -> bool:
    return (
        subprocess.run(["git", "merge-base", "--is-ancestor", a, b], capture_output=True).returncode
        == 0
    )


# --------------------------------------------------------------------------------------
# logic
# --------------------------------------------------------------------------------------


def refresh(st: dict[str, Any]) -> list[str]:
    """Update tip, batch merge status and tag conclusions. Returns warnings."""
    warn: list[str] = []
    tip = None
    try:
        tip = remote_tip()
    except (OSError, RuntimeError, subprocess.SubprocessError) as e:
        warn.append(f"could not read origin tip: {e}")
    if tip:
        old = st["deploy_branch"].get("tip")
        st["deploy_branch"].update(tip=tip, checked_at=now())
        if old != tip:
            event("tip-moved", old=old, new=tip)
        subprocess.run(
            ["git", "fetch", "-q", "origin", DEPLOY_BRANCH], capture_output=True, timeout=120
        )
        for name, b in st["batches"].items():
            if b.get("status") in ("merged", "abandoned"):
                continue
            if batch_landed(name, b, tip):
                b.update(status="merged", updated_at=now())
                event("batch-merged", batch=name, head=b["head"], tip=tip)
            else:
                rh = remote_head(name)
                b.update(remote_head=rh, pushed=bool(rh) and rh == b.get("head"))
    elif not warn:
        warn.append("origin tip unreadable (network?) — state may be stale")
    if tip:
        warn += backfill_tags(st)[1]
    warn += fill_tag_results(st)
    return warn


BACKFILL_CAP = 10  # most deploy tags one back-fill records (each costs a deploy-run read)


def pin_tags_floor(st: dict[str, Any]) -> str | None:
    """The back-fill floor, stored once in state (deploy_branch.tags_floor): the OLDEST recorded
    tag's time when it is first needed, and never lowered after. A tag recorded later that is older
    (by hand, or named to deploy_watch / done) does not move it, so it cannot pull in the history
    before the ledger. None while no tag is recorded (a fresh state imports nothing)."""
    db = st["deploy_branch"]
    if not db.get("tags_floor") and st["tags"]:
        db["tags_floor"] = min(tag_time_key(t) for t in st["tags"])
    return db.get("tags_floor")


def backfill_tags(
    st: dict[str, Any], want: str | None = None, remote: dict[str, str] | None = None
) -> tuple[list[str], list[str]]:
    """Record origin's unrecorded deploy tags (unrecorded_remote_tags: since the floor, plus
    `want`), at most BACKFILL_CAP a call, newest first; the rest wait for the next call, with a
    warning. Returns (tags recorded, warnings). The train pushes its tag from GitHub, where there
    is no state. A network failure warns and records nothing (GAP-train-tags-backfill)."""
    if remote is None:
        try:
            remote = remote_deploy_tags()
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            return [], [f"could not read origin's deploy tags: {e}"]
    pin_tags_floor(st)
    new = unrecorded_remote_tags(st, remote, want)
    warn: list[str] = []
    if len(new) > BACKFILL_CAP:
        keep = {tag for tag, _ in new[-BACKFILL_CAP:]} | ({want} if want else set())
        rest = len([x for x in new if x[0] not in keep])
        new = [x for x in new if x[0] in keep]
        warn.append(
            f"{rest} more unrecorded deploy tags since the floor; the next refresh records up "
            f"to {BACKFILL_CAP} more"
        )
    for tag, sha in new:
        st["tags"].append(
            {
                "tag": tag,
                "sha": sha,
                "session": "refresh",
                "at": now(),
                "conclusion": "pending",
                "run_id": None,
            }
        )
        event("tag", tag=tag, sha=sha, session="refresh")
    return [tag for tag, _ in new], warn


def fill_tag_results(st: dict[str, Any], only: list[str] | None = None) -> list[str]:
    """Read the deploy run of every tag without a result (or of `only` those tags): one read per
    tag. Returns warnings."""
    warn: list[str] = []
    for t in st["tags"]:
        if only is not None and t["tag"] not in only:
            continue
        if t.get("conclusion") in _RUNNING:
            try:
                run = deploy_run_for_tag(t["tag"])
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as e:
                warn.append(f"could not read deploy run for {t['tag']}: {e}")
                continue
            if run:
                t["run_id"] = run["id"]
                t["conclusion"] = run.get("conclusion") or run.get("status")
                if run.get("conclusion"):
                    event(
                        "tag-result", tag=t["tag"], conclusion=run["conclusion"], run_id=run["id"]
                    )
    return warn


def ensure_tag_recorded(tag: str, *, fill: bool = True) -> list[str]:
    """Before refusing "tag … is not recorded": back-fill from origin (and read the new tags'
    deploy runs when `fill`) unless `tag` is already in state. Returns warnings; the refusal
    then happens only for a tag origin does not have. origin is read outside the state lock, and
    STATE.json is written only when a tag is recorded (a refusal leaves it byte-identical)."""
    with locked_state(write=False) as st:
        if _tag_index(st, tag) is not None:
            return []
        snap = {"tags": list(st["tags"]), "deploy_branch": dict(st["deploy_branch"])}
    try:
        remote = remote_deploy_tags()
    except (OSError, RuntimeError, subprocess.SubprocessError) as e:
        return [f"could not read origin's deploy tags: {e}"]
    pin_tags_floor(snap)
    if not unrecorded_remote_tags(snap, remote, tag):
        return []
    with locked_state() as st:
        added, warn = backfill_tags(st, want=tag, remote=remote)
        if fill and added:
            warn += fill_tag_results(st, only=added)
    return warn


def migration_numbers_in(ref: str) -> set[int]:
    out = git("ls-tree", "--name-only", f"{ref}:{MIGRATIONS_DIR}", check=False)
    nums = set()
    for line in out.splitlines():
        m = re.match(r"(\d{3,})_", line)
        if m:
            nums.add(int(m.group(1)))
    return nums


def claim_batch(claim: dict[str, Any]) -> str | None:
    """The batch a migration claim belongs to: its `batch`, else (claims made before W50)
    the branch it was claimed for, which is the batch branch."""
    return claim.get("batch") or claim.get("branch")


def claim_holder(claim: dict[str, Any]) -> str | None:
    return claim.get("batch") or claim.get("session")


def owns_claim(claim: dict[str, Any], session: str | None, batch: str | None) -> bool:
    return bool(
        (session and claim.get("session") == session) or (batch and claim_batch(claim) == batch)
    )


def _paths_overlap(a: str, b: str) -> bool:
    a, b = a.rstrip("/"), b.rstrip("/")
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def path_overlaps(st: dict[str, Any], batch: str) -> list[str]:
    """Other active batches whose `--owns` paths overlap `batch`'s."""
    mine = st["batches"].get(batch, {}).get("owns") or []
    out = []
    for name, b in sorted(st["batches"].items()):
        if name == batch or b.get("status") not in ACTIVE_BATCH:
            continue
        both = sorted(
            {f"{x}~{y}" for x in mine for y in b.get("owns") or [] if _paths_overlap(x, y)}
        )
        if both:
            out.append(f"owned paths overlap with batch {name}: {', '.join(both)}")
    return out


def blockers(
    st: dict[str, Any],
    session: str | None,
    branch: str | None,
    batch: str | None = None,
    *,
    now: dt.datetime | None = None,
) -> tuple[list[str], list[str]]:
    """(blocking, advisory) messages for `session` and/or `batch` working on `branch`."""
    who = batch or session
    block: list[str] = []
    adv: list[str] = []
    tip = st["deploy_branch"].get("tip")
    if not tip:
        block.append("deploy-branch tip unknown — run `state.py refresh` with network")
    # pending / failed tags
    if st["tags"]:
        last = tags_by_time(st)[-1]
        if last.get("conclusion") in (None, "pending", "in_progress", "queued"):
            block.append(
                f"deploy tag {last['tag']} ({last['sha'][:8]}) has no result yet — do not tag or merge on top"
            )
        elif not deploy_succeeded(last):
            adv.append(
                f"last deploy tag {last['tag']} FAILED ({last.get('conclusion')}) — prod is NOT at {last['sha'][:8]}"
            )
        elif last.get("conclusion") != "success":
            adv.append(
                f"last deploy tag {last['tag']}: deploy OK (prod is at {last['sha'][:8]}), "
                f"live check failed/waived (run {last.get('conclusion')})"
            )
    if branch:
        head = git("rev-parse", branch, check=False)
        if tip and head and not is_ancestor(tip, head):
            block.append(
                f"{branch} does not contain the deploy tip {tip[:8]} — merge origin/{DEPLOY_BRANCH} first"
            )
        # migration numbers on the branch that nobody claimed / someone else claimed
        if tip:
            new_nums = migration_numbers_in(branch) - migration_numbers_in(tip)
            for n in sorted(new_nums):
                c = st["migrations"].get(str(n))
                if not c:
                    block.append(
                        f"migration {n} on {branch} is not claimed — `state.py claim-migration {n} ...`"
                    )
                elif not owns_claim(c, session, batch):
                    block.append(f"migration {n} is claimed by {claim_holder(c)}, not {who}")
    if batch:
        block.extend(path_overlaps(st, batch))
        block.extend(stale_blockers(st, batch, now=now))
        cblock, cadv = component_problems(st, batch, branch)
        block.extend(cblock)
        adv.extend(cadv)
    for a in st["asks"]:
        if a.get("status") == "open" and (
            (session and a.get("session") == session) or (batch and a.get("batch") == batch)
        ):
            adv.append(f"open owner ask #{a['id']} (Q{a['id']}): {a['text'][:120]}")
    me = st["sessions"].get(session, {}) if session else st["batches"].get(batch or "", {})
    seen = me.get("decisions_seen", 0)
    for d in st["decisions"]:
        if d["id"] > seen and (not session or d.get("by") != session):
            adv.append(
                f"OWNER DECISION #{d['id']} ({d['at']}, via {d.get('by')}): {d['text'][:200]}"
            )
    lock = st.get("suite_lock")
    if lock and lock.get("session") != session:
        adv.append(
            f"full test suite running: {lock.get('session')} since {lock.get('at')} ({lock.get('what', '')}) "
            "— don't start another (`suite-lock acquire` refuses)"
        )
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=STALE_HOURS)
    for name, b in st["batches"].items():
        if b.get("status") in ("building", "ready", "pr-open") and b.get("updated_at"):
            if dt.datetime.fromisoformat(b["updated_at"].replace("Z", "+00:00")) < cutoff:
                adv.append(f"batch {name} ({b.get('session')}) not updated for > {STALE_HOURS} h")
    return block, adv


def hours_since(ts: str) -> float:
    t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return (dt.datetime.now(dt.timezone.utc) - t).total_seconds() / 3600


def mark_decisions_seen(st: dict[str, Any], session: str | None, batch: str | None = None) -> None:
    if not st["decisions"]:
        return
    last = st["decisions"][-1]["id"]
    if session and session in st["sessions"]:
        st["sessions"][session]["decisions_seen"] = last
    elif not session and batch and batch in st["batches"]:
        st["batches"][batch]["decisions_seen"] = last


def handover(st: dict[str, Any], src: str, dst: str, approved_by: str) -> list[str]:
    """Move src's open batches and migration claims to dst; src becomes inactive."""
    moved: list[str] = []
    for name, b in st["batches"].items():
        if b.get("session") == src and b.get("status") in ("building", "ready", "pr-open"):
            b.update(session=dst, updated_at=now(), handed_over_from=src)
            moved.append(f"batch {name}")
    for n, m in st["migrations"].items():
        if m.get("session") == src and m.get("status") == "claimed":
            m.update(session=dst, transferred_from=src, approved_by=approved_by)
            moved.append(f"migration {n}")
    s0 = st["sessions"].setdefault(src, {})
    s0["role"] = f"inactive: handed over to {dst} ({approved_by})"
    s0["updated_at"] = now()
    lock = st.get("suite_lock")
    if lock and lock.get("session") == src:
        st["suite_lock"] = None
        moved.append("suite lock released")
    event("handover", from_session=src, to_session=dst, approved_by=approved_by, moved=moved)
    return moved


def suite_lock(st: dict[str, Any], action: str, session: str, what: str) -> str | None:
    """None on success, else the refusal message."""
    lock = st.get("suite_lock")
    if action == "acquire":
        if (
            lock
            and lock.get("session") != session
            and hours_since(lock["at"]) < SUITE_LOCK_STALE_HOURS
        ):
            return f"full suite already running: {lock['session']} since {lock['at']} ({lock.get('what', '')})"
        st["suite_lock"] = {"session": session, "what": what, "at": now()}
        event("suite-lock", action="acquire", session=session, what=what, took_stale=bool(lock))
        return None
    if lock and lock.get("session") != session:
        return f"suite lock is held by {lock['session']}, not {session}"
    st["suite_lock"] = None
    event("suite-lock", action="release", session=session)
    return None


def ab_assign(st: dict[str, Any], batch: str, slice_id: str, session: str) -> str:
    ab = st["ab"].setdefault(batch, {})
    if slice_id in ab:
        return ab[slice_id]["arm"]
    counts = {"A": 0, "B": 0}
    for s in ab.values():
        counts[s["arm"]] += 1
    # balanced: the arm with fewer slices; ties alternate by batch-wide order
    arm = (
        "A"
        if counts["A"] < counts["B"]
        else "B"
        if counts["B"] < counts["A"]
        else ("A" if len(ab) % 2 == 0 else "B")
    )
    ab[slice_id] = {"arm": arm, "session": session, "assigned_at": now(), "result": {}}
    event("ab-assign", batch=batch, slice=slice_id, arm=arm, session=session)
    return arm


# --------------------------------------------------------------------------------------
# slice states: "ready" and "done" are recorded only when the evidence checks out (W49 G1)
# --------------------------------------------------------------------------------------

_ROW_RE = re.compile(r"^\s*\|(.*)\|\s*$")
_SEP_RE = re.compile(r"^[\s:|-]+$")
# W50 A7: a DATA row (shape probe, printed by brief_rules.py) must predate the code like a
# PLATFORM capture; DATAJOB (dry run of the slice's own job) is made after it, so not checked.
_DATA_ROW = re.compile(r"(?i)^DATA(?!JOB)")
_PATH_TOKEN = re.compile(r"""[`'"(),;<>\[\]]""")


def split_cells(row: str) -> list[str]:
    """Split a table row on pipes that are neither escaped (`\\|`, unescaped in the cell) nor
    inside backticks."""
    cells, cur, tick, i = [], [], False, 0
    while i < len(row):
        ch = row[i]
        if ch == "\\" and i + 1 < len(row) and row[i + 1] == "|":
            cur.append("|")
            i += 2
            continue
        if ch == "`":
            tick = not tick
        if ch == "|" and not tick:
            cells.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    cells.append("".join(cur).strip())
    return cells


def parse_acceptance(text: str) -> list[dict[str, str]]:
    """Rows of the report's `## Acceptance` table: {id, evidence, cells}. The evidence column
    is found by its header name (case-insensitive); a row shorter than that column has empty
    evidence. Raises ValueError when there is no table, no header or no evidence column."""
    rows: list[dict[str, str]] = []
    in_section = False
    ev_idx: int | None = None
    seen_header = False
    for line in text.splitlines():
        if re.match(r"^##\s+Acceptance\b", line):
            in_section = True
            continue
        if in_section and re.match(r"^##\s", line):
            break
        if not in_section:
            continue
        m = _ROW_RE.match(line)
        if not m or _SEP_RE.match(m.group(1)):
            continue
        cells = split_cells(m.group(1))
        if not seen_header:
            seen_header = True
            names = [c.strip().lower() for c in cells]
            if "evidence" not in names:
                raise ValueError("the `## Acceptance` table has no evidence column in its header")
            ev_idx = names.index("evidence")
            continue
        assert ev_idx is not None
        rows.append(
            {
                "id": cells[0],
                "evidence": cells[ev_idx] if ev_idx < len(cells) else "",
                "cells": cells,
            }
        )
    if not seen_header:
        raise ValueError("the report has no `## Acceptance` table with an evidence column")
    return rows


def _load_gate_status() -> Any:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "fasttrack_gate_status", Path(__file__).resolve().parent / "gate_status.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def pr_merge_sha_and_tree(pr: int, get: Any) -> tuple[str | None, str | None, str | None]:
    """(merge commit sha, its tree, problem) for a PR, from GitHub: the gate artifact is keyed
    by the tree of the PR's MERGE commit (fasttrack-pr.yml), not of its head."""
    data = get(f"/repos/{REPO}/pulls/{pr}")
    merge = data.get("merge_commit_sha")
    if not merge:
        return (
            None,
            None,
            f"PR #{pr} has no merge_commit_sha yet (conflicts, or GitHub is still computing it)",
        )
    tree = ((get(f"/repos/{REPO}/git/commits/{merge}") or {}).get("tree") or {}).get("sha")
    if not tree:
        return merge, None, f"could not read the tree of merge commit {merge[:12]}"
    return merge, tree, None


def gate_problem(sha: str | None, get: Any, pr: int | None = None) -> tuple[str | None, str | None]:
    """(problem or None, the merge sha checked). None = gate_status says VALID for the tree
    (CI run, or a full non-fast local run: gate_status.gate decides that, not this function).
    `sha` must be a MERGE commit sha; with `pr` it is resolved from GitHub."""
    gs = _load_gate_status()
    if pr is not None:
        sha, tree, problem = pr_merge_sha_and_tree(pr, get)
        if problem:
            return problem, sha
    else:
        assert sha
        try:
            tree = gs.resolve_tree(sha)
        except gs.UnresolvedRef as exc:
            return f"gate not checked: {exc}", sha
    local_ok, rows = gs.gate(tree, state_dir())
    ci_ok, detail = False, ""
    try:
        ci_ok, detail = gs.ci_gate(tree, get, REPO)
    except Exception as exc:  # network / token: a full local record can still stand
        detail = f"could not check GitHub: {str(exc)[:160]}"
    if ci_ok or local_ok:
        return None, sha
    hint = (
        ""
        if pr is not None
        else ". The gate is keyed by the tree of the PR's merge commit: if this is a PR head sha, use --pr N"
    )
    return (
        f"gate is not VALID for sha {str(sha)[:12]} (tree {tree[:12]}): ci {detail}; "
        f"local {rows[0][1] if rows else 'no record'}{hint}"
    ), sha


def ready_gate_check(
    sha: str | None, get: Any, pr: int | None = None
) -> tuple[str | None, str | None, str]:
    """(problem or None, merge sha, kind). kind is "full" when `gate_problem` found a full-gate
    VALID, "fast" when only the fast PR check (`fasttrack-pr.yml`) is green, "" on a problem.
    Printed words must match it: only "full" may say VALID (WS-gap GAP-ready-says-gate-valid)."""
    full_problem, merge_sha = gate_problem(sha, get, pr)
    if not full_problem:
        return None, merge_sha, "full"
    gs = _load_gate_status()
    if pr is not None:
        merge_sha, tree, problem = pr_merge_sha_and_tree(pr, get)
        if problem:
            return problem, merge_sha, ""
    else:
        assert sha
        try:
            tree = gs.resolve_tree(sha)
        except gs.UnresolvedRef as exc:
            return f"gate not checked: {exc}", sha, ""
    try:
        ok, detail = gs.fast_gate(str(tree), get, REPO)
    except Exception as exc:  # network / token
        ok, detail = False, f"could not check GitHub: {str(exc)[:160]}"
    if ok:
        return None, merge_sha, "fast"
    return (
        (
            f"{full_problem}; fast PR check: {detail}. `ready` needs the fast PR check green on this "
            "merge tree: wait for fasttrack-pr.yml on the PR (push the merged tip if it is stale); "
            "no per-PR full gate is needed, the train's gate0 runs it before the tag (D778)"
        ),
        merge_sha,
        "",
    )


def ready_gate_problem(
    sha: str | None, get: Any, pr: int | None = None
) -> tuple[str | None, str | None]:
    """W52 T2: `ready` needs the FAST PR check green for the PR's merge-commit tree (the full gate
    runs once per deploy train). A full-gate record (gate_problem) still counts. Same return shape
    as gate_problem; `ready_gate_check` also says which of the two passed."""
    problem, merge_sha, _kind = ready_gate_check(sha, get, pr)
    return problem, merge_sha


# --------------------------------------------------------------------------------------
# W52 T1a: the `train:ready` label is how the deploy train (CI) learns what STATE.json knows
# --------------------------------------------------------------------------------------


def _load_train() -> Any:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "fasttrack_train", Path(__file__).resolve().parent / "train.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def origin_is_repo() -> bool:
    """The label lives on REPO: never touch GitHub from a clone of anything else (test repos)."""
    out = subprocess.run(["git", "remote", "get-url", "origin"], capture_output=True, text=True)
    url = out.stdout.strip().removesuffix(".git") if out.returncode == 0 else ""
    return url.endswith(REPO) and url[: -len(REPO)].endswith(("/", ":"))


def sync_train_label(batch: str) -> str:
    """Put `train:ready` on the batch PR when every slice is ready AND the owner approved auto-tag
    (autotag_problems is empty); take it off otherwise. Best effort: prints why it did nothing."""
    if os.environ.get("JULI_TRAIN_LABEL", "1") == "0":
        return "train label: skipped (JULI_TRAIN_LABEL=0)"
    if not origin_is_repo():
        return f"train label: skipped (origin is not {REPO})"
    with locked_state(write=False) as st:
        problems = autotag_problems(st, batch)
        known = (st["batches"].get(batch) or {}).get("pr")
        later = deferred_tracks(st, batch)
    try:
        tr = _load_train()
        tok = github_token()
        if not tok:
            return "train label: not synced (no GitHub token)"
        api = tr.curl_api(tok)
        pr = tr.find_batch_pr(api, REPO, batch, int(known) if known else None)
        if pr is None:
            return f"train label: no open PR from {batch} into {DEPLOY_BRANCH} yet"
        msg = tr.sync_label(api, REPO, pr, problems)
    except Exception as exc:  # network / token: the recorded state still stands
        return f"train label: not synced ({str(exc)[:160]}); retry: state.py train-label {batch}"
    event("train-label", batch=batch, pr=pr, ready=not problems)
    return (
        "train label: "
        + msg
        + ("" if not problems else f" ({len(problems)} condition(s) open)")
        + (f"; deferred tracks (later PR): {', '.join(later)}" if later else "")
    )


def is_waived(evidence: str) -> bool:
    return bool(re.match(r"(?i)^waived\b[\s:,;.—–-]*\w", evidence.strip()))


_MOVED_PREFIX = re.compile(r"(?i)^moved(\s*:|\s+to\b)")


def is_moved(item: dict[str, Any], st: dict[str, Any]) -> bool:
    """A done item closed as re-filed elsewhere (ledger items cannot change batch). The evidence
    starts "moved:" or "moved to" and the FIRST whitespace-separated token after it (edge
    punctuation stripped) must resolve in the state: a batch in st["batches"] other than the
    item's own (as written or with "fasttrack/" prepended), or an item id that exists in ANOTHER
    batch with a status other than "dropped". Anything else (empty or unknown target, own batch,
    dropped target, a good name only later in the sentence) is not a move: the track stays
    required."""
    if item.get("status") != "done":
        return False
    ev = item.get("evidence")
    m = _MOVED_PREFIX.match(ev.strip()) if isinstance(ev, str) else None
    rest = ev.strip()[m.end() :].split() if m else []
    tok = rest[0].strip("()[],;:.\"'`") if rest else ""
    if not tok:
        return False
    own = item.get("batch")
    if any(n in st["batches"] and n != own for n in (tok, f"fasttrack/{tok}")):
        return True
    return any(
        i.get("id") == tok and i.get("batch") != own and i.get("status") != "dropped"
        for i in st["items"]
    )


def _paths_in(evidence: str) -> list[Path]:
    out = []
    for tok in _PATH_TOKEN.sub(" ", evidence).split():
        tok = tok.rstrip(".:")
        if "://" in tok or not ("/" in tok or tok.startswith("~")):
            continue
        if tok.lower() == "n/a" or not tok.strip("/"):
            continue  # the word "n/a" and a lone "/" are not paths (B9)
        out.append(Path(os.path.expanduser(tok)))
    return out


def newest_mtime(p: Path) -> float:
    """mtime of a file, or of the newest non-hidden file under a directory."""
    if p.is_dir() and p != Path(p.anchor):  # never walk the filesystem root (B9)
        times = [
            f.stat().st_mtime
            for f in p.rglob("*")
            if f.is_file() and not any(x.startswith(".") for x in f.relative_to(p).parts)
        ]
        return max(times) if times else p.stat().st_mtime
    return p.stat().st_mtime


def _first_commit_after(base: str | None, branch: str) -> int | None:
    if not base:
        return None
    first = git("log", "--reverse", "--format=%ct", f"{base}..{branch}", check=False).splitlines()
    return int(first[0]) if first else None


def _merge_that_brought_in(branch: str, ref: str) -> str | None:
    """The first merge on `ref`'s first-parent line whose second side holds `branch` (and whose
    first parent does not): the merge of that slice. None for a fast-forward or no such ref."""
    merges = git(
        "rev-list", "--first-parent", "--merges", "--reverse", f"{branch}..{ref}", check=False
    ).splitlines()
    for m in merges:
        if is_ancestor(branch, m):
            if is_ancestor(branch, f"{m}^1"):
                return None  # already on the first-parent line: fast-forwarded
            return m
    return None


def first_slice_commit_time(branch: str, batch_ref: str) -> int | None:
    """Time of the slice's first commit. Normally the commits since the merge-base with the batch
    branch. A track already MERGED into the batch has none there (its tip is in the batch), so the
    batch base is used instead: the merge-base with the deploy tip (B8 A15), which still lists the
    slice's own commits."""
    # origin first: a stale local batch ref dates the merge-base too early (B9, as for the deploy tip)
    for ref in (f"origin/{batch_ref}", batch_ref):
        base = git("merge-base", branch, ref, check=False)
        if base:
            ct = _first_commit_after(base, branch)
            if ct is not None:
                return ct
            break
    # b10: merged already. The slice's own commits are those its merge brought in (M^1..branch);
    # the deploy merge-base below would date them at the batch's first commit, or find none at
    # all once the batch is in the deploy tip (t1g4 after PR 2430).
    for ref in (f"origin/{batch_ref}", batch_ref):
        merge = _merge_that_brought_in(branch, ref)
        if merge:
            return _first_commit_after(f"{merge}^1", branch)
    # origin first: a local deploy branch checked out in an old worktree can be weeks behind,
    # and an old merge-base dates the slice's first commit far too early.
    for ref in (f"origin/{DEPLOY_BRANCH}", DEPLOY_BRANCH):
        base = git("merge-base", branch, ref, check=False)
        if base:
            return _first_commit_after(base, branch)
    return None


def evidence_problems(
    rows: list[dict[str, str]], branch: str, batch_ref: str | None, *, for_ready: bool
) -> list[str]:
    problems: list[str] = []
    if not rows:
        return ["the report has no `## Acceptance` table rows"]
    for r in rows:
        rid, ev = r["id"], r["evidence"]
        if rid.upper() in ("LIVE", "SCREEN") and for_ready:
            continue  # filled after the deploy; `done` checks it
        if not ev:
            problems.append(f"row {rid}: evidence cell is empty")
            continue
        if rid.upper().startswith("PLATFORM") or _DATA_ROW.match(rid):
            if is_waived(ev):
                continue
            if ev.lower().startswith("waived"):
                problems.append(f"row {rid}: 'waived' needs a reason after it")
                continue
            paths = _paths_in(ev)
            if not paths:
                problems.append(
                    f"row {rid}: evidence must be a capture/probe path (or 'waived: <reason>')"
                )
                continue
            if not batch_ref:
                problems.append(
                    f"row {rid}: batch unknown, so 'before the first commit' cannot be checked (--batch)"
                )
                continue
            ct = first_slice_commit_time(branch, batch_ref)
            if ct is None:
                problems.append(
                    f"row {rid}: no slice commits to compare against (commit before the evidence is checked)"
                )
                continue
            for path in paths:
                if not path.exists():
                    problems.append(f"row {rid}: {path} does not exist")
                elif int(newest_mtime(path)) > ct:
                    problems.append(
                        f"row {rid}: {path} is newer than the slice's first commit (evidence must predate the code)"
                    )
    return problems


def slice_batch(st: dict[str, Any], slice_id: str, override: str | None) -> str | None:
    if override:
        return override
    for batch, sl in st["ab"].items():
        if slice_id in sl:
            return batch
    return None


def render_slices(st: dict[str, Any]) -> list[str]:
    seen = dict(st.get("slices", {}))
    for batch, sl in st["ab"].items():
        for sid in sl:
            seen.setdefault(f"{batch}/{sid}", {"state": "in progress"})
    if not seen:
        return []
    lines = ["slices:"]
    for k, v in sorted(seen.items()):
        extra = f" sha={str(v.get('sha'))[:8]}" if v.get("sha") else ""
        extra += f" tag={v['tag']}" if v.get("tag") else ""
        lines.append(f"  {k:40} {v.get('state', 'in progress')}{extra}")
    return lines


def render(st: dict[str, Any]) -> str:
    lines = []
    db = st["deploy_branch"]
    lines.append(f"deploy tip  {str(db.get('tip'))[:12]}  (checked {db.get('checked_at')})")
    if st["tags"]:
        t = tags_by_time(st)[-1]
        lines.append(
            f"last tag    {t['tag']} {t['sha'][:8]} -> {t.get('conclusion')} (run {t.get('run_id')})"
        )
    lines.append("sessions:")
    older_hook = 0
    for n, s in sorted(st["sessions"].items()):
        if s.get("hook") and hours_since(s.get("seen_at") or "1970-01-01T00:00:00Z") > 24:
            older_hook += 1
            continue
        lines.append(f"  {n:16} {s.get('role', '')[:40]:40} owns={','.join(s.get('owns', []))}")
    if older_hook:
        lines.append(f"  (+{older_hook} hook-recorded sessions not seen in the last 24 h)")
    lines.append("batches:")
    for n, b in sorted(st["batches"].items()):
        lines.append(
            f"  {n:40} {b.get('status', ''):9} {b.get('session', ''):14} head={str(b.get('head'))[:8]} pr={b.get('pr')}"
        )
    lines.extend(render_slices(st))
    lines.append("migrations:")
    for n, m in sorted(st["migrations"].items(), key=lambda x: int(x[0])):
        lines.append(f"  {n} {m.get('name', '')} {m.get('status')} by {m.get('session')}")
    if st["facts"]:
        lines.append("facts:")
        for k, f in sorted(st["facts"].items()):
            lines.append(f"  {k} = {f.get('value')}  ({f.get('by')}, {f.get('at')})")
    if st.get("suite_lock"):
        lk = st["suite_lock"]
        lines.append(f"suite lock  {lk['session']} since {lk['at']} ({lk.get('what', '')})")
    if st["decisions"]:
        lines.append("owner decisions (latest 10):")
        for d in st["decisions"][-10:]:
            lines.append(f"  #{d['id']} {d['at']} via {d.get('by')}: {d['text'][:140]}")
    open_asks = [a for a in st["asks"] if a.get("status") == "open"]
    if open_asks:
        lines.append("open owner asks:")
        for a in open_asks:
            lines.append(f"  #{a['id']} [{a.get('session')}] {a['text'][:140]}")
    return "\n".join(lines)


# --------------------------------------------------------------------------------------
# W50 batch ledger: items (G3), questions asked once (G2), decisions + supersede (G7)
# --------------------------------------------------------------------------------------

# Words that carry no meaning for "is this the same question" (English + Vietnamese
# without diacritics: the text is folded to ASCII first).
_STOPWORDS = frozenset(
    "a an the is are be been to of for on in at it its this that these those should "
    "we do does did can could would will shall i you our my with and or vs as by from "
    "please which what when how also any there their then than if so "
    "co la va thi cua cho de nay do duoc nhung cac mot".split()
)
# Negations (and yes/no) are never stopwords: "drop X?" and "NOT drop X?" differ.
_NEGATIONS = frozenset("not no never dont doesnt yes khong dung chua".split())
_NUM_RE = re.compile(r"\d")
# Two questions are the same when >= 80 % of their meaningful words match (Dice) and no
# unmatched word carries a number. Calibrated on paraphrase pairs in
# tests/unit/test_fasttrack_w50_ledger.py: real paraphrases score 0.86-1.0, near-but-
# different questions score <= 0.75 or differ only in a number (t6/t8, 07:00/08:00, which
# score 0.80-0.83 and are caught by the number rule).
DUPLICATE_DICE = 0.8


def _fold(text: str) -> list[str]:
    t = text.replace("đ", "d").replace("Đ", "D")
    t = "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c))
    words = re.findall(r"[a-z0-9]+", t.lower())
    out = []
    for w in words:
        if w in _STOPWORDS:
            continue
        for suf in ("ing", "ed", "es", "s", "ly"):
            if len(w) > len(suf) + 3 and w.endswith(suf):
                w = w[: -len(suf)]
                break
        if w not in out:
            out.append(w)
    return out


def _word_match(a: str, b: str) -> bool:
    if a == b:
        return True
    if _NUM_RE.search(a + b) or min(len(a), len(b)) < 4:
        return False
    return a.startswith(b) or b.startswith(a) or SequenceMatcher(None, a, b).ratio() >= 0.8


def is_duplicate_question(a: str, b: str) -> bool:
    """Normalised word similarity (stdlib difflib per word, Dice over words); no LLM."""
    wa, wb = _fold(a), _fold(b)
    if not wa or not wb:
        return a.strip().lower() == b.strip().lower()
    used: set[int] = set()
    unmatched: list[str] = []
    for x in wa:
        for i, y in enumerate(wb):
            if i not in used and _word_match(x, y):
                used.add(i)
                break
        else:
            unmatched.append(x)
    unmatched += [y for i, y in enumerate(wb) if i not in used]
    if any(_NUM_RE.search(w) or w in _NEGATIONS for w in unmatched):
        return False
    return 2 * len(used) / (len(wa) + len(wb)) >= DUPLICATE_DICE


def find_duplicate(st: dict[str, Any], text: str, batch: str | None) -> dict[str, Any] | None:
    """The earlier ask this one repeats. With a batch: any question of that batch, or an
    answered question of another batch. Without one (old form): any answered question.
    Answered matches win over open ones."""
    pool = [
        a
        for a in st["asks"]
        if (batch and a.get("batch") == batch) or a.get("status") == "answered"
    ]
    hits = [a for a in pool if is_duplicate_question(text, a.get("text", ""))]
    hits.sort(key=lambda a: (a.get("status") != "answered", -a["id"]))
    return hits[0] if hits else None


# --------------------------------------------------------------------------------------
# W50b (grill 2026-12-07 G9/G10): docs-first asks, rule-checked decisions, components,
# messages, session names. The component map and rules come from fasttrack/components.py
# (track t3); without it every W50b check degrades to a warning (old checkouts keep working).
# --------------------------------------------------------------------------------------

GRILL_GLOB = str(Path.home() / "Juli-AI-v2" / "pipeline-grill-*.md")
DOCS_STRONG = 0.8  # share of the question's words a passage covers: "answered by"
DOCS_WEAK = 0.5  # attached to the recorded ask
DOCS_ATTACH = 3
DOCS_MIN_WORDS = 3  # a shorter question is never "answered" by a passage
DOCS_WINDOW = 60  # words: the cover is scored over a sliding window, never a whole blob
DOCS_MIN_DENSITY = 0.3  # matched words / their span, for "answered by" (verifier D1)
_PASSAGE_START = re.compile(r"^\s{0,3}(?:[-*+] |\d+[.)] |\||#)")
_MMDD = re.compile(r"^(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])$")
SESSION_NAME_FORM = "<component>-<task>-<MMDD>"


def _components_api() -> Any:
    """fasttrack/components.py beside this file, or None (pre-W50b checkout)."""
    path = Path(__file__).resolve().parent / "components.py"
    if not path.is_file():
        return None
    name = "juli_fasttrack_components_for_state"
    try:
        import importlib.util

        mod = sys.modules.get(name)
        if mod is None:
            spec = importlib.util.spec_from_file_location(name, path)
            if not spec or not spec.loader:
                return None
            mod = importlib.util.module_from_spec(spec)
            sys.modules[name] = mod
            spec.loader.exec_module(mod)
        return mod
    except Exception:
        sys.modules.pop(name, None)
        return None


def repo_root() -> Path:
    top = git("rev-parse", "--show-toplevel", check=False)
    return Path(top) if top else Path(__file__).resolve().parent.parent


def load_comps(root: Path | None = None) -> dict[str, Any] | None:
    api = _components_api()
    if api is None:
        return None
    try:
        return api.load_components(root or repo_root())
    except Exception:
        return None


def component_names(root: Path | None = None) -> set[str] | None:
    """Just the component names of components.toml (no glob compiling: the SessionStart
    hook's session-name check must stay fast)."""
    path = (root or repo_root()) / "fasttrack" / "components.toml"
    try:
        import tomllib

        return set((tomllib.loads(path.read_text(encoding="utf-8")).get("component") or {}))
    except Exception:
        return None


def load_rule_list(root: Path | None = None) -> list[Any] | None:
    api = _components_api()
    if api is None:
        return None
    try:
        return list(api.load_rules(root or repo_root()))
    except Exception:
        return None


def batch_components(st: dict[str, Any], batch: str | None) -> list[str]:
    return list((st["batches"].get(batch or "") or {}).get("components") or [])


def split_list(raw: str | None) -> list[str]:
    return [x.strip() for x in (raw or "").split(",") if x.strip()]


# ---- repo goals (batch 9 tc-goals, owner 2026-12-10): fasttrack/GOALS.md is the one source ----

GOALS_FILE = Path(__file__).resolve().parent / "GOALS.md"
GOAL_MARKS = ("+", "0", "-")
_GOAL_ROW = re.compile(r"^\|\s*(G-[A-Z0-9-]+)\s*\|([^|]*)\|([^|]*)\|\s*$")
_GOAL_TOKEN = re.compile(r"(?<![A-Za-z0-9-])(G-[A-Za-z0-9-]*[A-Za-z0-9])\s*:")


class Goal(NamedTuple):
    id: str
    text: str
    check: str


def load_goals(path: Path | None = None) -> list[Goal]:
    """The goals table of GOALS.md, in file order; [] when the file is missing."""
    try:
        lines = (path or GOALS_FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        m = _GOAL_ROW.match(line.strip())
        if m:
            out.append(Goal(m.group(1), m.group(2).strip(), m.group(3).strip()))
    return out


def parse_goal_marks(
    raw: str | None, goal_ids: list[str]
) -> tuple[list[dict[str, str]], list[str]]:
    """`"G-SPEED:+ G-AUTO:0 G-REAL:- (reason)"` -> (marks in goal order, problems).
    Every goal id needs a mark; `-` needs a reason; unknown ids are problems. Marks are
    returned only when there is no problem."""
    raw = raw or ""
    found: dict[str, dict[str, str]] = {}
    problems: list[str] = []
    unknown: list[str] = []
    tokens = list(_GOAL_TOKEN.finditer(raw))
    for i, m in enumerate(tokens):
        gid = m.group(1).upper()
        end = tokens[i + 1].start() if i + 1 < len(tokens) else len(raw)
        body = raw[m.end() : end].strip().rstrip(",;").strip()
        mark, why = (body[:1], body[1:].strip()) if body else ("", "")
        why = why.strip(" ,;")
        if why.startswith("(") and why.endswith(")"):
            why = why[1:-1].strip()
        if gid not in goal_ids:
            unknown.append(gid)
            continue
        if mark not in GOAL_MARKS or (mark != "-" and why):
            problems.append(f"{gid}: mark must be +, 0 or - (got {body[:20]!r})")
            continue
        if mark == "-" and not why:
            problems.append(f"{gid}:- needs a reason")
            continue
        if gid in found:
            problems.append(f"{gid} given twice")
            continue
        found[gid] = {"id": gid, "mark": mark, **({"why": why} if why else {})}
    if unknown:
        problems.append(f"unknown {', '.join(unknown)} (goals: {', '.join(goal_ids)})")
    bad = {p.split(":", 1)[0].split(" ", 1)[0] for p in problems}
    missing = [g for g in goal_ids if g not in found and g not in bad]
    if missing:
        problems.append(f"missing {', '.join(missing)}")
    if problems:
        return [], problems
    return [found[g] for g in goal_ids], []


def goal_marks_or_refuse(raw: str | None, what: str) -> list[dict[str, str]] | None:
    """The parsed marks, or None after printing a REFUSED line that names every problem."""
    goals = load_goals()
    if not goals:
        print(f"REFUSED {what}: {GOALS_FILE} has no goals table", file=sys.stderr)
        return None
    ids = [g.id for g in goals]
    if not (raw or "").strip():
        example = " ".join(f"{g}:0" for g in ids)
        print(
            f"REFUSED {what} needs --goals scoring every repo goal (fasttrack/GOALS.md) "
            f'with +, 0 or - (a - needs a reason): --goals "{example}"',
            file=sys.stderr,
        )
        return None
    marks, problems = parse_goal_marks(raw, ids)
    if problems:
        print(f"REFUSED {what} --goals: {'; '.join(problems)}", file=sys.stderr)
        return None
    return marks


def goals_short(marks: list[dict[str, str]] | None) -> str:
    """`goals: SPEED+ AUTO0 REAL-(reason)` for the ledger; '' for records made before goals."""
    if not marks:
        return ""
    parts = []
    for g in marks:
        why = f"({g['why'][:60]})" if g.get("why") else ""
        parts.append(f"{g['id'].removeprefix('G-')}{g['mark']}{why}")
    return "goals: " + " ".join(parts)


def doc_passages(path: Path) -> list[tuple[int, str]]:
    """(start line, text) per paragraph: a blank line, a list item, a table row or a
    heading starts a new passage; indented continuation lines join the current one."""
    out: list[tuple[int, str]] = []
    buf: list[str] = []
    start = 0
    try:
        lines = path.read_text(errors="ignore").splitlines()
    except OSError:
        return out
    for n, line in enumerate(lines, 1):
        if not line.strip() or (buf and _PASSAGE_START.match(line)):
            if buf:
                out.append((start, " ".join(buf)))
                buf = []
        if line.strip():
            if not buf:
                start = n
            buf.append(line.strip())
    if buf:
        out.append((start, " ".join(buf)))
    return out


def _resolve_doc(root: Path, entry: str) -> list[Path]:
    """A components.toml docs entry: a file, a directory (its *.md) or `ADR-nnn`."""
    if re.fullmatch(r"ADR-\d+", entry):
        return sorted((root / "docs" / "adr").glob(f"{entry}*.md"))
    p = root / entry
    if p.is_dir():
        return sorted(p.glob("*.md"))
    return [p] if p.is_file() else []


def docs_corpus(st: dict[str, Any], batch: str | None, root: Path) -> list[tuple[str, Path]]:
    """(label, path) in search order: the batch's component docs, GLOSSARY, DECISIONS,
    grill pages. Recorded decisions are added by search_docs."""
    out: list[tuple[str, Path]] = []
    api = _components_api()
    comps = load_comps(root)
    if api is not None and comps is not None:
        for c in batch_components(st, batch):
            try:
                entries = api.docs_for(c, comps)
            except Exception:
                entries = []
            for e in entries:
                out += [(str(p.relative_to(root)), p) for p in _resolve_doc(root, e)]
    for rel in ("fasttrack/GLOSSARY.md", "fasttrack/DECISIONS.md"):
        if (root / rel).is_file():
            out.append((rel, root / rel))
    import glob as _glob

    out += [(g, Path(g)) for g in sorted(_glob.glob(GRILL_GLOB))]
    seen: set[str] = set()
    unique = []
    for label, path in out:
        key = str(path.resolve())
        if key not in seen:
            seen.add(key)
            unique.append((label, path))
    return unique


def _fold_seq(text: str) -> list[str]:
    """`_fold` that keeps word order and repeats (positions for the window score)."""
    t = text.replace("đ", "d").replace("Đ", "D")
    t = "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c))
    out = []
    for w in re.findall(r"[a-z0-9]+", t.lower()):
        if w in _STOPWORDS:
            continue
        for suf in ("ing", "ed", "es", "s", "ly"):
            if len(w) > len(suf) + 3 and w.endswith(suf):
                w = w[: -len(suf)]
                break
        out.append(w)
    return out


def passage_cover(question_words: list[str], passage: str, cache: dict) -> tuple[float, float]:
    """(cover, density) of the best window of <= DOCS_WINDOW passage words.

    cover: share of the question's folded words found in the window (the duplicate
    check's word match); an unmatched number or negation caps it below strong.
    density: matched words / the span (in words) they occupy in that window, so a long
    passage that mentions the words far apart is never "answered" (verifier D1)."""
    n = len(question_words)
    if not n:
        return 0.0, 0.0
    seq = _fold_seq(passage)
    pos: list[list[int]] = []
    for x in question_words:
        hits = []
        for i, y in enumerate(seq):
            key = (x, y)
            m = cache.get(key)
            if m is None:
                m = cache[key] = _word_match(x, y)
            if m:
                hits.append(i)
        pos.append(hits)
    starts = sorted({p for hits in pos for p in hits})
    best = (0, 0.0, [0] * 0)
    for s0 in starts or [0]:
        chosen = [next((p for p in hits if s0 <= p < s0 + DOCS_WINDOW), None) for hits in pos]
        got = [p for p in chosen if p is not None]
        if not got:
            continue
        dens = len(got) / (max(got) - min(got) + 1)
        if (len(got), dens) > (best[0], best[1]):
            best = (len(got), dens, [i for i, p in enumerate(chosen) if p is None])
    cover = best[0] / n
    unmatched = [question_words[i] for i in best[2]] if best[0] else question_words
    if any(_NUM_RE.search(w) or w in _NEGATIONS for w in unmatched):
        cover = min(cover, DOCS_STRONG - 0.01)
    return cover, best[1]


def _source_rank(label: str, component_docs: set[str]) -> int:
    """Ties go to the glossary and component docs, then grill pages, then decision blobs."""
    if label in component_docs or label.endswith("GLOSSARY.md"):
        return 0
    if "pipeline-grill-" in label:
        return 1
    return 2


def search_docs(
    st: dict[str, Any], text: str, batch: str | None, root: Path | None = None
) -> list[dict[str, Any]]:
    """Passages scoring >= DOCS_WEAK, best first: {file, line, passage, score, density}.
    A hit is "strong" (see is_strong) only when it is also dense."""
    root = root or repo_root()
    qw = _fold(text)
    cache: dict = {}
    hits: list[dict[str, Any]] = []
    corpus = docs_corpus(st, batch, root)
    comp_docs = {
        label
        for label, _ in corpus
        if label not in ("fasttrack/GLOSSARY.md", "fasttrack/DECISIONS.md")
        and "pipeline-grill-" not in label
    }
    sources: list[tuple[str, int | None, str]] = []
    for label, path in corpus:
        sources += [(label, line, passage) for line, passage in doc_passages(path)]
    sources += [(f"state.py:D{d['id']}", None, d.get("text", "")) for d in st["decisions"]]
    for order, (label, line, passage) in enumerate(sources):
        cover, dens = passage_cover(qw, passage, cache)
        if cover >= DOCS_WEAK:
            hits.append(
                {
                    "file": label,
                    "line": line,
                    "passage": passage[:400],
                    "score": round(cover, 3),
                    "density": round(dens, 3),
                    "_k": (_source_rank(label, comp_docs), order),
                }
            )
    hits.sort(key=lambda h: (-h["score"], not is_strong(h, len(qw)), h["_k"]))
    for h in hits:
        h.pop("_k")
    return hits


def is_strong(hit: dict[str, Any], n_words: int) -> bool:
    return (
        n_words >= DOCS_MIN_WORDS
        and hit["score"] >= DOCS_STRONG
        and hit.get("density", 1.0) >= DOCS_MIN_DENSITY
    )


def _plain_words(text: str) -> list[str]:
    t = text.replace("đ", "d").replace("Đ", "D")
    t = "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c))
    return re.findall(r"[a-z0-9]+", t.lower())


def term_in_text(term: str, text: str) -> bool:
    """Whole-word match of a rule term (diacritics folded; no stems, no fuzz, verifier D6).
    A multi-word term must appear as consecutive words; a term with symbols (`can(`,
    `shop+`) must appear literally."""
    low = text.lower()
    if re.search(r"[^\w\s-]", term):
        return term.lower() in low
    tw, xw = _plain_words(term), _plain_words(text)
    k = len(tw)
    return bool(k) and any(xw[i : i + k] == tw for i in range(len(xw) - k + 1))


def rule_overlaps(text: str, rules: list[Any], components: list[str]) -> list[Any]:
    """Rules with a match term in `text` (term_in_text). With components, only rules
    that bind one of them (or "all")."""
    out = []
    for r in rules:
        binds = list(getattr(r, "components", ()) or ())
        if components and binds and "all" not in binds and not set(binds) & set(components):
            continue
        if any(term_in_text(t, text) for t in getattr(r, "terms", ()) or ()):
            out.append(r)
    return out


def component_problems(
    st: dict[str, Any], batch: str, ref: str | None, root: Path | None = None
) -> tuple[list[str], list[str]]:
    """(blocking, advisory): paths the batch's diff vs the deploy tip touches outside its
    listed components. Test files are assigned by t3's `assign_test` (imports, keyword,
    tests/COMPONENTS.toml). Unassigned paths collapse into one counted NOTE. A batch
    without components is not checked (pre-W50b batches)."""
    mine = batch_components(st, batch)
    tip = st["deploy_branch"].get("tip")
    if not mine or not tip:
        return [], []
    api = _components_api()
    root = root or repo_root()
    comps = load_comps(root)
    if api is None or comps is None:
        return [], ["components map not readable: write scope not checked"]
    ref = ref or batch
    if not git("rev-parse", "--verify", "--quiet", ref, check=False):
        return [], [f"{ref} not found locally: write scope not checked"]
    changed = git("diff", "--name-only", f"{tip}...{ref}", check=False).splitlines()
    tracked: frozenset[str] | None = None
    explicit = None
    block, loose = [], []
    for path in changed:
        c = api.component_of(path, comps)
        if c is None and path.startswith("tests/") and hasattr(api, "assign_test"):
            if tracked is None:
                tracked = frozenset(git("ls-files", cwd=str(root), check=False).splitlines())
                try:
                    explicit = api.load_test_assignments(root)
                except Exception:
                    explicit = {}
            try:
                c, _how = api.assign_test(path, comps, root, tracked, explicit)
            except Exception:
                c = None
        if c is None:
            loose.append(path)
        elif c not in mine:
            block.append(
                f"{path} is component {c}, not in this batch's components ({', '.join(mine)})"
                " — add it with `state.py batch <batch> --component ...` or move the change"
            )
    adv = []
    if loose:
        shown = ", ".join(loose[:3]) + (", ..." if len(loose) > 3 else "")
        adv.append(f"{len(loose)} changed path(s) in no component (components map check): {shown}")
    return block, adv


def _where(h: dict[str, Any]) -> str:
    return h["file"] if h.get("line") is None else f"{h['file']}:{h['line']}"


def unread_messages(st: dict[str, Any], recipients: list[str]) -> list[dict[str, Any]]:
    want = set(recipients)
    return [m for m in st["messages"] if m.get("read_at") is None and m.get("to") in want]


def message_recipients(st: dict[str, Any], batch: str) -> list[str]:
    return [*batch_components(st, batch), batch]


def session_name_ok(title: str | None, comps: set[str] | None, batch_comps: list[str]) -> bool:
    """`<component>-<task>-<MMDD>`: the longest known component prefix (names like
    `ui-shared` contain a dash), a non-empty task, a real month/day. Without a map any
    lowercase prefix counts; with batch components the prefix must be one of them."""
    if not title:
        return False
    m = re.fullmatch(r"([a-z0-9][a-z0-9-]*)-(\d{4})", title)
    if not m or not _MMDD.match(m.group(2)):
        return False
    rest = m.group(1)
    names = sorted(comps, key=len, reverse=True) if comps else []
    comp = next((c for c in names if rest.startswith(c + "-") and len(rest) > len(c) + 1), None)
    if comps and comp is None:
        return False
    if comp is None:
        comp, _, task = rest.partition("-")
        if not task:
            return False
    return not batch_comps or comp in batch_comps


def session_name_hint(
    st: dict[str, Any],
    batch: str | None,
    title: str | None,
    today: str | None = None,
    root: Path | None = None,
) -> str | None:
    """One line for the SessionStart hook when the session has no proper name; never blocks."""
    names = component_names(root) if root else None
    mine = batch_components(st, batch)
    if session_name_ok(title, names or None, mine):
        return None
    mmdd = today or dt.datetime.now().strftime("%m%d")
    comp = mine[0] if mine else "<component>"
    return f"name this session `{comp}-<task>-{mmdd}` (`{SESSION_NAME_FORM}`, /rename)"


def parse_qid(raw: str) -> int:
    return int(raw[1:] if raw[:1] in ("Q", "q") else raw.lstrip("#"))


def parse_did(raw: str) -> int:
    return int(raw[1:] if raw[:1] in ("D", "d") else raw.lstrip("#"))


def find_items(st: dict[str, Any], item_id: str, batch: str | None) -> list[dict[str, Any]]:
    return [i for i in st["items"] if i["id"] == item_id and (batch is None or i["batch"] == batch)]


def open_items(st: dict[str, Any], track: str, batch: str | None) -> list[dict[str, Any]]:
    """Items of a slice that block `ready`/`done` (anything not done or dropped)."""
    return [
        i
        for i in st["items"]
        if i.get("track") == track
        and (batch is None or i.get("batch") == batch)
        and i.get("status") not in ITEM_PASSES_SLICE
    ]


def supersede(st: dict[str, Any], old_id: int, new_id: int) -> list[str]:
    """Mark decision old_id superseded and every item linked to it `re-brief`."""
    old = next(d for d in st["decisions"] if d["id"] == old_id)
    old.update(superseded_by=new_id, superseded_at=now())
    linked = set(old.get("items") or [])
    flipped = []
    for i in st["items"]:
        in_scope = not old.get("batch") or i.get("batch") == old.get("batch")
        if (i.get("decision") == old_id or (i["id"] in linked and in_scope)) and i.get(
            "status"
        ) != "dropped":
            i.update(status="re-brief", updated_at=now())
            flipped.append(i["id"])
    event(
        "decision-superseded",
        id=old_id,
        by_decision=new_id,
        items=flipped,
        batch=old.get("batch"),
    )
    return flipped


# --------------------------------------------------------------------------------------
# G-1217-workspace v3 §3b L1-L5: items linked to a spec row, spec-check, staleness, `next`,
# and moving the state dir. New item keys (spec, row, wave, depends, report) are optional and
# written only when given, so a STATE.json from before loads and behaves unchanged.
# --------------------------------------------------------------------------------------

STALE_ITEM_TAG = "STALE"
SPEC_ROW_HEADERS = ("#", "row", "item", "id")  # first header cell of a table of row ids
_SPEC_ROW_ID = re.compile(r"[A-Z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*")
_SPEC_SECTION = re.compile(r"^(#{2,3})\s+(\d+)(?:\.(\d+))?\b")
_DEFAULT_WORKSPACE = Path.home() / "Juli-AI-v2"


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _parse_ts(ts: str) -> dt.datetime:
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))


def work_dir() -> Path:
    """Batch state (`work/<batch>/`), per the workspace writing rules (spec v3 §4)."""
    return Path(os.environ.get("JULI_WORK_DIR") or _DEFAULT_WORKSPACE / "work")


def design_dir() -> Path:
    """Grill specs live at `<design>/grills/G-<MMDD>-<slug>/v<N>.md`."""
    return Path(os.environ.get("JULI_DESIGN_DIR") or _DEFAULT_WORKSPACE / "design")


def unlabelled_file() -> Path:
    """Where `decisions-label` lists decisions with no confident component (LOCAL only).
    Nothing reads it back, so it has no legacy fallback (coordinator s4-1217)."""
    return work_dir() / "_tools" / "decisions-unlabelled.md"


def spec_link_problem(
    spec: str | None, row: str | None, wave: int | None, has_spec: bool
) -> str | None:
    """Why an item's spec link is refused, or None. A row means nothing without its spec."""
    if spec is not None and not SPEC_REF_RE.fullmatch(spec):
        return f"--spec {spec!r} is not G-<MMDD>-<slug>@v<N> (e.g. G-1217-etl-two-platform@v7)"
    if row is not None and not (spec or has_spec):
        return "--row needs --spec (a row id is only defined inside one spec)"
    if wave is not None and wave < 0:
        return f"--wave {wave} must be 0 or more"
    return None


def item_last_event(i: dict[str, Any]) -> str | None:
    """Every item event (add, set, drop, supersede) stamps updated_at; `at` is the add."""
    return i.get("updated_at") or i.get("at")


def stale_items(
    st: dict[str, Any], batch: str, *, now: dt.datetime | None = None
) -> list[tuple[dict[str, Any], float]]:
    """(item, hours since its last event) for the batch's doing/review items idle for longer
    than STALE_HOURS: an item must not sit in doing for days unseen (spec v3 §3b L3)."""
    cur = now or _utcnow()
    out = []
    if (st["batches"].get(batch) or {}).get("status") in INACTIVE_BATCH:
        return out  # a merged/abandoned batch's old doing items are history, not a blocker
    for i in st["items"]:
        ts = item_last_event(i)
        if i.get("batch") != batch or i.get("status") not in ITEM_STALE_STATUSES or not ts:
            continue
        hours = (cur - _parse_ts(ts)).total_seconds() / 3600
        if hours > STALE_HOURS:
            out.append((i, hours))
    return out


def stale_blockers(st: dict[str, Any], batch: str, *, now: dt.datetime | None = None) -> list[str]:
    return [
        f"item {i['id']} ({i.get('status')}, track {i.get('track')}) {STALE_ITEM_TAG}: no event "
        f"for {hours:.0f} h (> {STALE_HOURS} h) — move it on with `state.py item set {i['id']} "
        "--status …` (or ask/waiting)"
        for i, hours in stale_items(st, batch, now=now)
    ]


def _dependency_status(st: dict[str, Any], dep: str, batch: str) -> str:
    """The status of an item named in `depends`: same batch first, then any batch."""
    same = [i for i in st["items"] if i["id"] == dep and i.get("batch") == batch]
    found = same or [i for i in st["items"] if i["id"] == dep]
    return str(found[0].get("status")) if found else "unknown"


def next_items(
    st: dict[str, Any], batch: str
) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], list[str]]]]:
    """(dispatchable, waiting) for `next`: todo items whose depends are all verified or done
    (none = dispatchable), sorted by wave (no wave last) then id; waiting carries the unmet
    `dep (status)` strings."""
    ready: list[dict[str, Any]] = []
    waiting: list[tuple[dict[str, Any], list[str]]] = []
    todo = [i for i in st["items"] if i.get("batch") == batch and i.get("status") == "todo"]
    for i in sorted(todo, key=lambda x: (x.get("wave", 10**6), x["id"])):
        unmet = [
            f"{d} ({s})"
            for d in i.get("depends") or []
            if (s := _dependency_status(st, d, batch)) not in DEPS_MET
        ]
        if unmet:
            waiting.append((i, unmet))
        else:
            ready.append(i)
    return ready, waiting


def spec_path(ref: str) -> Path:
    spec_id, version = ref.rsplit("@", 1)
    return design_dir() / "grills" / spec_id / f"{version}.md"


def _row_id_column(headers: list[str]) -> int | None:
    """Which column of a table holds row ids: the first when its header names ids (#, Row, Item,
    Id), else the first later column headed Item/Row/Id (the v7 §11.4 Gap table: `Gap | What |
    Under the new design | Item | Wave`). None = the table lists something else."""
    names = [h.replace("**", "").strip().lower() for h in headers]
    if names and names[0] in SPEC_ROW_HEADERS:
        return 0
    for idx, name in enumerate(names):
        if name in ("item", "row", "id"):
            return idx
    return None


def parse_spec_rows(text: str) -> tuple[list[str], list[str]]:
    """(row ids, skipped table headers) of a spec's `## 10.` and `## 11.` sections (and their
    `### 11.x`). A table counts when a column is headed #, Row, Item or Id (first column, or a
    later `Item` column as in the §11.4 Gap table); a `Wave` table lists other things. A cell's
    id is its first word (`**ETL-G1** registry fix` is ETL-G1; `—` is none). Fenced blocks are a
    template, never rows."""
    rows: list[str] = []
    skipped: list[str] = []
    in_fence = in_scope = False
    in_table = False
    col: int | None = None  # the id column of the current table (None = skip its rows)
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _SPEC_SECTION.match(line)
        if m:
            in_scope = m.group(2) in ("10", "11")
            in_table = False
            continue
        row = _ROW_RE.match(line) if in_scope else None
        if not row:
            in_table = False
            continue
        cells = split_cells(row.group(1))
        if not in_table:
            in_table = True
            col = _row_id_column(cells)
            if col is None:
                skipped.append(cells[0].strip() if cells else "")
            continue
        if _SEP_RE.match(line) or col is None or col >= len(cells):
            continue
        words = cells[col].replace("**", "").replace("`", "").split()
        cell = words[0] if words else ""
        if col == 0:
            cell = cells[0].replace("**", "").replace("`", "").strip()
        if _SPEC_ROW_ID.fullmatch(cell) and cell not in rows:
            rows.append(cell)
    return rows, skipped


_ACC_RANGE = re.compile(r"\b([A-Z][A-Za-z]*)(\d+)\s*[\u2013\u2014-]\s*(?:\1)?(\d+)\b")


def parse_spec_acceptance(text: str) -> tuple[list[str], dict[str, set[str]]]:
    """(§10 row ids, {§11 item row id: the §10 rows its Acceptance cell names}). The column is the
    one whose header starts with `acceptance` (`Acceptance`, `Acceptance rows`); a cell is free
    text (`A1\u2013A3`, `feeds A4, A5 (live)`, `\u2014`): ranges are expanded, and only tokens that
    are §10 row ids count, so words never create rows. Fenced blocks are skipped."""
    ten: list[str] = []
    cells_by_item: dict[str, str] = {}
    in_fence = False
    section = ""
    ids_col: int | None = None
    acc_col: int | None = None
    in_table = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _SPEC_SECTION.match(line)
        if m:
            section, in_table = m.group(2), False
            continue
        row = _ROW_RE.match(line) if section in ("10", "11") else None
        if not row:
            in_table = False
            continue
        cells = split_cells(row.group(1))
        if not in_table:
            in_table = True
            ids_col = _row_id_column(cells)
            names = [c.replace("**", "").strip().lower() for c in cells]
            acc_col = next((i for i, n in enumerate(names) if n.startswith("acceptance")), None)
            continue
        if _SEP_RE.match(line) or ids_col is None or ids_col >= len(cells):
            continue
        words = cells[ids_col].replace("**", "").replace("`", "").split()
        rid = words[0] if words else ""
        if not _SPEC_ROW_ID.fullmatch(rid):
            continue
        if section == "10" and rid not in ten:
            ten.append(rid)
        elif section == "11" and acc_col is not None and acc_col < len(cells):
            cells_by_item[rid] = cells[acc_col]
    named: dict[str, set[str]] = {}
    ids = set(ten)
    for item, cell in cells_by_item.items():
        found: set[str] = set()
        for r in _ACC_RANGE.finditer(cell):
            lo, hi = int(r.group(2)), int(r.group(3))
            found |= {f"{r.group(1)}{n}" for n in range(lo, hi + 1)}
        found |= set(re.findall(r"[A-Z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*", cell))
        found &= ids
        if found:
            named[item] = found
    return ten, named


def parse_spec_row_waves(text: str) -> dict[str, str]:
    """{row id: its Wave cell} for the spec's `## 10.` and `## 11.` tables that have a column
    headed Wave (the id column is read as in parse_spec_rows). A row in a table with no Wave
    column has no entry. Fenced blocks are skipped."""
    out: dict[str, str] = {}
    in_fence = in_scope = in_table = False
    ids_col: int | None = None
    wave_col: int | None = None
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _SPEC_SECTION.match(line)
        if m:
            in_scope, in_table = m.group(2) in ("10", "11"), False
            continue
        row = _ROW_RE.match(line) if in_scope else None
        if not row:
            in_table = False
            continue
        cells = split_cells(row.group(1))
        if not in_table:
            in_table = True
            ids_col = _row_id_column(cells)
            names = [c.replace("**", "").strip().lower() for c in cells]
            wave_col = names.index("wave") if "wave" in names else None
            continue
        if _SEP_RE.match(line) or ids_col is None or wave_col is None:
            continue
        if ids_col >= len(cells) or wave_col >= len(cells):
            continue
        words = cells[ids_col].replace("**", "").replace("`", "").split()
        rid = words[0] if words else ""
        if (
            _SPEC_ROW_ID.fullmatch(rid)
            and rid not in out
            and not _successor_ref(cells, ids_col, rid)
        ):
            out[rid] = cells[wave_col].replace("**", "").replace("`", "").strip()
    return out


def _successor_ref(cells: list[str], ids_col: int, rid: str) -> bool:
    """PS-7: the row only points at `rid` as its successor (a gap row `superseded by ETL-B9 |
    ETL-B9 | W4`, where ETL-B9 is another spec's row), so its Wave cell is not `rid`'s wave."""
    pattern = re.compile(rf"superseded by\s+[*`]*{re.escape(rid)}\b", re.IGNORECASE)
    return any(pattern.search(c) for i, c in enumerate(cells) if i != ids_col)


def _wave_number(cell: str) -> int | None:
    """`W3` (or `3`) -> 3; a range, a list or prose (`W3–W6`, `W3 (removals)`) -> None, so a
    row is never required of a batch by a wave cell that is not exactly that batch's wave."""
    m = re.fullmatch(r"[Ww]?(\d+)", cell.strip())
    return int(m.group(1)) if m else None


def spec_check(
    st: dict[str, Any],
    ref: str,
    rows: list[str],
    batch: str | None,
    acceptance: tuple[list[str], dict[str, set[str]]] | None = None,
    row_waves: dict[str, str] | None = None,
    wave: int | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """(spec rows with no item, items of this spec whose row is not in it).

    With `acceptance` (parse_spec_acceptance), a §10 row is also covered when a §11 item that has
    a ledger item in scope names it in its Acceptance cell.

    With `batch` (PS-1, orchestrator review of #2511): a batch is answerable only for the rows its
    own items claim, so no row is missing for it; only its items whose row is not in the spec are
    reported. An item with no row (a GAP follow-up) is legitimate and never reported.

    With `wave` and `row_waves` (parse_spec_row_waves): the wave-level view (D752). A row whose
    Wave cell is exactly that wave, or a §10 row such a §11 row names, is missing when no item of
    this spec in ANY batch claims it. Without either this is the whole-spec view."""
    mine = [
        i
        for i in st["items"]
        if i.get("spec") == ref and (batch is None or i.get("batch") == batch)
    ]
    covered = {i.get("row") for i in mine}
    ten, named = acceptance if acceptance else ([], {})
    via = set().union(*(named.get(r, set()) for r in covered)) if named else set()
    gone = covered | via
    if batch is not None:
        return [], [i for i in mine if i.get("row") is not None and i.get("row") not in rows]
    in_wave: set[str] | None = None
    if wave is not None:
        cells = row_waves or {}
        in_wave = {r for r in rows if _wave_number(cells.get(r, "")) == wave}
        in_wave |= set().union(*(named.get(r, set()) for r in in_wave)) if named else set()
    missing = [r for r in rows if r not in gone and (in_wave is None or r in in_wave)]
    return missing, [i for i in mine if i.get("row") not in rows]


def spec_report(
    st: dict[str, Any], ref: str, batch: str | None, wave: int | None = None
) -> dict[str, Any] | None:
    """Everything spec-check prints for one spec ref, or None when the spec file is absent."""
    path = spec_path(ref)
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    rows, skipped = parse_spec_rows(text)
    acceptance = parse_spec_acceptance(text)
    missing, stray = spec_check(
        st, ref, rows, batch, acceptance, row_waves=parse_spec_row_waves(text), wave=wave
    )
    return {
        "path": path,
        "rows": rows,
        "skipped": skipped,
        "acceptance": acceptance,
        "missing": missing,
        "stray": stray,
    }


def spec_gate_problems(st: dict[str, Any], batch: str | None) -> list[str]:
    """PS-2: one line per spec named by an item of `batch` whose spec-check --batch is not clean."""
    if not batch:
        return []
    out = []
    for ref in sorted(
        {str(i["spec"]) for i in st["items"] if i.get("batch") == batch and i.get("spec")}
    ):
        if not SPEC_REF_RE.fullmatch(ref):
            continue
        rep = spec_report(st, ref, batch)
        if rep is None or not (rep["missing"] or rep["stray"]):
            continue
        parts = []
        if rep["missing"]:
            parts.append(f"rows with no item ({len(rep['missing'])}): {', '.join(rep['missing'])}")
        if rep["stray"]:
            parts.append(
                f"items with no row ({len(rep['stray'])}): "
                + ", ".join(f"{i['id']} ({i.get('row')})" for i in rep["stray"])
            )
        out.append(
            f"spec {ref} is not clean for {batch}: {'; '.join(parts)} "
            f"(state.py spec-check {ref} --batch {batch}; add the items, or --spec-waive D<n>)"
        )
    return out


def spec_check_command(st: dict[str, Any], args: argparse.Namespace) -> int:
    """Exit 0 = every row has an item and every item a row; 1 = a list is non-empty;
    2 = the spec is not found (or the ref is malformed)."""
    if not SPEC_REF_RE.fullmatch(args.spec):
        print(f"REFUSED {args.spec!r} is not G-<MMDD>-<slug>@v<N>", file=sys.stderr)
        return 2
    wave = getattr(args, "wave", None)
    if wave is not None and args.batch:
        print("REFUSED spec-check takes --batch or --wave, not both", file=sys.stderr)
        return 2
    rep = spec_report(st, args.spec, args.batch, wave)
    if rep is None:
        print(f"REFUSED spec {args.spec} not found at {spec_path(args.spec)}", file=sys.stderr)
        return 2
    rows, skipped, acceptance = rep["rows"], rep["skipped"], rep["acceptance"]
    missing, stray = rep["missing"], rep["stray"]
    scope = f" in {args.batch}" if args.batch else (f" in wave W{wave}" if wave is not None else "")
    print(f"spec {args.spec}: {len(rows)} rows in §10/§11 ({rep['path']})")
    for header in skipped:
        print(f"  skipped table: {header}")
    print(f"rows with no item{scope} ({len(missing)}): {', '.join(missing) or '-'}")
    if acceptance[1]:
        mine = [
            i
            for i in st["items"]
            if i.get("spec") == args.spec and (args.batch is None or i.get("batch") == args.batch)
        ]
        via = {r for i in mine for r in acceptance[1].get(i.get("row"), ())}
        print(f"§10 rows covered through §11 acceptance: {len(via - set(missing))}")
    print(
        f"items with no row{scope} ({len(stray)}): "
        + (", ".join(f"{i['id']} ({i.get('row')})" for i in stray) or "-")
    )
    bad = bool(missing or stray)
    print("spec-check: MISSING" if bad else "spec-check: OK")
    return 1 if bad else 0


def _split_ref(ref: str) -> tuple[str, int]:
    spec_id, version = ref.rsplit("@v", 1)
    return spec_id, int(version)


def spec_carry_command(st: dict[str, Any], args: argparse.Namespace) -> int:
    """PS-4: after a spec version bump, relink the old version's items to the new one.

    Every non-dropped item whose `spec` is OLD and whose `row` is still a row of NEW gets
    `spec` = NEW (only with --apply; the default is a dry run). Printed: the carried items, the
    rows new in NEW (they need items) and the rows removed from OLD (their items need a decision).
    Exit 2 when a ref is malformed, the two are not versions of one spec, or a file is missing."""
    old, new = args.old, args.new
    for ref in (old, new):
        if not SPEC_REF_RE.fullmatch(ref):
            print(f"REFUSED {ref!r} is not G-<MMDD>-<slug>@v<N>", file=sys.stderr)
            return 2
    if _split_ref(old)[0] != _split_ref(new)[0] or old == new:
        print(f"REFUSED {old} and {new} must be two versions of one spec", file=sys.stderr)
        return 2
    texts = {}
    for ref in (old, new):
        path = spec_path(ref)
        if not path.is_file():
            print(f"REFUSED spec {ref} not found at {path}", file=sys.stderr)
            return 2
        texts[ref] = parse_spec_rows(path.read_text(encoding="utf-8"))[0]
    old_rows, new_rows = texts[old], texts[new]
    mine = [i for i in st["items"] if i.get("spec") == old and i.get("status") != "dropped"]
    carried = [i for i in mine if i.get("row") in new_rows]
    orphaned = [i for i in mine if i.get("row") not in new_rows]
    fresh_rows = [r for r in new_rows if r not in old_rows]
    removed = [r for r in old_rows if r not in new_rows]
    verb = "carried" if args.apply else "would carry"
    print(f"spec-carry {old} -> {new}: {verb} {len(carried)} item(s) ({len(mine)} linked to {old})")
    for i in carried:
        print(f"  {i['id']} ({i['batch']}) row {i.get('row')}")
    print(f"rows new in {new} (need items) ({len(fresh_rows)}): {', '.join(fresh_rows) or '-'}")
    print(f"rows removed from {old} ({len(removed)}): {', '.join(removed) or '-'}")
    for i in orphaned:
        print(
            f"  needs a decision: {i['id']} ({i['batch']}) row {i.get('row') or '-'} not in {new}"
        )
    if not args.apply:
        print("spec-carry: dry run (add --apply to write)")
        return 0
    for i in carried:
        i.update(spec=new, updated_at=now())
    event("spec-carry", old=old, new=new, carried=[i["id"] for i in carried])
    print(f"spec-carry: {len(carried)} item(s) relinked to {new}")
    return 0


def _event_lines(path: Path) -> int:
    if not path.exists():
        return 0
    with path.open("rb") as f:
        return sum(1 for _ in f)


def migrate_state_dir(dest: Path) -> int:
    """Copy STATE.json + events.jsonl to `dest` under the state lock, then compare counts
    (spec v3 §3b L5: state outside the clone's .git). Never deletes the source."""
    src = state_dir().resolve()
    dest = dest.expanduser().resolve()
    if dest == src:
        print(f"REFUSED {dest} is the current state dir", file=sys.stderr)
        return 1
    if (dest / "STATE.json").exists():
        print(f"REFUSED {dest} already has a STATE.json", file=sys.stderr)
        return 1
    with locked_state(write=False):
        dest.mkdir(parents=True, exist_ok=True)
        for name in ("STATE.json", "events.jsonl"):
            if (src / name).exists():
                shutil.copy2(src / name, dest / name)
    old, new = (json.loads((d / "STATE.json").read_text()) for d in (src, dest))
    pairs = {
        "events": (_event_lines(src / "events.jsonl"), _event_lines(dest / "events.jsonl")),
        "items": (len(old.get("items", [])), len(new.get("items", []))),
        "decisions": (len(old.get("decisions", [])), len(new.get("decisions", []))),
    }
    bad = [f"{k} {a} != {b}" for k, (a, b) in pairs.items() if a != b]
    print(f"migrate-dir {src} -> {dest}")
    print("counts: " + ", ".join(f"{k} {a} = {b}" for k, (a, b) in pairs.items() if a == b))
    for x in bad:
        print(f"MISMATCH {x}", file=sys.stderr)
    if bad:
        return 1
    print(f"source kept. Use the new dir with:\nexport JULI_FASTTRACK_STATE_DIR={dest}")
    return 0


def record_session(
    session_id: str,
    batch: str | None,
    source: str,
    wait_s: float = 0.1,
    title: str | None = None,
) -> None:
    """The SessionStart hook's silent registration (decisions-seen + metrics only, G1
    addendum): never blocks longer than wait_s on the state lock."""
    with locked_state(wait_s=wait_s) as st:
        cutoff = HOOK_SESSION_KEEP_DAYS * 24
        for sid in [
            k
            for k, v in st["sessions"].items()
            if v.get("hook")
            and k != session_id
            and hours_since(v.get("seen_at") or "1970-01-01T00:00:00Z") > cutoff
        ]:
            del st["sessions"][sid]
        s = st["sessions"].setdefault(session_id, {"role": "claude session (hook)", "hook": True})
        s.setdefault("started_at", now())
        s.update(batch=batch, source=source, seen_at=now(), updated_at=now())
        if title:
            s["title"] = title
        if st["decisions"]:
            s["decisions_seen"] = st["decisions"][-1]["id"]
    event("session-seen", session_id=session_id, batch=batch, source=source, session_title=title)


def resolve_batch(st: dict[str, Any], branch: str | None) -> str | None:
    """The batch a git branch works on: the batch branch itself, or a track branch
    `<stem>-<track>` where `<track>` is the track of an item of a batch starting with
    `<stem>` (fasttrack/batch-1207-w50-t1 -> fasttrack/batch-1207-w50-pipeline)."""
    if not branch:
        return None
    if branch in st["batches"]:
        return branch
    best: tuple[int, str] | None = None
    for i in st.get("items", []):
        track, batch = i.get("track") or "", i.get("batch") or ""
        if not track or not branch.endswith(f"-{track}"):
            continue
        stem = branch[: -len(track) - 1]
        if batch.startswith(stem) and (best is None or len(stem) > best[0]):
            best = (len(stem), batch)
    return best[1] if best else None


def _stale(b: dict[str, Any]) -> bool:
    ts = b.get("updated_at")
    return not ts or hours_since(ts) > STALE_HOURS


def render_batches_summary(st: dict[str, Any], cmd: str = "python fasttrack/state.py") -> str:
    """One line per active batch; stale ones (> 24 h) collapsed into one line at the end."""
    live, stale = [], []
    for name, b in sorted(st["batches"].items()):
        if b.get("status") not in ACTIVE_BATCH:
            continue
        if _stale(b):
            stale.append(name)
            continue
        items = [i for i in st["items"] if i.get("batch") == name]
        n_open = len([i for i in items if i.get("status") not in ITEM_CLOSED])
        qs = len([a for a in st["asks"] if a.get("batch") == name and a.get("status") == "open"])
        live.append(
            f"  {name} {b.get('status')} pr={b.get('pr')} head={str(b.get('head'))[:8]} "
            f"items open {n_open}/{len(items)} questions open {qs}"
        )
    lines = [f"Active fast-track batches ({len(live)}):", *live]
    if stale:
        lines.append(f"{len(stale)} stale batches (> {STALE_HOURS} h): {', '.join(stale)}")
    lines.append(f"Full ledger of one batch: {cmd} ledger --batch <batch>")
    return "\n".join(lines)


def _item_line(i: dict[str, Any], stale_h: float | None = None) -> str:
    extra = f" [{i['spec']} {i.get('row') or '-'}]" if i.get("spec") else ""
    extra += f" w{i['wave']}" if i.get("wave") is not None else ""
    extra += f" after {','.join(i['depends'])}" if i.get("depends") else ""
    extra += f" [{STALE_ITEM_TAG} {stale_h:.0f}h]" if stale_h is not None else ""
    extra += f" [D{i['decision']}]" if i.get("decision") else ""
    extra += " [CRITICAL]" if i.get("severity") == "critical" else ""
    extra += f" — {i['evidence'][:100]}" if i.get("evidence") else ""
    return f"  {i['id']} ({i.get('status')}) {i.get('track')}: {i.get('text', '')[:160]}{extra}"


def render_ledger(
    st: dict[str, Any],
    batch: str | None = None,
    max_chars: int = LEDGER_MAX_CHARS,
    *,
    now: dt.datetime | None = None,
) -> str:
    """The batch ledger, most important first, cut to max_chars from the bottom."""
    if not batch:
        return _cap(
            [*screen_due_lines(st), *render_batches_summary(st).splitlines()], max_chars, None
        )
    b = st["batches"].get(batch, {})
    items = [i for i in st["items"] if i.get("batch") == batch]
    asks = [a for a in st["asks"] if a.get("batch") == batch]
    lines = [
        *screen_due_lines(st, batch),
        f"BATCH LEDGER {batch}: status={b.get('status', 'unregistered')} pr={b.get('pr')} "
        f"head={str(b.get('head'))[:8]} pushed={b.get('pushed')} "
        f"deploy tip={str(st['deploy_branch'].get('tip'))[:8]}",
    ]
    if b.get("owns"):
        lines.append(f"owns: {', '.join(b['owns'])}")
    if b.get("components"):
        lines.append(f"components: {', '.join(b['components'])}")
    if b.get("later_tracks"):
        lines.append(f"later tracks (deferred to a later PR): {', '.join(b['later_tracks'])}")
    unread = unread_messages(st, message_recipients(st, batch))
    if unread:
        lines.append(f"UNREAD MESSAGES (state.py msg --read --batch {batch} when handled):")
        lines += [
            f"  M{m['id']} to {m['to']} from {m.get('from') or '-'} ({m['at']}): {m['text'][:240]}"
            for m in unread
        ]
    for key, v in sorted(st["slices"].items()):
        if key.startswith(f"{batch}/"):
            lines.append(
                f"slice {key[len(batch) + 1 :]}: "
                f"{v.get('state')} gate sha={str(v.get('sha'))[:8]} tag={v.get('tag')}"
            )
    lines += _header_extras(st, batch)
    urgent = [i for i in items if i.get("status") in ("waiting", "re-brief")]
    if urgent:
        lines.append("ITEMS WAITING / RE-BRIEF:")
        lines += [_item_line(i) for i in urgent]
    open_q = [a for a in asks if a.get("status") == "open"]
    if open_q:
        lines.append("OPEN QUESTIONS (ask the owner once, in one numbered message):")
        for a in open_q:
            lines.append(f"  Q{a['id']}: {a['text'][:200]} — rec: {a.get('rec') or '-'}")
            if a.get("goals"):
                lines.append(f"    {goals_short(a['goals'])}")
    work = [i for i in items if i.get("status") in ("todo", *ITEM_STALE_STATUSES)]
    if work:
        stale = {id(i): h for i, h in stale_items(st, batch, now=now)}
        lines.append("ITEMS TODO / DOING / REVIEW:")
        lines += [_item_line(i, stale.get(id(i))) for i in work]
    verified = [i for i in items if i.get("status") == "verified"]
    if verified:
        lines.append(f"ITEMS VERIFIED ({len(verified)}): " + ", ".join(i["id"] for i in verified))
    lines += decision_ledger_lines(st, batch, max_chars)
    answered = [a for a in asks if a.get("status") == "answered"]
    if answered:
        lines.append("ANSWERED QUESTIONS (do not ask again):")
        lines += [
            f"  Q{a['id']}: {a['text'][:100]} -> {str(a.get('answer'))[:140]}" for a in answered
        ]
    closed = [i for i in items if i.get("status") in ITEM_CLOSED]
    if closed:
        lines.append(
            f"ITEMS DONE/DROPPED ({len(closed)}): "
            + ", ".join(f"{i['id']}{'' if i['status'] == 'done' else '(dropped)'}" for i in closed)
        )
    return _cap(lines, max_chars, batch)


def _header_extras(st: dict[str, Any], batch: str) -> list[str]:
    """What the old handoff carried: last deploy tag, the batch's migration claims, the
    batch's facts and global facts of the last 7 days (capped)."""
    out: list[str] = []
    if st["tags"]:
        t = tags_by_time(st)[-1]
        out.append(
            f"last deploy tag: {t['tag']} {str(t.get('sha'))[:8]} -> {t.get('conclusion')} "
            f"(run {t.get('run_id')})"
        )
    claims = [
        f"{n} {m.get('name', '')} {m.get('status')}"
        for n, m in sorted(st["migrations"].items(), key=lambda x: int(x[0]))
        if claim_batch(m) == batch
    ]
    if claims:
        out.append(f"migrations: {'; '.join(claims)}")
    facts = [
        (k, f)
        for k, f in sorted(st["facts"].items(), key=lambda x: str(x[1].get("at")), reverse=True)
        if f.get("batch") == batch
        or (not f.get("batch") and f.get("at") and hours_since(f["at"]) <= LEDGER_FACT_DAYS * 24)
    ]
    if facts:
        out.append(f"facts (this batch + global, last {LEDGER_FACT_DAYS} days):")
        out += [
            f"  {k} = {str(f.get('value'))[:160]} ({f.get('at')})"
            for k, f in facts[:LEDGER_MAX_FACTS]
        ]
        if len(facts) > LEDGER_MAX_FACTS:
            out.append(f"  ... {len(facts) - LEDGER_MAX_FACTS} more facts: state.py show")
    return out


def _cap(lines: list[str], max_chars: int, batch: str | None) -> str:
    text = "\n".join(lines)
    if len(text) <= max_chars:
        return text
    full = f"ledger --batch {batch}" if batch else "ledger"
    kept = list(lines)
    while kept:
        note = f"... {len(lines) - len(kept)} lines cut; full: python fasttrack/state.py {full}"
        text = "\n".join([*kept, note])
        if len(text) <= max_chars:
            return text
        kept.pop()
    return note[:max_chars]


# --------------------------------------------------------------------------------------
# W52 (owner D359/D360): decisions by component, enforced; SCREEN row for UI batches
# --------------------------------------------------------------------------------------

GLOBAL_COMPONENT = "all"
DECISION_LEDGER_CHARS = 5000
_DECISION_CITE = re.compile(r"(?<![A-Za-z0-9])D(\d+)(?![A-Za-z0-9])")
_SCREEN_WAIVER = re.compile(r"(?i)^waived:\s*owner\s+\d{4}-\d{2}-\d{2}\s+\S")
_LABEL_PATH_TOKEN = re.compile(
    r"[\w@.\-]+(?:/[\w@.\-]+)+|\b[\w\-]+\.(?:py|tsx?|md|toml|sql|ya?ml|json|sh|css|js)\b"
)
LABEL_MAX_KEYWORD_COMPONENTS = 3


def decision_active(d: dict[str, Any]) -> bool:
    """A decision is active until a later decision supersedes it (or `active` is false)."""
    return not d.get("superseded_by") and d.get("active") is not False


def decision_components(d: dict[str, Any]) -> list[str]:
    return list(d.get("components") or [])


def batch_decisions(st: dict[str, Any], batch: str) -> list[dict[str, Any]]:
    """Every active decision of the batch: made in it, global (`all`), or sharing a component."""
    comps = set(batch_components(st, batch))
    out = []
    for d in st["decisions"]:
        if not decision_active(d):
            continue
        dc = set(decision_components(d))
        if d.get("batch") == batch or GLOBAL_COMPONENT in dc or (comps and dc & comps):
            out.append(d)
    return out


def component_decisions(st: dict[str, Any], component: str) -> list[dict[str, Any]]:
    return [
        d
        for d in st["decisions"]
        if decision_active(d)
        and (component in decision_components(d) or GLOBAL_COMPONENT in decision_components(d))
    ]


def decision_ledger_lines(st: dict[str, Any], batch: str, max_chars: int) -> list[str]:
    """One truncated line per active decision of the batch's components; when the block would
    exceed its share of the ledger, only the ids plus the command that prints them in full."""
    decs = batch_decisions(st, batch)
    unlabelled = sum(1 for d in st["decisions"] if decision_active(d) and "components" not in d)
    lines: list[str] = []
    if decs:
        comps = batch_components(st, batch)
        body = []
        for d in decs:
            ro = f"; rules out: {d['rules_out']}" if d.get("rules_out") else ""
            its = f" items={','.join(d['items'])}" if d.get("items") else ""
            body.append(f"  D{d['id']}: {d['text'][:160]}{ro}{its}")
            if d.get("goals"):
                body.append(f"    {goals_short(d['goals'])}")
        budget = min(DECISION_LEDGER_CHARS, max(max_chars // 3, 400))
        if len("\n".join(body)) <= budget:
            lines.append(f"DECISIONS ({len(decs)} active for {', '.join(comps) or batch}):")
            lines += body
        else:
            ids = ", ".join(f"D{d['id']}" for d in decs)
            if len(ids) > budget:
                ids = ids[:budget].rsplit(",", 1)[0] + ", ..."
            lines.append(
                f"DECISIONS ({len(decs)} active for {', '.join(comps) or batch}; too many to "
                "list, read them with the commands below):"
            )
            lines.append(f"  ids: {ids}")
            for c in comps[:12]:
                lines.append(f"  python fasttrack/state.py decisions --component {c}")
    if unlabelled:
        lines.append(
            f"({unlabelled} active decisions carry no component label yet: "
            "state.py decisions-label)"
        )
    return lines


def decision_citation_problems(
    st: dict[str, Any], batch: str | None, rows: list[dict[str, str]]
) -> list[str]:
    """`ready` refuses a report whose Acceptance table has no row citing each active decision
    of the batch's components (`D<n>`; its evidence may be `n/a: <reason>`)."""
    if not batch or not batch_components(st, batch):
        return []
    cited = {int(m) for r in rows for m in _DECISION_CITE.findall(" ".join(r["cells"]))}
    missing = [d["id"] for d in batch_decisions(st, batch) if d["id"] not in cited]
    if not missing:
        return []
    return [
        f"the Acceptance table has no row citing {len(missing)} owner decision(s) of the batch's "
        "components (one row per decision or one row naming several, evidence may be "
        "`n/a: <reason>`): " + ", ".join(f"D{i}" for i in missing)
    ]


def components_command(st: dict[str, Any], args: argparse.Namespace) -> int:
    """`decisions [--component X] [--batch B] [--unlabelled] [--all]`: full text, one per line."""
    if args.unlabelled:
        decs = [d for d in st["decisions"] if decision_active(d) and "components" not in d]
    elif args.component:
        decs = component_decisions(st, args.component)
    elif args.batch:
        decs = batch_decisions(st, args.batch)
    else:
        decs = [d for d in st["decisions"] if decision_active(d)]
    if args.all:
        decs = [d for d in st["decisions"]]
    for d in decs:
        sup = f" SUPERSEDED by D{d['superseded_by']}" if d.get("superseded_by") else ""
        print(
            f"D{d['id']}{sup} [{', '.join(decision_components(d)) or '-'}] "
            f"({str(d.get('at'))[:10]}): {d['text']}"
        )
        if d.get("goals"):
            print(f"  {goals_short(d['goals'])}")
    print(f"{len(decs)} decisions", file=sys.stderr)
    return 0


def _tracked_files() -> list[str]:
    out = git("ls-files", cwd=str(repo_root()), check=False)
    return [x for x in out.splitlines() if x]


def _owners(comps: dict[str, Any], path: str) -> list[str]:
    owners = []
    for name, c in comps.items():
        match = getattr(c, "matches", None)
        if match is not None:
            ok = match(path)
        else:
            ok = any(path.startswith(p) for p in getattr(c, "paths", ()))
        if ok:
            owners.append(name)
    return owners


def _kw_hit(term: str, text: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(term.lower()) + r"(?!\w)", text.lower()))


def label_decision(
    d: dict[str, Any],
    st: dict[str, Any],
    comps: dict[str, Any],
    tracked: list[str],
    by_name: dict[str, list[str]],
) -> tuple[list[str], list[str], list[str]]:
    """(components, reasons, candidates) for one decision, token-free. The batch's components
    and path/file-name matches are confident; keyword hits are confident when they name at most
    LABEL_MAX_KEYWORD_COMPONENTS components. `candidates` is what an unlabelled decision came
    close to (for the review file)."""
    found: dict[str, list[str]] = {}
    text = d.get("text", "")
    batch_comps = batch_components(st, d.get("batch"))
    for c in batch_comps:
        found.setdefault(c, []).append(f"batch {d['batch']}")
    seen_tokens: set[str] = set()
    for tok in _LABEL_PATH_TOKEN.findall(text):
        tok = tok.rstrip(".,;:)")
        if tok in seen_tokens:
            continue
        seen_tokens.add(tok)
        paths = [tok] if "/" in tok else by_name.get(tok, [])
        owners = {o for p in paths for o in _owners(comps, p)}
        if not owners and "/" in tok:
            owners = {
                o for t in tracked if t.startswith(tok.rstrip("/") + "/") for o in _owners(comps, t)
            }
        if 0 < len(owners) <= LABEL_MAX_KEYWORD_COMPONENTS:
            for o in owners:
                found.setdefault(o, []).append(f"path {tok}")
    confident = bool(found)
    kw: dict[str, list[str]] = {}
    if not batch_comps:
        for name, c in comps.items():
            hit = [k for k in getattr(c, "keywords", ()) if _kw_hit(k, text)]
            if hit:
                kw[name] = hit
        if kw and (confident or len(kw) <= LABEL_MAX_KEYWORD_COMPONENTS):
            for name, hit in kw.items():
                found.setdefault(name, []).append("keyword " + "/".join(hit[:3]))
            confident = True
    if confident:
        return sorted(found), [f"{n}: {'; '.join(r)}" for n, r in sorted(found.items())], []
    return [], [], sorted(kw, key=lambda n: -len(kw[n]))


def decisions_label_command(st: dict[str, Any], args: argparse.Namespace) -> int:
    comps = load_comps() or {}
    if not comps:
        print("REFUSED components.toml not readable", file=sys.stderr)
        return 1
    tracked = _tracked_files()
    by_name: dict[str, list[str]] = {}
    for t in tracked:
        by_name.setdefault(t.rsplit("/", 1)[-1], []).append(t)
    labelled: dict[int, tuple[list[str], list[str]]] = {}
    unlabelled: list[tuple[dict[str, Any], list[str]]] = []
    kept = 0
    for d in st["decisions"]:
        if "components" in d:
            kept += 1
            continue
        cs, why, cand = label_decision(d, st, comps, tracked, by_name)
        if cs:
            labelled[d["id"]] = (cs, why)
        else:
            unlabelled.append((d, cand))
    by_id = {d["id"]: d for d in st["decisions"]}
    sup = [
        (d["supersedes"], d["id"])
        for d in st["decisions"]
        if d.get("supersedes") in by_id and not by_id[d["supersedes"]].get("superseded_by")
    ]
    for did, (cs, why) in sorted(labelled.items()):
        print(f"D{did} -> {', '.join(cs)}  [{' | '.join(why)[:200]}]")
    for d, cand in unlabelled:
        print(f"D{d['id']} -> ?  [no confident label; candidates: {', '.join(cand) or '-'}]")
    for old, new in sup:
        print(f"D{old} -> inactive (superseded by D{new})")
    per: dict[str, int] = {}
    for cs, _ in labelled.values():
        for c in cs:
            per[c] = per.get(c, 0) + 1
    per_un: dict[str, int] = {}
    for _, cand in unlabelled:
        for c in cand[:1] or ["(no candidate)"]:
            per_un[c] = per_un.get(c, 0) + 1
    mode = "APPLIED" if args.apply else "DRY RUN (nothing written)"
    print(
        f"decisions-label {mode}: {len(labelled)} labelled, {len(unlabelled)} unlabelled, "
        f"{kept} already labelled, {len(sup)} newly inactive (superseded)"
    )
    print(
        "labelled per component: " + (", ".join(f"{c}={n}" for c, n in sorted(per.items())) or "-")
    )
    print(
        "unlabelled by best candidate: "
        + (", ".join(f"{c}={n}" for c, n in sorted(per_un.items())) or "-")
    )
    review = Path(args.review_file) if args.review_file else unlabelled_file()
    review.parent.mkdir(parents=True, exist_ok=True)
    review.write_text(
        "# Decisions without a confident component label (LOCAL: may name clients, never commit)\n\n"
        "Label each with `python fasttrack/state.py decide`-style review, or edit STATE.json via the "
        "coordinator. Format: id | at | candidates | text\n\n"
        + "\n".join(
            f"- D{d['id']} | {str(d.get('at'))[:10]} | {', '.join(c) or '-'} | {d['text']}"
            for d, c in unlabelled
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"review file: {review} ({len(unlabelled)} decisions)")
    if args.apply:
        for d in st["decisions"]:
            if d["id"] in labelled:
                cs, why = labelled[d["id"]]
                d["components"] = cs
                d["label_reason"] = " | ".join(why)[:300]
        for old, new in sup:
            by_id[old].update(superseded_by=new, active=False, superseded_at=now())
        event("decisions-label", labelled=len(labelled), unlabelled=len(unlabelled))
    return 0


def slice_needs_screen(slice_id: str, st: dict[str, Any] | None = None) -> bool:
    """True when the slice's report carried a SCREEN row and the walk is not done yet (for
    the live track to ask the owner for Chrome)."""
    if st is None:
        with locked_state(write=False) as cur:
            return slice_needs_screen(slice_id, cur)
    return any(
        k.rsplit("/", 1)[-1] == slice_id and v.get("screen") in ("required", "due")
        for k, v in st["slices"].items()
    )


def screen_problems(rows: list[dict[str, str]]) -> list[str]:
    """`done`: the SCREEN row's evidence is an existing capture path or an owner waiver."""
    out = []
    for r in rows:
        if r["id"].upper() != "SCREEN":
            continue
        ev = r["evidence"].strip()
        if _SCREEN_WAIVER.match(ev):
            continue
        paths = _paths_in(ev)
        if not paths:
            out.append(
                "row SCREEN: evidence must be an existing capture path (screenshot/notes under "
                "work/<batch>/evidence) or `waived: owner <date> <reason>`"
            )
        out += [f"row SCREEN: {p} does not exist" for p in paths if not p.exists()]
    return out


def mark_screen_due(st: dict[str, Any], tag: str, conclusion: str) -> list[str]:
    """After a successful deploy tag, slices with an open SCREEN row become `screen-due`."""
    if conclusion != "success":
        return []
    rec = next((t for t in st["tags"] if t["tag"] == tag), None)
    at = rec.get("at") if rec else None
    # a tag recorded late (by `refresh`, for the train) must not pull in slices readied after it
    # was made: take the earlier of the record time and the end of the tag's stamp minute
    made = tagged_at(rec) if rec else None
    if at and made:
        at = min(str(at), (made + dt.timedelta(seconds=59)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    due = []
    for key, v in st["slices"].items():
        if v.get("screen") == "required" and (not at or str(v.get("at")) <= str(at)):
            v.update(screen="due", screen_tag=tag)
            due.append(key)
    if due:
        event("screen-due", tag=tag, slices=due)
    return due


def screen_due_lines(st: dict[str, Any], batch: str | None = None) -> list[str]:
    out = []
    for key, v in sorted(st["slices"].items()):
        if v.get("screen") != "due":
            continue
        if batch and not key.startswith(f"{batch}/"):
            continue
        name = key[len(batch) + 1 :] if batch else key
        out.append(
            f"SCREEN WALK DUE: {name} (tag {v.get('screen_tag')}) — ask the owner to hand over Chrome"
        )
    return out


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------


def _item_lookup_problem(item_id: str, found: list[dict[str, Any]]) -> str:
    if not found:
        return f"REFUSED no item {item_id} (state.py item add first)"
    batches = ", ".join(sorted(i["batch"] for i in found))
    return f"REFUSED item {item_id} exists in several batches ({batches}): pass --batch"


def ask_command(st: dict[str, Any], args: argparse.Namespace) -> int:
    """G2: one question, asked once. Exit 3 on a near-duplicate when the ask is batch-scoped;
    the old `--session` form only warns (old-pipeline sessions keep working)."""
    if not (args.session or args.batch):
        print("REFUSED ask needs --batch (or the old --session)", file=sys.stderr)
        return 1
    ask_goals = None
    if args.rec:
        ask_goals = goal_marks_or_refuse(getattr(args, "goals", None), "ask --rec")
        if ask_goals is None:
            return 1
    dup = find_duplicate(st, args.text, args.batch)
    if dup and args.batch:
        event("ask-duplicate", batch=args.batch, matched=dup["id"], session=args.session)
        if dup.get("status") == "answered":
            print(f"duplicate of Q{dup['id']}: {dup.get('answer')}")
        else:
            print(f"already open as Q{dup['id']}: {dup['text'][:160]}")
        return 3
    if dup:
        print(f"WARN looks answered already, Q{dup['id']}: {dup.get('answer')}")
    if args.run:
        if not args.expect:
            print(
                "REFUSED ask --run needs --expect (the output the owner should see)",
                file=sys.stderr,
            )
            return 1
        bad = _cmdlint_problems(args.run)
        if bad:
            print(f"REFUSED --run fails cmdlint: {'; '.join(bad)}", file=sys.stderr)
            return 1
    elif args.expect:
        print("REFUSED --expect goes with --run", file=sys.stderr)
        return 1
    for m in answered_matches(st, args.text, skip=dup["id"] if dup else None):
        print(f"answered before, Q{m['id']}: {m.get('text', '')[:120]} -> {m.get('answer')}")
    nid = max([a["id"] for a in st["asks"]] or [0]) + 1
    hits: list[dict[str, Any]] = []
    if args.batch:
        hits = search_docs(st, args.text, args.batch)
        strong = hits[0] if hits and is_strong(hits[0], len(_fold(args.text))) else None
        if strong and not args.not_answered:
            event(
                "ask-answered-by-docs",
                batch=args.batch,
                file=strong["file"],
                line=strong["line"],
                score=strong["score"],
                session=args.session,
            )
            print(f"answered by {_where(strong)}: {strong['passage']}")
            return 4
        if strong:
            event(
                "ask-docs-overridden",
                id=nid,
                batch=args.batch,
                file=strong["file"],
                line=strong["line"],
                score=strong["score"],
                reason=args.not_answered,
            )
    else:
        print("WARN no --batch: docs not searched (state.py ask TEXT --batch B)", file=sys.stderr)
    rec: dict[str, Any] = {
        "id": nid,
        "session": args.session or "",
        "text": args.text,
        "status": "open",
        "at": now(),
    }
    if args.batch:
        rec["batch"] = args.batch
    if args.rec:
        rec["rec"] = args.rec
    if ask_goals:
        rec["goals"] = ask_goals
    if args.scope:
        rec["scope"] = True
    if hits:
        rec["attached"] = hits[:DOCS_ATTACH]
    if args.checked:
        rec["checked"] = split_list(args.checked)
    if args.rules:
        rec["rules"] = split_list(args.rules)
        known = load_rule_list()
        if known is not None:
            unknown = sorted(set(rec["rules"]) - {r.id for r in known})
            if unknown:
                print(f"WARN unknown rule ids: {', '.join(unknown)}", file=sys.stderr)
    if args.not_answered:
        rec["not_answered"] = args.not_answered
    if args.run:
        rec["run"] = args.run
        rec["expect"] = args.expect
    st["asks"].append(rec)
    event("ask", id=nid, session=args.session, batch=args.batch)
    if args.scope:
        event("scope-ask", id=nid, batch=args.batch, session=args.session)
    if args.batch:
        print(f"Q{nid}")
    else:
        print(f"ask #{nid} recorded (Q{nid})")
    return 0


#: Whose PR an auto-tag approval covers. "pr" (default, conservative): the approval covers the PR it
#: was recorded for; once that PR's tracks are all `done`, a later PR of the same batch needs the
#: approval recorded again. "batch": one approval covers every PR of the batch. The owner's answer
#: is this one line.
AUTOTAG_APPROVAL_SCOPE = "pr"


def deferred_tracks(st: dict[str, Any], batch: str) -> list[str]:
    """Tracks recorded as shipping in a later PR (`state.py batch B --later-track T`)."""
    return list((st["batches"].get(batch) or {}).get("later_tracks") or [])


def later_track_problem(st: dict[str, Any], batch: str, track: str) -> str | None:
    """Why `--later-track TRACK` is refused: a track with a ready/done line is not later."""
    rec = st["slices"].get(f"{batch}/{track}", {})
    if rec.get("state") in ("ready", "done"):
        pr = f" for PR #{rec['pr']}" if rec.get("pr") else ""
        return f"track {track} already has a {rec['state']} line{pr}; it is not a later track"
    return None


def clear_later_track(st: dict[str, Any], batch: str, track: str) -> bool:
    """Remove TRACK from the batch's deferred list (called when it records its own `ready`)."""
    b = st["batches"].get(batch)
    if not b or track not in (b.get("later_tracks") or []):
        return False
    b["later_tracks"] = [t for t in b["later_tracks"] if t != track]
    return True


def bind_approval_to_pr(st: dict[str, Any], batch: str, pr: int | None) -> bool:
    """An approval recorded before any PR existed (`pr: None`) binds to the first PR that records
    `ready`. Old facts (no `pr` key) are never bound: they keep covering the whole batch."""
    fact = st["facts"].get(f"autotag:{batch}")
    if _pr_num(pr) and fact and "pr" in fact and fact["pr"] is None:
        fact["pr"] = _pr_num(pr)
        return True
    return False


def _pr_num(value: Any) -> int | None:
    """A recorded PR number as an int (a hand-edited "41" compares equal to 41); None if unset
    or unreadable (callers that must tell the two apart use :func:`_pr_unreadable`)."""
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _pr_unreadable(value: Any) -> bool:
    return value not in (None, "") and _pr_num(value) is None


def _approval_problem(st: dict[str, Any], batch: str, pr: int | None) -> str | None:
    fact = st["facts"].get(f"autotag:{batch}")
    cmd = f'state.py autotag approve {batch} --approved-by "owner <date>" --quote "<owner words>"'
    if not fact or fact.get("value") != "approved" or not fact.get("decision"):
        return f"owner has not approved auto-tag for {batch} ({cmd})"
    if AUTOTAG_APPROVAL_SCOPE != "pr" or not pr:
        return None
    if "pr" not in fact:
        # Written by an old checkout: fine while the batch has only ever had one PR; a batch whose
        # slices name another PR must be approved again (it must not become a batch-wide approval).
        others = {
            n
            for k, v in st["slices"].items()
            if k.startswith(f"{batch}/") and (n := _pr_num(v.get("pr"))) and n != pr
        }
        if others:
            return (
                f"the auto-tag approval for {batch} has no PR recorded and the batch has slices "
                f"for PR #{sorted(others)[0]}; PR #{pr} needs it recorded again ({cmd})"
            )
        return None
    approved_pr = _pr_num(fact.get("pr"))
    if approved_pr is None and not _pr_unreadable(fact.get("pr")):
        return None  # recorded before any PR existed: binds at the first `ready` with a PR
    if approved_pr != pr:
        return (
            f"the auto-tag approval for {batch} was for PR #{approved_pr or fact.get('pr')}; "
            f"PR #{pr} needs it recorded again ({cmd})"
        )
    return None


def autotag_problems(st: dict[str, Any], batch: str, pr: int | None = None) -> list[str]:
    """What stops `tag-deploy.sh --auto` for this batch (state-side conditions only), judged for
    PR `pr` (default: the batch record's current PR). A track is satisfied only by a ready/done
    line recorded for THIS PR; a `ready` line for another PR must be re-recorded, a `done` line
    for another PR is an earlier PR (ignored); a line with no recorded PR (old records) counts as
    before. A track with no ready line refuses unless recorded as shipping in a later PR."""
    if pr is None:
        pr = _pr_num((st["batches"].get(batch) or {}).get("pr"))
    out: list[str] = []
    prob = _approval_problem(st, batch, pr)
    if prob:
        out.append(prob)
    tracks = {
        i.get("track")
        for i in st["items"]
        if i.get("batch") == batch
        and i.get("status") != "dropped"
        and not is_moved(i, st)
        and i.get("track")
    }
    tracks |= {k[len(batch) + 1 :] for k in st["slices"] if k.startswith(f"{batch}/")}
    if not tracks:
        out.append(f"batch {batch} has no slices recorded")
    later = set(deferred_tracks(st, batch))
    shipping = 0
    track_problems = len(out)
    for t in sorted(tracks):
        rec = st["slices"].get(f"{batch}/{t}", {})
        if rec.get("state") not in ("ready", "done"):
            if t not in later:
                out.append(
                    f"slice {t} has no recorded ready line (state.py ready); if it ships in a "
                    f"later PR: state.py batch {batch} --later-track {t}"
                )
            continue
        got = _pr_num(rec.get("pr"))
        if _pr_unreadable(rec.get("pr")):
            out.append(f"slice {t} has an unreadable PR number {rec.get('pr')!r} (state.py ready)")
        elif not pr or got is None or got == pr:
            shipping += 1  # this PR, or no PR recorded (old record): as before
        elif rec.get("state") == "ready":
            out.append(
                f"slice {t} is ready for PR #{got}, not PR #{pr}: record it ready for PR #{pr} "
                f"(state.py ready {t} --pr {pr})"
            )
        # done for another PR: an earlier PR, ignored
    if tracks and not shipping and len(out) == track_problems:
        out.append(
            f"batch {batch} has no ready slice for PR #{pr}"
            if pr
            else f"batch {batch} has no ready slice"
        )
    return out


AUTOTAG_BY_RE = re.compile(r"^owner \d{4}-\d{2}-\d{2}\b")


def autotag_approve(st: dict[str, Any], args: argparse.Namespace) -> int:
    """The ONLY writer of the autotag:<batch> fact. Records a decision plus an `autotag-approved`
    event that carries the owner's words, so the weekly eval can check each approval against an
    owner message. `decide` text never sets it (a negation or a forgery in a decision is just text)."""
    if not AUTOTAG_BY_RE.match(args.approved_by or ""):
        print('REFUSED --approved-by must look like "owner 2026-12-07"', file=sys.stderr)
        return 1
    quote = (args.quote or "").strip()
    if not quote:
        print("REFUSED --quote <the owner's words> is required", file=sys.stderr)
        return 1
    nid = max([d["id"] for d in st["decisions"]] or [0]) + 1
    st["decisions"].append(
        {
            "id": nid,
            "text": f'owner approved auto-tag for {args.batch}: "{quote}"',
            "by": args.approved_by,
            "at": now(),
            "batch": args.batch,
        }
    )
    st["facts"][f"autotag:{args.batch}"] = {
        "value": "approved",
        "by": args.approved_by,
        "at": now(),
        "decision": nid,
        "quote": quote,
        # the PR the approval is for; None = no PR yet, bound by the first `ready` (scope "pr")
        "pr": (st["batches"].get(args.batch) or {}).get("pr"),
    }
    event("autotag-approved", batch=args.batch, by=args.approved_by, decision=nid, quote=quote)
    bound = st["facts"][f"autotag:{args.batch}"]["pr"]
    print(
        f"autotag:{args.batch} approved by {args.approved_by} (D{nid})"
        + (f" for PR #{bound}" if bound else " (binds to the first PR that records ready)")
    )
    return 0


def decide_command(st: dict[str, Any], args: argparse.Namespace) -> int:
    dec_goals = goal_marks_or_refuse(getattr(args, "goals", None), "decide")
    if dec_goals is None:
        return 1
    if args.overrides and not (args.reason or "").strip():
        print("REFUSED --overrides needs --reason", file=sys.stderr)
        return 1
    rules = load_rule_list()
    hit = rule_overlaps(args.text, rules or [], batch_components(st, args.batch))
    if rules is None and args.batch:
        print("WARN rules not readable (fasttrack/components.py): not checked", file=sys.stderr)
    if hit and not args.batch:
        for r in hit:
            print(f"WARN overlaps {r.id}: {r.text}")
    elif hit and not (args.consistent or args.overrides):
        print("REFUSED this decision overlaps owner rules:")
        for r in hit:
            print(f"  {r.id}: {r.text} ({r.source})")
        print('re-run with --consistent, or --overrides <rule id> --reason "..."')
        event("decide-rule-overlap", batch=args.batch, rules=[r.id for r in hit])
        return 5
    if args.overrides and args.overrides not in {r.id for r in hit}:
        matched = ", ".join(r.id for r in hit) or "none"
        print(
            f"REFUSED --overrides {args.overrides}: not a rule this decision overlaps "
            f"(matched: {matched})",
            file=sys.stderr,
        )
        return 1
    old_id = None
    if args.supersedes:
        try:
            old_id = parse_did(args.supersedes)
        except ValueError:
            old_id = -1
        if not any(d["id"] == old_id for d in st["decisions"]):
            print(f"REFUSED no decision {args.supersedes} to supersede", file=sys.stderr)
            return 1
    dec_comps = split_list(getattr(args, "component", None)) or batch_components(st, args.batch)
    known = component_names()
    unknown = [c for c in dec_comps if known is not None and c not in known | {GLOBAL_COMPONENT}]
    if unknown:
        print(f"REFUSED unknown component {', '.join(unknown)}", file=sys.stderr)
        return 1
    nid = max([d["id"] for d in st["decisions"]] or [0]) + 1
    rec: dict[str, Any] = {"id": nid, "text": args.text, "by": args.session, "at": now()}
    if args.batch:
        rec["batch"] = args.batch
    rec["goals"] = dec_goals
    if dec_comps:
        rec["components"] = dec_comps
    if args.items:
        rec["items"] = [x.strip() for x in args.items.split(",") if x.strip()]
        for iid in rec["items"]:
            for it in find_items(st, iid, args.batch):
                it.update(decision=nid, updated_at=now())
    if args.rules_out:
        rec["rules_out"] = args.rules_out
    if old_id is not None:
        rec["supersedes"] = old_id
    if hit and args.consistent:
        rec["consistent_with"] = [r.id for r in hit]
    if args.overrides:
        rec["overrides"] = {"rule": args.overrides, "reason": args.reason}
    st["decisions"].append(rec)
    event("decision", id=nid, session=args.session, batch=args.batch)
    if args.overrides:
        event(
            "rule-override",
            decision=nid,
            rule=args.overrides,
            reason=args.reason,
            batch=args.batch,
            session=args.session,
        )
    print(f"D{nid}: decision #{nid} recorded; every other session sees it on its next check")
    if old_id is not None:
        flipped = supersede(st, old_id, nid)
        print(f"D{old_id} superseded; items to re-brief: {', '.join(flipped) or 'none'}")
    return 0


def msg_command(st: dict[str, Any], args: argparse.Namespace) -> int:
    """G10 (4): a message into the recipient's ledger (component or session name)."""
    if args.read:
        if args.read_to:
            who = [args.read_to]
        elif args.batch:
            who = message_recipients(st, args.batch)
        else:
            print("REFUSED msg --read needs --batch B or --to X", file=sys.stderr)
            return 1
        unread = unread_messages(st, who)
        for m in unread:
            m["read_at"] = now()
        event("msg-read", ids=[m["id"] for m in unread], batch=args.batch, to=args.read_to)
        print(f"{len(unread)} message(s) marked read")
        return 0
    if not (args.to and args.text):
        print("REFUSED msg needs TO and TEXT (or --read)", file=sys.stderr)
        return 1
    nid = max([m["id"] for m in st["messages"]] or [0]) + 1
    rec: dict[str, Any] = {
        "id": nid,
        "to": args.to,
        "text": args.text,
        "from": args.session or "",
        "at": now(),
        "read_at": None,
    }
    if args.batch:
        rec["batch"] = args.batch
    st["messages"].append(rec)
    event("msg", id=nid, to=args.to, batch=args.batch, session=args.session)
    print(f"M{nid} to {args.to}")
    return 0


def _apply_spec_link(rec: dict[str, Any], args: argparse.Namespace) -> None:
    """Write only the link fields given, so an old record keeps its exact shape."""
    if args.spec is not None:
        rec["spec"] = args.spec
    if args.row is not None:
        rec["row"] = args.row
    if args.wave is not None:
        rec["wave"] = args.wave
    if args.depends is not None:
        rec["depends"] = split_list(args.depends)


def _verified_problem(it: dict[str, Any], args: argparse.Namespace) -> str | None:
    """L2: only a reviewer report moves review -> verified; nothing else reaches verified."""
    if args.report is not None and args.status != "verified":
        return "--report goes with --status verified (the reviewer's report)"
    if args.status == "done" and (it.get("spec") or args.spec):
        if it.get("status") not in ("verified", "done"):
            return (
                f"item {it['id']} is {it.get('status')}: a spec item needs verified before done "
                "(order todo -> doing -> review -> verified -> done; verified needs the "
                "reviewer's --report)"
            )
        return None
    if args.status != "verified":
        return None
    if it.get("status") != "review":
        return (
            f"item {it['id']} is {it.get('status')}: verified is reached only from review "
            "(`item set <id> --status review` first)"
        )
    if args.report is None:
        return "verified needs --report <reviewer report path>"
    if not Path(args.report).is_file():
        return f"report {args.report} does not exist"
    return None


def open_children(st: dict[str, Any], it: dict[str, Any]) -> list[dict[str, Any]]:
    """PS-6: items that list `it` in their `depends` and are already started or parked (doing,
    review, waiting). A `todo` dependent is NOT a child that blocks: it waits for `it` to be
    done, which is what `next` (L4) is for, and refusing it would stop any chain A -> B."""
    return [
        c
        for c in st["items"]
        if it["id"] in (c.get("depends") or [])
        and c.get("status") in OPEN_ITEM_STATUSES
        and c.get("status") != "todo"
        and c is not it
    ]


def _children_problem(st: dict[str, Any], it: dict[str, Any], status: str | None) -> str | None:
    """PS-6: an umbrella is not done or verified while a started or parked item depends on it."""
    if status not in ("done", "verified"):
        return None
    kids = open_children(st, it)
    if not kids:
        return None
    return (
        f"item {it['id']} cannot be {status}: {len(kids)} open item(s) depend on it: "
        + ", ".join(f"{c['id']} ({c.get('status')}, {c.get('batch')})" for c in kids)
        + " (finish, move or drop them first)"
    )


def item_set(st: dict[str, Any], args: argparse.Namespace) -> int:
    found = find_items(st, args.item_id, args.batch)
    if len(found) != 1:
        print(_item_lookup_problem(args.item_id, found), file=sys.stderr)
        return 1
    it = found[0]
    link = (args.spec, args.row, args.wave, args.depends)
    if args.status is None and args.evidence is None and all(x is None for x in link):
        print("REFUSED item set needs --status or a field to set", file=sys.stderr)
        return 1
    problem = (
        spec_link_problem(args.spec, args.row, args.wave, has_spec=bool(it.get("spec")))
        or _children_problem(st, it, args.status)
        or _verified_problem(it, args)
    )
    if problem:
        print(f"REFUSED {problem}", file=sys.stderr)
        return 1
    _apply_spec_link(it, args)
    it["updated_at"] = now()
    if args.evidence is not None:
        it["evidence"] = args.evidence
    data: dict[str, Any] = {}
    if args.status == "verified":
        it["report"] = data["report"] = str(Path(args.report).resolve())
    if args.status is not None:
        it["status"] = args.status
        event("item-status", id=it["id"], batch=it["batch"], status=args.status, **data)
        print(f"item {it['id']} -> {args.status}")
    else:
        event("item-link", id=it["id"], batch=it["batch"], spec=it.get("spec"), row=it.get("row"))
        print(f"item {it['id']} updated")
    return 0


def item_set_live(st: dict[str, Any], args: argparse.Namespace) -> int:
    """OH-11: the live-evidence rule in front of `item_set`, then the evidence is stored."""
    found = find_items(st, args.item_id, args.batch)
    if len(found) == 1:
        problem = live_problem(found[0], args)
        if problem:
            print(f"REFUSED {problem}", file=sys.stderr)
            return 1
    rc = item_set(st, args)
    if rc == 0 and len(found) == 1 and getattr(args, "live", None):
        found[0]["live"] = str(Path(args.live).resolve())
        event("item-live", id=found[0]["id"], batch=found[0]["batch"], live=found[0]["live"])
    return rc


def drop_problem(
    st: dict[str, Any], it: dict[str, Any], successor: str | None, decision: str | None
) -> str | None:
    """PS-5: a drop names where the work went (an existing other item) or the decision that ends
    it; a silent drop is how work was moved and lost."""
    if not successor and not decision:
        return (
            f"drop {it['id']} needs --successor <item id> (where the work went) or "
            "--decision D<n> (the decision that retires it)"
        )
    if successor:
        if successor == it["id"]:
            return "--successor cannot be the dropped item itself"
        if not any(i["id"] == successor and i.get("status") != "dropped" for i in st["items"]):
            return f"--successor {successor}: no such live item in the ledger"
    if decision:
        try:
            did = parse_did(decision)
        except ValueError:
            return f"--decision {decision!r} is not a decision id (D<n>)"
        if not any(d["id"] == did for d in st["decisions"]):
            return f"--decision D{did}: no such decision"
    return None


def item_command(st: dict[str, Any], args: argparse.Namespace) -> int:
    if args.item_cmd == "add":
        if find_items(st, args.item_id, args.batch):
            print(f"REFUSED item {args.item_id} already exists in {args.batch}", file=sys.stderr)
            return 1
        problem = spec_link_problem(args.spec, args.row, args.wave, has_spec=False)
        if problem:
            print(f"REFUSED {problem}", file=sys.stderr)
            return 1
        rec: dict[str, Any] = {
            "id": args.item_id,
            "batch": args.batch,
            "track": args.track,
            "text": args.text,
            "status": "todo",
            "severity": args.severity,
            "evidence": "",
            "at": now(),
            "updated_at": now(),
        }
        if args.decision:
            try:
                rec["decision"] = parse_did(args.decision)
            except ValueError:
                print(f"REFUSED {args.decision} is not a decision id (D<n>)", file=sys.stderr)
                return 1
        comps = split_list(args.component) or batch_components(st, args.batch)
        if comps:
            rec["components"] = comps
        _apply_spec_link(rec, args)
        st["items"].append(rec)
        event(
            "item-add",
            id=args.item_id,
            batch=args.batch,
            track=args.track,
            **{k: rec[k] for k in ("spec", "row") if k in rec},
        )
        print(f"item {args.item_id} added to {args.batch} (track {args.track})")
        return 0
    if args.item_cmd == "move":
        return item_move(st, args)
    return item_set_live(st, args)


def normalise_slice(slice_id: str, batch: str | None) -> str:
    """B8 A15: a slice named with its batch prefix (`fasttrack/batch-8/8-A`) is stored once as
    `<batch>/8-A`, never `<batch>/<batch>/8-A`. With --batch the prefix must match it; without,
    a `fasttrack/batch-*/` prefix names the batch (see :func:`slice_prefix_batch`)."""
    named = slice_prefix_batch(slice_id)
    if batch and named and named != batch:
        raise ValueError(f"slice {slice_id} names batch {named} but --batch is {batch}")
    if batch and slice_id.startswith(f"{batch}/"):
        return slice_id[len(batch) + 1 :]
    return slice_id


def default_track_branch(slice_id: str, batch: str | None) -> str:
    """B9: the track branch of a slice (`fasttrack/batch-9` + `t4-x` -> `fasttrack/b9-t4-x`) when it
    exists, else HEAD. HEAD in the batch worktree is the merged batch, whose first commit would be
    compared with the PLATFORM evidence instead of the track's."""
    m = re.match(r"^fasttrack/batch-(.+)$", batch or "")
    if m:
        prefix = f"b{m.group(1)}-"
        cand = f"fasttrack/{prefix}{slice_id.removeprefix(prefix)}"
        for ref in (cand, f"origin/{cand}"):
            if git("rev-parse", "--verify", "--quiet", ref, check=False):
                return cand
    return "HEAD"


def slice_prefix_batch(slice_id: str) -> str | None:
    m = re.match(r"^(fasttrack/batch-[^/]+)/.+$", slice_id)
    return m.group(1) if m else None


def _spec_waive_problem(st: dict[str, Any], raw: str | None) -> str | None:
    """PS-2: `--spec-waive D<n>` must name a recorded decision, or the waiver is refused."""
    if raw is None:
        return None
    try:
        did = parse_did(raw)
    except ValueError:
        return f"--spec-waive {raw!r} is not a decision id (D<n>)"
    if not any(d["id"] == did for d in st["decisions"]):
        return f"--spec-waive D{did}: no such decision (state.py decide)"
    return None


def slice_command(args: argparse.Namespace) -> int:
    """`ready` / `done`: every check runs first (outside the state lock: the gate may call
    GitHub); the record is written only when none failed. Prints one line to quote."""
    args.batch = args.batch or slice_prefix_batch(args.slice)
    try:
        args.slice = normalise_slice(args.slice, args.batch)
    except ValueError as exc:
        print(f"REFUSED {args.cmd} {args.slice}: {exc}", file=sys.stderr)
        return 1
    if args.cmd == "ready" and not args.branch:
        args.branch = default_track_branch(args.slice, args.batch)
    if not args.report.is_file():
        print(f"REFUSED {args.cmd} {args.slice}: report {args.report} not found", file=sys.stderr)
        return 1
    try:
        rows = parse_acceptance(args.report.read_text())
    except ValueError as exc:
        print(f"REFUSED {args.cmd} {args.slice}: {exc}", file=sys.stderr)
        return 1
    tag_warn = ensure_tag_recorded(args.tag) if getattr(args, "tag", None) else []
    with locked_state(write=False) as st:
        batch = slice_batch(st, args.slice, args.batch)
        key = f"{batch or '?'}/{args.slice}"
        rec = st["slices"].get(key, {})
        tags = {t["tag"]: t for t in st["tags"]}
        blocking_items = open_items(st, args.slice, batch)
        # W52 T5c: only a first `ready` is checked; slices already ready stay ready
        missing_decisions = (
            decision_citation_problems(st, batch, rows)
            if args.cmd == "ready" and rec.get("state") not in ("ready", "done")
            else []
        )
        spec_problems = spec_gate_problems(st, batch) if args.cmd == "ready" else []
        waive_problem = _spec_waive_problem(st, getattr(args, "spec_waive", None))
    problems: list[str] = list(missing_decisions)
    if spec_problems:
        if waive_problem:
            problems.append(waive_problem)
        if getattr(args, "spec_waive", None) and not waive_problem:
            print(f"NOTE spec check waived by {args.spec_waive}: " + " | ".join(spec_problems))
        elif not waive_problem:
            problems += spec_problems
    if args.cmd == "ready" and args.pr and batch:
        with locked_state(write=False) as st:
            bpr = _pr_num((st["batches"].get(batch) or {}).get("pr"))
        if bpr and bpr != args.pr:
            problems.append(
                f"--pr {args.pr} differs from the batch record's PR #{bpr}: set the new PR first "
                f"(state.py batch {batch} --pr {args.pr}), then record ready"
            )
    if blocking_items:
        problems.append(
            "open items for slice "
            + f"{args.slice}: "
            + ", ".join(
                f"{i['id']} ({i.get('status')}{', needs verified' if i.get('spec') else ''})"
                for i in blocking_items
            )
            + " (state.py item set / drop --approved-by … --successor|--decision)"
        )
    if args.cmd == "ready":
        try:
            gp, merge_sha, gate_kind = ready_gate_check(
                args.sha, lambda path: github_get(path), args.pr
            )
        except Exception as exc:  # network / token while resolving the PR
            gp, merge_sha, gate_kind = (
                f"could not resolve PR #{args.pr}: {str(exc)[:160]}",
                None,
                "",
            )
        if gp:
            problems.append(gp)
        problems += evidence_problems(rows, args.branch, batch, for_ready=True)
    else:
        if rec.get("state") not in ("ready", "done"):
            problems.append(f"slice {key} has no recorded 'ready' (run state.py ready first)")
        live = [r for r in rows if r["id"].upper() == "LIVE"]
        if not live or not live[0]["evidence"]:
            problems.append("the LIVE row is missing or its evidence cell is empty")
        elif any(not r["evidence"] for r in rows):
            problems.append(
                "an acceptance row has an empty evidence cell: "
                + ", ".join(r["id"] for r in rows if not r["evidence"])
            )
        if rec.get("screen") in ("required", "due") and not any(
            r["id"].upper() == "SCREEN" for r in rows
        ):
            problems.append("the slice has a SCREEN row in its ready report; keep it in the report")
        problems += screen_problems(rows)
        t = tags.get(args.tag)
        if not t:
            problems.append(
                f"tag {args.tag} is not recorded and origin has no such tag"
                + (f" ({'; '.join(tag_warn)})" if tag_warn else "")
            )
        elif t.get("conclusion") != "success":
            problems.append(f"tag {args.tag} result is {t.get('conclusion')}, not success")
        else:
            skipped = skipped_live_problem(t)
            if skipped:
                problems.append(skipped)
    if problems:
        for pr in problems:
            print(f"REFUSED {args.cmd} {key}: {pr}", file=sys.stderr)
        print(f"{args.cmd}: REFUSED {key} (in progress)")
        return 1
    with locked_state() as st:
        cur = st["slices"].setdefault(key, {})
        cur.update(
            state=args.cmd,
            report=str(args.report),
            at=now(),
            session=args.session or cur.get("session", ""),
        )
        if args.cmd == "ready":
            cur.update(sha=merge_sha, pr=_pr_num(args.pr), branch=args.branch)
            if batch:
                bat = st["batches"].get(batch)
                if bat is not None and args.pr and not bat.get("pr"):
                    bat["pr"] = args.pr  # the batch record learns its PR from the first ready
                clear_later_track(st, batch, args.slice)
                bind_approval_to_pr(st, batch, args.pr)
            if any(r["id"].upper() == "SCREEN" for r in rows) and cur.get("screen") not in (
                "due",
                "done",
            ):
                cur["screen"] = "required"
        else:
            cur.update(tag=args.tag)
            if cur.get("screen") in ("required", "due"):
                cur["screen"] = "done"
        event(f"slice-{args.cmd}", slice=key, sha=cur.get("sha"), tag=cur.get("tag"))
    if args.cmd == "ready":
        via = (
            f"pr #{args.pr} merge {str(merge_sha)[:12]}"
            if args.pr
            else f"sha {str(merge_sha)[:12]}"
        )
        passed = "gate VALID" if gate_kind == "full" else "fast check green (fasttrack-pr.yml)"
        print(
            f"ready: {key} {via} {passed}, {len(rows)} acceptance rows with evidence (LIVE after deploy)"
        )
        if batch:
            with locked_state(write=False) as st2:
                later = deferred_tracks(st2, batch)
            if later:
                print(f"later tracks (deferred to a later PR): {', '.join(later)}")
            print(sync_train_label(batch))
    else:
        print(
            f"done: {key} tag {args.tag} success, LIVE row filled, {len(rows)} acceptance rows with evidence"
        )
    return 0


# --------------------------------------------------------------------------------------
# W52 T3d / T4 (owner D359/D360): the tag's LIVE result. The deploy workflow's `live-check` and
# `screen-walk` jobs run on the VPS and print one counts line each to the public log; this reads
# those lines (GitHub jobs + logs API), records them on the tag, auto-fills `done` when there is no
# new mismatch, adds a critical item when there is, and gates the next tag (`live-gate`).
# --------------------------------------------------------------------------------------

DEPLOY_JOB_NAME = "Deploy to the VPS"
LIVE_JOB_PREFIX = "Live check on the VPS"
SCREEN_JOB_PREFIX = "Screen walk on the VPS"
LIVE_GATE_MINUTES = 60
LIVE_GATE_LOOKBACK = 5  # newest tags walked to find the last successful deploy
LIVE_LINE_RE = re.compile(
    r"LIVE_CHECK tag=(?P<tag>[A-Za-z0-9._-]+) shops=(?P<shops>\d+) metrics=(?P<metrics>\d+) "
    r"new=(?P<new>\d+) pre_existing=(?P<pre>\d+) unverifiable=(?P<unverifiable>\d+)"
    r"(?: stale=(?P<stale>\d+))?"
    r"(?: real=(?P<real>\d+))?(?: disk=(?P<disk>\d+)%)?"
)
#: GAP-live-check-real-shop: the one line a live check that refused prints (too-few-shops,
#: no-real-shop-comparable, chain-stale, ...): no counts, so no live result is recorded.
LIVE_ERROR_RE = re.compile(r"LIVE_CHECK tag=(?P<tag>[A-Za-z0-9._-]+) error=(?P<error>[a-z-]+)")
#: B10 (TD-05): a live result whose VPS disk is this full or fuller adds a critical item.
DISK_ALERT_PCT = 85
SCREEN_LINE_RE = re.compile(
    r"SCREEN_WALK tag=(?P<tag>[A-Za-z0-9._-]+) screens=(?P<screens>\d+) "
    r"mismatches=(?P<mismatches>\d+)(?: failed=(?P<failed>\d+))?(?: shops=(?P<shops>\d+))?"
)
#: EG-5: the line a skipped live-check / screen-walk job prints (fasttrack-deploy.yml, `live-scope`).
SKIPPED_LINE_RE = re.compile(
    r"(?:LIVE_CHECK|SCREEN_WALK) tag=[A-Za-z0-9._-]+ skipped=unchanged - skipped"
)
JOB_SKIPPED = "skipped"
_RUNNING = (None, "pending", "in_progress", "queued")


def github_get_text(path: str) -> str:
    """GET a plain-text endpoint (a job's log: a 302 to a signed URL, so `-L`)."""
    tok = github_token()
    if not tok:
        raise RuntimeError("no GitHub token (gh auth token is empty)")
    cmd = [
        "curl",
        "-sS",
        "-f",
        "-L",
        "-H",
        f"Authorization: Bearer {tok}",
        "-H",
        "Accept: application/vnd.github+json",
        f"https://api.github.com{path}",
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        raise RuntimeError(f"GET {path}: {out.stderr.strip()[:200]}")
    return out.stdout


def _last_match(rx: re.Pattern[str], text: str) -> dict[str, int | str] | None:
    hits = list(rx.finditer(text or ""))
    if not hits:
        return None
    m = hits[-1].groupdict()
    return {k: (v if k == "tag" else int(v)) for k, v in m.items() if v is not None}


def parse_live_line(text: str) -> dict[str, int | str] | None:
    """The last `LIVE_CHECK tag=... shops= metrics= new= pre_existing= unverifiable=` in a log."""
    return _last_match(LIVE_LINE_RE, text)


def skipped_live_problem(t: dict[str, Any]) -> str | None:
    """EG-5: `done` may not rest on a tag whose live check was skipped (no numbers were read)."""
    if t.get("live_job") != JOB_SKIPPED:
        return None
    return (
        f"tag {t.get('tag')} live check was skipped (unchanged - skipped): no live numbers were "
        "read, so the LIVE row cannot cite it; cite a later tag with a live result, or the daily "
        "full run"
    )


def parse_live_error(text: str) -> str | None:
    """The error word of the last `LIVE_CHECK tag=... error=<word>` line in a log, if any."""
    hits = list(LIVE_ERROR_RE.finditer(text or ""))
    return hits[-1]["error"] if hits else None


def parse_skipped_line(text: str) -> bool:
    """True when the log says the job was skipped because the deploy changed no metric/UI path."""
    return bool(SKIPPED_LINE_RE.search(text or ""))


def parse_screen_line(text: str) -> dict[str, int | str] | None:
    return _last_match(SCREEN_LINE_RE, text)


def run_live_jobs(run_id: int, get_json: Any = None, get_text: Any = None) -> dict[str, Any]:
    """The deploy job's conclusion and the live-check / screen-walk jobs' conclusions and counts
    lines for one fasttrack-deploy.yml run. A job that is absent (a run from before W52) is
    reported as "absent"; a log is read only once its job concluded."""
    get_json = get_json or github_get
    get_text = get_text or github_get_text
    jobs = get_json(f"/repos/{REPO}/actions/runs/{run_id}/jobs?per_page=100").get("jobs", [])
    out: dict[str, Any] = {
        "deploy": None,
        "live_job": "absent",
        "live": None,
        "screen_job": "absent",
        "screen": None,
    }
    for j in jobs:
        name = j.get("name") or ""
        concl = j.get("conclusion")
        if name == DEPLOY_JOB_NAME:
            out["deploy"] = concl or j.get("status")
            continue
        for prefix, job_key, line_key, parse in (
            (LIVE_JOB_PREFIX, "live_job", "live", parse_live_line),
            (SCREEN_JOB_PREFIX, "screen_job", "screen", parse_screen_line),
        ):
            if name.startswith(prefix):
                out[job_key] = concl or j.get("status") or "pending"
                if concl and concl != "skipped":
                    log = get_text(f"/repos/{REPO}/actions/jobs/{j['id']}/logs")
                    if concl == "success" and parse_skipped_line(log):
                        out[job_key] = JOB_SKIPPED  # EG-5: skipped, never a pass with numbers
                    else:
                        out[line_key] = parse(log)
                        if line_key == "live" and out["live"] is None:
                            out["live_error"] = parse_live_error(log)
    return out


_TAG_STAMP_RE = re.compile(r"(\d{8})T(\d{4})(\d{2})?Z$")


def tag_time_key(t: dict[str, Any]) -> str:
    """Sort key for a tag record: the UTC stamp in the tag name (fasttrack-deploy-<stamp>Z), else
    the record time. `tags` is in RECORD order, and a tag recorded late (by hand, after newer
    tags) must not become "the last tag" (GAP-train-does-not-record-tags)."""
    m = _TAG_STAMP_RE.search(str(t.get("tag") or ""))
    if m:
        return f"{m.group(1)}T{m.group(2)}{m.group(3) or '00'}"
    return re.sub(r"[-:Z]", "", str(t.get("at") or ""))


def tags_by_time(st: dict[str, Any]) -> list[dict[str, Any]]:
    """The recorded tags, oldest first by tag time (stable for equal keys)."""
    return sorted(st["tags"], key=tag_time_key)


def newest_tag_pending(st: dict[str, Any]) -> bool:
    """True when the newest tag (by tag time) has no deploy result yet (tag-deploy.sh)."""
    tags = tags_by_time(st)
    return bool(tags) and tags[-1].get("conclusion") in _RUNNING


def tagged_at(t: dict[str, Any]) -> dt.datetime | None:
    """When the tag was made: its name's stamp, else its record time."""
    key = tag_time_key(t)
    try:
        return dt.datetime.strptime(key, "%Y%m%dT%H%M%S").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def unrecorded_remote_tags(
    st: dict[str, Any], remote: dict[str, str], want: str | None = None
) -> list[tuple[str, str]]:
    """(tag, sha) of the remote deploy tags not in state whose tag time is at or after the FLOOR,
    oldest first. The floor is deploy_branch.tags_floor (pin_tags_floor: the OLDEST recorded
    tag's time, stored once, never lowered): every tag since the ledger began is recorded, whatever order sessions recorded tags in (a hand-recorded newer tag used to hide
    every older train tag; GAP-train-tags-backfill), and history from before the ledger stays
    out. A fresh state has no floor and imports nothing. `want`, a tag a command names
    (deploy_watch, done), is recorded whatever its time: naming it is not importing history.
    Each recorded tag costs one deploy-run read (fill_tag_results)."""
    have = {t["tag"] for t in st["tags"]}
    floor = st.get("deploy_branch", {}).get("tags_floor") or (
        min(tag_time_key(t) for t in st["tags"]) if st["tags"] else None
    )
    out = [
        (tag, sha)
        for tag, sha in remote.items()
        if tag not in have
        and _TAG_STAMP_RE.search(tag)
        and re.fullmatch(r"[0-9a-f]{40}", sha)
        and (tag == want or (floor is not None and tag_time_key({"tag": tag}) >= floor))
    ]
    return sorted(out, key=lambda x: tag_time_key({"tag": x[0]}))


def remote_deploy_tags() -> dict[str, str]:
    """{tag: commit sha} of origin's fasttrack-deploy-* tags (an annotated tag's peeled sha)."""
    r = subprocess.run(
        ["git", "ls-remote", "origin", "refs/tags/fasttrack-deploy-*"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "git ls-remote failed")
    out: dict[str, str] = {}
    for line in r.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        name = ref.removeprefix("refs/tags/")
        if name.endswith("^{}"):
            out[name[:-3]] = sha
        else:
            out.setdefault(name, sha)
    return out


def deploy_succeeded(t: dict[str, Any]) -> bool:
    """The deploy itself succeeded (a failed live-check job fails the RUN, not the deploy)."""
    if t.get("deploy_conclusion"):
        return t["deploy_conclusion"] == "success"
    return t.get("conclusion") == "success"


def _tag_index(st: dict[str, Any], tag: str) -> int | None:
    for i, t in enumerate(st["tags"]):
        if t["tag"] == tag:
            return i
    return None


def batches_in_tag(st: dict[str, Any], tag: str) -> tuple[list[str], list[str]]:
    """(batches whose head the tag contains, those of them the previous deployed tag lacked)."""
    i = _tag_index(st, tag)
    if i is None:
        return [], []
    sha = st["tags"][i].get("sha")
    key = tag_time_key(st["tags"][i])
    older = [t for t in tags_by_time(st) if tag_time_key(t) < key]
    prev = next((t.get("sha") for t in reversed(older) if deploy_succeeded(t)), None)
    contained: list[str] = []
    fresh: list[str] = []
    if not sha:
        return contained, fresh
    for name, b in st["batches"].items():
        head = b.get("head")
        if b.get("status") == "abandoned" or not head or head == b.get("base"):
            continue
        if not is_ancestor(head, sha):
            continue
        contained.append(name)
        if not prev or not is_ancestor(head, prev):
            fresh.append(name)
    return contained, fresh


def _merged_sort_key(st: dict[str, Any], name: str) -> tuple[str, int]:
    """(when the batch last changed, its head commit time): newest sorts last."""
    b = st["batches"].get(name) or {}
    ct = git("log", "-1", "--format=%ct", str(b.get("head") or ""), check=False) or "0"
    return str(b.get("updated_at") or ""), int(ct) if ct.isdigit() else 0


def live_targets(st: dict[str, Any], fresh: list[str], contained: list[str]) -> list[str]:
    """PS-3: the batches a NEW live mismatch is filed on: only those newly contained by the tag
    (`fresh`); when none is, the one most recently merged of the contained batches. Filing on
    every contained batch gave 316 open rows for 12 distinct ids."""
    if fresh:
        return list(fresh)
    if not contained:
        return []
    return [max(contained, key=lambda n: (_merged_sort_key(st, n), n))]


def live_dupes(st: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """PS-3: {LIVE id: its open rows} for each LIVE id with more than one open row (read-only)."""
    by_id: dict[str, list[dict[str, Any]]] = {}
    for i in st["items"]:
        if str(i.get("id", "")).startswith("LIVE-") and i.get("status") in OPEN_ITEM_STATUSES:
            by_id.setdefault(i["id"], []).append(i)
    return {k: v for k, v in sorted(by_id.items()) if len(v) > 1}


def live_dupes_command(st: dict[str, Any]) -> int:
    """Print the duplicate LIVE rows. Never writes: the owner decides the cleanup."""
    dupes = live_dupes(st)
    open_rows = sum(len(v) for v in dupes.values())
    print(f"live-dupes: {len(dupes)} LIVE ids with more than one open row ({open_rows} rows)")
    for item_id, rows in dupes.items():
        print(
            f"  {item_id} ({len(rows)} open rows): " + ", ".join(sorted(r["batch"] for r in rows))
        )
    return 0


def record_live_result(
    st: dict[str, Any],
    tag: str,
    *,
    new: int,
    pre: int,
    metrics: int,
    run_id: int | None,
    unverifiable: int | None = None,
    screen: dict[str, Any] | None = None,
    disk: int | None = None,
    real: int | None = None,
) -> list[str]:
    """Record the tag's live result. new == 0: every `ready` slice of every batch the tag contains
    becomes `done` with evidence `live-check run R: metrics K new 0` (the LIVE row), except slices
    with open items or that need a SCREEN row. new > 0: a critical item `LIVE-<tag time>` on each
    batch the tag newly brought (live_targets; no metric->component map exists in components.toml
    or the registry, so attribution is every such batch). Returns the lines to print."""
    i = _tag_index(st, tag)
    if i is None:
        return [f"REFUSED tag {tag} is not recorded (state.py tag-record)"]
    t = st["tags"][i]
    live = {
        "new": new,
        "pre": pre,
        "metrics": metrics,
        "run_id": run_id,
        "unverifiable": unverifiable,
        "at": now(),
    }
    if screen:
        live["screen"] = screen
    if disk is not None:
        live["disk"] = disk
    if real is not None:
        live["real"] = real
    t["live"] = live
    event("live-result", tag=tag, new=new, pre=pre, metrics=metrics, run_id=run_id, screen=screen)
    lines = [f"live result {tag}: metrics {metrics} new {new} pre-existing {pre} (run {run_id})"]
    if screen:
        lines.append(
            f"screen walk {tag}: screens {screen.get('screens')} mismatches "
            f"{screen.get('mismatches')} failed {screen.get('failed', 0)}"
        )
    contained, fresh = batches_in_tag(st, tag)
    if disk is not None:
        lines.extend(_disk_alert(st, tag, disk, fresh or contained))
    if new == 0:
        evidence = f"live-check run {run_id}: metrics {metrics} new 0"
        for name in contained:
            for key, rec in st["slices"].items():
                if not key.startswith(f"{name}/") or rec.get("state") != "ready":
                    continue
                slice_id = key[len(name) + 1 :]
                if open_items(st, slice_id, name):
                    lines.append(f"not done {key}: open items")
                    continue
                if slice_needs_screen(slice_id, st):
                    lines.append(f"not done {key}: the SCREEN row is not filled")
                    continue
                rec.update(
                    state="done", tag=tag, at=now(), live_evidence=evidence, auto="live-check"
                )
                event("slice-done", slice=key, tag=tag, auto="live-check")
                lines.append(f"done: {key} tag {tag} ({evidence})")
        return lines
    item_id = "LIVE-" + tag.rsplit("-", 1)[-1]
    for name in live_targets(st, fresh, contained):
        if find_items(st, item_id, name):
            continue
        rec_item: dict[str, Any] = {
            "id": item_id,
            "batch": name,
            "track": "live",
            "text": f"NEW live mismatch after {tag}: {new} new (live-check run {run_id}); "
            "table in ~/live-checks/<tag>.txt on the VPS; fix, accept into baseline.txt, "
            "or state.py live-waive",
            "status": "todo",
            "severity": "critical",
            "evidence": "",
            "at": now(),
            "updated_at": now(),
        }
        comps = batch_components(st, name)
        if comps:
            rec_item["components"] = comps
        st["items"].append(rec_item)
        event("item-add", id=item_id, batch=name, track="live", severity="critical")
        lines.append(f"critical item {item_id} added to {name}")
    return lines


def _fill_from_run(st: dict[str, Any], t: dict[str, Any], fetch: Any) -> None:
    """Best effort: read the tag's run jobs (deploy conclusion, live/screen lines) into state."""
    if not fetch or not t.get("run_id"):
        return
    try:
        info = fetch(t["run_id"])
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return
    apply_run_info(st, t["tag"], info, t["run_id"])


def _disk_alert(st: dict[str, Any], tag: str, disk: int, batches: list[str]) -> list[str]:
    """B10 (TD-05): the VPS disk after the deploy; at DISK_ALERT_PCT or more a critical item
    `DISK-<tag time>` on each batch the tag brought (once)."""
    if disk < DISK_ALERT_PCT:
        return [f"disk {tag}: {disk}% used"]
    item_id = "DISK-" + tag.rsplit("-", 1)[-1]
    lines = [f"disk {tag}: {disk}% used (>= {DISK_ALERT_PCT}%)"]
    for name in batches:
        if find_items(st, item_id, name):
            continue
        st["items"].append(
            {
                "id": item_id,
                "batch": name,
                "track": "c-infra",
                "text": f"VPS disk {disk}% used after {tag}: see what grew (df -h, du -sh ~/releases "
                "~/fasttrack-artifacts ~/.cache/*); the deploy keeps 2 releases and 2 artifacts",
                "status": "todo",
                "severity": "critical",
                "evidence": "",
                "at": now(),
                "updated_at": now(),
            }
        )
        event("item-add", id=item_id, batch=name, track="c-infra", severity="critical")
        lines.append(f"critical item {item_id} added to {name}")
    return lines


def apply_run_info(st: dict[str, Any], tag: str, info: dict[str, Any], run_id: int) -> list[str]:
    """Store run_live_jobs() output on the tag; a counts line becomes the live result."""
    i = _tag_index(st, tag)
    if i is None:
        return [f"REFUSED tag {tag} is not recorded"]
    t = st["tags"][i]
    if info.get("deploy"):
        t["deploy_conclusion"] = info["deploy"]
    t["live_job"] = info.get("live_job")
    t["screen_job"] = info.get("screen_job")
    live = info.get("live")
    if live and (t.get("live") or {}).get("run_id") != run_id:
        return record_live_result(
            st,
            tag,
            new=int(live["new"]),
            pre=int(live["pre"]),
            metrics=int(live["metrics"]),
            run_id=run_id,
            unverifiable=int(live["unverifiable"]),
            screen=info.get("screen"),
            disk=int(live["disk"]) if live.get("disk") is not None else None,
            real=int(live["real"]) if live.get("real") is not None else None,
        )
    if info.get("screen") and t.get("live"):
        t["live"]["screen"] = info["screen"]
    return []


def live_gate(
    st: dict[str, Any], now_ts: dt.datetime | None = None, fetch: Any = None
) -> tuple[list[str], list[str]]:
    """(problems, notes) for a NEW deploy tag: the last successfully deployed tag must have a live
    result with new == 0, or an owner waiver; with no live result 60 min after it was tagged the
    gate refuses. A run without the live-check job (before W52) does not need one."""
    now_ts = now_ts or dt.datetime.now(dt.timezone.utc)
    concluded = [t for t in tags_by_time(st) if t.get("conclusion") not in _RUNNING]
    only_skipped = False
    for t in list(reversed(concluded))[:LIVE_GATE_LOOKBACK]:
        if "live_job" not in t or (
            t.get("live") is None and t.get("live_job") not in ("absent", JOB_SKIPPED)
        ):
            _fill_from_run(st, t, fetch)
        if deploy_succeeded(t):
            if t.get("live_job") != JOB_SKIPPED:
                break
            only_skipped = True  # EG-5: nothing was read; the gate looks at the tag before it
    else:
        if only_skipped:
            return [], ["live gate: only skipped (unchanged) live checks in the last tags"]
        return [], ["live gate: no successful deploy tag in state"]
    tag = t["tag"]
    if t.get("live_waiver"):
        w = t["live_waiver"]
        return [], [f"live gate: {tag} waived by {w.get('approved_by')} ({w.get('reason')})"]
    live = t.get("live")
    if live is not None:
        if int(live.get("new") or 0) > 0:
            return [
                f"{tag} has {live['new']} NEW live mismatch(es) (live-check run "
                f"{live.get('run_id')}): fix it, accept it in ~/live-checks/baseline.txt on the "
                f'VPS and re-run, or state.py live-waive {tag} --approved-by "owner <date>" --reason R'
            ], []
        return [], [f"live gate: {tag} live result new 0 (metrics {live.get('metrics')})"]
    if t.get("live_job") == "absent":
        return [], [f"live gate: {tag}'s run has no live-check job (before W52): not required"]
    tagged = tagged_at(t)
    minutes = (now_ts - tagged).total_seconds() / 60 if tagged else None
    if minutes is None or minutes >= LIVE_GATE_MINUTES:
        return [
            f"{tag} has no live result {LIVE_GATE_MINUTES}+ min after it was tagged (live-check "
            f"job: {t.get('live_job') or 'unknown'}): run fasttrack/bin/deploy_watch.py {tag} "
            f'--once, or state.py live-waive {tag} --approved-by "owner <date>" --reason R'
        ], []
    return [], [f"live gate: {tag} live result pending ({minutes:.0f} min after the tag)"]


def live_command(st: dict[str, Any], args: argparse.Namespace) -> int:
    """`live-result`, `live-waive` and `live-gate` (W52)."""
    if args.cmd == "live-result":
        screen = None
        if args.screens is not None:
            screen = {
                "screens": args.screens,
                "mismatches": args.screen_mismatches or 0,
                "failed": args.screen_failed or 0,
            }
        lines = record_live_result(
            st,
            args.tag,
            new=args.new,
            pre=args.pre,
            metrics=args.metrics,
            run_id=args.run_id,
            unverifiable=args.unverifiable,
            screen=screen,
            disk=args.disk,
        )
        refused = [x for x in lines if x.startswith("REFUSED")]
        for x in lines:
            print(x, file=sys.stderr if x.startswith("REFUSED") else sys.stdout)
        return 1 if refused else 0
    if args.cmd == "live-waive":
        i = _tag_index(st, args.tag)
        if i is None:
            print(f"REFUSED tag {args.tag} is not recorded", file=sys.stderr)
            return 1
        if not AUTOTAG_BY_RE.match(args.approved_by.strip()):
            print('REFUSED --approved-by must be "owner YYYY-MM-DD"', file=sys.stderr)
            return 1
        if not args.reason.strip():
            print("REFUSED --reason is empty", file=sys.stderr)
            return 1
        st["tags"][i]["live_waiver"] = {
            "approved_by": args.approved_by.strip(),
            "reason": args.reason.strip(),
            "at": now(),
        }
        event("live-waive", tag=args.tag, approved_by=args.approved_by, reason=args.reason)
        print(f"live waiver recorded for {args.tag} ({args.approved_by})")
        return 0
    fetch = None if args.no_fetch else (lambda run_id: run_live_jobs(run_id))
    problems, notes = live_gate(st, fetch=fetch)
    for x in notes:
        print(f"NOTE    {x}")
    for x in problems:
        print(f"BLOCKED {x}")
    print("live-gate: BLOCKED" if problems else "live-gate: OK")
    return 1 if problems else 0


def _add_spec_link_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--spec", help="G-<MMDD>-<slug>@v<N>: the spec this item implements")
    p.add_argument("--row", help="the spec's §10/§11 row id (ETL-I3, E1); needs --spec")
    p.add_argument("--wave", type=int, help="orchestration wave (spec §11)")
    p.add_argument("--depends", help="comma-separated item ids this item waits on")


def next_command(st: dict[str, Any], batch: str) -> int:
    ready, waiting = next_items(st, batch)
    print(f"next in {batch}: {len(ready)} dispatchable")
    print("\n".join(_item_line(i) for i in ready) or "  -")
    for i, unmet in waiting:
        print(f"waiting: {i['id']} waits on {', '.join(unmet)}")
    return 0


# --------------------------------------------------------------------------------------
# G-1228 orchestrator harness, track ledger-a: OH-8 inbox, OH-9 item move, OH-10 answered-ask
# search + scope answers, OH-11 live acceptance before verified.
# --------------------------------------------------------------------------------------

ANSWERED_MIN_SHARED = 2  # words two asks must share to count as "the same terms"
ANSWERED_MIN_COVER = 0.5  # share of the shorter ask's words that the other one has
ANSWERED_SHOW = 3


def answered_matches(
    st: dict[str, Any], text: str, skip: int | None = None
) -> list[dict[str, Any]]:
    """OH-10: answered asks that share the new ask's terms (plain word overlap, stdlib only;
    looser than the duplicate test, so it also finds a related answer). Newest first."""
    words = set(_fold(text))
    hits: list[tuple[float, int, dict[str, Any]]] = []
    for a in st["asks"]:
        if a.get("status") != "answered" or a["id"] == skip:
            continue
        other = set(_fold(a.get("text", "")))
        shared = {w for w in words if any(_word_match(w, o) for o in other)}
        if len(shared) < ANSWERED_MIN_SHARED:
            continue
        cover = len(shared) / max(1, min(len(words), len(other)))
        if cover >= ANSWERED_MIN_COVER:
            hits.append((cover, a["id"], a))
    hits.sort(key=lambda h: (-h[1], -h[0]))
    return [h[2] for h in hits[:ANSWERED_SHOW]]


def _cmdlint_problems(cmd: str) -> list[str]:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "fasttrack_cmdlint", Path(__file__).resolve().parent / "bin" / "cmdlint.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return list(mod.lint(cmd))


def inbox_asks(st: dict[str, Any]) -> list[dict[str, Any]]:
    """Every open ask across sessions and batches, oldest first (ids rise with time)."""
    return sorted((a for a in st["asks"] if a.get("status") == "open"), key=lambda a: a["id"])


def inbox_command(st: dict[str, Any], run: bool) -> int:
    """OH-8: one list of open asks; with --run one owner script of the queued commands."""
    asks = inbox_asks(st)
    if not run:
        print(f"inbox: {len(asks)} open")
        for a in asks:
            queued = " [run]" if a.get("run") else ""
            print(
                f"Q{a['id']} {a.get('at', '')} batch={a.get('batch') or '-'} "
                f"session={a.get('session') or '-'}{queued}: {a['text']}"
            )
            if a.get("rec"):
                print(f"    recommend: {a['rec']}")
        return 0
    root = str(repo_root())
    print("# owner script: run in order; each command is followed by its result write")
    count = 0
    for a in asks:
        if not a.get("run"):
            continue
        record = (
            f"cd {shlex.quote(root)} && python fasttrack/state.py answer Q{a['id']} "
            f"{shlex.quote('ran: ' + (a.get('expect') or 'ok'))}"
        )
        bad = _cmdlint_problems(a["run"]) + _cmdlint_problems(record)
        if bad:
            print(f"# SKIPPED Q{a['id']}: cmdlint {'; '.join(bad)}")
            continue
        count += 1
        print(f"# Q{a['id']} ({a.get('batch') or '-'}): {a['text']}")
        if a.get("expect"):
            print(f"# expect: {a['expect']}")
        print(a["run"])
        print(record)
    if not count:
        print("# nothing queued")
    return 0


def item_move(st: dict[str, Any], args: argparse.Namespace) -> int:
    """OH-9: the same item (id, status, history) in another batch; one `item-move` event."""
    found = find_items(st, args.item_id, args.batch)
    if len(found) != 1:
        print(_item_lookup_problem(args.item_id, found), file=sys.stderr)
        return 1
    it = found[0]
    if args.to not in st["batches"]:
        print(f"REFUSED unknown batch {args.to}", file=sys.stderr)
        return 1
    if args.to == it["batch"] and args.track in (None, it.get("track")):
        print(f"REFUSED item {it['id']} is already in {args.to}", file=sys.stderr)
        return 1
    if args.to != it["batch"] and find_items(st, it["id"], args.to):
        print(f"REFUSED {args.to} already has an item {it['id']}", file=sys.stderr)
        return 1
    old = {"batch": it["batch"], "track": it.get("track"), "at": now()}
    it.setdefault("moves", []).append(old)
    it["batch"] = args.to
    if args.track:
        it["track"] = args.track
    it["updated_at"] = now()
    event(
        "item-move",
        id=it["id"],
        batch=args.to,
        from_batch=old["batch"],
        track=it.get("track"),
    )
    print(f"item {it['id']} moved {old['batch']} -> {args.to} (track {it.get('track')})")
    return 0


def parse_live_rows(text: str) -> set[str]:
    """OH-11: ids of the §10 rows tagged as number rows: their Check cell starts with `live:`
    (case-insensitive, markdown marks ignored). The smallest marking that fits every existing
    acceptance table (`| Row | Check | Expected | Evidence path |`)."""
    out: set[str] = set()
    in_fence = False
    section = ""
    ids_col = chk_col = None
    in_table = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _SPEC_SECTION.match(line)
        if m:
            section, in_table = m.group(2), False
            continue
        row = _ROW_RE.match(line) if section == "10" else None
        if not row:
            in_table = False
            continue
        cells = split_cells(row.group(1))
        if not in_table:
            in_table = True
            ids_col = _row_id_column(cells)
            names = [c.replace("**", "").strip().lower() for c in cells]
            chk_col = next((i for i, n in enumerate(names) if n.startswith("check")), None)
            continue
        if _SEP_RE.match(line) or ids_col is None or chk_col is None:
            continue
        if ids_col >= len(cells) or chk_col >= len(cells):
            continue
        words = cells[ids_col].replace("**", "").replace("`", "").split()
        rid = words[0] if words else ""
        check = cells[chk_col].replace("**", "").replace("`", "").strip().lower()
        if _SPEC_ROW_ID.fullmatch(rid) and check.startswith("live:"):
            out.add(rid)
    return out


def live_rows_of_item(it: dict[str, Any]) -> set[str]:
    """The number rows an item answers for: its own row, or the §10 rows its §11 row names.
    Empty when the item has no spec link or the spec file is missing (fails open)."""
    ref, row = it.get("spec"), it.get("row")
    if not (ref and row and SPEC_REF_RE.fullmatch(ref)):
        return set()
    try:
        text = spec_path(ref).read_text()
    except OSError:
        return set()
    live = parse_live_rows(text)
    if not live:
        return set()
    _, named = parse_spec_acceptance(text)
    return live & ({row} | named.get(row, set()))


def live_problem(it: dict[str, Any], args: argparse.Namespace) -> str | None:
    """OH-11 (b): verified on a number row needs --live <evidence path> of the comparison."""
    live = getattr(args, "live", None)
    if live is not None and args.status != "verified":
        return "--live goes with --status verified (the read-only comparison's output)"
    if args.status != "verified":
        return None
    if live is not None:
        return None if Path(live).is_file() else f"live evidence {live} does not exist"
    rows = live_rows_of_item(it)
    if rows:
        return (
            f"item {it['id']} answers number row(s) {', '.join(sorted(rows))} (Check cell "
            "starts `live:`): verified needs --live <path of the read-only comparison output>"
        )
    return None


# --------------------------------------------------------------------------------------
# G-1228 orchestrator harness, track ledger-b: OH-1 role / seen / session-id binding.
# --------------------------------------------------------------------------------------

HARNESS_ROLES = ("orchestrator", "executor")


def events_path() -> Path:
    return state_dir() / "events.jsonl"


def last_event_id() -> int:
    """An event's id is its 1-based line number in events.jsonl (the file is append-only), so the
    last event id is the line count; 0 = no events yet."""
    return _event_lines(events_path())


def role_session(st: dict[str, Any], name_or_id: str) -> tuple[str | None, dict[str, Any] | None]:
    """(session name, its record) of a session with a harness role, found by its name or by the
    Claude Code session id bound to it (`role --session-id`); (None, None) when there is none."""
    rec = st["sessions"].get(name_or_id)
    if rec and rec.get("harness_role"):
        return name_or_id, rec
    for name, s in st["sessions"].items():
        if s.get("harness_role") and s.get("session_id") == name_or_id:
            return name, s
    return None, None


def _role_active_at(s: dict[str, Any]) -> str:
    return max(s.get("role_at") or "", s.get("seen_at") or "") or "1970-01-01T00:00:00Z"


def role_live(s: dict[str, Any]) -> bool:
    """An orchestrator holds its batches while it is live: a `role` or `seen` (every turn, via
    the goal hook) within STALE_HOURS. A session silent for longer gives its batches up."""
    return hours_since(_role_active_at(s)) <= STALE_HOURS


def orchestrator_conflicts(
    st: dict[str, Any], session: str, batches: list[str]
) -> list[tuple[str, str]]:
    """(batch, holder) for each batch that a different live orchestrator already holds."""
    out = []
    for name, s in sorted(st["sessions"].items()):
        if name == session or s.get("harness_role") != "orchestrator" or not role_live(s):
            continue
        out.extend((b, name) for b in batches if b in (s.get("harness_batches") or []))
    return out


def role_command(st: dict[str, Any], args: argparse.Namespace) -> int:
    """OH-1: record a session's harness role and batches (and its Claude Code session id).
    One live orchestrator per batch. A re-run with the same values changes nothing."""
    batches = split_list(args.batch)
    if not batches:
        print("REFUSED role needs --batch B[,B…]", file=sys.stderr)
        return 1
    unknown = [b for b in batches if b not in st["batches"]]
    if unknown:
        print(
            f"REFUSED unknown batch {', '.join(unknown)} (register it with `state.py batch`)",
            file=sys.stderr,
        )
        return 1
    if args.role == "orchestrator":
        clash = orchestrator_conflicts(st, args.session, batches)
        if clash:
            print(
                "REFUSED one orchestrator per batch: "
                + "; ".join(f"{b} is held by {holder}" for b, holder in clash)
                + " (it stays held while that session is seen within "
                f"{STALE_HOURS} h)",
                file=sys.stderr,
            )
            return 1
    s = st["sessions"].get(args.session) or {}
    want: dict[str, Any] = {"harness_role": args.role, "harness_batches": batches}
    if args.session_id:
        want["session_id"] = args.session_id
    if all(s.get(k) == v for k, v in want.items()):
        print(f"role {args.session}: {args.role} on {', '.join(batches)} (unchanged)")
        return 0
    s = st["sessions"].setdefault(args.session, {})
    s.update(want, role_at=now(), updated_at=now())
    s.setdefault("cursor", last_event_id())
    event(
        "role",
        session=args.session,
        role=args.role,
        batches=batches,
        **({"bound_session_id": args.session_id} if args.session_id else {}),
    )
    print(f"role {args.session}: {args.role} on {', '.join(batches)}")
    return 0


def seen_command(st: dict[str, Any], args: argparse.Namespace) -> int:
    """OH-1: move the session's cursor to the last event id (the goal hook calls it after the
    block). Writes no event: one per turn would only grow the file."""
    name, s = role_session(st, args.session)
    if s is None:
        print(
            f"REFUSED session {args.session} has no role (state.py role <orchestrator|executor> "
            f"--session {args.session} --batch B)",
            file=sys.stderr,
        )
        return 1
    s.update(cursor=last_event_id(), seen_at=now())
    print(f"seen {name}: cursor {s['cursor']}")
    return 0


# --------------------------------------------------------------------------------------
# G-1228 orchestrator harness, track ledger-b: OH-2 goal block (spec §6.3).
# --------------------------------------------------------------------------------------

GOAL_MAX_CHARS = 1500
GOAL_NEW_LINES = 10
GOAL_TRIM = "  …"
#: Section indexes of goal_sections in the order the cap trims them: open asks, deployed tags,
#: review, unclaimed rows, next items, and "new since you last looked" LAST (it keeps at least
#: GOAL_NEW_MIN lines), because `seen` moves the cursor past whatever the block hid.
GOAL_TRIM_ORDER = (5, 4, 3, 2, 1, 6)
GOAL_NEW_MIN = 3
_GOAL_ITEM_TEXT = 60


def events_after(cursor: int) -> list[tuple[int, dict[str, Any]]]:
    """(event id, event) for every event after `cursor` (ids are 1-based line numbers). A line
    that is not JSON is skipped, never fatal: the goal block must not break a turn."""
    path = events_path()
    if not path.exists():
        return []
    out = []
    with path.open("rb") as f:
        for n, raw in enumerate(f, start=1):
            if n <= cursor:
                continue
            try:
                out.append((n, json.loads(raw)))
            except ValueError:
                continue
    return out


def _short(batch: str | None) -> str:
    return str(batch or "-").rsplit("/", 1)[-1]


def tags_without_live(st: dict[str, Any]) -> list[dict[str, Any]]:
    """Successfully deployed tags with no live result and no waiver, from the first tag the live
    check ran for (a tag before W52 had no live-check job; a skipped or absent job needs none)."""
    ordered = tags_by_time(st)
    first = next(
        (n for n, t in enumerate(ordered) if t.get("live") is not None or t.get("live_job")),
        None,
    )
    if first is None:
        return []
    return [
        t
        for t in ordered[first:]
        if deploy_succeeded(t)
        and t.get("live") is None
        and not t.get("live_waiver")
        and t.get("live_job") not in ("absent", JOB_SKIPPED)
    ]


_README_ROW = re.compile(r"^\|\s*(G-\d{4}-[a-z0-9-]+)\s*\|[^|]*\|\s*v(\d+)\s*\|\s*approved", re.I)


def current_specs() -> dict[str, int]:
    """{spec id: current version} for each approved spec in design/README.md (the index names
    the current version); empty when the index is absent."""
    p = design_dir() / "README.md"
    if not p.is_file():
        return {}
    out = {}
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if m := _README_ROW.match(line.strip()):
            out[m.group(1)] = int(m.group(2))
    return out


def superseded_ref(ref: str, current: dict[str, int]) -> int | None:
    """The approved current version when `ref` (<spec>@v<N>) cites an older one, else None."""
    spec, _, ver = ref.partition("@v")
    cur = current.get(spec)
    return cur if cur is not None and ver.isdigit() and int(ver) < cur else None


def wave_unclaimed(
    st: dict[str, Any], batches: list[str], open_only: bool = False
) -> list[tuple[str, int, list[str], list[str]]]:
    """(spec ref, wave, rows no item claims, batches of that wave) for each spec wave that items
    of `batches` work in (spec-check --wave, D752). Only specs whose file is present count."""
    waves: dict[tuple[str, int], set[str]] = {}
    for i in st["items"]:
        if i.get("batch") not in batches or not i.get("spec") or i.get("wave") is None:
            continue
        if open_only and i.get("status") not in OPEN_ITEM_STATUSES:
            continue
        if SPEC_REF_RE.fullmatch(str(i["spec"])):
            waves.setdefault((str(i["spec"]), int(i["wave"])), set()).add(i["batch"])
    out = []
    for (ref, wave), owners in sorted(waves.items()):
        rep = spec_report(st, ref, None, wave)
        if rep is not None and rep["missing"]:
            out.append((ref, wave, rep["missing"], sorted(owners)))
    return out


#: Order of "new since you last looked": owner answers and decisions first (a hidden one is lost
#: once `seen` moves the cursor), then GAPs, closes, tags and live results; by time within a kind.
GOAL_NEW_RANK = {
    "answer": 0,
    "decision": 1,
    "item-add": 2,
    "item-status": 3,
    "item-drop": 3,
    "tag": 4,
    "live-result": 5,
}


def _new_line(st: dict[str, Any], e: dict[str, Any], name: str, batches: list[str]) -> str | None:
    """One "new since you last looked" line for an event of interest to this session, else None.
    Tags and live results concern every session; the rest only the session's batches (an answer
    also when the session asked it)."""
    kind = e.get("kind")
    mine = e.get("batch") in batches
    if kind == "answer":
        a = next((x for x in st["asks"] if x.get("id") == e.get("id")), None)
        if a is None or not (a.get("batch") in batches or a.get("session") == name):
            return None
        flag = " [scope]" if a.get("scope_answer") else ""
        return f"Q{a['id']} answered{flag}: {str(a.get('answer') or '')[:90]}"
    if kind == "decision":
        if e.get("batch") is not None and not mine:
            return None
        d = next((x for x in st["decisions"] if x.get("id") == e.get("id")), None)
        return f"D{e.get('id')}: {str((d or {}).get('text') or '')[:90]}"
    if kind == "item-status" and mine and e.get("status") == "done":
        return f"closed {e.get('id')} ({_short(e.get('batch'))})"
    if kind == "item-drop" and mine:
        return f"dropped {e.get('id')} ({_short(e.get('batch'))})"
    if kind == "item-add" and mine and str(e.get("id", "")).startswith(("GAP", "LIVE-")):
        return f"new gap {e.get('id')} ({_short(e.get('batch'))})"
    if kind == "tag":
        return f"tag {e.get('tag')}"
    if kind == "live-result":
        return f"live {e.get('tag')}: new {e.get('new')} pre {e.get('pre')}"
    return None


def goal_sections(st: dict[str, Any], name: str, s: dict[str, Any]) -> list[list[str]]:
    """The §6.3 sections, in order; each is [header, line, …]."""
    batches = list(s.get("harness_batches") or [])
    head = [f"goal {name}: {s.get('harness_role')} on {', '.join(batches) or '-'}"]
    nxt = ["next items:"]
    for b in batches:
        ready, _waiting = next_items(st, b)
        nxt += [
            f"  {i['id']} ({_short(b)}) {str(i.get('text', ''))[:_GOAL_ITEM_TEXT]}" for i in ready
        ]
    rows = ["unclaimed spec rows (wave):"]
    current = current_specs()
    rows += [
        f"  {ref} W{wave}: {', '.join(missing)}"
        for ref, wave, missing, _owners in wave_unclaimed(st, batches)
        if superseded_ref(ref, current) is None
    ]
    review = ["in review, no verifier report:"]
    review += [
        f"  {i['id']} ({_short(i.get('batch'))})"
        for i in st["items"]
        if i.get("batch") in batches and i.get("status") == "review" and not i.get("report")
    ]
    live = ["deployed, no live result:"] + [f"  {t['tag']}" for t in tags_without_live(st)]
    asks = ["open asks:"]
    asks += [
        f"  Q{a['id']} ({_short(a.get('batch'))}) {str(a.get('text', ''))[:80]}"
        for a in st["asks"]
        if a.get("status") == "open" and (a.get("batch") in batches or a.get("session") == name)
    ]
    ranked = sorted(
        (GOAL_NEW_RANK.get(str(e.get("kind")), 9), n, line)
        for n, e in events_after(int(s.get("cursor") or 0))
        if (line := _new_line(st, e, name, batches))
    )
    news = [line for _rank, _n, line in ranked]
    new = ["new since you last looked:"] + [f"  {x}" for x in news]
    return [head, nxt, rows, review, live, asks, new]


def _goal_more(hidden: int) -> str:
    """The line that replaces hidden lines: a count and the command that shows them."""
    return f"{GOAL_TRIM} +{hidden} more (goal --full)"


def cap_sections(
    sections: list[list[str]],
    max_chars: int = GOAL_MAX_CHARS,
    *,
    order: tuple[int, ...] | None = None,
    keep: dict[int, int] | None = None,
    limits: dict[int, int] | None = None,
) -> str:
    """Join the sections. A section over its line limit (`limits`) shows its first lines; over
    `max_chars`, sections lose lines in `order` (default: the lowest section first), each down to
    `keep` lines (default 0) before a second pass takes everything but headers. A section that
    lost lines ends with a count and `goal --full`, so nothing is hidden silently."""
    secs = [list(x) for x in sections]
    hidden = [0] * len(secs)
    for k, lim in (limits or {}).items():
        if len(secs[k]) - 1 > lim:
            hidden[k] = len(secs[k]) - 1 - lim
            del secs[k][1 + lim :]

    def text() -> str:
        return "\n".join(
            line
            for k, sec in enumerate(secs)
            for line in (sec + ([_goal_more(hidden[k])] if hidden[k] else []))
        )

    seq = order if order is not None else tuple(range(len(secs) - 1, -1, -1))
    for floor in (keep or {}, {}):
        for k in seq:
            while len(text()) > max_chars and len(secs[k]) > 1 + floor.get(k, 0):
                secs[k].pop()
                hidden[k] += 1
    out = text()
    return out if len(out) <= max_chars else out[: max_chars - 1] + "…"


def goal_command(st: dict[str, Any], args: argparse.Namespace) -> int:
    """OH-2: print the goal block (--full: uncapped). Read-only: it never moves the cursor."""
    name, s = role_session(st, args.session)
    if s is None or name is None:
        print(
            f"goal: session {args.session} has no role; set it with state.py role "
            f"<orchestrator|executor> --session {args.session} --batch B"
        )
        return 0
    sections = goal_sections(st, name, s)
    if args.full:
        print("\n".join(line for sec in sections for line in sec))
        return 0
    new = len(sections) - 1
    print(
        cap_sections(
            sections,
            order=GOAL_TRIM_ORDER,
            keep={new: GOAL_NEW_MIN},
            limits={new: GOAL_NEW_LINES},
        )
    )
    return 0


# --------------------------------------------------------------------------------------
# G-1228 orchestrator harness, track ledger-b: OH-7 audit (spec §6.1).
# --------------------------------------------------------------------------------------

#: Findings that name no batch, or name a merged/abandoned one, are filed here: one standing
#: pipeline batch, created by the first `audit --file` that needs it.
AUDIT_BATCH = "fasttrack/pipeline-audit"
AUDIT_TRACK = "audit"
AUDIT_LIST = 8  # ids shown per finding line
AUDIT_CLASSES = (
    ("stale", "items > 24 h in doing/review"),
    ("done-no-verifier", "done without a verifier report"),
    ("tag-no-live", "deployed tags, no live check recorded"),
    ("tag-live-unrecorded", "live check ran, live result not recorded"),
    ("unclaimed-rows", "unclaimed spec rows per active wave"),
    ("cites-superseded-spec", "open items citing a spec version an approved one replaced"),
    ("live-dupes", "duplicate LIVE rows"),
    ("open-in-closed", "items open in merged or abandoned batches"),
    ("ask-open", "asks open > 24 h"),
    ("scope-no-spec", "scope answers with no spec line"),
)


class Finding(NamedTuple):
    cls: str
    subject: str
    batch: str | None  # the batch the finding names (None = none or several)
    text: str

    @property
    def key(self) -> str:
        return f"{self.cls}:{self.subject}"


#: Evidence of a done item that was closed without being built here (moved, superseded,
#: triaged, carried or split): no verifier report is due for it.
_NOT_BUILT = re.compile(r"(?i)^(moved\b|superseded\b|triage\b|carried\b|split into\b)")


def closed_unbuilt(item: dict[str, Any], st: dict[str, Any]) -> bool:
    ev = item.get("evidence")
    return is_moved(item, st) or bool(isinstance(ev, str) and _NOT_BUILT.match(ev.strip()))


def _ids(items: list[dict[str, Any]]) -> str:
    ids = [str(i["id"]) for i in items]
    more = f" +{len(ids) - AUDIT_LIST} more" if len(ids) > AUDIT_LIST else ""
    return ", ".join(ids[:AUDIT_LIST]) + more


def _spec_texts() -> list[str]:
    grills = design_dir() / "grills"
    if not grills.is_dir():
        return []
    return [p.read_text(encoding="utf-8", errors="replace") for p in sorted(grills.glob("*/v*.md"))]


def cites_question(texts: list[str], qid: int) -> bool:
    """A spec version carries a scope answer when it names it as Q<n> (a bare token: `OH-Q1`
    is a spec's own question, not ledger ask 1)."""
    rx = re.compile(rf"(?<![\w-])Q{qid}(?!\d)")
    return any(rx.search(t) for t in texts)


def audit_findings(st: dict[str, Any], *, now_ts: dt.datetime | None = None) -> list[Finding]:
    """The §6.1 classes, read-only; deployed tags are split by whether a live check ran. Keys
    are class + subject; the subject is the item, tag, ask, LIVE id, spec wave or batch the
    finding is about."""
    cur = now_ts or _utcnow()
    active = sorted(n for n, b in st["batches"].items() if b.get("status") not in INACTIVE_BATCH)
    out: list[Finding] = []
    for b in active:
        for i, hours in stale_items(st, b, now=cur):
            out.append(
                Finding("stale", f"{i['id']}@{b}", b, f"{i['id']} {i.get('status')} {hours:.0f} h")
            )
    for b in active:
        done = [
            i
            for i in st["items"]
            if i.get("batch") == b
            and i.get("status") == "done"
            and not i.get("report")
            and not closed_unbuilt(i, st)
        ]
        if done:
            out.append(Finding("done-no-verifier", b, b, f"{len(done)} items: {_ids(done)}"))
    for t in tags_without_live(st):
        job = t.get("live_job")
        cls, why = (
            ("tag-live-unrecorded", f"live_job {job}, no live result recorded")
            if job
            else ("tag-no-live", "no live check recorded")
        )
        out.append(Finding(cls, t["tag"], None, f"{t['tag']} ({t.get('at')}): {why}"))
    current = current_specs()
    for ref, wave, missing, owners in wave_unclaimed(st, active, open_only=True):
        if superseded_ref(ref, current) is not None:
            continue  # reported once below, as cites-superseded-spec
        out.append(
            Finding(
                "unclaimed-rows",
                f"{ref}@W{wave}",
                owners[0] if len(owners) == 1 else None,
                f"{ref} W{wave}: {', '.join(missing)}",
            )
        )
    old_refs: dict[str, list[dict[str, Any]]] = {}
    for i in st["items"]:
        ref = str(i.get("spec") or "")
        if (
            i.get("batch") in active
            and i.get("status") in OPEN_ITEM_STATUSES
            and SPEC_REF_RE.fullmatch(ref)
            and superseded_ref(ref, current) is not None
        ):
            old_refs.setdefault(ref, []).append(i)
    for ref, items in sorted(old_refs.items()):
        cur = superseded_ref(ref, current)
        out.append(
            Finding(
                "cites-superseded-spec",
                ref,
                None,
                f"{len(items)} open items cite {ref}; current is v{cur}: {_ids(items)}",
            )
        )
    dupes = live_dupes(st)
    closed = {n for n, x in st["batches"].items() if x.get("status") in INACTIVE_BATCH}
    for item_id, rows in dupes.items():
        where = sorted(r["batch"] for r in rows)
        n_closed = sum(1 for b in where if b in closed)
        out.append(
            Finding(
                "live-dupes",
                item_id,
                None,
                f"{item_id}: {len(rows)} open rows, {n_closed} in closed batches "
                f"({_ids([{'id': _short(b)} for b in where])})",
            )
        )
    for b in sorted(closed):
        later = set(deferred_tracks(st, b))
        # a LIVE copy is reported once, under live-dupes, not again for every closed batch
        left = [
            i
            for i in st["items"]
            if i.get("batch") == b
            and i.get("status") in OPEN_ITEM_STATUSES
            and i.get("id") not in dupes
            # a todo item on a deferred track is deferred; work in flight there is still open
            and not (i.get("track") in later and i.get("status") == "todo")
        ]
        if left:
            status = st["batches"][b].get("status")
            out.append(Finding("open-in-closed", b, None, f"{b} ({status}): {_ids(left)}"))
    for a in st["asks"]:
        at = a.get("at")
        if a.get("status") == "open" and at and (cur - _parse_ts(at)).total_seconds() > 86400:
            out.append(
                Finding(
                    "ask-open", f"Q{a['id']}", a.get("batch"), f"Q{a['id']} {at}: {a['text'][:100]}"
                )
            )
    scoped = [a for a in st["asks"] if a.get("scope_answer") and a.get("status") == "answered"]
    texts = _spec_texts() if scoped else []
    for a in scoped:
        if not cites_question(texts, int(a["id"])):
            out.append(
                Finding(
                    "scope-no-spec",
                    f"Q{a['id']}",
                    a.get("batch"),
                    f"Q{a['id']} {str(a.get('answer') or '')[:100]}",
                )
            )
    return out


def audit_item_id(f: Finding) -> str:
    return f"GAP-audit-{f.cls}-{hashlib.sha1(f.key.encode()).hexdigest()[:8]}"


def audit_target(st: dict[str, Any], f: Finding) -> str:
    b = st["batches"].get(f.batch or "")
    return f.batch if f.batch and b and b.get("status") not in INACTIVE_BATCH else AUDIT_BATCH


def audit_file(st: dict[str, Any], findings: list[Finding]) -> tuple[list[str], int]:
    """File each finding not yet filed (no item carries its audit_key) as a GAP item of severity
    normal; returns (lines, already filed)."""
    filed = {i.get("audit_key") for i in st["items"] if i.get("audit_key")}
    lines: list[str] = []
    skipped = 0
    for f in findings:
        if f.key in filed:
            skipped += 1
            continue
        batch = audit_target(st, f)
        if batch not in st["batches"]:
            st["batches"][batch] = {
                "status": "building",
                "notes": [{"at": now(), "text": "OH-7: holds audit findings with no open batch"}],
                "session": "audit",
                "updated_at": now(),
            }
            event("batch", batch=batch, session="audit", status="building", head=None)
        item_id = audit_item_id(f)
        st["items"].append(
            {
                "id": item_id,
                "batch": batch,
                "track": AUDIT_TRACK,
                "text": f"audit {f.cls}: {f.text}",
                "status": "todo",
                "severity": "normal",
                "evidence": "",
                "audit_key": f.key,
                "at": now(),
                "updated_at": now(),
            }
        )
        filed.add(f.key)
        event("item-add", id=item_id, batch=batch, track=AUDIT_TRACK, audit_key=f.key)
        lines.append(f"filed {item_id} in {batch} ({f.key})")
    return lines, skipped


def audit_command(st: dict[str, Any], args: argparse.Namespace) -> int:
    """OH-7: report every class (count, then one line per finding); --file files new ones."""
    findings = audit_findings(st)
    print(f"audit: {len(findings)} findings")
    for cls, title in AUDIT_CLASSES:
        mine = [f for f in findings if f.cls == cls]
        print(f"{cls} ({title}): {len(mine)}")
        for f in mine:
            print(f"  [{f.key}] {f.text}")
    if args.file:
        lines, skipped = audit_file(st, findings)
        for x in lines:
            print(x)
        print(f"audit --file: filed {len(lines)}, already filed {skipped}")
    return 0


def _newest_tag() -> tuple[str, str] | None:
    """(tag, sha) of the newest recorded deploy tag, read from STATE.json without the lock."""
    try:
        st = json.loads((state_dir() / "STATE.json").read_text())
        tags = [t for t in st.get("tags", []) if t.get("sha")]
        best = max(tags, key=tag_time_key) if tags else None
        return (str(best["tag"]), str(best["sha"])) if best else None
    except Exception:
        return None


def warn_if_stale_tooling(root: Path | None = None, *, _run: Any = None) -> str | None:
    """One stderr line when the fasttrack/ tree this code runs from is behind the deploy tip.

    Only the primary checkout warns (git dir == common dir): a linked batch worktree is behind on
    purpose. The tip is the newest of (a) the newest deploy tag sha in the ledger (the back-fill
    learns it by ls-remote, so it is fresh even when no fetch ran) and (b) the local ref
    origin/<DEPLOY_BRANCH>. Behind means `git rev-list -n1 <tips> ^HEAD -- fasttrack/` is not
    empty, so an unrelated branch or a non-fasttrack change stays silent. No network. Calls: one
    rev-parse for the primary test, one rev-list (a tag sha absent locally falls back to the ref
    alone), and one rev-parse for the message only when warning. Never fast-forwards, never
    raises, silent when git cannot be read.
    """
    root = root or Path(__file__).resolve().parents[1]
    tip = f"origin/{DEPLOY_BRANCH}"
    run = _run or subprocess.run

    def git(*a: str) -> str | None:
        try:
            r = run(["git", "-C", str(root), *a], capture_output=True, text=True, timeout=10)
        except Exception:
            return None
        return r.stdout.strip() if r.returncode == 0 else None

    try:
        dirs = (git("rev-parse", "--git-dir", "--git-common-dir") or "").splitlines()
        if len(dirs) != 2 or (root / dirs[0]).resolve() != (root / dirs[1]).resolve():
            return None  # not a repo, or a linked worktree
        rec = _newest_tag()
        tag_sha = rec[1] if rec else None
        # a recorded tag sha that is not a local object: the checkout has never fetched it, so
        # warn (a false alarm when that commit misses fasttrack/ is accepted: a fetch is harmless)
        missing = bool(tag_sha) and git("cat-file", "-e", f"{tag_sha}^{{commit}}") is None
        have_tag = bool(tag_sha) and not missing
        out = git(
            "rev-list", "-n1", tip, *([tag_sha] if have_tag else []), "^HEAD", "--", "fasttrack/"
        )
        if out is None and have_tag:  # the origin ref is absent: the tag alone
            out = git("rev-list", "-n1", tag_sha, "^HEAD", "--", "fasttrack/")
        if not out and not missing:
            return None
        head = git("rev-parse", "--short=9", "HEAD")
        if not head:
            return None
        ff = f"git -C {root} merge --ff-only {tip}"
        if rec:  # the tip used is the recorded tag: fetch first, it may not be local yet
            ff = f"git -C {root} fetch origin && {ff}"
        if missing and rec:
            why = f"deploy tag {rec[0]} ({rec[1][:9]}) is not in this checkout"
        else:
            why = f"tip {out.splitlines()[0][:9]}"
        msg = (
            f"WARN fasttrack tooling in {root} is behind the deploy tip ({why}; running {head}): "
            f"tooling fixes do not run here. Fast-forward: {ff}"
        )
        print(msg, file=sys.stderr)
        return msg
    except Exception:
        return None


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="state.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--json", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show")
    sub.add_parser("refresh")
    at = sub.add_parser("autotag")
    atsub = at.add_subparsers(dest="autotag_cmd", required=True)
    atc = atsub.add_parser("check")
    atc.add_argument("batch")
    ata = atsub.add_parser("approve")
    ata.add_argument("batch")
    ata.add_argument("--approved-by", required=True, help='e.g. "owner 2026-12-07"')
    ata.add_argument("--quote", required=True, help="the owner's words approving auto-tag")
    tl = sub.add_parser("train-label")
    tl.add_argument("batch")
    c = sub.add_parser("check")
    c.add_argument("--session")
    c.add_argument("--batch", help="the batch you work on (W50: ownership is by batch)")
    c.add_argument("--branch")
    c.add_argument("--no-refresh", action="store_true")
    s = sub.add_parser("session")
    s.add_argument("name")
    s.add_argument("--role", default="")
    s.add_argument("--owns", default="")
    s.add_argument(
        "--fresh", action="store_true", help="a new session took this name: reset started_at"
    )
    b = sub.add_parser("batch")
    b.add_argument("branch")
    b.add_argument("--session", default="")
    b.add_argument("--owns", help="comma-separated paths this batch writes (check compares)")
    b.add_argument("--status", choices=BATCH_STATUSES)
    b.add_argument("--pr", type=int)
    b.add_argument("--note")
    b.add_argument(
        "--component",
        help="comma-separated components to ADD to the batch's list (check blocks others)",
    )
    b.add_argument(
        "--component-set",
        help="comma-separated components that REPLACE the batch's whole list",
    )
    b.add_argument(
        "--owner",
        help="set the batch owner explicitly ('' clears it); without it an owned batch keeps "
        "its owner, whoever passes --session",
    )
    b.add_argument(
        "--take-over", action="store_true", help="make --session the owner of an owned batch"
    )
    b.add_argument(
        "--later-track",
        action="append",
        help="track(s) of this batch that ship in a LATER PR (repeatable or comma-separated); "
        "the train label ignores them for this PR; cleared when the track records `ready`",
    )
    m = sub.add_parser("claim-migration")
    m.add_argument("number", type=int)
    m.add_argument("--session")
    m.add_argument("--batch", help="claim for a batch (any session on it owns the claim)")
    m.add_argument("--name", required=True)
    m.add_argument("--branch", required=True)
    m.add_argument("--transfer-from", help="session that holds the claim now")
    m.add_argument("--approved-by", help="who approved the transfer, e.g. 'owner, ask #6'")
    m.add_argument("--component", help="component(s) of the claim (default: the batch's)")
    ms = sub.add_parser("migration")
    ms.add_argument("number", type=int)
    ms.add_argument("--status", required=True, choices=MIGRATION_STATUSES)
    t = sub.add_parser("tag-record")
    t.add_argument("tag")
    t.add_argument("sha")
    t.add_argument("--session", default="")
    tr = sub.add_parser("tag-result")
    tr.add_argument("tag")
    tr.add_argument("--conclusion", required=True)
    tr.add_argument("--run-id", type=int)
    f = sub.add_parser("fact")
    f.add_argument("key")
    f.add_argument("value")
    f.add_argument("--session", default="")
    f.add_argument("--batch", help="a fact of this batch (shown in its ledger)")
    a = sub.add_parser("ask")
    a.add_argument("text")
    a.add_argument("--session")
    a.add_argument("--batch")
    a.add_argument("--rec", help="your recommended answer")
    a.add_argument(
        "--goals",
        help="required with --rec: every repo goal (fasttrack/GOALS.md) scored +, 0 or -, "
        'e.g. "G-SPEED:+ G-AUTO:0 G-REAL:- (reason)"',
    )
    a.add_argument("--scope", action="store_true", help="scope growth past the brief (G7)")
    a.add_argument("--checked", help="comma-separated paths you read before asking (G9)")
    a.add_argument("--rules", help="comma-separated RULES.toml ids the recommendation follows")
    a.add_argument(
        "--not-answered",
        metavar="WHY",
        help="a docs passage matched strongly but does not answer: record anyway",
    )
    a.add_argument("--run", help="queue an owner-run command (cmdlint-clean); needs --expect")
    a.add_argument("--expect", help="with --run: the output the owner should see")
    an = sub.add_parser("answer")
    an.add_argument("id", help="Q<n> (or the old integer id)")
    an.add_argument("text")
    an.add_argument(
        "--scope",
        action="store_true",
        help="the answer changes scope: flagged until a spec version cites it (audit lists it)",
    )
    aa = sub.add_parser("ab-assign")
    aa.add_argument("batch")
    aa.add_argument("slice")
    aa.add_argument("--session", default="")
    de = sub.add_parser("decide")
    de.add_argument("text")
    de.add_argument("--session")
    de.add_argument("--batch")
    de.add_argument("--items", help="comma-separated item ids this decision drives")
    de.add_argument("--rules-out", help="what this decision rules out")
    de.add_argument("--supersedes", help="D<n>: its linked items become re-brief")
    de.add_argument(
        "--goals",
        required=False,
        help="required: every repo goal (fasttrack/GOALS.md) scored +, 0 or -, "
        'e.g. "G-SPEED:+ G-AUTO:0 G-REAL:- (reason)"',
    )
    de.add_argument(
        "--consistent", action="store_true", help="checked against the overlapping rules: fits"
    )
    de.add_argument(
        "--component",
        help="component(s) the decision belongs to, comma-separated, or `all` for a global "
        "rule (default: the batch's components)",
    )
    de.add_argument("--overrides", metavar="RULE_ID", help="this decision overrides a rule")
    de.add_argument("--reason", help="why the rule is overridden (with --overrides)")
    it = sub.add_parser("item")
    isub = it.add_subparsers(dest="item_cmd", required=True)
    ia = isub.add_parser("add")
    ia.add_argument("batch")
    ia.add_argument("item_id")
    ia.add_argument("--track", required=True, help="slice name used by ready/done")
    ia.add_argument("--text", required=True)
    ia.add_argument("--decision", help="D<n> this item is built on")
    ia.add_argument("--component", help="component(s) of the item (default: the batch's)")
    _add_spec_link_args(ia)
    ia.add_argument(
        "--severity",
        choices=("critical", "normal"),
        default="normal",
        help="a critical gap stops the run (batch-goal step 14)",
    )
    imv = isub.add_parser("move", help="OH-9: move an item to another batch, same id")
    imv.add_argument("item_id")
    imv.add_argument("--to", required=True, help="the batch to move it to")
    imv.add_argument("--track", help="the item's track in the new batch")
    imv.add_argument("--batch", help="the item's current batch, when the id is in two")
    ib = sub.add_parser("inbox", help="OH-8: every open ask across sessions, oldest first")
    ib.add_argument("--run", action="store_true", help="one owner script of the queued commands")
    mg = sub.add_parser("msg")
    mg.add_argument("to", nargs="?", help="a component or a session name")
    mg.add_argument("text", nargs="?")
    mg.add_argument("--batch", help="the batch the message is about (sender side)")
    mg.add_argument("--session", default="", help="sender")
    mg.add_argument("--read", action="store_true", help="mark unread messages read")
    mg.add_argument("--to", dest="read_to", help="with --read: messages to this recipient")
    iset = isub.add_parser("set")
    iset.add_argument("item_id")
    iset.add_argument("--status", choices=ITEM_STATUSES)
    iset.add_argument("--evidence")
    iset.add_argument(
        "--report", help="with --status verified: the reviewer's report (review -> verified)"
    )
    iset.add_argument(
        "--live", help="with --status verified: output of the read-only live comparison"
    )
    _add_spec_link_args(iset)
    iset.add_argument("--batch", help="needed when the id exists in two batches")
    dr = sub.add_parser("drop")
    dr.add_argument("item_id")
    dr.add_argument("--approved-by", required=True, help="e.g. 'owner 2026-12-07'")
    dr.add_argument("--batch")
    dr.add_argument("--successor", metavar="ITEM", help="the item that replaces the dropped one")
    dr.add_argument("--decision", metavar="D<n>", help="the decision that retires it")
    dc = sub.add_parser("decisions", help="print decisions in full (by component or batch)")
    dc.add_argument("--component")
    dc.add_argument("--batch")
    dc.add_argument("--unlabelled", action="store_true", help="active decisions with no label")
    dc.add_argument("--all", action="store_true", help="include superseded decisions")
    dl = sub.add_parser(
        "decisions-label",
        help="token-free labelling of every decision with its components (dry run by default)",
    )
    dl.add_argument("--apply", action="store_true", help="write the labels to the state")
    dl.add_argument(
        "--review-file",
        help="where unlabelled decisions are listed (LOCAL; default "
        "$JULI_WORK_DIR/_tools/decisions-unlabelled.md)",
    )
    sc = sub.add_parser("spec-check", help="L1: spec rows with no item, items with no row")
    sc.add_argument("spec", help="G-<MMDD>-<slug>@v<N>")
    sc.add_argument("--batch", help="only this batch's items: rows they claim (no missing rows)")
    sc.add_argument(
        "--wave", type=int, help="D752: rows of this wave that no item in any batch claims"
    )
    sk = sub.add_parser("spec-carry", help="PS-4: relink items from one spec version to the next")
    sk.add_argument("old", help="G-<MMDD>-<slug>@v<old>")
    sk.add_argument("new", help="G-<MMDD>-<slug>@v<new>")
    sk.add_argument("--apply", action="store_true", help="write (default: dry run)")
    sub.add_parser("live-dupes", help="PS-3: LIVE ids with more than one open row (read-only)")
    nx = sub.add_parser("next", help="L4: todo items whose depends are verified or done")
    nx.add_argument("--batch", required=True)
    md = sub.add_parser("migrate-dir", help="L5: copy the state to DEST and check the counts")
    md.add_argument("dest", type=Path)
    lg = sub.add_parser("ledger")
    lg.add_argument("--batch")
    lg.add_argument("--max-chars", type=int, default=LEDGER_MAX_CHARS)
    ho = sub.add_parser("handover")
    ho.add_argument("--from", dest="src", required=True)
    ho.add_argument("--to", dest="dst", required=True)
    ho.add_argument("--approved-by", required=True, help="who approved, e.g. 'owner 2026-11-23'")
    sl = sub.add_parser("suite-lock")
    sl.add_argument("action", choices=("acquire", "release"))
    sl.add_argument("--session", default="")
    sl.add_argument("--what", default="")
    for name in ("ready", "done"):
        rd = sub.add_parser(name)
        rd.add_argument("slice")
        rd.add_argument("--report", type=Path, required=True)
        rd.add_argument(
            "--batch", help="batch branch (default: the one the slice was ab-assigned in)"
        )
        rd.add_argument("--session", default="")
        if name == "ready":
            g = rd.add_mutually_exclusive_group(required=True)
            g.add_argument(
                "--pr",
                type=int,
                help="PR number: its merge commit's tree is looked up on GitHub (use this one)",
            )
            g.add_argument(
                "--sha",
                help="a MERGE commit sha (the gate is keyed by the merge commit's tree; a PR "
                "head sha is refused when the base has moved: use --pr)",
            )
            rd.add_argument(
                "--spec-waive",
                metavar="D<n>",
                help="PS-2: ready is refused while spec-check --batch is not clean for a spec "
                "the batch's items name; a recorded decision id waives that",
            )
            rd.add_argument(
                "--branch",
                default=None,
                help="the slice branch (default: the track branch fasttrack/b<N>-<slice> if it exists, else HEAD)",
            )
        else:
            rd.add_argument("--tag", required=True)
    ar = sub.add_parser("ab-result")
    ar.add_argument("slice")
    for fld in AB_FIELDS:
        ar.add_argument(f"--{fld.replace('_', '-')}")
    lr = sub.add_parser("live-result", help="W52: record a tag's live-check result")
    lr.add_argument("tag")
    lr.add_argument("--new", type=int, required=True)
    lr.add_argument("--pre", type=int, required=True)
    lr.add_argument("--metrics", type=int, required=True)
    lr.add_argument("--run-id", type=int)
    lr.add_argument("--unverifiable", type=int)
    lr.add_argument("--screens", type=int)
    lr.add_argument("--screen-mismatches", type=int)
    lr.add_argument("--screen-failed", type=int)
    lr.add_argument("--disk", type=int, help="B10: VPS disk %% used after the deploy")
    lw = sub.add_parser("live-waive", help="W52: owner waiver for a tag's live result")
    lw.add_argument("tag")
    lw.add_argument("--approved-by", required=True, help='e.g. "owner 2026-12-08"')
    lw.add_argument("--reason", required=True)
    gl = sub.add_parser("goal", help="OH-2: the session's goal block (read-only)")
    gl.add_argument("--session", required=True, help="the session's name or bound session id")
    gl.add_argument("--full", action="store_true", help="no character cap, no line limit")
    au = sub.add_parser("audit", help="OH-7: read-only audit of the ledger (the §6.1 classes)")
    au.add_argument("--file", action="store_true", help="file each new finding as a GAP item")
    ro = sub.add_parser("role", help="OH-1: a session's harness role and batches")
    ro.add_argument("role", choices=HARNESS_ROLES)
    ro.add_argument("--session", required=True, help="the session's name")
    ro.add_argument("--batch", required=True, help="B[,B…]: the batches it works on")
    ro.add_argument("--session-id", help="the Claude Code session id (the goal hook fills it)")
    se = sub.add_parser("seen", help="OH-1: move the session's event cursor to the last event")
    se.add_argument("--session", required=True, help="the session's name or bound session id")
    lgp = sub.add_parser("live-gate", help="W52: may a new deploy tag be made? (tag-deploy.sh)")
    lgp.add_argument("--no-fetch", action="store_true", help="state only, no GitHub read")
    args = p.parse_args(argv)
    if args.cmd in ("check", "ledger", "ready", "done"):
        warn_if_stale_tooling()
    if args.cmd in ("check", "claim-migration") and not (args.session or args.batch):
        p.error(f"{args.cmd} needs --batch (or the old --session)")
    if args.cmd == "suite-lock" and not args.session:
        p.error("suite-lock needs --session (the lock holder's name)")

    if args.cmd == "ledger":
        with locked_state(write=False) as st:
            print(render_ledger(st, args.batch, args.max_chars))
        return 0

    if args.cmd == "decisions":
        with locked_state(write=False) as st:
            return components_command(st, args)

    if args.cmd == "spec-check":
        with locked_state(write=False) as st:
            return spec_check_command(st, args)

    if args.cmd == "inbox":
        with locked_state(write=False) as st:
            return inbox_command(st, args.run)

    if args.cmd == "live-dupes":
        with locked_state(write=False) as st:
            return live_dupes_command(st)

    if args.cmd == "spec-carry" and not args.apply:
        with locked_state(write=False) as st:
            return spec_carry_command(st, args)

    if args.cmd == "next":
        with locked_state(write=False) as st:
            return next_command(st, args.batch)

    if args.cmd == "goal":
        with locked_state(write=False) as st:
            return goal_command(st, args)

    if args.cmd == "audit":
        with locked_state(write=args.file) as st:
            return audit_command(st, args)

    if args.cmd == "migrate-dir":
        return migrate_state_dir(args.dest)

    if args.cmd == "decisions-label" and not args.apply:
        with locked_state(write=False) as st:
            return decisions_label_command(st, args)

    if args.cmd in ("show",):
        with locked_state(write=False) as st:
            print(json.dumps(st, indent=2, ensure_ascii=False) if args.json else render(st))
        return 0

    if args.cmd == "refresh":
        with locked_state() as st:
            for w in refresh(st):
                print(f"WARN {w}", file=sys.stderr)
            print(json.dumps(st, indent=2, ensure_ascii=False) if args.json else render(st))
        return 0

    if args.cmd == "check":
        with locked_state() as st:
            warn = [] if args.no_refresh else refresh(st)
            block, adv = blockers(st, args.session, args.branch, args.batch)
            mark_decisions_seen(st, args.session, args.batch)
        for w in warn:
            print(f"WARN    {w}")
        for x in adv:
            print(f"NOTE    {x}")
        for x in block:
            print(f"BLOCKED {x}")
        print("check: BLOCKED" if block else "check: OK")
        event(
            "check", session=args.session, batch=args.batch, branch=args.branch, blocked=len(block)
        )
        return 1 if block else 0

    if args.cmd in ("ready", "done"):
        return slice_command(args)

    if args.cmd == "autotag" and args.autotag_cmd == "approve":
        with locked_state() as st:
            rc = autotag_approve(st, args)
        if rc == 0:
            print(sync_train_label(args.batch))
        return rc

    if args.cmd == "train-label":
        print(sync_train_label(args.batch))
        return 0

    if args.cmd == "autotag" and args.autotag_cmd == "check":
        with locked_state(write=False) as st:
            probs = autotag_problems(st, args.batch)
            later = deferred_tracks(st, args.batch)
        for x in probs:
            print(f"REFUSED {x}", file=sys.stderr)
        print(
            "autotag: BLOCKED"
            if probs
            else f"autotag: OK {args.batch}" + (f" (deferred: {', '.join(later)})" if later else "")
        )
        return 1 if probs else 0

    if args.cmd == "tag-result":
        # an unknown tag used to be a silent no-op that still logged the event and marked every
        # SCREEN slice due. Back-fill it from origin first (a train tag); refuse a tag origin does
        # not have either, and write nothing (GAP-train-tags-backfill)
        warn = ensure_tag_recorded(args.tag, fill=False)
        with locked_state(write=False) as st:
            known = _tag_index(st, args.tag) is not None
        if not known:
            print(
                f"REFUSED tag {args.tag} is not recorded"
                + (f" ({'; '.join(warn)})" if warn else " and origin has no such tag")
                + ": nothing written",
                file=sys.stderr,
            )
            return 1

    if args.cmd in ("live-result", "live-waive") and args.tag:
        warn = ensure_tag_recorded(args.tag, fill=False)
        with locked_state(write=False) as st:
            known = _tag_index(st, args.tag) is not None
        if not known:  # refuse before the write lock: a refusal leaves STATE.json as it was
            print(
                f"REFUSED tag {args.tag} is not recorded"
                + (f" ({'; '.join(warn)})" if warn else " and origin has no such tag"),
                file=sys.stderr,
            )
            return 1

    if args.cmd in ("live-result", "live-waive", "live-gate"):
        with locked_state() as st:
            return live_command(st, args)

    with locked_state() as st:
        if args.cmd == "session":
            s = st["sessions"].setdefault(args.name, {})
            s.update(role=args.role or s.get("role", ""), updated_at=now())
            if args.fresh or "started_at" not in s:
                s["started_at"] = now()
            if args.owns:
                s["owns"] = [x.strip() for x in args.owns.split(",") if x.strip()]
            event("session", name=args.name, role=s["role"])
        elif args.cmd == "batch":
            if args.component and args.component_set is not None:
                print("REFUSED --component and --component-set are exclusive", file=sys.stderr)
                return 1
            if args.take_over and not args.session:
                print("REFUSED --take-over needs --session", file=sys.stderr)
                return 1
            later_new: list[str] = []
            for chunk in args.later_track or []:
                for t in split_list(chunk):
                    try:
                        t = normalise_slice(t, args.branch)
                    except ValueError as exc:
                        print(f"REFUSED --later-track {t}: {exc}", file=sys.stderr)
                        return 1
                    why = later_track_problem(st, args.branch, t)
                    if why:
                        print(f"REFUSED --later-track {t}: {why}", file=sys.stderr)
                        return 1
                    later_new.append(t)
            wanted = args.component_set if args.component_set is not None else args.component
            if wanted:
                comps = load_comps()
                unknown = [c for c in split_list(wanted) if comps is not None and c not in comps]
                if unknown:
                    print(f"REFUSED unknown component {', '.join(unknown)}", file=sys.stderr)
                    return 1
            b = st["batches"].setdefault(args.branch, {"notes": []})
            head = current_head(args.branch, b)
            tip = st["deploy_branch"].get("tip")
            base = (
                git("merge-base", args.branch, tip, check=False)
                if (tip and head)
                else b.get("base")
            )
            rh = remote_head(args.branch)
            old_owner = b.get("session", "")
            if args.owner is not None:
                owner = args.owner
            elif args.take_over or not old_owner:
                owner = args.session or old_owner
            else:
                owner = old_owner  # a note or a status never changes who owns the batch
                if args.session and args.session != old_owner:
                    print(
                        f"note: batch {args.branch} stays with {old_owner} "
                        f"(--session {args.session} is not the owner; --take-over or --owner to change)"
                    )
            b.update(
                session=owner,
                head=head,
                base=base or b.get("base"),
                remote_head=rh,
                pushed=bool(rh) and rh == head,
                updated_at=now(),
            )
            if args.status:
                b["status"] = args.status
            elif b.get("status") == "merged" and tip and not batch_landed(args.branch, b, tip):
                b["status"] = "building"  # the head moved past what was merged
                event("batch-unmerged", batch=args.branch, head=head, tip=tip)
            b.setdefault("status", "building")
            if args.pr:
                b["pr"] = args.pr
            if args.note:
                b["notes"].append({"at": now(), "text": args.note})
            if args.owns is not None:
                b["owns"] = [x.strip() for x in args.owns.split(",") if x.strip()]
            if later_new:
                b["later_tracks"] = list(
                    dict.fromkeys([*(b.get("later_tracks") or []), *later_new])
                )
                print(f"later tracks of {args.branch}: {b['later_tracks']}")
            if args.component_set is not None:
                before = list(b.get("components") or [])
                b["components"] = split_list(args.component_set)
                print(
                    f"components of {args.branch}: replaced {before or '[]'} with {b['components']}"
                )
            elif args.component:
                b["components"] = list(
                    dict.fromkeys([*(b.get("components") or []), *split_list(args.component)])
                )
                print(f"components of {args.branch}: {b['components']}")
            event("batch", batch=args.branch, session=owner, status=b["status"], head=head)
        elif args.cmd == "claim-migration":
            key = str(args.number)
            cur = st["migrations"].get(key)
            holder = claim_holder(cur) if cur else None
            mine = bool(cur) and owns_claim(cur, args.session, args.batch)
            transfer = bool(args.transfer_from) and holder is not None and not mine
            if args.transfer_from and args.transfer_from not in (
                holder,
                (cur or {}).get("session"),
            ):
                print(
                    f"REFUSED migration {key} is held by {holder}, not {args.transfer_from}",
                    file=sys.stderr,
                )
                return 1
            if transfer and not args.approved_by:
                print("REFUSED a transfer needs --approved-by (owner approval)", file=sys.stderr)
                return 1
            if transfer and cur.get("status") != "claimed":
                print(
                    f"REFUSED migration {key} is {cur.get('status')}; only a claim can move",
                    file=sys.stderr,
                )
                return 1
            if holder is not None and not mine and not transfer:
                print(
                    f"REFUSED migration {key} already claimed by {holder} ({cur.get('name')}); "
                    f"to move it: --transfer-from {holder} --approved-by <who>",
                    file=sys.stderr,
                )
                return 1
            st["migrations"][key] = {
                "session": args.session or "",
                "name": args.name,
                "branch": args.branch,
                "status": "claimed",
                "at": now(),
            }
            if args.batch:
                st["migrations"][key]["batch"] = args.batch
            claim_comps = split_list(args.component) or batch_components(st, args.batch)
            if claim_comps:
                st["migrations"][key]["components"] = claim_comps
            if transfer:
                st["migrations"][key].update(transferred_from=holder, approved_by=args.approved_by)
                event(
                    "claim-migration-transfer",
                    number=args.number,
                    from_session=holder,
                    to_session=args.session,
                    approved_by=args.approved_by,
                )
            else:
                event(
                    "claim-migration",
                    number=args.number,
                    session=args.session,
                    batch=args.batch,
                    name=args.name,
                )
        elif args.cmd == "migration":
            st["migrations"].setdefault(str(args.number), {})["status"] = args.status
            event("migration", number=args.number, status=args.status)
        elif args.cmd == "tag-record":
            if not re.fullmatch(r"[0-9a-f]{40}", args.sha):
                print("REFUSED sha must be a full 40-character sha", file=sys.stderr)
                return 1
            have = _tag_index(st, args.tag)
            if have is not None:
                if st["tags"][have].get("sha") != args.sha:
                    print(
                        f"REFUSED tag {args.tag} is already recorded at "
                        f"{str(st['tags'][have].get('sha'))[:12]}, not {args.sha[:12]}: "
                        "a tag has one sha (a new deploy needs a new tag)",
                        file=sys.stderr,
                    )
                    return 1
                print(f"tag {args.tag} already recorded at {args.sha[:12]}; nothing changed")
                return 0
            pin_tags_floor(st)  # before the append: an older hand-recorded tag never lowers it
            st["tags"].append(
                {
                    "tag": args.tag,
                    "sha": args.sha,
                    "session": args.session,
                    "at": now(),
                    "conclusion": "pending",
                    "run_id": None,
                }
            )
            event("tag", tag=args.tag, sha=args.sha, session=args.session)
        elif args.cmd == "tag-result":
            for t in st["tags"]:
                if t["tag"] == args.tag:
                    t["conclusion"] = args.conclusion
                    if args.run_id:
                        t["run_id"] = args.run_id
            event("tag-result", tag=args.tag, conclusion=args.conclusion, run_id=args.run_id)
            mark_screen_due(st, args.tag, args.conclusion)
        elif args.cmd == "fact":
            if args.key.startswith("autotag:"):
                print("REFUSED autotag facts are written only by `decide`", file=sys.stderr)
                return 1
            st["facts"][args.key] = {"value": args.value, "by": args.session, "at": now()}
            if args.batch:
                st["facts"][args.key]["batch"] = args.batch
            event("fact", key=args.key, value=args.value, session=args.session)
        elif args.cmd == "ask":
            return ask_command(st, args)
        elif args.cmd == "role":
            return role_command(st, args)
        elif args.cmd == "seen":
            return seen_command(st, args)
        elif args.cmd == "answer":
            try:
                qid = parse_qid(args.id)
            except ValueError:
                print(f"REFUSED {args.id} is not a question id (Q<n>)", file=sys.stderr)
                return 1
            if not any(a["id"] == qid for a in st["asks"]):
                print(f"REFUSED no question Q{qid}", file=sys.stderr)
                return 1
            for a in st["asks"]:
                if a["id"] == qid:
                    a.update(status="answered", answer=args.text, answered_at=now())
                    if args.scope:
                        a["scope_answer"] = True
            event("answer", id=qid, **({"scope": True} if args.scope else {}))
            print(f"Q{qid} answered")
        elif args.cmd == "decide":
            return decide_command(st, args)
        elif args.cmd == "decisions-label":
            return decisions_label_command(st, args)
        elif args.cmd == "spec-carry":
            return spec_carry_command(st, args)
        elif args.cmd == "msg":
            return msg_command(st, args)
        elif args.cmd == "autotag":
            return autotag_approve(st, args)
        elif args.cmd == "item":
            return item_command(st, args)
        elif args.cmd == "drop":
            found = find_items(st, args.item_id, args.batch)
            if len(found) != 1:
                print(_item_lookup_problem(args.item_id, found), file=sys.stderr)
                return 1
            if not args.approved_by.strip():
                print("REFUSED drop needs --approved-by (owner approval)", file=sys.stderr)
                return 1
            problem = drop_problem(st, found[0], args.successor, args.decision)
            if problem:
                print(f"REFUSED {problem}", file=sys.stderr)
                return 1
            link: dict[str, Any] = {}
            if args.successor:
                link["successor"] = args.successor
            if args.decision:
                link["drop_decision"] = parse_did(args.decision)
            found[0].update(
                status="dropped", approved_by=args.approved_by, updated_at=now(), **link
            )
            event(
                "item-drop",
                id=args.item_id,
                batch=found[0]["batch"],
                approved_by=args.approved_by,
                **link,
            )
            via = f"successor {args.successor}" if args.successor else f"decision {args.decision}"
            print(f"item {args.item_id} dropped ({args.approved_by}; {via})")
        elif args.cmd == "handover":
            if args.src == args.dst:
                print("REFUSED --from and --to are the same session", file=sys.stderr)
                return 1
            moved = handover(st, args.src, args.dst, args.approved_by)
            print(f"handover {args.src} -> {args.dst}: {', '.join(moved) or 'nothing open'}")
            print(
                "note: handover is no longer needed: ownership is by batch (W50 G1 addendum); "
                "claim with --batch and check with --batch"
            )
        elif args.cmd == "suite-lock":
            refused = suite_lock(st, args.action, args.session, args.what)
            if refused:
                print(f"REFUSED {refused}", file=sys.stderr)
                return 1
            print(f"suite lock {args.action}d by {args.session}")
        elif args.cmd == "ab-assign":
            arm = ab_assign(st, args.batch, args.slice, args.session)
            print(arm)
        elif args.cmd == "ab-result":
            for batch in st["ab"].values():
                if args.slice in batch:
                    res = batch[args.slice]["result"]
                    for fld in AB_FIELDS:
                        v = getattr(args, fld)
                        if v is not None:
                            res[fld] = v
                    event("ab-result", slice=args.slice, **res)
                    break
            else:
                print(f"REFUSED unknown slice {args.slice} — ab-assign it first", file=sys.stderr)
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
