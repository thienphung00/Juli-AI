"""Split Phase 2 (D453): the backend and its tests never reach into the web packages.

Phase 3 moves the web into its own repository, so no backend source file and no Python
test may open, glob, import or exec a path under the web trees, or name one in text.
Shared data lives backend-side; the web side compares against ``contracts/parity/*.json``.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_WEB_DIRS = ("ap" + "ps", "pack" + "ages")
# A web path: ``<dir>/<name>`` not glued to a longer path (``/fulfillment/1/<dir>/combine`` is
# the TikTok API, ``git-ap<dir>/`` etc. are not ours).
_PATH_RE = re.compile(r"(?<![\w/}.\-])(?:" + "|".join(_WEB_DIRS) + r")/[A-Za-z@]")
_TEXT_SUFFIXES = {".py", ".md", ".json", ".txt", ".toml", ".yml", ".yaml", ".sh", ".ts"}
_ROOTS = ("backend/src", "tests")
_SELF = Path(__file__).resolve()
# Tests of the web apps themselves (packaging, deploy layout, e2e specs). They leave with the web in
# Phase 3; until then they stay collectable by `pytest tests/`. Nothing else is exempt.
_WEB_OWNED = ROOT / "tests" / "web_owned"


def _files() -> list[Path]:
    out: list[Path] = []
    for root in _ROOTS:
        for path in sorted((ROOT / root).rglob("*")):
            parts = path.parts
            if "node_modules" in parts or "__pycache__" in parts or not path.is_file():
                continue
            if _WEB_OWNED in path.parents:
                continue
            if path.suffix in _TEXT_SUFFIXES and path.resolve() != _SELF:
                out.append(path)
    return out


def _is_web_part(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value in _WEB_DIRS


def _ast_hits(path: Path, text: str) -> list[str]:
    """Path-part constants such as ``ROOT / "<dir>"`` or ``Path(root, "<dir>")``, which the string
    scan cannot see."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    hits: list[str] = []
    for node in ast.walk(tree):
        parts: list[ast.AST] = []
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            parts = [node.right]
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in {"joinpath", "Path", "PurePath", "join"}:
                parts = list(node.args)
        for part in parts:
            if _is_web_part(part):
                hits.append(f"{path.relative_to(ROOT)}:{node.lineno}: path part {part.value!r}")  # type: ignore[attr-defined]
    return hits


def test_no_backend_file_or_python_test_references_web_paths() -> None:
    hits: list[str] = []
    for path in _files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), start=1):
            if _PATH_RE.search(line):
                hits.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()[:100]}")
        if path.suffix == ".py":
            hits.extend(_ast_hits(path, text))
    assert not hits, f"{len(hits)} web-path references:\n" + "\n".join(hits)


def test_guard_scans_a_real_tree() -> None:
    assert len(_files()) > 500


def test_only_web_owned_tests_are_exempt() -> None:
    assert _WEB_OWNED.is_dir()
    assert not any(_WEB_OWNED in p.parents for p in _files())
