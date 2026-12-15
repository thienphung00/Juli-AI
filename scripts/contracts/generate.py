#!/usr/bin/env python3
"""Generate (or check) the files under ``contracts/`` from the backend code.

Every module in ``scripts/contracts/producers/`` exposes ``OUTPUT`` (a path relative to
``contracts/``) and ``build()`` (a JSON-able dict or list, or a ``str`` written verbatim, e.g.
the generated web client). JSON is written as
``json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\\n"``: no timestamp, no
git sha, so a second run changes nothing.

Usage::

    python scripts/contracts/generate.py            # write every contract
    python scripts/contracts/generate.py --check    # exit 1 listing stale/missing/orphan files
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS_DIR = ROOT / "contracts"
PRODUCERS_DIR = Path(__file__).resolve().parent / "producers"
#: hand-written, not generated: never reported as an orphan
HAND_WRITTEN = frozenset({"README.md"})


def _ensure_import_paths() -> None:
    for path in (ROOT / "backend" / "src", ROOT):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))


def load_producers() -> list[ModuleType]:
    _ensure_import_paths()
    modules: list[ModuleType] = []
    for file in sorted(PRODUCERS_DIR.glob("*.py")):
        if file.name.startswith("_"):
            continue
        spec = importlib.util.spec_from_file_location(f"contracts_producer_{file.stem}", file)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load producer {file}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        modules.append(module)
    return modules


def render(obj: object) -> str:
    """JSON for a dict or list; a ``str`` (a generated source file) is written verbatim."""
    if isinstance(obj, str):
        return obj
    return json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def expected() -> dict[str, str]:
    """Relative output path -> the exact text it must hold."""
    out: dict[str, str] = {}
    for producer in load_producers():
        if producer.OUTPUT in out:
            raise ValueError(f"two producers write {producer.OUTPUT}")
        out[producer.OUTPUT] = render(producer.build())
    return out


def check() -> list[str]:
    """Problems found: stale, missing and orphan files (empty list when fresh)."""
    want = expected()
    problems: list[str] = []
    for rel, text in sorted(want.items()):
        path = CONTRACTS_DIR / rel
        if not path.exists():
            problems.append(f"missing: contracts/{rel}")
        elif path.read_text(encoding="utf-8") != text:
            problems.append(f"stale: contracts/{rel}")
    if CONTRACTS_DIR.exists():
        for path in sorted(CONTRACTS_DIR.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(CONTRACTS_DIR).as_posix()
            if rel not in want and rel not in HAND_WRITTEN:
                problems.append(f"orphan: contracts/{rel}")
    return problems


def write() -> list[str]:
    written: list[str] = []
    for rel, text in sorted(expected().items()):
        path = CONTRACTS_DIR / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        written.append(f"contracts/{rel}")
    return written


def main(argv: list[str]) -> int:
    if "--check" in argv:
        problems = check()
        for problem in problems:
            print(problem)
        if problems:
            print("run: python scripts/contracts/generate.py")
            return 1
        return 0
    for name in write():
        print(f"wrote {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
