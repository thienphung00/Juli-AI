"""B10 (D432): Chat takes every metric ratio from `services/metrics`, never its own division.

An AST scan over `services/analytics_agent`: a division (`/`, `//`, a call named `*div*`) where
an operand names a metric (a registry metric / component id, or a word such as gmv, orders,
cost, profit) and the divisor is not a constant, a count of rows (`len(...)`) or a day count, is
a ratio Chat computed itself. Each one must route to the registry (`registry_reads`,
`metrics.compute.raw_value`) or stand in `ALLOWED` with the reason it is not a metric ratio, or
in `BLOCKED` when the registry has no metric for it yet (listed, not fixed here: the registry is
another component's). A stale entry fails too, so the lists stay exact.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from juli_backend.services.metrics.components import COMPONENTS
from juli_backend.services.metrics.registry import METRICS

ROOT = Path(__file__).resolve().parents[3] / "backend/src/juli_backend/services/analytics_agent"

#: words that make an operand a metric value (split on "_" so `known_gmv` counts)
METRIC_WORDS = frozenset(
    {
        "gmv",
        "orders",
        "units",
        "views",
        "clicks",
        "spend",
        "cost",
        "costs",
        "revenue",
        "profit",
        "aov",
        "roas",
        "commission",
        "cogs",
        "fees",
        "margin",
        "impressions",
        "buyers",
        "payout",
        "contribution",
    }
)
IDS = frozenset(METRICS) | frozenset(COMPONENTS)

#: (file, expression) -> why this division is not a metric ratio
ALLOWED: dict[tuple[str, str], str] = {
    # the cost chain's decomposition: each line's share of the CHANGE in cost (a delta share
    # for the "what moved the cost" sentence), not a metric of the window
    ("chains.py", "d / d_cost"): "delta share of a cost change",
    ("chains.py", "100 * d / d_cost"): "delta share of a cost change, in percent",
    ("chains.py", "max(same, key=abs) / d_cost"): "delta share of a cost change",
    ("chains.py", "sum(fol) / d_cost"): "delta share of a cost change",
    ("chains.py", "(q1 - q0) / d_cost"): "delta share of a cost change",
    ("chains.py", "100 * (q1 - q0) / d_cost"): "delta share of a cost change, in percent",
    # days with a source's views over the window's days: data coverage, not a metric
    (
        "lookup.py",
        "len({r['day'] for r in srows if bucket(r['source']) == s and r['views'] is not None}) / n",
    ): "day coverage of a source",
}

#: (file, expression) -> the registry metric that is missing; listed for the owner, not fixed
BLOCKED: dict[tuple[str, str], str] = {
    ("cards_service.py", "facts.profit_per_order / facts.aov_now"): (
        "profit rate per order value: no registry metric (profit per order / AOV)"
    ),
    ("data_service.py", "g['ppo_x_orders'] / g['ppo_orders']"): (
        "order-weighted profit per order: no registry metric"
    ),
    ("entities.py", "float(t['cost']) / known_gmv"): (
        "voucher cost / the voucher orders' GMV: registry cost_offers_pct is over net revenue"
    ),
    ("frames/blocks.py", "float(t['cost']) / float(t['gmv'])"): (
        "voucher cost / the voucher orders' GMV: registry cost_offers_pct is over net revenue"
    ),
    ("step4.py", "spend / own"): "ads cost per own order (CPA): no registry metric",
    ("step4.py", "-cost / margin_rate"): "break-even added basket: no registry metric",
}


def _names(node: ast.AST) -> list[str]:
    out: list[str] = []
    for x in ast.walk(node):
        if isinstance(x, ast.Name):
            out.append(x.id)
        elif isinstance(x, ast.Attribute):
            out.append(x.attr)
        elif isinstance(x, ast.Constant) and isinstance(x.value, str):
            out.append(x.value)
    return out


def _metricish(node: ast.AST) -> bool:
    for name in _names(node):
        low = name.lower()
        if low in IDS or set(re.split(r"[_\W]+", low)) & METRIC_WORDS:
            return True
    return False


def _plain_divisor(node: ast.AST) -> bool:
    """A constant, a row count or a day count: a mean or a scale, not a metric ratio."""
    src = ast.unparse(node)
    return isinstance(node, ast.Constant) or "len(" in src or "days" in src


def scan(root: Path = ROOT) -> list[tuple[str, str, int]]:
    """Every metric-on-metric division under `root`: (file, expression, line)."""
    found: list[tuple[str, str, int]] = []
    for f in sorted(root.rglob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            pair: tuple[ast.AST, ast.AST] | None = None
            if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.FloorDiv)):
                pair = (node.left, node.right)
            elif isinstance(node, ast.Call) and len(node.args) >= 2:
                fn = node.func
                name = (
                    fn.id
                    if isinstance(fn, ast.Name)
                    else fn.attr
                    if isinstance(fn, ast.Attribute)
                    else ""
                )
                if "div" in name.lower():
                    pair = (node.args[0], node.args[1])
            if pair is None or _plain_divisor(pair[1]):
                continue
            if _metricish(pair[0]) or _metricish(pair[1]):
                rel = f.relative_to(root).as_posix()
                found.append((rel, ast.unparse(node), node.lineno))
    return found


def test_no_metric_ratio_is_computed_in_analytics_agent() -> None:
    found = scan()
    print(f"{len(found)} metric divisions collected:")
    for rel, expr, line in found:
        print(f"  {rel}:{line}: {expr}")
    assert found, "the scan collected nothing: it is broken, not clean"
    keys = {(rel, expr) for rel, expr, _ in found}
    new = sorted(
        f"{rel}:{line}: {expr}"
        for rel, expr, line in found
        if (rel, expr) not in ALLOWED and (rel, expr) not in BLOCKED
    )
    assert not new, (
        "ratio computed in analytics_agent; take it from services/metrics "
        "(registry_reads / compute.raw_value):\n" + "\n".join(new)
    )
    stale = sorted(k for k in (*ALLOWED, *BLOCKED) if k not in keys)
    assert not stale, f"allowlist entries no longer found (remove them): {stale}"


def test_the_scan_catches_an_injected_ratio(tmp_path: Path) -> None:
    """Guard on the guard: a module dividing GMV by orders is caught; a mean over days is not."""
    (tmp_path / "bad.py").write_text(
        "def f(gmv, orders, days):\n    return gmv / orders, gmv / days, gmv / 2\n",
        encoding="utf-8",
    )
    assert [(r, e) for r, e, _ in scan(tmp_path)] == [("bad.py", "gmv / orders")]
