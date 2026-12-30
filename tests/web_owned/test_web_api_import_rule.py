"""Web import rule (split prep): apps reach the backend contract only through shared/api.

* no import from a backend path (``backend/``, ``juli_backend``);
* ``contracts/web-client/`` is imported only by ``apps/demo/src/shared/api/index.ts``, plus the
  shrink-only allowlist below; ``@juli/contracts`` imports stay allowed (the npm alias).
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SHARED_API = "apps/demo/src/shared/api/index.ts"
#: Shrink-only. The sync-status pilot's test, kept until the next wave moves it to shared/api.
#: When a listed file stops importing contracts/web-client the test fails: remove its entry.
KNOWN_EXCEPTIONS = frozenset({"apps/demo/src/lib/sync-status/__tests__/api-client.test.ts"})

_SPEC = re.compile(r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)["']([^"']+)["']""", re.S)
_BACKEND = re.compile(r"(?:^|[/.])backend/|juli_backend")
_WEB_CLIENT = "contracts/web-client/"


def _files(root: Path) -> list[Path]:
    return [
        f
        for app in sorted((root / "apps").glob("*/src"))
        for f in app.rglob("*")
        if f.suffix in (".ts", ".tsx") and "node_modules" not in f.parts
    ]


def violations(root: Path) -> tuple[list[str], set[str]]:
    """(rule violations, files importing contracts/web-client), repo-relative."""
    bad: list[str] = []
    web_importers: set[str] = set()
    for f in _files(root):
        rel = f.relative_to(root).as_posix()
        for spec in _SPEC.findall(f.read_text(encoding="utf-8", errors="replace")):
            if _BACKEND.search(spec):
                bad.append(f"{rel}: backend import {spec!r}")
            if _WEB_CLIENT in spec:
                web_importers.add(rel)
                if rel != SHARED_API and rel not in KNOWN_EXCEPTIONS:
                    bad.append(f"{rel}: imports {spec!r}; go through apps/demo shared/api")
    return bad, web_importers


def test_tree_obeys_the_import_rule():
    bad, importers = violations(REPO_ROOT)
    assert bad == [], "\n".join(bad)
    assert SHARED_API in importers


def test_known_exceptions_only_shrink():
    _, importers = violations(REPO_ROOT)
    stale = KNOWN_EXCEPTIONS - importers
    assert stale == set(), (
        f"no longer import contracts/web-client, remove from KNOWN_EXCEPTIONS: {stale}"
    )


def _plant(root: Path, rel: str, text: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


def test_planted_violations_are_caught(tmp_path):
    _plant(
        tmp_path,
        SHARED_API,
        'import type { paths } from "../../../../../contracts/web-client/openapi";\n',
    )
    _plant(
        tmp_path, "apps/demo/src/ok.ts", 'import type { X } from "@juli/contracts/web-client";\n'
    )
    assert violations(tmp_path)[0] == []
    _plant(
        tmp_path, "apps/demo/src/a.ts", 'import { x } from "../../../backend/src/juli_backend/m";\n'
    )
    _plant(
        tmp_path,
        "apps/landing/src/b.tsx",
        'import type { p } from "../../../contracts/web-client/openapi";\n',
    )
    _plant(tmp_path, "apps/demo/src/c.ts", 'const m = require("juli_backend.api");\n')
    found = violations(tmp_path)[0]
    assert len(found) == 3
    bad = "\n".join(found)
    assert "a.ts: backend import" in bad
    assert "b.tsx: imports" in bad
    assert "c.ts: backend import" in bad
