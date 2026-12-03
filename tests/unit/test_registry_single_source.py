"""One formula, one place: a registry metric must not be re-computed outside the registry."

Owner decisions #311/#312 (2026-12-03): data flows Shopee -> Connector -> DB -> registry ->
tools/calculation -> every component, and every metric formula and constant lives only in
services/metrics/registry.py. This test reads the registry itself (no hand-copied id list) and
scans backend/src/juli_backend with ast (no DB, no imports of the scanned code).

What it detects
  * a division a / b or safe_div(a, b) (any callee with div in its name) whose
    numerator and denominator leaf names are the operands of a div formula in METRICS
    (gmv/orders is AOV, profit/net_revenue_known is the margin, ...); a leaf is a name,
    an attribute, a string subscript or .get("x"); a source field of a metric that no other
    id shares (buyer_paid for net_revenue) counts as that id;
  * a *LEAD*/*COVER* ..._DAYS constant or default equal to the registry PARAMS value.

Known violations are the explicit ALLOWED_RATIOS / ALLOWED_CONSTANTS rows below, each with
the item number of fasttrack-notes/2026-12-03/pipeline-order-audit.md section 3 (the rows were
counted by this scan; the audit lists files, the scan finds more). The match is exact: a NEW use
fails, and a row whose violation was fixed fails as stale, so the list can only shrink.
"""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from juli_backend.services.metrics.registry import METRICS, PARAMS

SRC = Path(__file__).resolve().parents[2] / "backend" / "src" / "juli_backend"
EXEMPT_PREFIX = "services/metrics/"
_PASS_THROUGH = frozenset({"Decimal", "float", "int", "abs", "_d", "D"})

FIX_HINT = (
    "A registry metric is computed outside the registry. Fix it: read the value through "
    "services/metrics (see services/analytics_agent/registry_reads.py and "
    "services/shopee_profit/ladder.py for how to evaluate a metric id), do not divide again. "
    "If the violation was removed, delete its row from the allowlist in "
    "tests/unit/test_registry_single_source.py. Rows may only be removed, never added."
)


@dataclass(frozen=True)
class Allow:
    """A known violation: file (under juli_backend/), ratio "num/den", exact count, audit item."""

    file: str
    ratio: str
    count: int
    item: int
    reason: str


@dataclass(frozen=True)
class AllowConst:
    file: str
    name: str
    item: int
    reason: str


# The 'item' is the section-3 rank of the audit: 2 Excel goal margin, 3 three margin
# implementations (and exports re-deriving them), 4 measurement reads tables / own resolver,
# 8 duplicate ratios in tools and builders, 9 stock constants.
ALLOWED_RATIOS: tuple[Allow, ...] = (
    Allow("services/action_cards/group_design.py", "orders/clicks", 1, 8, "CTOR by hand"),
    Allow("services/content_cards/measurement.py", "orders/clicks", 1, 8, "CTOR by hand"),
    Allow("services/content_cards/poll.py", "orders/clicks", 1, 8, "CTOR by hand"),
    Allow("services/forecast/triggers.py", "clicks/views", 1, 8, "CTR by hand"),
    Allow("services/forecast/triggers.py", "gmv/orders", 1, 8, "AOV by hand"),
    Allow("services/forecast/triggers.py", "orders/clicks", 1, 8, "CTOR by hand"),
    Allow("services/optimize_product/forecast.py", "gmv/orders", 1, 8, "AOV by hand"),
    Allow("services/optimize_product/forecast.py", "orders/clicks", 1, 8, "CTOR by hand"),
    Allow("services/optimize_product/volatility.py", "gmv/orders", 2, 8, "AOV by hand"),
    Allow("services/optimize_product/volatility.py", "orders/clicks", 2, 8, "CTOR by hand"),
    Allow("services/shopee_analytics/channel_split.py", "clicks/views", 3, 8, "CTR by hand"),
    Allow("services/shopee_analytics/channel_split.py", "gmv/orders", 3, 8, "AOV by hand"),
    Allow("services/shopee_analytics/channel_split.py", "orders/clicks", 3, 8, "CTOR by hand"),
    Allow("services/shopee_analytics/critical.py", "clicks/views", 3, 8, "CTR by hand"),
    Allow("services/shopee_analytics/critical.py", "gmv/orders", 3, 8, "AOV by hand"),
    Allow("services/shopee_analytics/critical.py", "orders/clicks", 4, 8, "CTOR by hand"),
    Allow("services/shopee_analytics/forecast_base.py", "clicks/views", 1, 8, "CTR by hand"),
    Allow("services/shopee_analytics/forecast_base.py", "orders/clicks", 1, 8, "CTOR by hand"),
    Allow("services/shopee_analytics/funnel.py", "clicks/views", 1, 8, "CTR by hand"),
    Allow("services/shopee_analytics/funnel.py", "orders/clicks", 1, 8, "CTOR by hand"),
    Allow("services/shopee_analytics/kol.py", "orders/clicks", 1, 8, "CTOR by hand"),
    Allow("services/shopee_analytics/metric_view.py", "clicks/views", 1, 3, "CTR by hand"),
    Allow("services/shopee_analytics/metric_view.py", "gmv/orders", 1, 3, "AOV by hand"),
    Allow("services/shopee_analytics/metric_view.py", "orders/clicks", 1, 3, "CTOR by hand"),
    Allow("services/shopee_analytics/metrics.py", "clicks/views", 1, 3, "CTR by hand"),
    Allow("services/shopee_analytics/metrics.py", "gmv/orders", 1, 3, "AOV by hand"),
    Allow("services/shopee_analytics/metrics.py", "orders/clicks", 1, 3, "CTOR by hand"),
    Allow("services/shopee_analytics/product.py", "clicks/views", 1, 8, "CTR by hand"),
    Allow("services/shopee_analytics/rankings.py", "clicks/views", 1, 8, "CTR by hand"),
    Allow("services/shopee_analytics/rankings.py", "orders/clicks", 1, 8, "CTOR by hand"),
    Allow("services/shopee_analytics/tiktok_days.py", "gmv/orders", 1, 8, "AOV by hand"),
    Allow("services/shopee_builder/engine/contract.py", "clicks/views", 1, 8, "CTR by hand"),
    Allow("services/shopee_builder/engine/contract.py", "gmv/orders", 1, 8, "AOV by hand"),
    Allow("services/shopee_builder/engine/contract.py", "orders/clicks", 1, 8, "CTOR by hand"),
    Allow("services/shopee_builder/engine/wire.py", "clicks/views", 1, 8, "CTR by hand"),
    Allow("services/shopee_builder/engine/wire.py", "gmv/orders", 1, 8, "AOV by hand"),
    Allow("services/shopee_builder/engine/wire.py", "orders/clicks", 1, 8, "CTOR by hand"),
    Allow(
        "services/shopee_builder/engine_families/ads_edit.py", "orders/clicks", 1, 8, "CTOR by hand"
    ),
    Allow(
        "services/shopee_builder/engine_families/families.py", "clicks/views", 1, 8, "CTR by hand"
    ),
    Allow("services/shopee_builder/engine_families/families.py", "gmv/orders", 1, 8, "AOV by hand"),
    Allow(
        "services/shopee_builder/engine_families/families.py", "orders/clicks", 1, 8, "CTOR by hand"
    ),
    Allow(
        "services/shopee_builder/engine_families/integrate.py", "clicks/views", 2, 8, "CTR by hand"
    ),
    Allow(
        "services/shopee_builder/engine_families/integrate.py", "gmv/orders", 2, 8, "AOV by hand"
    ),
    Allow(
        "services/shopee_builder/engine_families/integrate.py",
        "orders/clicks",
        2,
        8,
        "CTOR by hand",
    ),
    Allow(
        "services/shopee_builder/engine_families/measure.py", "clicks/views", 1, 8, "CTR by hand"
    ),
    Allow("services/shopee_builder/engine_families/measure.py", "gmv/orders", 3, 8, "AOV by hand"),
    Allow(
        "services/shopee_builder/engine_families/measure.py", "orders/clicks", 3, 8, "CTOR by hand"
    ),
    Allow("services/shopee_builder/picker_table.py", "orders/clicks", 1, 8, "CTOR by hand"),
    Allow("services/shopee_builder/service.py", "gmv/orders", 1, 8, "AOV by hand"),
    Allow("services/shopee_builder/traffic.py", "clicks/views", 1, 8, "CTR by hand"),
    Allow("services/shopee_builder/traffic.py", "orders/clicks", 1, 8, "CTOR by hand"),
    Allow("services/shopee_profit/five_numbers.py", "gmv/orders", 2, 8, "AOV by hand"),
    Allow("services/shopee_profit/flows.py", "clicks/views", 1, 8, "CTR by hand"),
    Allow("services/shopee_profit/flows.py", "orders/clicks", 1, 8, "CTOR by hand"),
    Allow("services/shopee_profit/sources.py", "gmv/orders", 1, 8, "AOV by hand"),
    Allow("services/shopee_profit/whatif.py", "gmv/orders", 1, 8, "AOV by hand"),
    Allow(
        "services/shopee_recommendations/bundle_tiers.py",
        "contribution/net_revenue_known",
        1,
        3,
        "margin by hand (found by net_revenue denominator rule)",
    ),
    Allow("services/shopee_recommendations/cards.py", "gmv/orders", 1, 8, "AOV by hand"),
    Allow("services/shopee_recommendations/forecast.py", "gmv/orders", 1, 8, "AOV by hand"),
    Allow(
        "services/shopee_recommendations/forecast.py",
        "profit/net_revenue_known",
        1,
        3,
        "net margin by hand (found by net_revenue denominator rule)",
    ),
    Allow("services/shopee_recommendations/manual.py", "gmv/orders", 1, 8, "AOV by hand"),
    Allow("services/shopee_recommendations/measure.py", "clicks/views", 1, 4, "CTR by hand"),
    Allow("services/shopee_recommendations/measure.py", "gmv/orders", 1, 4, "AOV by hand"),
    Allow("services/shopee_recommendations/measure.py", "orders/clicks", 1, 4, "CTOR by hand"),
    Allow("services/shopee_recommendations/no_order_prior.py", "gmv/orders", 1, 8, "AOV by hand"),
    Allow("services/shopee_recommendations/plan.py", "clicks/views", 1, 8, "CTR by hand"),
    Allow("services/shopee_recommendations/plan.py", "orders/clicks", 1, 8, "CTOR by hand"),
    Allow("services/shopee_recommendations/plan_aggregate.py", "clicks/views", 2, 8, "CTR by hand"),
    Allow("services/shopee_recommendations/plan_aggregate.py", "gmv/orders", 6, 8, "AOV by hand"),
    Allow(
        "services/shopee_recommendations/plan_aggregate.py", "orders/clicks", 2, 8, "CTOR by hand"
    ),
    Allow("services/shopee_recommendations/plan_base.py", "gmv/orders", 1, 8, "AOV by hand"),
    Allow("services/shopee_recommendations/result_store.py", "clicks/views", 1, 8, "CTR by hand"),
    Allow("services/shopee_recommendations/result_store.py", "gmv/orders", 1, 8, "AOV by hand"),
    Allow("services/shopee_recommendations/result_store.py", "orders/clicks", 1, 8, "CTOR by hand"),
    Allow("services/shopee_recommendations/running.py", "gmv/orders", 1, 4, "AOV by hand"),
)

ALLOWED_CONSTANTS: tuple[AllowConst, ...] = (
    AllowConst("services/exports/report_calc.py", "LEAD_DAYS", 9, "stock lead time beside PARAMS"),
    AllowConst(
        "services/exports/report_calc.py", "COVER_DAYS", 9, "stock cover days beside PARAMS"
    ),
)


def registry_ratios() -> dict[tuple[str, str], set[str]]:
    """(numerator id, denominator id) -> metric ids, from every div of two bare ids."""
    out: dict[tuple[str, str], set[str]] = {}

    def walk(expr: object, metric_id: str) -> None:
        if not isinstance(expr, tuple):
            return
        if (
            len(expr) == 3
            and expr[0] == "div"
            and isinstance(expr[1], str)
            and isinstance(expr[2], str)
        ):
            out.setdefault((expr[1], expr[2]), set()).add(metric_id)
        for part in expr[1:]:
            walk(part, metric_id)

    for metric in METRICS.values():
        walk(metric.formula, metric.id)
    return out


def source_aliases() -> dict[str, str]:
    """Source field names that belong to exactly one metric and are not a metric id themselves."""
    owners: dict[str, set[str]] = {}
    for metric in METRICS.values():
        for spec in metric.sources.values():
            if spec.field and spec.field != metric.id and spec.field not in METRICS:
                owners.setdefault(spec.field, set()).add(metric.id)
    return {field: next(iter(ids)) for field, ids in owners.items() if len(ids) == 1}


def _is_number(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, int | float)
        and not isinstance(node.value, bool)
    )


def _leaf(node: ast.expr) -> str | None:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        # 100 * a / b and a * 100 / b: a numeric scale factor does not change what is divided.
        if _is_number(node.left):
            return _leaf(node.right)
        if _is_number(node.right):
            return _leaf(node.left)
        return None
    if (
        isinstance(node, ast.Call)
        and len(node.args) == 1
        and isinstance(node.func, ast.Name)
        and node.func.id in _PASS_THROUGH
    ):
        return _leaf(node.args[0])
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.slice, ast.Constant)
        and isinstance(node.slice.value, str)
    ):
        return node.slice.value
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and node.args
        and isinstance(node.args[0], ast.Constant)
    ):
        return str(node.args[0].value)
    return None


def _norm(name: str | None, aliases: dict[str, str]) -> str | None:
    if name is None:
        return None
    low = name.lstrip("_").lower()
    return aliases.get(low, low)


def _divisions(tree: ast.AST) -> Iterator[tuple[ast.expr, ast.expr]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            yield node.left, node.right
        elif isinstance(node, ast.Call) and len(node.args) >= 2:
            callee = getattr(node.func, "id", None) or getattr(node.func, "attr", "")
            if "div" in str(callee).lower():
                yield node.args[0], node.args[1]


_PARSED: dict[Path, tuple[int, ast.Module]] = {}


def _parse(path: Path) -> ast.Module:
    """Parse a source file once per session (keyed by mtime so edited temp files re-parse)."""
    stamp = path.stat().st_mtime_ns
    hit = _PARSED.get(path)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    tree = ast.parse(path.read_text(encoding="utf-8"))
    _PARSED[path] = (stamp, tree)
    return tree


def scan_ratios(src: Path = SRC) -> Counter[tuple[str, str]]:
    """(file, "num/den") -> how many times a registry ratio is divided by hand in that file."""
    ratios = registry_ratios()
    aliases = source_aliases()
    found: Counter[tuple[str, str]] = Counter()
    for path in sorted(src.rglob("*.py")):
        rel = path.relative_to(src).as_posix()
        if rel.startswith(EXEMPT_PREFIX):
            continue
        for num, den in _divisions(_parse(path)):
            n, d = _norm(_leaf(num), aliases), _norm(_leaf(den), aliases)
            if n is not None and d == "net_revenue" and (n, d) not in ratios:
                d = "net_revenue_known"  # plain net_revenue is the same denominator
            if n is not None and d is not None and (n, d) in ratios:
                found[(rel, f"{n}/{d}")] += 1
    return found


def _assignments(tree: ast.AST) -> Iterator[tuple[str, ast.expr, int]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                name = _leaf(target)
                if name:
                    yield name, node.value, node.lineno
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            name = _leaf(node.target)
            if name:
                yield name, node.value, node.lineno
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            args = node.args
            positional = args.posonlyargs + args.args
            for arg, default in zip(
                positional[len(positional) - len(args.defaults) :], args.defaults
            ):
                yield arg.arg, default, node.lineno
            for arg, kw_default in zip(args.kwonlyargs, args.kw_defaults):
                if kw_default is not None:
                    yield arg.arg, kw_default, node.lineno


def scan_constants(src: Path = SRC) -> set[tuple[str, str]]:
    """(file, name) of every *lead*/*cover* *day* number equal to a PARAMS default."""
    tokens = {key.split("_")[0]: float(value) for key, value in PARAMS.items()}
    found: set[tuple[str, str]] = set()
    for path in sorted(src.rglob("*.py")):
        rel = path.relative_to(src).as_posix()
        if rel.startswith(EXEMPT_PREFIX):
            continue
        for name, value, _line in _assignments(_parse(path)):
            if not (isinstance(value, ast.Constant) and isinstance(value.value, int | float)):
                continue
            low = name.lower()
            for token, param in tokens.items():
                if token in low and "day" in low and float(value.value) == param:
                    found.add((rel, name))
    return found


def test_registry_scan_reads_the_registry() -> None:
    ratios = registry_ratios()
    assert ("gmv", "orders") in ratios and "aov" in ratios[("gmv", "orders")]
    assert ("profit", "net_revenue_known") in ratios
    assert source_aliases()["buyer_paid"] == "net_revenue"
    assert {"lead_time_days", "cover_days"} <= set(PARAMS)


def test_scanner_flags_a_hand_written_ratio_and_constant(tmp_path: Path) -> None:
    (tmp_path / "services").mkdir()
    source = "\n".join(
        [
            "LEAD_DAYS = 7",
            "def f(m):",
            "    a = m.gmv / m.orders",
            "    b = safe_div(m.cogs, m.buyer_paid)",
            "    c = m.profit / m.net_revenue_known",
            "    return a, b, c",
        ]
    )
    (tmp_path / "services" / "bad.py").write_text(source, encoding="utf-8")
    assert scan_ratios(tmp_path) == Counter(
        {
            ("services/bad.py", "gmv/orders"): 1,
            ("services/bad.py", "cost_cogs/net_revenue"): 1,
            ("services/bad.py", "profit/net_revenue_known"): 1,
        }
    )
    assert scan_constants(tmp_path) == {("services/bad.py", "LEAD_DAYS")}


def _scan_source(tmp_path: Path, body: str) -> Counter[tuple[str, str]]:
    (tmp_path / "services").mkdir(exist_ok=True)
    (tmp_path / "services" / "m.py").write_text(body, encoding="utf-8")
    return scan_ratios(tmp_path)


def test_scanner_sees_a_percent_scaled_ratio(tmp_path: Path) -> None:
    body = "\n".join(
        [
            "def f(m):",
            "    a = 100 * m.profit / m.net_revenue_known",
            "    b = m.profit * 100 / m.net_revenue_known",
            "    c = m.profit / m.net_revenue_known * 100",
            "    return a, b, c",
        ]
    )
    assert _scan_source(tmp_path, body) == Counter(
        {("services/m.py", "profit/net_revenue_known"): 3}
    )


def test_scanner_treats_plain_net_revenue_as_the_known_denominator(tmp_path: Path) -> None:
    body = "def f(m):\n    return m.profit / m.net_revenue\n"
    assert _scan_source(tmp_path, body) == Counter(
        {("services/m.py", "profit/net_revenue_known"): 1}
    )


def test_scanner_ignores_unrelated_scaled_or_plain_divisions(tmp_path: Path) -> None:
    body = "\n".join(
        [
            "def f(m):",
            "    a = 100 * m.weight / m.height",
            "    b = m.profit * m.orders / m.net_revenue_known",
            "    c = m.profit / 100",
            "    d = True * m.profit / m.net_revenue_known",
            "    return a, b, c, d",
        ]
    )
    assert _scan_source(tmp_path, body) == Counter()


def test_no_new_registry_metric_computed_outside_the_registry() -> None:
    allowed = {(row.file, row.ratio): row.count for row in ALLOWED_RATIOS}
    found = scan_ratios()
    new = {key: n - allowed.get(key, 0) for key, n in found.items() if n > allowed.get(key, 0)}
    assert not new, f"{FIX_HINT} New hand-written registry ratios: {sorted(new.items())}"


def test_allowlist_has_no_stale_entries() -> None:
    allowed = {(row.file, row.ratio): row.count for row in ALLOWED_RATIOS}
    found = scan_ratios()
    stale = {key: n - found.get(key, 0) for key, n in allowed.items() if n > found.get(key, 0)}
    assert not stale, (
        "These allowlist rows are fixed (or over-counted); lower the count or delete the row so "
        f"the list only shrinks: {sorted(stale.items())}"
    )


def test_allowlist_rows_are_well_formed_and_unique() -> None:
    keys = [(row.file, row.ratio) for row in ALLOWED_RATIOS]
    assert len(keys) == len(set(keys))
    ratios = {f"{a}/{b}" for a, b in registry_ratios()}
    for row in ALLOWED_RATIOS:
        assert row.ratio in ratios, row
        assert row.count >= 1 and row.reason and 1 <= row.item <= 11, row
        assert (SRC / row.file).is_file(), row


def test_no_new_registry_constant_outside_the_registry() -> None:
    allowed = {(row.file, row.name) for row in ALLOWED_CONSTANTS}
    found = scan_constants()
    assert found <= allowed, (
        f"{FIX_HINT} New duplicated PARAMS constants: {sorted(found - allowed)}"
    )
    assert allowed <= found, f"Stale constant rows, delete them: {sorted(allowed - found)}"
    assert all(row.reason for row in ALLOWED_CONSTANTS)
