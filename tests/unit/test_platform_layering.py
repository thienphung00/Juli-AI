"""Platform layering guard (grill G10(5), rule R9): feature code does not branch on a platform name.

Platform components (shopee, tiktok, connector) own adapters; feature components
(``layer = "feature"`` in fasttrack/components.toml: cards, chat, forecast, jobs, market) read
canonical tables, the metric registry and ``can(platform, capability)``. In a feature component,
no comparison may use a platform name: ``platform == "shopee"``, ``!= "tiktok"``,
``in ("shopee", ...)``, a ``match`` case, or a module constant that holds one (``PLATFORM``,
``CARD_PLATFORMS``). The platform names are the rows of ``services/capabilities/registry.py``.

Known branches are the ALLOWED rows below, an exact count per file. A new branch fails the test;
a row whose branch was removed fails as stale, so the list only shrinks. When you remove a branch,
delete or lower its row here.
"""

from __future__ import annotations

import ast
import importlib.util
import re
import subprocess
import sys
import textwrap
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from juli_backend.services.capabilities import registry as cap_registry

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "fasttrack_components", REPO / "fasttrack" / "components.py"
)
comp = sys.modules.get("fasttrack_components") or importlib.util.module_from_spec(_spec)
if "fasttrack_components" not in sys.modules:
    sys.modules["fasttrack_components"] = comp
    _spec.loader.exec_module(comp)

SRC = "backend/src/juli_backend/"
PLATFORMS = frozenset(cap_registry._ROWS)  # the platforms the capability registry declares
_CMP_OPS = (ast.Eq, ast.NotEq, ast.In, ast.NotIn, ast.Is, ast.IsNot)

FIX_HINT = (
    "A feature component branches on a platform name. Read the value from the canonical tables / "
    "registry, or ask services/capabilities `can(platform, capability)`; platform-specific code "
    "belongs in the platform component (shopee, tiktok, connector). If a branch was removed, lower "
    "or delete its row in tests/unit/test_platform_layering.py. Rows may only shrink."
)


@dataclass(frozen=True)
class Allow:
    file: str  # under backend/src/juli_backend/
    count: int  # exact number of platform comparisons in the file
    why: str


ALLOWED = (
    Allow("services/action_cards/optimize_product_cards.py", 1, "diagnosis source tag 'tiktok'"),
    Allow(
        "services/analytics_agent/engine.py", 4, "Chat: platform gate, CARD_PLATFORMS, TikTok label"
    ),
    Allow("services/analytics_agent/labels.py", 1, "label table chosen by platform"),
    Allow("services/card_change_verification.py", 1, "verification for Shopee only (PLATFORM)"),
    Allow("services/card_events/verification.py", 8, "canonical-table filters pinned to PLATFORM"),
    Allow("services/demo_decisions/card_view.py", 1, "diagnosis entry source tag 'tiktok'"),
)


# ---- scanner --------------------------------------------------------------------------------

_CONST_ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*(?::[^=\n]+)?=\s*(.*)$", re.M)


def platform_constants(sources: list[str]) -> frozenset[str]:
    """Names of module-level constants whose value holds a platform name."""
    names: set[str] = set()
    pat = re.compile(
        "|".join(re.escape(f'"{p}"') + "|" + re.escape(f"'{p}'") for p in sorted(PLATFORMS))
    )
    for src in sources:
        for m in _CONST_ASSIGN.finditer(src):
            if m.group(1).isupper() or m.group(1).lstrip("_").isupper():
                if pat.search(m.group(2)):
                    names.add(m.group(1))
    return frozenset(names)


def _literal_platform(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and node.value.lower() in PLATFORMS
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return any(_literal_platform(e) for e in node.elts)
    return False


def count_platform_comparisons(source: str, consts: frozenset[str]) -> int:
    """Number of comparisons (and match cases) that use a platform name or a platform constant."""
    tree = ast.parse(source)
    total = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and any(isinstance(op, _CMP_OPS) for op in node.ops):
            for operand in [node.left, *node.comparators]:
                if (
                    _literal_platform(operand)
                    or (isinstance(operand, ast.Name) and operand.id in consts)
                    or (isinstance(operand, ast.Attribute) and operand.attr in consts)
                ):
                    total += 1
                    break
        elif isinstance(node, ast.MatchValue) and _literal_platform(node.value):
            total += 1
    return total


def feature_files(comps, tracked: list[str]) -> list[str]:
    out = []
    for path in tracked:
        if path.startswith(SRC) and path.endswith(".py"):
            owner = comp.component_of(path, comps)
            if owner and comps[owner].layer == "feature":
                out.append(path)
    return out


def scan(root: Path, comps, tracked: list[str]) -> Counter[str]:
    """File (under juli_backend/) -> number of platform comparisons, feature components only."""
    backend = [p for p in tracked if p.startswith(SRC) and p.endswith(".py")]
    consts = platform_constants([(root / p).read_text(encoding="utf-8") for p in backend])
    found: Counter[str] = Counter()
    for path in feature_files(comps, tracked):
        n = count_platform_comparisons((root / path).read_text(encoding="utf-8"), consts)
        if n:
            found[path[len(SRC) :]] = n
    return found


# ---- tests ----------------------------------------------------------------------------------


def _tracked() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout
    return sorted(p for p in out.split("\0") if p and (REPO / p).exists())


def test_platform_names_come_from_the_capability_registry():
    assert PLATFORMS == {"shopee", "tiktok"}


def test_feature_components_do_not_branch_on_a_platform_name():
    comps = comp.load_components(REPO)
    found = scan(REPO, comps, _tracked())
    allowed = {a.file: a.count for a in ALLOWED}
    new = {f: (n, allowed.get(f, 0)) for f, n in found.items() if n > allowed.get(f, 0)}
    stale = {f: (found.get(f, 0), n) for f, n in allowed.items() if found.get(f, 0) < n}
    assert new == {}, f"{FIX_HINT}\n(file: (found, allowed)) {new}"
    assert stale == {}, f"allowlist rows whose branch is gone, delete or lower them: {stale}"
    assert dict(found) == allowed
    assert sum(found.values()) == 16


def test_allowlist_rows_are_unique_positive_and_in_feature_components():
    comps = comp.load_components(REPO)
    files = [a.file for a in ALLOWED]
    assert len(files) == len(set(files))
    for a in ALLOWED:
        assert a.count > 0, a.file
        assert a.why.strip() != "", a.file
        owner = comp.component_of(SRC + a.file, comps)
        assert owner is not None and comps[owner].layer == "feature", a.file


def test_feature_list_is_read_from_components_toml():
    comps = comp.load_components(REPO)
    assert sorted(n for n, c in comps.items() if c.layer == "feature") == [
        "cards",
        "chat",
        "forecast",
        "jobs",
        "market",
    ]


# ---- the scanner itself (a planted branch must be caught) ---------------------------------

NO_CONSTS: frozenset[str] = frozenset()


def _n(code: str, consts: frozenset[str] = NO_CONSTS) -> int:
    return count_platform_comparisons(textwrap.dedent(code), consts)


def test_scanner_catches_each_comparison_form():
    assert _n('x = platform == "shopee"\n') == 1
    assert _n('x = platform != "tiktok"\n') == 1
    assert _n('x = "shopee" == platform\n') == 1
    assert _n('x = platform in ("shopee", "tiktok")\n') == 1
    assert _n('x = platform not in {"tiktok"}\n') == 1
    assert _n('x = row.platform == "Shopee"\n') == 1
    assert _n('match p:\n    case "tiktok":\n        pass\n') == 1
    assert _n("x = platform == PLATFORM\n", frozenset({"PLATFORM"})) == 1
    assert _n("x = shop.platform in CARD_PLATFORMS\n", frozenset({"CARD_PLATFORMS"})) == 1
    assert _n("x = platform == mod.PLATFORM\n", frozenset({"PLATFORM"})) == 1
    two = 'if platform == "shopee":\n    pass\nelif platform == "tiktok":\n    pass\n'
    assert _n(two) == 2


def test_scanner_catches_identity_comparisons():
    assert _n('x = platform is "shopee"\n') == 1
    assert _n('x = platform is not "tiktok"\n') == 1
    assert _n("x = shop.platform is PLATFORM\n", frozenset({"PLATFORM"})) == 1
    assert _n("x = platform is not mod.PLATFORM\n", frozenset({"PLATFORM"})) == 1
    assert _n("x = platform is None\n") == 0


def test_scanner_ignores_what_is_not_a_platform_branch():
    assert _n('x = can(platform, "read_orders")\n') == 0
    assert _n('x = {"shopee": 1}\n') == 0
    assert _n("x = platform == other\n") == 0
    assert _n('x = status == "ok"\n') == 0
    assert _n('x = platform < "shopee"\n') == 0
    assert _n("x = platform in supported\n") == 0
    assert _n('LABEL = "shopee"\n') == 0
    assert _n('x = platform == "lazada"\n') == 0


def test_platform_constants_are_found_by_name():
    src = (
        'PLATFORM = "shopee"\n'
        'CARD_PLATFORMS = ("shopee",)\n'
        'OTHER: tuple[str, ...] = ("shopee", "tiktok")\n'
        'lower = "shopee"\n'
        "LIMIT = 5\n"
    )
    assert platform_constants([src]) == {"PLATFORM", "CARD_PLATFORMS", "OTHER"}


def test_a_planted_branch_in_a_feature_component_is_reported(tmp_path):
    (tmp_path / "fasttrack").mkdir()
    toml = (
        '[component.cards]\nlayer = "feature"\npaths = ["' + SRC + 'services/cards/**"]\n'
        '[component.shopee]\nlayer = "platform"\npaths = ["' + SRC + 'services/shopee/**"]\n'
    )
    (tmp_path / "fasttrack" / "components.toml").write_text(toml, encoding="utf-8")
    feat = tmp_path / SRC / "services" / "cards"
    plat = tmp_path / SRC / "services" / "shopee"
    feat.mkdir(parents=True)
    plat.mkdir(parents=True)
    (feat / "clean.py").write_text(
        'def f(p):\n    return can(p, "read_orders")\n', encoding="utf-8"
    )
    (feat / "bad.py").write_text(
        'def f(p):\n    return 1 if p == "shopee" else 2\n', encoding="utf-8"
    )
    (plat / "adapter.py").write_text('def g(p):\n    return p == "shopee"\n', encoding="utf-8")
    tracked = [
        SRC + "services/cards/clean.py",
        SRC + "services/cards/bad.py",
        SRC + "services/shopee/adapter.py",
    ]
    found = scan(tmp_path, comp.load_components(tmp_path), tracked)
    assert dict(found) == {"services/cards/bad.py": 1}
