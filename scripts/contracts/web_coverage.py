"""Which ``/v1`` paths the web apps call vs the web client whitelist (read-only report).

Usage: ``python scripts/contracts/web_coverage.py [--out FILE]``. Statically scans string
literals in ``apps/demo/src`` and ``apps/landing/src``, matches them against
``contracts/openapi.json`` (path params as ``{x}``) and prints three lists: whitelisted,
called but not whitelisted, called but not in the OpenAPI document. Growing the whitelist
stays a manual edit of ``OPERATIONS`` in ``producers/web_client.py``.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP_SRC = ("apps/demo/src", "apps/landing/src")
_LITERAL = re.compile(r"""(["'`])((?:\\.|(?!\1).)*?)\1""", re.S)
_V1 = re.compile(r"/v1/[A-Za-z0-9_\-/{}$.:]*")
_PARAM = re.compile(r"\$\{[^}]*\}|\{[^}]*\}|:[A-Za-z_]\w*")


def _norm(path: str) -> str:
    path = path.split("?")[0].rstrip("/.")
    return _PARAM.sub("{}", path)


def called_paths(root: Path = ROOT) -> dict[str, set[str]]:
    """Normalised path -> files (relative) whose string literals contain it."""
    found: dict[str, set[str]] = {}
    for base in APP_SRC:
        for f in sorted((root / base).rglob("*")):
            if f.suffix not in (".ts", ".tsx") or "node_modules" in f.parts:
                continue
            for m in _LITERAL.finditer(f.read_text(encoding="utf-8", errors="replace")):
                for hit in _V1.findall(m.group(2)):
                    norm = _norm(hit)
                    if norm != "/v1":
                        found.setdefault(norm, set()).add(str(f.relative_to(root)))
    return found


def whitelisted_paths(spec: dict) -> set[str]:
    from scripts.contracts.producers import web_client

    out = set()
    for path, item in spec["paths"].items():
        for op in item.values():
            if isinstance(op, dict) and op.get("operationId") in web_client.OPERATIONS:
                out.add(_norm(path))
    return out


def classify(root: Path = ROOT) -> dict[str, list[str]]:
    spec = json.loads((root / "contracts" / "openapi.json").read_text())
    documented = {_norm(p) for p in spec["paths"]}
    white = whitelisted_paths(spec)
    result: dict[str, list[str]] = {"whitelisted": [], "not_whitelisted": [], "not_in_openapi": []}
    for path in sorted(called_paths(root)):
        if path in white:
            result["whitelisted"].append(path)
        elif path in documented:
            result["not_whitelisted"].append(path)
        else:
            result["not_in_openapi"].append(path)
    return result


def render(result: dict[str, list[str]]) -> str:
    titles = (
        ("whitelisted", "Called and whitelisted"),
        ("not_whitelisted", "Called, in OpenAPI, not whitelisted"),
        ("not_in_openapi", "Called, not in the OpenAPI document"),
    )
    lines: list[str] = []
    for key, title in titles:
        lines.append(f"## {title} ({len(result[key])})")
        lines.extend(f"  {p}" for p in result[key])
        lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    text = render(classify())
    print(text)
    if args.out:
        args.out.write_text(text)


if __name__ == "__main__":
    import sys

    sys.path.insert(0, str(ROOT))
    main()
