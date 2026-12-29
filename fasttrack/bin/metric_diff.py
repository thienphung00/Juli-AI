#!/usr/bin/env python3
"""Old code vs new code, same data: the headline metrics at two commits (W50 A8, grill G4).

    fasttrack/bin/metric_diff.py --base <sha> [--head <sha>] [--shop ID ...] [--full]
                                 --window 7d|28d [--end YYYY-MM-DD] [--reasons FILE] [--out F]

EG-3: without `--shop` it reads the sample shop plus ONE real shop (discovered from `shops`,
the same two on both sides), over the bounded window (7d default). `--shop` (repeatable) picks
the shops; `--full` reads every sample and real shop and prints one FULL READ line. The last
line, `ROWS_READ shops=N rows=M scope=...`, says what the run read (base + head).

W49: verifiers found data-loss bugs after executors reported every row met. Before a data slice
is ready, run it: the registry headline metrics (the `live_check.py` set: GMV, đơn, AOV, ads,
profit, Biên gộp, Biên đóng góp, Biên lợi nhuận) are computed at BASE and at HEAD over the same
window and the same read-only database, through the in-process read path (the service
functions the routes call: `shopee_analytics.queries.overview` + `channel_split`). Prints per
shop x metric: base, head, diff, %.

Exit 1 when any difference has no reason line (`metric: reason`, one per line) in `--reasons`.
Exit 0 when every difference is explained (or there is none).

How: each commit is exported with `git archive <sha>` into `$TMPDIR` and a worker subprocess
runs with `PYTHONPATH` pinned to that export, so the code under test is that commit's. The
worker opens the RO DSN (`~/.juli-prod-ro.dsn`, never printed) as `live_check.py` does: READ ONLY
transactions, rolled back. Nothing is written. Shops print as `shop N (platform)`, never an id.
Output holds shop data: keep `--out` under `$JULI_WORK_DIR/<batch>/live/` (default `~/Juli-AI-v2/work`).
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Awaitable, Callable
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
ROOT_ENV = "JULI_METRIC_DIFF_ROOT"
#: same statements as dryrun_job.RO_SESSION_SETTINGS (kept here: the worker must not import
#: this checkout's helpers ahead of the exported tree): a killed run frees its prod session
RO_SESSION_SETTINGS = (
    "SET idle_in_transaction_session_timeout = '120s'",
    "SET tcp_keepalives_idle = 30",
    "SET tcp_keepalives_interval = 10",
    "SET tcp_keepalives_count = 3",
)


def _default_python() -> str:
    """The main checkout's .venv, found through git (a worktree has none of its own); this
    interpreter when there is no such venv. Never a fixed home path."""
    try:
        common = subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return sys.executable
    for root in (REPO, Path(common).parent):
        candidate = root / ".venv" / "bin" / "python"
        if candidate.exists():
            return str(candidate)
    return sys.executable


PY = os.environ.get("PYTHON") or _default_python()

#: the live_check headline metrics (key, label, unit); the worker reads them from live_check
KINDS = {"money": "", "count": "", "pp": " pp"}


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, mod)
    spec.loader.exec_module(mod)
    return mod


ro_scope = _load("ro_scope")

Reader = Callable[[Any, uuid.UUID, Any], Awaitable[dict[str, Decimal | None]]]


async def default_reader(session: Any, shop: uuid.UUID, win: Any) -> dict[str, Decimal | None]:
    """The in-process read path of `live_check.py`, at whatever code `PYTHONPATH` holds."""
    from sqlalchemy import text

    lc = _load("live_check")
    platform = (
        await session.execute(text("select platform from shops where id=:s"), {"s": shop})
    ).scalar_one()
    try:
        out = await lc.in_process_api(session, shop, platform, win)
    except Exception as exc:  # a default-picked shop may hold no data in the window
        if type(exc).__name__ != "NoShopeeData":
            raise
        out = {}
    out["_platform"] = platform  # type: ignore[assignment]
    return out


async def collect(
    factory: Callable[[], Any],
    shops: list[uuid.UUID],
    win: Any,
    reader: Reader,
    limit_seconds: float | None = None,
) -> list[dict[str, Any]]:
    """One read-only transaction per shop through `reader`: [{platform, values}]."""
    from sqlalchemy import text

    rows: list[dict[str, Any]] = []
    for sid in shops:
        async with factory() as s:
            await s.execute(text("SET TRANSACTION READ ONLY"))
            for setting in RO_SESSION_SETTINGS:
                await s.execute(text(setting))
            if limit_seconds:
                await s.execute(
                    text("SELECT set_config('statement_timeout', :ms, true)"),
                    {"ms": str(int(limit_seconds * 1000))},
                )
            values = dict(await reader(s, sid, win))
            await s.rollback()
        platform = str(values.pop("_platform", "?"))
        rows.append({"platform": platform, "values": {k: _s(v) for k, v in values.items()}})
    return rows


def _s(v: Any) -> str | None:
    return None if v is None else str(v)


# ---------------------------------------------------------------- the comparison
def _d(v: str | None) -> Decimal | None:
    return None if v is None else Decimal(v)


def compare(
    base: list[dict[str, Any]],
    head: list[dict[str, Any]],
    reasons: dict[str, str],
    metrics: tuple[tuple[str, str, str], ...],
) -> tuple[list[str], int]:
    """Report lines and the exit code: 1 when a difference has no reason line."""
    lines = [f"{'shop / metric':34} {'base':>16} {'head':>16} {'diff':>14} {'%':>9}  reason"]
    unexplained = 0
    for i, (b, h) in enumerate(zip(base, head, strict=True), 1):
        lines.append(f"-- shop {i} ({b['platform']})")
        for key, label, kind in metrics:
            bv, hv = _d(b["values"].get(key)), _d(h["values"].get(key))
            diff = None if bv is None or hv is None else hv - bv
            same = (bv is None and hv is None) or (diff is not None and diff == 0)
            pct = (
                f"{diff / bv * 100:+.2f}%"
                if diff is not None and bv not in (None, 0)
                else ("" if same else "n/a")
            )
            reason = ""
            if not same:
                reason = reasons.get(key, "")
                if not reason:
                    unexplained += 1
                    reason = "UNEXPLAINED"
            lines.append(
                f"  {label:32} {_f(bv, kind):>16} {_f(hv, kind):>16} "
                f"{('0' if same else _f(diff, kind)):>14} {pct:>9}  {reason}"
            )
    lines.append(
        f"METRIC_DIFF shops={len(base)} metrics={len(base) * len(metrics)} "
        f"unexplained_differences={unexplained}"
    )
    return lines, 1 if unexplained else 0


def _f(v: Decimal | None, kind: str) -> str:
    if v is None:
        return "—"
    return f"{v:,.1f}{KINDS[kind]}" if kind == "pp" else f"{v:,.0f}"


def read_reasons(path: Path | None) -> dict[str, str]:
    out: dict[str, str] = {}
    if path is None:
        return out
    for line in Path(path).read_text().splitlines():
        metric, _, why = line.partition(":")
        if metric.strip() and why.strip() and not metric.lstrip().startswith("#"):
            out[metric.strip()] = why.strip()
    return out


# ---------------------------------------------------------------- the two commits
def export_sha(sha: str, dest: Path) -> Path:
    """`git archive <sha>` of the repo into dest (a fresh directory); returns dest."""
    dest.mkdir(parents=True, exist_ok=True)
    arc = subprocess.Popen(["git", "-C", str(REPO), "archive", sha], stdout=subprocess.PIPE)  # noqa: S603, S607
    tar = subprocess.run(["tar", "-x", "-C", str(dest)], stdin=arc.stdout, check=False)  # noqa: S603, S607
    arc.stdout.close()  # type: ignore[union-attr]
    if arc.wait() != 0 or tar.returncode != 0:
        raise SystemExit(f"git archive {sha} failed")
    return dest


def worker_command(py: str, args: argparse.Namespace) -> list[str]:
    cmd = [py, str(Path(__file__).resolve()), "--worker", "--window", args.window]
    cmd += ["--limit-seconds", str(args.limit_seconds)]
    for s in args.shop:
        cmd += ["--shop", s]
    if args.full:
        cmd.append("--full")
    if args.end:
        cmd += ["--end", args.end]
    return cmd


def encode_worker(payload: dict[str, Any]) -> str:
    return json.dumps(payload)


def decode_worker(stdout: str) -> dict[str, Any]:
    return json.loads(stdout.splitlines()[-1])


def run_worker(root: Path, args: argparse.Namespace, sha: str) -> dict[str, Any]:
    # a warm bytecode cache per commit: a repeat run of the same sha skips the cold compile
    pyc = Path(tempfile.gettempdir()) / "metric-diff-pyc" / sha[:40].replace("/", "_")
    env = {
        **os.environ,
        "PYTHONPYCACHEPREFIX": str(pyc),
        "PYTHONPATH": f"{root / 'backend' / 'src'}:{root}",
        ROOT_ENV: str(root),
        "SUPABASE_JWT_SECRET": os.environ.get("SUPABASE_JWT_SECRET", "metric-diff-unused"),
        "SUPABASE_URL": os.environ.get("SUPABASE_URL", "https://metric-diff.invalid"),
    }
    cmd = worker_command(PY, args)
    done = subprocess.run(  # noqa: S603
        cmd, cwd=root, env=env, capture_output=True, text=True, check=False
    )
    if done.returncode != 0:
        # stderr can name values or a DSN: print only the last line's exception type
        tail = (done.stderr.strip().splitlines() or ["?"])[-1].split(":")[0][:80]
        raise SystemExit(f"worker failed ({tail})")
    return decode_worker(done.stdout)


async def worker_main(args: argparse.Namespace) -> int:
    root = Path(os.environ[ROOT_ENV]).resolve()
    # the code under test is the export's, never this checkout's
    import juli_backend

    if root not in Path(juli_backend.__file__).resolve().parents:
        raise SystemExit("worker is not importing the exported tree")
    lc = _load("live_check")
    win = lc.window_of(args.window, date.fromisoformat(args.end) if args.end else None)
    smoke = sys.modules["smoke_deploy"]
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import async_sessionmaker

    smoke.APPLICATION_NAME = "ro:metric_diff"
    eng = smoke.ro_engine()
    try:
        counter = ro_scope.RowCounter()
        counter.attach(eng.sync_engine)
        factory = async_sessionmaker(eng, expire_on_commit=False)
        async with factory() as s:
            await s.execute(text("SET TRANSACTION READ ONLY"))
            shops, _mode = await ro_scope.resolve_shops(
                s, [uuid.UUID(x) for x in args.shop], full=args.full
            )
            await s.rollback()
        rows = await collect(
            factory,
            shops,
            win,
            default_reader,
            limit_seconds=args.limit_seconds,
        )
    finally:
        await eng.dispose()
    print(encode_worker({"rows": rows, "rows_read": counter.rows}))
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--base", help="commit to compare from")
    ap.add_argument("--head", default="HEAD", help="commit to compare to (default HEAD)")
    ap.add_argument(
        "--shop",
        action="append",
        default=[],
        help="shop id, repeatable (default: the sample shop + one real shop)",
    )
    ap.add_argument(
        "--full",
        action="store_true",
        help="every sample and real shop (the pre-EG-3 behaviour); prints a FULL READ line",
    )
    ap.add_argument("--window", choices=("7d", "28d"), default="7d")
    ap.add_argument("--end", help="last day YYYY-MM-DD (default: yesterday, Vietnam)")
    ap.add_argument("--reasons", type=Path, help="file of `metric: reason` lines")
    ap.add_argument(
        "--out", type=Path, help="write the report here (under $JULI_WORK_DIR/<batch>/live/)"
    )
    ap.add_argument(
        "--limit-seconds", type=float, default=300, help="statement timeout per read (default 300)"
    )
    ap.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.worker:
        return asyncio.run(worker_main(args))
    if not args.base:
        print("usage error: --base is required", file=sys.stderr)
        return 2
    try:
        for s in args.shop:
            uuid.UUID(s)
        reasons = read_reasons(args.reasons)
    except (ValueError, OSError) as exc:
        print(f"usage error: {type(exc).__name__}", file=sys.stderr)
        return 2
    lc = _load("live_check")
    with tempfile.TemporaryDirectory(prefix="metric-diff-") as tmp:
        sides = {}
        for name, sha in (("base", args.base), ("head", args.head)):
            sides[name] = run_worker(export_sha(sha, Path(tmp) / name), args, sha)
    base, head = sides["base"]["rows"], sides["head"]["rows"]
    lines, code = compare(base, head, reasons, lc.METRICS)
    if args.full and not args.shop:
        lines.insert(0, ro_scope.full_read_line())
    mode = "explicit" if args.shop else ("full" if args.full else "default")
    lines.append(
        ro_scope.scope_line(
            len(base), sides["base"]["rows_read"] + sides["head"]["rows_read"], mode
        )
    )
    win = lc.window_of(args.window, date.fromisoformat(args.end) if args.end else None)
    report = "\n".join([f"base {args.base[:10]} -> head {args.head[:10]} | {win.text()}", *lines])
    print(report)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
