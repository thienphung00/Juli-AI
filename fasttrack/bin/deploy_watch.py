#!/usr/bin/env python3
"""fasttrack/bin/deploy_watch.py <tag> [--interval 60] [--once]

Read-only: polls the Fast-track deploy run for <tag> until it concludes, records the
result in the shared state (fasttrack/state.py), and on failure prints every failing
job + step, so nobody has to ask "did the deploy pass?". Agents may run this (e.g.
under Monitor); it never tags, merges or pushes.

W52 T3d: once the run concludes it also reads the `live-check` and `screen-walk` jobs (their
conclusion and the one counts line each prints) and records them as the tag's live result
(`state.py live-result`: new 0 auto-fills `done` for the tag's ready slices, new > 0 adds a
critical item). A failed live check fails the RUN, not the deploy: both are printed.
Every GitHub read is retried (RETRY_TRIES tries, backoff) so one TLS hiccup does not kill the
watch; after that it gives up with a clear message (exit 3).
A tag not in state is back-filled from origin first (the train tags from GitHub); a tag origin
does not have either is refused and nothing is recorded (exit 4; exit 3 when origin's tags
cannot be read).
"""

from __future__ import annotations

import argparse
import importlib.util
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

_spec = importlib.util.spec_from_file_location(
    "state", Path(__file__).resolve().parent.parent / "state.py"
)
assert _spec and _spec.loader
state = importlib.util.module_from_spec(_spec)
sys.modules["state"] = state
_spec.loader.exec_module(state)


NO_NUMBERS = "no live numbers read"  # EG-5: a skipped check is recorded as skipped, not a pass
RETRY_TRIES = 5
RETRY_BASE_S = 2.0
_TRANSIENT = (OSError, RuntimeError, ValueError, subprocess.SubprocessError)


class GaveUp(RuntimeError):
    """A GitHub read failed RETRY_TRIES times in a row."""


#: The watcher's own sleep: tests patch this, never the process-wide time.sleep.
_sleep: Callable[[float], None] = time.sleep


def with_retry(
    fn: Callable[..., Any],
    *args: Any,
    tries: int | None = None,
    base_s: float | None = None,
    sleep: Callable[[float], None] | None = None,
) -> Any:
    """fn(*args), retried on a transient error (curl TLS/connect, HTTP 5xx, a cut JSON body) with
    backoff base_s, 2*base_s, 4*base_s, ...; GaveUp after `tries` failures (module defaults)."""
    tries = RETRY_TRIES if tries is None else tries
    base_s = RETRY_BASE_S if base_s is None else base_s
    sleep = sleep or _sleep
    last: BaseException | None = None
    for n in range(tries):
        try:
            return fn(*args)
        except _TRANSIENT as exc:
            last = exc
            if n + 1 < tries:
                print(f"  network: try {n + 1}/{tries} failed ({str(exc)[:120]}); retrying")
                sleep(base_s * (2**n))
    raise GaveUp(f"giving up after {tries} tries: {str(last)[:200]}")


def _get_json(path: str) -> Any:
    return with_retry(state.github_get, path)


def _get_text(path: str) -> str:
    return with_retry(state.github_get_text, path)


def failing_steps(run_id: int) -> list[str]:
    jobs = _get_json(f"/repos/{state.REPO}/actions/runs/{run_id}/jobs?per_page=100").get("jobs", [])
    out = []
    for j in jobs:
        if j.get("conclusion") not in ("success", "skipped", None):
            steps = [s["name"] for s in j.get("steps", []) if s.get("conclusion") == "failure"]
            trial = (
                " [trial job, does not block the deploy]"
                if "(trial, not gating)" in j["name"]
                else ""
            )
            out.append(f"{j['name']}: {' / '.join(steps) or j.get('conclusion')}{trial}")
    return out


def record_live(tag: str, run_id: int) -> dict[str, Any]:
    """Read the run's deploy / live-check / screen-walk jobs and record them on the tag."""
    info = state.run_live_jobs(run_id, get_json=_get_json, get_text=_get_text)
    with state.locked_state() as st:
        lines = state.apply_run_info(st, tag, info, run_id)
    print(f"  deploy job: {info.get('deploy')}")
    live = info.get("live")
    skipped = f" (unchanged - skipped, {NO_NUMBERS})"
    print(
        f"  live-check job: {info.get('live_job')}"
        + (skipped if info.get("live_job") == state.JOB_SKIPPED else "")
        + (
            f" (metrics {live['metrics']} new {live['new']} pre-existing {live['pre']} "
            f"unverifiable {live['unverifiable']}"
            + (f" real {live['real']}" if live.get("real") is not None else "")
            + ")"
            if live
            else (
                ""
                if info.get("live_job") == state.JOB_SKIPPED
                else (
                    f" (error={info['live_error']}: no live result recorded)"
                    if info.get("live_error")
                    else " (no LIVE_CHECK line)"
                )
            )
        )
    )
    scr = info.get("screen")
    print(
        f"  screen-walk job: {info.get('screen_job')}"
        + (skipped if info.get("screen_job") == state.JOB_SKIPPED else "")
        + (
            f" (screens {scr['screens']} mismatches {scr['mismatches']} failed "
            f"{scr.get('failed', 0)})"
            if scr
            else ""
        )
    )
    for x in lines:
        print(f"  {x}")
    return info


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("tag")
    p.add_argument("--interval", type=int, default=60)
    p.add_argument("--once", action="store_true")
    a = p.parse_args(argv)
    state.warn_if_stale_tooling()
    try:
        return _watch(a)
    except GaveUp as exc:
        print(f"{a.tag}: GitHub unreachable, {exc}; re-run deploy_watch.py {a.tag} later")
        return 3
    except SystemExit as exc:
        # state.py stops waiting for a busy state lock and writes nothing. Every write here is
        # repeated by the next run, so report it and let the caller run the watch again.
        if "state lock" not in str(exc.code):
            raise
        print(exc.code, file=sys.stderr)
        print(f"{a.tag}: the result is not fully recorded; re-run deploy_watch.py {a.tag}")
        return 3


def _watch(a: argparse.Namespace) -> int:
    while True:
        run = with_retry(state.deploy_run_for_tag, a.tag)
        if run is None:
            print(f"{a.tag}: no deploy run yet")
        else:
            concl = run.get("conclusion")
            print(
                f"{a.tag}: run {run['id']} status={run.get('status')} conclusion={concl} {run.get('html_url')}"
            )
            if concl:
                # the train tags from GitHub, where there is no state: back-fill from origin
                # first, and refuse (writing nothing) only for a tag origin does not have
                warn = state.ensure_tag_recorded(a.tag, fill=False)
                for w in warn:
                    print(f"  WARN {w}")
                with state.locked_state(write=False) as st:
                    i = state._tag_index(st, a.tag)
                if i is not None:
                    with state.locked_state() as st:
                        j = state._tag_index(st, a.tag)
                        st["tags"][j].update(conclusion=concl, run_id=run["id"])
                if i is None and warn:
                    print(
                        f"{a.tag}: could not read origin tags: not a deploy failure (the run "
                        f"concluded {concl}); nothing recorded, re-run deploy_watch.py {a.tag}"
                    )
                    return 3
                if i is None:
                    print(
                        f"REFUSED tag {a.tag} is not recorded and origin has no such tag: "
                        "nothing recorded",
                        file=sys.stderr,
                    )
                    return 4
                state.event("tag-result", tag=a.tag, conclusion=concl, run_id=run["id"])
                info = record_live(a.tag, run["id"])
                if concl != "success":
                    for line in failing_steps(run["id"]):
                        print(f"  FAILED {line}")
                    if info.get("deploy") == "success":
                        print("  the deploy itself succeeded; the live check / screen walk did not")
                    return 1
                return 0
        if a.once:
            return 2
        _sleep(a.interval)


if __name__ == "__main__":
    sys.exit(main())
