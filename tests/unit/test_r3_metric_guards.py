"""R3 metric guards (R3-guards-meta): the Vietnamese copy, the entity table, one definition."""

from __future__ import annotations

import ast
import importlib.util
import re
from collections import Counter
from pathlib import Path

from juli_backend.services.metrics.copy_vi import COPY_VI
from juli_backend.services.metrics.entities import ENTITIES, ID_FIELDS, entity
from juli_backend.services.metrics.registry import METRICS, Platform
from tests.unit.test_registry_single_source import registry_ratios, scan_ratios

# -- B1: Vietnamese copy (D580, D604) -----------------------------------------------------------


def test_every_metric_has_nonempty_vi_copy() -> None:
    empty = sorted(
        m.id
        for m in METRICS.values()
        if not (
            m.short_vi.strip()
            and m.formula_text.strip()
            and m.aliases_vi
            and all(a.strip() for a in m.aliases_vi)
        )
    )
    assert empty == []
    assert len(METRICS) == 120


def test_copy_ids_equal_metric_ids() -> None:
    assert set(COPY_VI) == set(METRICS)


# -- B2: the two Q233 labels --------------------------------------------------------------------


def test_q233_labels() -> None:
    assert METRICS["clicks"].label_vi == "Lượt nhấp"
    assert METRICS["flash_sale_product_units"].label_vi == "Số lượng bán sản phẩm Flash Sale"


# -- B3: the entity table -----------------------------------------------------------------------


def test_every_metric_level_has_an_entity_row() -> None:
    unresolved = sorted(
        (m.id, level.value, platform.value)
        for m in METRICS.values()
        for level in m.levels
        for platform in Platform
        if entity(platform, level) is None
    )
    assert unresolved == []
    assert all(m.levels for m in METRICS.values())


def test_every_metric_source_platform_has_an_entity_row() -> None:
    unresolved = sorted(
        (m.id, platform.value, level.value)
        for m in METRICS.values()
        for platform in m.sources
        for level in m.levels
        if entity(platform, level) is None
    )
    assert unresolved == []
    assert {row.id_field for row in ENTITIES} == set(ID_FIELDS.values())


# -- B4: one definition (Q216): SQL, Excel exporters, generated TS ------------------------------

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "backend" / "src" / "juli_backend"
EXPORTERS = ("report_calc", "tong_quan_xlsx", "ke_hoach_xlsx", "profit_bridge", "collect", "sku")
EXPORT_DIR = "domains/exports/services"

#: .sql outside migrations that may hold a metric ratio: tooling for the owner, not product code
SQL_EXEMPT = frozenset(
    {
        "fasttrack/contracts/p100-owner-checks.sql",  # owner check queries, not shipped
        "fasttrack/contracts/p100-owner-checks-editor.sql",  # owner check queries, not shipped
    }
)
_SKIP_DIRS = frozenset({".git", ".worktrees", "node_modules", ".venv", "migrations", "versions"})

#: today's second definitions in the Excel exporters, per file and metric ("unattributed" =
#: a written ratio formula whose cells name no registry pair, e.g. a share of a column). R4
#: (w4-r4 t3) moves the exporters onto the registry and empties this; rows only shrink, and a
#: count that no longer matches fails as stale. Kinds: a written Excel ratio formula string
#: ("=IFERROR(B5/B9, ..)") and a hand-divided registry ratio (scan_ratios).
ALLOWED_EXPORTER_DEFS: dict[tuple[str, str], int] = {
    ("ke_hoach_xlsx", "unattributed"): 3,
    ("tong_quan_xlsx", "aov"): 3,
    ("tong_quan_xlsx", "roi"): 3,
    ("tong_quan_xlsx", "unattributed"): 24,
}


def sql_definitions(root: Path = REPO) -> list[str]:
    """.sql files (not migrations, not exempt) that divide one registry id by another."""
    pairs = sorted(registry_ratios())
    found: list[str] = []
    for path in sorted(root.rglob("*.sql")):
        rel = path.relative_to(root)
        if _SKIP_DIRS & set(rel.parts) or rel.as_posix() in SQL_EXEMPT:
            continue
        text = path.read_text(encoding="utf-8", errors="replace").lower()
        for num, den in pairs:
            pattern = rf"\b{re.escape(num)}\b\)*\s*/\s*(?:nullif\(\s*)?\b{re.escape(den)}\b"
            if re.search(pattern, text):
                found.append(f"{rel.as_posix()}: {num}/{den}")
    return found


def _formula_text(node: ast.expr) -> tuple[str, set[str]] | None:
    """(text with holes for the f-string parts, string keys used inside them), or None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, set()
    if isinstance(node, ast.JoinedStr):
        text, keys = "", set()
        for part in node.values:
            if isinstance(part, ast.Constant):
                text += str(part.value)
            else:
                text += "{}"
                keys |= {
                    n.value
                    for n in ast.walk(part)
                    if isinstance(n, ast.Constant) and isinstance(n.value, str)
                }
        return text, keys
    return None


def exporter_definitions(src: Path = SRC) -> Counter[tuple[str, str]]:
    """(exporter, metric id or "unattributed") -> written Excel ratio formulas + hand ratios."""
    ratios = registry_ratios()
    found: Counter[tuple[str, str]] = Counter()
    for name in EXPORTERS:
        path = src / EXPORT_DIR / f"{name}.py"
        if not path.is_file():
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            got = _formula_text(node) if isinstance(node, ast.Constant | ast.JoinedStr) else None
            if got is None or not got[0].startswith("=") or "/" not in got[0]:
                continue
            ids = sorted(
                {m for (num, den), ms in ratios.items() if {num, den} <= got[1] for m in ms}
            )
            found[(name, ids[0] if ids else "unattributed")] += 1
    for (rel, ratio), count in scan_ratios(src).items():
        if rel.startswith(f"{EXPORT_DIR}/") and Path(rel).stem in EXPORTERS:
            found[(Path(rel).stem, ratio)] += count
    return found


def generated_ts_matches_generator() -> bool:
    spec = importlib.util.spec_from_file_location(
        "gen_metric_contract_guard", REPO / "scripts/gen_metric_contract.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.OUT.read_text(encoding="utf-8") == mod.render()


def test_no_metric_defined_in_sql_outside_migrations() -> None:
    assert sql_definitions() == []
    assert all((REPO / rel).is_file() for rel in SQL_EXEMPT)


def test_sql_guard_flags_a_second_definition(tmp_path: Path) -> None:
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "aov.sql").write_text(
        "SELECT SUM(gmv) / NULLIF(orders, 0) FROM t", encoding="utf-8"
    )
    (tmp_path / "migrations").mkdir()
    (tmp_path / "migrations" / "m.sql").write_text("SELECT gmv / orders", encoding="utf-8")
    assert sql_definitions(tmp_path) == ["reports/aov.sql: gmv/orders"]


def test_excel_exporters_define_no_metric_beyond_the_allowlist() -> None:
    found = exporter_definitions()
    new = {
        k: n - ALLOWED_EXPORTER_DEFS.get(k, 0)
        for k, n in found.items()
        if n > ALLOWED_EXPORTER_DEFS.get(k, 0)
    }
    assert not new, (
        f"a registry metric is defined again in an Excel exporter: {sorted(new.items())}"
    )
    stale = {
        k: n - found.get(k, 0) for k, n in ALLOWED_EXPORTER_DEFS.items() if n > found.get(k, 0)
    }
    assert not stale, (
        f"fixed: lower or delete these allowlist rows (shrink only): {sorted(stale.items())}"
    )
    assert all(count >= 1 for count in ALLOWED_EXPORTER_DEFS.values())


def test_exporter_guard_flags_a_second_definition(tmp_path: Path) -> None:
    folder = tmp_path / EXPORT_DIR
    folder.mkdir(parents=True)
    (folder / "sku.py").write_text(
        "def f(r, OV):\n"
        "    return f'=IFERROR(B{r}/B{r},\"\")', f\"=B{OV['gmv']}/B{OV['orders']}\"\n",
        encoding="utf-8",
    )
    assert exporter_definitions(tmp_path) == Counter(
        {("sku", "unattributed"): 1, ("sku", "aov"): 1}
    )


def test_generated_ts_equals_the_generator_output() -> None:
    assert generated_ts_matches_generator()
