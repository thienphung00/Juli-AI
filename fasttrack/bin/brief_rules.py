#!/usr/bin/env python3
"""fasttrack/bin/brief_rules.py BRIEF.md [--top N] [--memory-dir DIR] [--json]

Why (pipeline-eval 2026-W47): 18 "memory note not applied" and 18 "platform-doc miss"
incidents. The notes and owner decisions existed, but never reached the executor's brief,
and Shopee / TikTok behaviour was assumed before anyone looked at a real page or a probe.

What it does, for one executor brief:
  1. Standing rules: ranks the coordinator's feedback/project memory notes and the owner
     decisions in `state.py` by term overlap with the brief, and prints them as the brief's
     RULES rows (EXECUTOR-BRIEF.md §3), one per note, to be applied and evidenced.
  2. PLATFORM row: when the brief touches vendor behaviour (Shopee / TikTok pages, fills,
     readers, fees, API fields), the slice needs a real page capture or sandbox probe plus
     the doc it was checked against, BEFORE the first edit.
  3. DATAJOB row: backfill / job / migration terms need a read-only dry run (dryrun_job.py).
  4. DATA row (W50 A7): data paths/terms (metrics, loaders, jobs, backfills, migrations) need a
     `shape_probe.py` file (evidence cell starts with its path), a fixture per edge case it
     reports, and the `metric_diff.py` output (A8).
  5. REGISTRY row (W50 A14): a brief naming a file in the registry guard's allowlist
     (`tests/unit/test_registry_single_source.py`) must convert that file's hand-written ratios.
  6. LIB row: when the brief touches a library API, a Context7 lookup (`npx ctx7@latest`)
     cited in `## Sources`.

The output is local: notes can name clients, so never paste it into a committed file or PR
text unscrubbed (`open_pr.py` scrubs PR text). Exit 0 always; it advises, the verifier gates.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

PLATFORM_TERMS = (
    "shopee",
    "tiktok",
    "seller centre",
    "seller center",
    "connector",
    "fill",
    "reader",
    "read-back",
    "voucher",
    "combo",
    "flash sale",
    "deal sốc",
    "dvht",
    "affiliate",
    "fee",
    "phí",
    "settlement",
    "openapi",
    "partner center",
    "price_detail",
    "webhook",
    "sync",
)
LIVE_TERMS = (
    "live:",
    "gmv",
    "aov",
    "margin",
    "profit",
    "doanh thu",
    "lợi nhuận",
    "đơn",
    "revenue",
)
LIB_TERMS = (
    "fastapi",
    "sqlalchemy",
    "alembic",
    "pydantic",
    "asyncpg",
    "celery",
    "redis",
    "httpx",
    "react",
    "next.js",
    "nextjs",
    "tailwind",
    "vitest",
    "playwright",
    "zod",
    "tanstack",
    "recharts",
    "chrome.",
    "manifest v3",
    "openpyxl",
    "pandas",
    "upgrade",
    "new dependency",
    "library",
)
DATAJOB_TERMS = ("backfill", "job", "migration", "recompute", "alembic")
#: W50 A7: paths / terms of a data slice (metrics, loaders, jobs, backfills, migrations)
DATA_TERMS = (
    "services/metrics",
    "loader",
    "workers/tasks",
    "jobs/",
    "backfill",
    "migration",
    "alembic",
    "materialize",
    "layer4",
    "recompute",
)
REGISTRY_GUARD = (
    Path(__file__).resolve().parents[2] / "tests" / "unit" / "test_registry_single_source.py"
)
COMPONENTS_FILE = Path(__file__).resolve().parents[1] / "components.toml"
DECISION_MAX = 5  # decisions printed per brief (A11)
DECISION_MIN_SHARED = 2  # distinct SPECIFIC words a decision must share with the brief
STOP = set(
    "the a an and or of to in on for is are be with as by at it this that from not no never "
    "when each every one all any its into than then only before after over under per via use "
    "used uses same new owner session sessions juli rule rules note notes".split()
)


def default_memory_dir() -> Path:
    home = Path.home()
    slug = "-" + str(home).strip("/").replace("/", "-")
    return home / ".claude" / "projects" / slug / "memory"


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-zà-ỹđ0-9_+.-]{3,}", text.lower()) if w not in STOP}


def front(text: str) -> dict[str, str]:
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    out: dict[str, str] = {}
    if m:
        for line in m.group(1).splitlines():
            k, _, v = line.partition(":")
            if v.strip():
                out[k.strip()] = v.strip().strip('"')
    return out


def load_notes(mem: Path) -> list[dict]:
    notes = []
    for p in sorted(mem.glob("*.md")):
        if p.name == "MEMORY.md":
            continue
        t = p.read_text(errors="replace")
        fm = front(t)
        kind = fm.get("type")  # nested `metadata:\n  type: x` is flattened by front()
        if kind not in ("feedback", "project"):
            continue
        name = fm.get("name", p.stem)
        desc = fm.get("description", "")
        notes.append(
            {
                "name": name,
                "desc": desc,
                "kind": kind,
                "path": str(p),
                "head": words(name.replace("-", " ") + " " + desc),
                "body": words(t),
            }
        )
    return notes


def load_state() -> dict:
    d = os.environ.get("JULI_FASTTRACK_STATE_DIR")
    if not d:
        try:
            import subprocess

            common = subprocess.run(
                ["git", "rev-parse", "--git-common-dir"], capture_output=True, text=True, check=True
            ).stdout.strip()
            d = str(Path(common).resolve() / "fasttrack-state")
        except Exception:
            return {}
    p = Path(d) / "STATE.json"
    if not p.exists():
        return {}
    return json.loads(p.read_text())


def load_decisions() -> list[dict]:
    return load_state().get("decisions", [])


def active(d: dict) -> bool:
    """A decision counts until a later decision supersedes it (state.py decision_active)."""
    return not d.get("superseded_by") and d.get("active") is not False


def batch_decisions(state: dict, batch: str | None, components: list[str]) -> list[dict]:
    """W52 T5c: EVERY active decision of the batch's components (not a top-N by overlap),
    plus global (`all`) ones and the ones made in the batch itself."""
    comps = set(components)
    out = []
    for d in state.get("decisions", []):
        if not active(d):
            continue
        dc = set(d.get("components") or [])
        if (batch and d.get("batch") == batch) or "all" in dc or (comps and dc & comps):
            out.append(d)
    return out


def ui_components(root: Path = COMPONENTS_FILE.parent) -> set[str]:
    """Components marked `ui = true` in components.toml (W52 T7)."""
    import tomllib

    try:
        data = tomllib.loads((root / "components.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return set()
    return {n for n, body in (data.get("component") or {}).items() if body.get("ui")}


def find_batch(state: dict, text: str, given: str | None) -> str | None:
    """The brief's batch: `--batch`, else the single known batch name the brief mentions."""
    if given:
        return given
    named = [b for b in (state.get("batches") or {}) if b in text]
    return named[0] if len(named) == 1 else None


def screen_row() -> str:
    return (
        "| SCREEN | the batch touches UI components: after the deploy a Chrome walk of every "
        "changed screen (ask the owner to hand over Chrome), capture saved under "
        "`work/<batch>/evidence/` | standing rule (W52 T7) | `state.py done` refuses until the evidence "
        "cell holds an existing capture path or `waived: owner <date> <reason>`; the SessionStart "
        "ledger prints SCREEN WALK DUE after the deploy | |"
    )


def rank(brief: set[str], notes: list[dict], top: int) -> list[dict]:
    scored = []
    for n in notes:
        s = 3 * len(brief & n["head"]) + len(brief & n["body"]) / 10
        if n["kind"] == "feedback":
            s *= 1.5  # standing rules from owner corrections first
        if s >= 3:
            scored.append((round(s, 1), n))
    scored.sort(key=lambda x: -x[0])
    return [dict(n, score=s) for s, n in scored[:top]]


def rank_decisions(brief: set[str], decisions: list[dict], top: int = DECISION_MAX) -> list[dict]:
    """Owner decisions related to the brief, best first. A word that occurs in more than
    ~5 % of all decisions is generic ("keep", "stays", "shows") and counts for nothing: the
    old rule (>= 2 shared words) matched 109-127 of 139 decisions. A decision needs
    DECISION_MIN_SHARED specific shared words; the score is their summed rarity (ln N/df)."""
    import math

    n = len(decisions)
    if not n:
        return []
    sets = [words(d["text"]) for d in decisions]
    df: dict[str, int] = {}
    for ws in sets:
        for w in ws:
            df[w] = df.get(w, 0) + 1
    cap = max(2, n // 20)
    scored = []
    for d, ws in zip(decisions, sets, strict=True):
        shared = [w for w in brief & ws if df[w] <= cap]
        if len(shared) >= DECISION_MIN_SHARED:
            scored.append((sum(math.log(n / df[w]) + 1 for w in shared), d["id"], d))
    scored.sort(key=lambda x: (-x[0], -int(x[1])))
    return [dict(d, score=round(sc, 1)) for sc, _, d in scored[:top]]


def hits(text: str, terms: tuple[str, ...]) -> list[str]:
    low = text.lower()
    return [t for t in terms if re.search(r"(?<![a-z])" + re.escape(t), low)]


def allowlisted_ratios(guard: Path) -> dict[str, int]:
    """file (under juli_backend/) -> number of allowlisted hand-written ratios, parsed from the
    guard's `Allow("<file>", "<ratio>", <count>, ...)` rows. {} when the guard is absent."""
    import ast

    if not guard.is_file():
        return {}
    out: dict[str, int] = {}
    for node in ast.walk(ast.parse(guard.read_text())):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "Allow"
            and len(node.args) >= 3
            and all(isinstance(a, ast.Constant) for a in node.args[:3])
        ):
            f, _ratio, count = (a.value for a in node.args[:3])
            if isinstance(f, str) and isinstance(count, int):
                out[f] = out.get(f, 0) + count
    return out


def registry_hits(text: str, guard: Path) -> dict[str, int]:
    """Allowlisted files the brief names (as a path or its `juli_backend/...` tail)."""
    return {f: n for f, n in allowlisted_ratios(guard).items() if f in text}


def data_row(terms: list[str]) -> str:
    return (
        f"| DATA | `fasttrack/bin/shape_probe.py <table>` on the read-only DSN BEFORE the first edit "
        f"for each table the slice reads (terms: {', '.join(terms[:6])}); tests carry a fixture "
        "for each edge case the probe reports (duplicates on keys, status values, nulls, partial "
        "days, gaps); the A8 diff `fasttrack/bin/metric_diff.py --base <sha> --shop <id> "
        "--window 7d` with a reason for every difference | standing rule (W50 G4) | the evidence "
        "cell STARTS with the probe file path (it must predate the slice's first commit: "
        "`state.py ready` checks), then the fixture test names and the diff output path | |"
    )


def live_row(terms: list[str]) -> str:
    return (
        f"| LIVE-CMP | every §10 row whose check shows a number (tagged `live:` in the Check cell; "
        f"terms: {', '.join(terms[:6])}) names a read-only comparison, sample shop plus client "
        "shop A, with a tolerance; the verifier RUNS it before `verified` (`state.py item set "
        "<id> --status verified --report <r> --live <evidence path>`; refused without it) | "
        "standing rule (G-1228 §6.4, D763) | the evidence cell is the comparison output path; "
        "fixtures are cut from the shape of real data (fields only, no client values) | |"
    )


def registry_row(hits_: dict[str, int]) -> str:
    parts = "; ".join(
        f"convert the {n} allowlisted ratio(s) in {f}" for f, n in sorted(hits_.items())
    )
    return (
        f"| REGISTRY | {parts} to registry reads (services/metrics, see "
        "`analytics_agent/registry_reads.py`); shrink the allowlist rows | standing rule (W50 G6) "
        "| `tests/unit/test_registry_single_source.py` passes with the rows removed | "
        "evidence = the diff of the allowlist |"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("brief", type=Path)
    ap.add_argument("--top", type=int, default=8)
    ap.add_argument("--top-decisions", type=int, default=DECISION_MAX)
    ap.add_argument("--memory-dir", type=Path, default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--batch", help="the brief's batch branch (default: the one the brief names)")
    ap.add_argument("--component", help="comma-separated components (default: the batch's)")
    ap.add_argument("--registry-guard", type=Path, default=REGISTRY_GUARD)
    a = ap.parse_args(argv)
    text = a.brief.read_text()
    mem = a.memory_dir or Path(os.environ.get("JULI_MEMORY_DIR") or default_memory_dir())
    notes = load_notes(mem) if mem.is_dir() else []
    bw = words(text)
    chosen = rank(bw, notes, a.top)
    state = load_state()
    batch = find_batch(state, text, a.batch)
    comps = [c.strip() for c in (a.component or "").split(",") if c.strip()] or list(
        ((state.get("batches") or {}).get(batch or "") or {}).get("components") or []
    )
    ranked = rank_decisions(
        bw, [d for d in state.get("decisions", []) if active(d)], a.top_decisions
    )
    decisions = list(ranked)
    have = {d["id"] for d in decisions}
    decisions += [d for d in batch_decisions(state, batch, comps) if d["id"] not in have]
    decisions.sort(key=lambda d: d["id"])
    screen = bool(set(comps) & ui_components(COMPONENTS_FILE.parent))
    plat, lib = hits(text, PLATFORM_TERMS), hits(text, LIB_TERMS)
    datajob = hits(text, DATAJOB_TERMS)
    data = hits(text, DATA_TERMS)
    live = hits(text, LIVE_TERMS)
    reg = registry_hits(text, a.registry_guard)
    if a.json:
        print(
            json.dumps(
                {
                    "notes": [
                        {k: n[k] for k in ("name", "desc", "kind", "path", "score")} for n in chosen
                    ],
                    "decisions": decisions,
                    "platform": plat,
                    "library": lib,
                    "datajob": datajob,
                    "data": data,
                    "registry": reg,
                    "live": live,
                    "screen": screen,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if not mem.is_dir():
        print(f"WARN no memory dir at {mem} (set --memory-dir or JULI_MEMORY_DIR)", file=sys.stderr)
    print("<!-- brief_rules.py output: LOCAL ONLY, may name clients; scrub before any commit -->")
    print("### Rows to add to §3 (each needs evidence that the rule was applied)")
    print("| id | requirement | source | verification | evidence |\n|---|---|---|---|---|")
    for i, n in enumerate(chosen, 1):
        print(
            f"| R{i} | apply: {n['desc'][:160]} | memory [[{n['name']}]] | verifier checks the diff against the note | |"
        )
    for d in decisions:
        print(
            f"| D{d['id']} | owner decision D{d['id']}: {d['text'][:160]} | state.py decide ({d['at']}) | verifier checks the diff; evidence may be `n/a: <reason>` | |"
        )
    if plat:
        print(
            f"| PLATFORM | real page capture or sandbox probe of the vendor behaviour, plus the doc it was checked against, BEFORE the first edit (terms: {', '.join(plat[:6])}) | standing rule (W47 M10) | capture/probe path + doc URL in `## Sources`; the path must predate the slice's first commit (`state.py ready` checks). Reuse first: `fasttrack/bin/capture_cache.py get <key>` (hit < 14 days = valid evidence), then `put <key> <files>` after a new capture | |"
        )
    if lib:
        print(
            f"| LIB | Context7 lookup (`npx ctx7@latest docs <lib> <topic>`) for each library API touched (terms: {', '.join(lib[:6])}) | standing rule (W47 M8a) | lookup cited in `## Sources` | |"
        )
    if datajob:
        print(
            f"| DATAJOB | dry run of every backfill / job / migration on the read-only DSN with `fasttrack/bin/dryrun_job.py` (built by track t2), output path as evidence; owner runs the real write (terms: {', '.join(datajob[:6])}) | standing rule (W49 G2) | dry-run output path in `## Sources` | |"
        )
    if data:
        print(data_row(data))
    if live:
        print(live_row(live))
    if reg:
        print(registry_row(reg))
    if screen:
        print(screen_row())
    if not (chosen or decisions or plat or lib or datajob or data or live or reg or screen):
        print("| — | no standing rule matched: the coordinator confirms none applies | | | |")
    print("\n### §4 memory notes to read")
    for n in chosen:
        print(f"- {n['path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
