"""Exported surface of packages/contracts and its semver rule (D804).

The surface is the set of names exported from ``packages/contracts/src/index.ts``, read
statically (no node, no network). ``packages/contracts/api-surface.json`` is the committed
baseline taken at a released version. The rule, checked by
``tests/web_owned/test_contracts_semver.py``:

* a name removed (or renamed) needs a higher major version than the baseline;
* a name added needs a higher minor (or a higher major) than the baseline.

Refresh the baseline when you release: ``python scripts/contracts/api_surface.py --update``.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PKG_DIR = REPO_ROOT / "packages" / "contracts"
INDEX_TS = PKG_DIR / "src" / "index.ts"
BASELINE = PKG_DIR / "api-surface.json"

_EXPORT_BLOCK = re.compile(r"export\s+(?:type\s+)?\{([^}]*)\}", re.S)
#: forms the static reader cannot name: refused, so a removal through them never goes unnoticed
_UNREADABLE = re.compile(r"\bexport\s+(?:\*|default\b)")
_EXPORT_DECL = re.compile(
    r"^[ \t]*export\s+(?:declare\s+)?(?:const|let|var|function|class|interface|type|enum)\s+(\w+)",
    re.M,
)


def exported_names(index_source: str) -> list[str]:
    """Names exported by index.ts: ``export {a, b as c}``, ``export type {…}``, declarations."""
    source = re.sub(r"//[^\n]*|/\*.*?\*/", "", index_source, flags=re.S)
    unreadable = _UNREADABLE.search(source)
    if unreadable:
        raise ValueError(
            f"index.ts uses `{unreadable.group(0)}`: name the exports instead "
            "(the semver rule reads names statically)"
        )
    names: set[str] = set()
    for block in _EXPORT_BLOCK.findall(source):
        for part in block.split(","):
            part = re.sub(r"^\s*type\s+", "", part.strip())
            if part:
                names.add(part.split(" as ")[-1].strip())
    names.update(_EXPORT_DECL.findall(source))
    return sorted(names)


def parse_version(version: str) -> tuple[int, int, int]:
    major, minor, patch = (int(p) for p in version.split("-")[0].split("."))
    return major, minor, patch


def check_surface(
    baseline_version: str, baseline_names: list[str], version: str, names: list[str]
) -> list[str]:
    """Problems with the surface change from the baseline to ``names`` at ``version``."""
    base_v, cur_v = parse_version(baseline_version), parse_version(version)
    removed = sorted(set(baseline_names) - set(names))
    added = sorted(set(names) - set(baseline_names))
    problems: list[str] = []
    if removed and cur_v[0] <= base_v[0]:
        problems.append(
            f"removed {removed} but major did not go up ({baseline_version} -> {version})"
        )
    if added and not (cur_v[0] > base_v[0] or (cur_v[0] == base_v[0] and cur_v[1] > base_v[1])):
        problems.append(f"added {added} but minor did not go up ({baseline_version} -> {version})")
    return problems


def current_state() -> tuple[str, list[str]]:
    version = json.loads((PKG_DIR / "package.json").read_text())["version"]
    return version, exported_names(INDEX_TS.read_text())


def main(argv: list[str]) -> int:
    version, names = current_state()
    if "--update" in argv:
        BASELINE.write_text(json.dumps({"version": version, "names": names}, indent=2) + "\n")
        print(f"wrote {BASELINE} ({len(names)} names at {version})")
        return 0
    baseline = json.loads(BASELINE.read_text())
    problems = check_surface(baseline["version"], baseline["names"], version, names)
    print("\n".join(problems) or "ok")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
