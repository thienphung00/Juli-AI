"""Owner #151 (30/11): no "ước tính" / AI wording or how-Juli-works lines in backend screen text.

Scans the string literals (ast) of Session A's backend services for the removed phrases.
Docstrings are skipped; the allowlist holds only non-visible uses (note-matching rules).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from juli_backend.services.analytics_agent import tool_loop

ROOT = Path(__file__).resolve().parents[2]
SERVICES = ROOT / "backend" / "src" / "juli_backend" / "services"
DIRS = [
    SERVICES / "shopee_builder",
    SERVICES / "shopee_recommendations",
    SERVICES / "shop_diagnosis",
    SERVICES / "planned_changes",
    SERVICES / "optimize_product",
    SERVICES / "analytics_agent",  # Chat text (owner #151 on top of r4-chat)
    # tag 5 (live check 30/11): the Shopee dashboards' labels and the Excel files are screen
    # text too ("ước tính" under Biên on Luồng sản phẩm came from shopee_analytics)
    SERVICES / "shopee_analytics",
    SERVICES / "exports",
]
FILES = [SERVICES / "content_analysis" / "costs.py"]

BANNED = (
    "ước tính",
    "minh hoạ",
    "bằng AI",
    "Juli soạn",
    "Mô phỏng ·",
    "Juli không ước",
    "Mọi con số là",
)

_WRITER = "backend/src/juli_backend/services/analytics_agent/writer.py"
_MATRIX = "backend/src/juli_backend/services/shopee_analytics/matrix.py"
_TOOL_LOOP = "backend/src/juli_backend/services/analytics_agent/tool_loop.py"
#: (relative file, literal) pairs that are matched against, never shown: the Chat writer's
#: rewrite of the word in model text (`writer.no_estimate_word`), patterns and probe only
ALLOW: set[tuple[str, str]] = {
    (_WRITER, "ước tính"),
    (_WRITER, r"\bchưa ước tính được\b"),
    (_WRITER, r"\b(không|chưa|để) ước tính\b"),
    (_WRITER, r"\s*\(ước tính\)"),
    (_WRITER, r"\bước tính\b"),
    # the margin basis key: the screens compare against it and never print it
    # (apps/demo/src/lib/shopee-analytics/margin-basis.ts)
    (_MATRIX, "ước tính"),
    # the Chat tool loop's system prompt tells the model "không ước tính"; the seller never sees it
    (_TOOL_LOOP, tool_loop.SYSTEM),
}
#: a phrase as whole words: "kỳ trước tính" holds the letters of "ước tính" but not the word
_PATTERNS = {p: re.compile(rf"(?<!\w){re.escape(p.casefold())}(?!\w)") for p in BANNED}


def _docstring_nodes(tree: ast.AST) -> set[int]:
    out: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                out.add(id(body[0].value))
    return out


def _scan_source(rel: str, source: str) -> list[str]:
    tree = ast.parse(source)
    skip = _docstring_nodes(tree)
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            for phrase in BANNED:
                if (
                    _PATTERNS[phrase].search(node.value.casefold())
                    and (rel, node.value) not in ALLOW
                ):
                    hits.append(f"{rel}:{node.lineno}: {phrase}")
    return hits


def _files() -> list[Path]:
    files = list(FILES)
    for d in DIRS:
        files += sorted(d.rglob("*.py"))
    return files


def _hits() -> list[str]:
    out: list[str] = []
    for p in _files():
        out += _scan_source(str(p.relative_to(ROOT)), p.read_text(encoding="utf-8"))
    return out


def test_scan_covers_the_owned_dirs():
    names = {p.name for p in _files()}
    assert {
        "reasons.py",
        "result_store.py",
        "render.py",
        "costs.py",
        "step4.py",
        "blocks.py",
        "matrix.py",
        "ke_hoach_xlsx.py",
    } <= names


def test_the_scan_catches_a_reintroduced_phrase():
    assert _scan_source("x.py", 'NOTE = "Chưa ước tính được"\n')
    assert _scan_source("x.py", 'X = "Phân tích bằng AI"\n')
    assert not _scan_source("x.py", '"""ước tính in a docstring"""\nX = "—"\n')
    assert not _scan_source("x.py", 'X = "khi kỳ trước tính kênh khác"\n')  # "trước tính"
    assert _scan_source("x.py", 'X = "Biên (ước tính)"\n')


def test_no_banned_wording_in_backend_screen_text():
    hits = _hits()
    assert hits == [], "\n".join(hits)
