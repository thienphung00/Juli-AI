"""R4 guard: no L4-L6 module reads L1/L2 money (ETL-R4; D667, D668, D669).

Import-linter cannot say this (the line models sit in ``models.shopee_profit``, an L4 package),
so D667 makes it a name scan of the source: AST plus SQL strings.

What counts as a read, in a file at level L4, L5a, L5b or L6, or a level-X file under
``services/ops/`` (D667):
- a money column of a line or legacy model: ``ShopeeOrderLine``, ``ShopeeAffiliateLine``,
  ``ShopeeOrderIncome``, the TikTok ``OrderItem`` / ``Order`` / ``Return`` / ``Settlement`` (D669)
  and the three gold daily tables, read as ``Model.column`` or queried as ``select(Model)``;
- one of their repositories or loaders (``ShopeeOrderLinesRepo``, ``load_order_lines``, ...);
- a line money attribute (``.deal_price``, ``.order_value``, ...) in a file that holds engine
  line types or reads ``.pairs`` / ``.lines``;
- a SQL string that selects from or joins one of those tables.
A model, repository or loader named without any money attribute in the file (a row count, a
status read) is not a money read and is not counted.

The hourly ads dataset (G4-hourly-ads, D711, D722) is guarded by its key, not its model: in the same
scoped files, a string constant that holds ``ads_hourly`` (a quoted key in SQL text too) or starts
with ``ads_hour_``, or the loader's / ingest's dataset constants (``ADS_HOURLY``, ``ADS_HOUR_ZERO``,
``ADS_HOUR_SEGMENTS``, ``ads_hour_segment``, ...) imported by name or read as an attribute
(``ads_hours.ADS_HOURLY``), is a finding (``dataset:...``). Chat reaches hourly ads only by
calling ``facts.ads_hours.load_ads_by_hour``, which is not a finding; ``facts/`` is L1 and not
scanned.

Exempt by package (D667): ``services/shopee_analytics/**`` and ``services/shopee_profit/**``, the
engine, until the target.md split.

What it does not prove: a read through a name this scan does not know (a new money model, a
``getattr`` by string, a helper that returns lines under another name), or a read in a file at
L0-L3. A money read in an engine function counts as the engine's.

``ALLOWED`` is exact and shrink-only: every row names a file, the enclosing function (or
``<module>``) and the findings there, with its reason. A new read fails; a row whose read is gone
fails too, so the list only shrinks.
"""

from __future__ import annotations

import ast
import importlib.util
import re
import sys
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BE = "backend/src/juli_backend/"

pytestmark = pytest.mark.timeout(300)

EXEMPT = (BE + "services/shopee_analytics/", BE + "services/shopee_profit/")
SCOPE_LEVELS = frozenset({"L4", "L5a", "L5b", "L6"})
X_SCANNED = BE + "services/ops/"

#: Money columns named here; ``None`` means every money column of the model's class body.
_MONEY_NAMED: dict[str, frozenset[str] | None] = {
    "ShopeeOrderLine": frozenset(
        {
            "original_price",
            "deal_price",
            "shop_voucher_share",
            "platform_voucher_share",
            "bundle_discount",
            "commission",
            "fee_fixed",
            "fee_service",
            "fee_payment",
            "fee_other",
            "payout",
            "buyer_shipping_fee",
            "bank_promo",
            "seller_subsidy",
            "platform_subsidy",
        }
    ),
    "ShopeeAffiliateLine": frozenset({"price", "order_value", "refund_amount", "commission"}),
    "OrderItem": frozenset({"line_total", "unit_price"}),
    "Order": frozenset({"total_amount", "order_value"}),
    "Return": frozenset({"refund_amount"}),
    "ShopeeOrderIncome": None,
    "Settlement": None,
    "ShopeeShopMetricsDaily": None,
    "ShopeeProductMetricsDaily": None,
    "ShopeeSourceMetricsDaily": None,
}
_MODEL_FILES = {
    "ShopeeOrderIncome": "models/shopee_profit.py",
    "Settlement": "models/tiktok.py",
    "ShopeeShopMetricsDaily": "models/shopee_metrics.py",
    "ShopeeProductMetricsDaily": "models/shopee_metrics.py",
    "ShopeeSourceMetricsDaily": "models/shopee_metrics.py",
}
REPO_MODEL = {
    "ShopeeOrderLinesRepo": "ShopeeOrderLine",
    "ShopeeOrderIncomeRepo": "ShopeeOrderIncome",
    "OrdersRepo": "Order",
    "OrderItemsRepo": "OrderItem",
    "SettlementsRepo": "Settlement",
    "load_order_lines": "ShopeeOrderLine",
    "load_income": "ShopeeOrderIncome",
    "load_stored": "ShopeeShopMetricsDaily",
}
LOADER_MODULES = frozenset({"loaders", "stored"})
ENGINE_LINES = frozenset({"OrderLine", "RawLine", "ProfitBreakdown", "OrderLinesLoad"})
#: names that hand out order lines (or ``(line, breakdown)`` pairs): reading one of them makes
#: a file a line reader. ``view.pairs`` / ``.lines`` plus the accessors built on them: the
#: recommendation env's ``sales_pairs`` (and its cache) and ``lines_for``, the builder's
#: ``sales_lines``, the engine's ``profit_pairs`` (W4 gate check 2026-12-26: the scan missed
#: ``env.sales_pairs`` reads)
LINE_ACCESSORS = frozenset(
    {"pairs", "lines", "sales_pairs", "_sales_pairs", "lines_for", "sales_lines", "profit_pairs"}
)
#: of those, the functions a file may import and call by bare name (a local ``lines`` is not one)
LINE_FUNCS = frozenset({"sales_lines", "profit_pairs"})

LINE_ATTRS = frozenset(
    {
        "original_price",
        "deal_price",
        "shop_voucher_share",
        "platform_voucher_share",
        "bundle_discount",
        "order_value",
        "line_total",
        "payout",
        "refund_amount",
        "buyer_shipping_fee",
        "bank_promo",
        "product_price",
    }
)
QUERY_FUNCS = frozenset(
    {
        "select",
        "query",
        "aliased",
        "join",
        "outerjoin",
        "select_from",
        "get",
        "with_entities",
        "delete",
        "update",
        "exists",
    }
)
_TABLES = (
    "order_lines|affiliate_lines|order_settlements|order_items|orders|returns|settlements|"
    "shop_metrics_daily|product_metrics_daily|source_metrics_daily"
)
#: the hourly ads dataset (platform_daily_metrics): its key, its segment prefix, the constants
DATASET_KEY = "ads_hourly"
DATASET_PREFIX = "ads_hour_"
DATASET_NAMES = frozenset(
    {
        "ADS_HOURLY",
        "ADS_HOUR_ZERO",
        "ADS_HOUR_PREFIX",
        "ADS_HOUR_STREAM",
        "ADS_HOUR_SEGMENTS",
        "ads_hour_segment",
    }
)
SQL_RX = re.compile(rf"\b(?:from|join)\s+(?:public\.)?({_TABLES})\b", re.I)

_PRICING = "line-level pricing input; a W5 R5 item decides its home (D668)"
_COMBO_PRICES = "line product price as a combo pricing input (D668)"
_FINGERPRINT = "data-change fingerprint, not a money total"
_SETTLEMENT = "TikTok Settlement fee ratio for recommendations; gold has no equivalent (D669)"
_SINGLE_ORDERS = "single orders listed as rows, not a total; legacy TikTok orders (D669)"
_GROUP_NET = (
    "per-product-day removed (cancelled/refunded) value and partial-refund value for Ops group "
    "verdicts; gold has no per-product cancelled/refund value column (D669)"
)
_QUICK_SCAN = (
    "sandbox quick scan (services/onboarding/quick_scan.py) ranks products by paid order "
    "revenue; the diagnosis job no longer reads it; follow-up item (D669)"
)
_PRODUCT_AFFILIATE = (
    "product gold has no affiliate figures yet (D677); commission moves when w4-engine-2 ETL-B8 "
    "fills it"
)
_CHAT_VOUCHER = (
    "Chat voucher-use đơn/GMV split from engine view lines; gold has no voucher-use split "
    "(D677 precedent: keep lines until gold fills); W5 item GAP-chat-voucher-split-gold"
)
_SKU_SPLIT = "per-SKU revenue split; gold has no SKU grain (D667); W5 item GAP-sku-grain-gold"

#: (file under backend/src/juli_backend, enclosing function, findings) -> reason.
ALLOWED: dict[tuple[str, str, frozenset[str]], str] = {
    (
        "ai/recommendations/engine.py",
        "_get_average_fee_ratio",
        frozenset({"Settlement.*"}),
    ): _SETTLEMENT,
    ("api/routes/orders.py", "list_orders", frozenset({"OrdersRepo"})): _SINGLE_ORDERS,
    ("domains/exports/services/sku.py", "sku_figures", frozenset({"line.deal_price"})): _SKU_SPLIT,
    (
        "repositories/combo_lines.py",
        "_product_prices",
        frozenset({"ShopeeOrderIncome.product_price"}),
    ): _COMBO_PRICES,
    (
        "services/action_cards/group_net.py",
        "load_order_days",
        frozenset({"OrderItem.line_total", "Return.refund_amount"}),
    ): _GROUP_NET,
    (
        "services/analytics_agent/data_service.py",
        "ServiceData.product_affiliate_from_lines",
        frozenset({"sql:affiliate_lines", "sql:order_lines"}),
    ): _PRODUCT_AFFILIATE,
    (
        "services/analytics_agent/data_service.py",
        "voucher_figures_of",
        frozenset({"line.order_value", "line.shop_voucher_share"}),
    ): _CHAT_VOUCHER,
    (
        "services/shop_diagnosis_daily/orders_source.py",
        "load_paid_order_lines",
        frozenset({"OrderItem.*", "OrderItem.line_total"}),
    ): _QUICK_SCAN,
    (
        "services/shopee_builder/engine_families/adapters.py",
        "affiliate_rate_facts",
        frozenset({"line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_builder/engine_families/adapters.py",
        "combo_facts",
        frozenset({"line.deal_price"}),
    ): _PRICING,
    (
        "services/shopee_builder/engine_families/adapters.py",
        "listing_combo_facts",
        frozenset({"line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_builder/engine_families/adapters.py",
        "new_listing_facts",
        frozenset({"line.deal_price"}),
    ): _PRICING,
    (
        "services/shopee_builder/engine_families/adapters.py",
        "order_values",
        frozenset({"line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_builder/engine_families/adapters.py",
        "qualifying_share",
        frozenset({"line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_builder/engine_families/adapters.py",
        "variation_set_offer",
        frozenset({"line.deal_price"}),
    ): _PRICING,
    (
        "services/shopee_builder/engine_families/evidence.py",
        "order_values",
        frozenset({"line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_builder/engine_families/evidence.py",
        "voucher_takeup",
        frozenset({"line.shop_voucher_share"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/bundle_tiers.py",
        "eval_bundle_tiers",
        frozenset({"line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/combo.py",
        "apply_offer",
        frozenset({"line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/combo.py",
        "combo_lines",
        frozenset({"line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/combo.py",
        "eval_combo",
        frozenset({"line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/combo.py",
        "price_combo",
        frozenset(
            {
                "line.bundle_discount",
                "line.deal_price",
                "line.order_value",
                "line.shop_voucher_share",
            }
        ),
    ): _PRICING,
    (
        "services/shopee_recommendations/env.py",
        "RecoEnv.item_ids",
        frozenset({"line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/env.py",
        "RecoEnv.listing_item_ids",
        frozenset({"line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/evaluate.py",
        "_bundle_line",
        frozenset({"line.deal_price"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/evaluate.py",
        "_item_gmv",
        frozenset({"line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/evaluate.py",
        "_scope_gmv_per_day",
        frozenset({"line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/evaluate.py",
        "_voucher_lift_scale",
        frozenset({"line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/evaluate.py",
        "eval_add_on",
        frozenset({"line.deal_price", "line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/evaluate.py",
        "eval_bundle",
        frozenset({"line.deal_price", "line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/evaluate.py",
        "eval_gift",
        frozenset({"line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/evaluate.py",
        "eval_listing",
        frozenset({"line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/evaluate.py",
        "eval_price",
        frozenset({"line.original_price"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/freshness.py",
        "fingerprint",
        frozenset({"line.order_value"}),
    ): _FINGERPRINT,
    (
        "services/shopee_recommendations/listing_combo.py",
        "eval_listing_combo",
        frozenset({"line.deal_price", "line.order_value"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/mega.py",
        "_apply_best_voucher",
        frozenset({"line.order_value", "line.shop_voucher_share"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/mega.py",
        "evaluate_mega",
        frozenset({"line.deal_price", "line.order_value", "line.original_price"}),
    ): _PRICING,
    (
        "services/shopee_recommendations/mega.py",
        "precedence_lever",
        frozenset(
            {
                "line.bundle_discount",
                "line.order_value",
                "line.original_price",
                "line.shop_voucher_share",
            }
        ),
    ): _PRICING,
    # W4 gate check 2026-12-26: reads through ``env.sales_pairs`` / ``env.lines_for``, seen once the
    # scan knew those accessors (D668; one ledger item per row, D702)
    (
        "services/shopee_builder/engine_families/__init__.py",
        "option_for",
        frozenset({"line.order_value"}),
    ): _PRICING + "; W5 item GAP-r4-pairs-option-for",
    (
        "services/shopee_recommendations/no_order_prior.py",
        "order_prior",
        frozenset({"line.order_value"}),
    ): _PRICING + "; W5 item GAP-r4-pairs-order-prior",
    (
        "services/shopee_recommendations/plan.py",
        "stats_for",
        frozenset({"line.order_value"}),
    ): (
        "per-order value spread and daily orders for the plan's evidence (D668 line reader); "
        "W5 item GAP-r4-pairs-stats-for"
    ),
    (
        "services/shopee_recommendations/plan_aggregate.py",
        "_product_block",
        frozenset({"line.order_value"}),
    ): (
        "displayed 30-day GMV base of a product block (base_gmv_30d) and the denominator of "
        "predicted_rel_gmv: a money total, candidate to read gold product line_gmv; "
        "W5 item GAP-r4-pairs-product-block"
    ),
}


def _money_columns(cls: str) -> frozenset[str]:
    tree = ast.parse((REPO / BE / _MODEL_FILES[cls]).read_text("utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == cls:
            out = set()
            for stmt in node.body:
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    src = ast.unparse(stmt.value) if stmt.value else ""
                    if "Numeric(18" in src or "_MONEY" in src:
                        out.add(stmt.target.id)
            return frozenset(out)
    raise AssertionError(f"{cls} not found in {_MODEL_FILES[cls]}")


def _money() -> dict[str, frozenset[str]]:
    return {c: cols if cols is not None else _money_columns(c) for c, cols in _MONEY_NAMED.items()}


def _scopes(tree: ast.AST) -> dict[ast.AST, str]:
    """Each node's enclosing ``Class.function`` (or ``<module>``)."""
    out: dict[ast.AST, str] = {}

    def walk(node: ast.AST, scope: str, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{prefix}{child.name}" if scope == "<module>" else scope
                out[child] = name
                walk(child, name, prefix)
            elif isinstance(child, ast.ClassDef) and scope == "<module>":
                out[child] = scope
                walk(child, scope, f"{prefix}{child.name}.")
            else:
                out[child] = scope
                walk(child, scope, prefix)

    walk(tree, "<module>", "")
    return out


def scan(source: str, money: dict[str, frozenset[str]]) -> dict[str, set[str]]:
    """The money reads of one file, by enclosing function."""
    tree = ast.parse(source)
    docstrings = {  # prose about the dataset is not a read of it
        id(body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and (body := node.body)
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    }
    alias: dict[str, str] = {}
    known = set(money) | set(REPO_MODEL)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("juli_backend"):
            for a in node.names:
                if a.name in known:
                    alias[a.asname or a.name] = a.name
    for node in ast.walk(tree):  # a local alias: ``s = ShopeeShopMetricsDaily``
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Name):
            if node.value.id in alias:
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        alias[t.id] = alias[node.value.id]
    engine_lines = any(
        isinstance(n, ast.ImportFrom)
        and (n.module or "").startswith(
            ("juli_backend.services.shopee_profit", "juli_backend.services.shopee_analytics")
        )
        and any(a.name in ENGINE_LINES for a in n.names)
        for n in ast.walk(tree)
    )
    line_funcs = set(LINE_FUNCS) | {  # ``from ... import sales_lines as sl`` makes ``sl`` one too
        a.asname
        for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom)
        for a in n.names
        if a.name in LINE_FUNCS and a.asname
    }
    reads_lines = engine_lines or any(
        (isinstance(n, ast.Attribute) and n.attr in LINE_ACCESSORS)
        or (isinstance(n, ast.Name) and n.id in line_funcs)
        for n in ast.walk(tree)
    )
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    scopes = _scopes(tree)
    found: dict[str, set[str]] = {}

    def add(node: ast.AST, finding: str) -> None:
        found.setdefault(scopes.get(node, "<module>"), set()).add(finding)

    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("juli_backend"):
            for a in n.names:
                if a.name in DATASET_NAMES:
                    add(n, f"dataset:{a.name}")
        elif isinstance(n, ast.Attribute):
            if n.attr in DATASET_NAMES:  # ``ads_hours.ADS_HOURLY``, ``mapping.ADS_HOUR_SEGMENTS``
                add(n, f"dataset:{n.attr}")
            model = alias.get(n.value.id) if isinstance(n.value, ast.Name) else None
            if reads_lines and n.attr in LINE_ATTRS and model is None:
                add(n, f"line.{n.attr}")
            if model is not None and model in money and n.attr in money[model]:
                add(n, f"{model}.{n.attr}")
            if n.attr in REPO_MODEL and isinstance(n.value, ast.Name):
                if n.value.id in LOADER_MODULES and money[REPO_MODEL[n.attr]] & attrs:
                    add(n, n.attr)
        elif isinstance(n, ast.Call):
            fn = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
            if fn in QUERY_FUNCS:
                for a in n.args:
                    cls = alias.get(a.id) if isinstance(a, ast.Name) else None
                    if cls in money and money[cls] & attrs:
                        add(n, f"{cls}.*")
        elif isinstance(n, ast.Name) and alias.get(n.id) in REPO_MODEL:
            if money[REPO_MODEL[alias[n.id]]] & attrs:
                add(n, alias[n.id])
        elif isinstance(n, ast.Constant) and isinstance(n.value, str):
            in_text = DATASET_KEY in n.value or n.value.startswith(DATASET_PREFIX)
            if in_text and id(n) not in docstrings:  # also inside SQL text, never a docstring
                add(n, f"dataset:{DATASET_KEY}")
            for m in SQL_RX.finditer(n.value):
                add(n, f"sql:{m.group(1).lower()}")
    return found


def in_scope(rel: str, level: str | None) -> bool:
    if rel.startswith(EXEMPT):
        return False
    return level in SCOPE_LEVELS or (level == "X" and rel.startswith(X_SCANNED))


def _levels() -> dict[str, str]:
    """Each backend file's level: its module's (``architecture.toml``), or a ``level_paths``
    override of that module (the same rule ``scripts/arch/layers_contract.py`` renders)."""
    spec = importlib.util.spec_from_file_location(
        "arch_extract_r4", REPO / "scripts/arch/extract.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["arch_extract_r4"] = mod
    spec.loader.exec_module(mod)
    result = mod.extract(REPO)
    cfg = tomllib.loads((REPO / "architecture.toml").read_text("utf-8"))["module"]
    by_module = {m["module"]: m["level"] for m in result["modules"]}
    overrides = {
        name: [(mod.glob_to_regex(g), lv) for g, lv in body.get("level_paths", {}).items()]
        for name, body in cfg.items()
    }
    out: dict[str, str] = {}
    for rel, module in result["file_modules"]:
        if module is None or not rel.startswith(BE) or not rel.endswith(".py"):
            continue
        hit = next((lv for rx, lv in overrides.get(module, []) if rx.fullmatch(rel)), None)
        out[rel] = hit or by_module[module]
    return out


def reads_of(
    files: dict[str, tuple[str | None, str]], money: dict[str, frozenset[str]]
) -> set[tuple[str, str, frozenset[str]]]:
    """The money reads of ``{repo path: (level, source)}``, keyed as ``ALLOWED`` is."""
    out: set[tuple[str, str, frozenset[str]]] = set()
    for rel, (level, source) in sorted(files.items()):
        if in_scope(rel, level):
            for scope, findings in scan(source, money).items():
                out.add((rel[len(BE) :], scope, frozenset(findings)))
    return out


def _tree_reads() -> set[tuple[str, str, frozenset[str]]]:
    files = {
        rel: (level, (REPO / rel).read_text("utf-8"))
        for rel, level in _levels().items()
        if in_scope(rel, level)
    }
    return reads_of(files, _money())


def _new_and_gone(
    reads: set[tuple[str, str, frozenset[str]]],
) -> tuple[list[tuple[str, str, list[str]]], list[tuple[str, str, list[str]]]]:
    new = sorted((r, s, sorted(f)) for r, s, f in reads - set(ALLOWED))
    gone = sorted((r, s, sorted(f)) for r, s, f in set(ALLOWED) - reads)
    return new, gone


def test_no_l4_l6_money_read_outside_the_allowlist() -> None:
    new, gone = _new_and_gone(_tree_reads())
    assert new == [], f"money read outside the allowlist (read gold or the registry): {new}"
    assert gone == [], f"allowlist row whose read is gone: remove it (shrink-only): {gone}"


def test_every_allowlist_row_has_a_reason() -> None:
    blank = [key for key, reason in ALLOWED.items() if not reason.strip()]
    assert len(ALLOWED) >= 1
    assert blank == []


def test_a_planted_read_is_found_and_an_exempt_path_is_skipped() -> None:
    money = _money()
    model = (
        "from juli_backend.models.shopee_profit import ShopeeOrderLine\n"
        "def total(q):\n"
        "    return q(ShopeeOrderLine.deal_price)\n"
    )
    assert scan(model, money) == {"total": {"ShopeeOrderLine.deal_price"}}
    lines = (
        "class V:\n    def gmv(self, view):\n        return [p.order_value for p in view.pairs]\n"
    )
    assert scan(lines, money) == {"V.gmv": {"line.order_value"}}
    # order-line accessors that are not literally ``.pairs`` / ``.lines`` (W4 gate check 12-26)
    sales_pairs = "def gmv(env):\n    return sum(ln.order_value for ln, _ in env.sales_pairs)\n"
    assert scan(sales_pairs, money) == {"gmv": {"line.order_value"}}
    sales_lines = (
        "from juli_backend.services.shopee_builder.engine_families.adapters import sales_lines\n"
        "def gmv(env):\n    return sum(ln.deal_price for ln in sales_lines(env, None))\n"
    )
    assert scan(sales_lines, money) == {"gmv": {"line.deal_price"}}
    aliased = (
        "from juli_backend.services.shopee_builder.engine_families.adapters import (\n"
        "    sales_lines as sl,\n)\n"
        "def gmv(env):\n    return sum(ln.deal_price for ln in sl(env, None))\n"
    )
    assert scan(aliased, money) == {"gmv": {"line.deal_price"}}
    lines_for = (
        "def base(env, pid):\n    return sum(ln.order_value for ln in env.lines_for([pid]))\n"
    )
    assert scan(lines_for, money) == {"base": {"line.order_value"}}
    profit_pairs = "def p(engine, v):\n    return [ln.payout for ln, _ in engine.profit_pairs(v)]\n"
    assert scan(profit_pairs, money) == {"p": {"line.payout"}}
    sql = 'Q = "select sum(x) from order_lines where shop_id = :s"\n'
    assert scan(sql, money) == {"<module>": {"sql:order_lines"}}
    count_only = (
        "from juli_backend.models.shopee_profit import ShopeeOrderLine\n"
        "def n(q):\n"
        "    return q(select(ShopeeOrderLine).where(ShopeeOrderLine.status == 'x'))\n"
    )
    assert scan(count_only, money) == {}
    assert in_scope(BE + "services/planted.py", "L4")
    assert in_scope(BE + "services/ops/planted.py", "X")
    assert not in_scope(BE + "services/shopee_analytics/planted.py", "L4")
    assert not in_scope(BE + "services/shopee_profit/planted.py", "L4")
    assert not in_scope(BE + "services/planted.py", "X")
    assert not in_scope(BE + "facts/planted.py", "L1")


def test_a_planted_file_fails_the_check_and_an_exempt_one_does_not() -> None:
    """The allowlist's own reads pass; a planted scoped file adds a new row; the same source
    in the engine package adds none."""
    money = _money()
    allowed_files = {
        BE + rel: ("L4", (REPO / BE / rel).read_text("utf-8")) for rel, _, _ in ALLOWED
    }
    planted = "def f(view):\n    return sum(p.deal_price for p in view.pairs)\n"
    base = reads_of(allowed_files, money)
    assert _new_and_gone(base)[0] == []
    scoped = reads_of({**allowed_files, BE + "services/planted.py": ("L4", planted)}, money)
    assert _new_and_gone(scoped)[0] == [("services/planted.py", "f", ["line.deal_price"])]
    exempt = {**allowed_files, BE + "services/shopee_profit/planted.py": ("L4", planted)}
    assert _new_and_gone(reads_of(exempt, money))[0] == []


def test_the_hourly_ads_dataset_key_is_a_finding_outside_the_loader() -> None:
    """G4-hourly-ads (D711, D722): a literal of the dataset or its segments, or its constants
    imported by name, in a scoped file is a finding; the typed loader's call is not; the same
    source in ``facts/`` (L1, not scanned) adds nothing."""
    money = _money()
    literal = (
        "from juli_backend.models.ingest import PlatformDailyMetric\n"
        "def f(m):\n"
        "    return m.dataset == 'ads_hourly' and m.segment.startswith('ads_hour_')\n"
    )
    assert scan(literal, money) == {"f": {"dataset:ads_hourly"}}
    prefix = "def g():\n    return 'ads_hour_00'\n"
    assert scan(prefix, money) == {"g": {"dataset:ads_hourly"}}
    consts = "from juli_backend.facts.ads_hours import ADS_HOURLY, ADS_HOUR_ZERO\n"
    assert scan(consts, money) == {"<module>": {"dataset:ADS_HOURLY", "dataset:ADS_HOUR_ZERO"}}
    call = (
        "from juli_backend.facts.ads_hours import load_ads_by_hour\n"
        "async def read(s, shop, a, b):\n"
        "    return await load_ads_by_hour(s, shop, a, b)\n"
    )
    assert scan(call, money) == {}
    scoped = reads_of({BE + "services/planted.py": ("L4", literal)}, money)
    assert _new_and_gone(scoped)[0] == [("services/planted.py", "f", ["dataset:ads_hourly"])]
    assert reads_of({BE + "facts/planted.py": ("L1", literal)}, money) == set()
    assert reads_of({BE + "services/planted.py": ("L4", call)}, money) == set()


def test_the_dataset_key_rule_catches_the_attribute_the_ingest_constant_and_sql_text() -> None:
    """Round 2 (verify MED-2): three shapes the first scan let through, each planted."""
    money = _money()
    attribute = (
        "from juli_backend.facts import ads_hours\n"
        "def f(repo, shop):\n"
        "    return repo.window(shop, datasets=[ads_hours.ADS_HOURLY])\n"
    )
    assert scan(attribute, money) == {"f": {"dataset:ADS_HOURLY"}}
    ingest_const = (
        "from juli_backend.services.ingest.mapping import ADS_HOUR_SEGMENTS\n"
        "def g(m):\n"
        "    return m.segment.in_(ADS_HOUR_SEGMENTS)\n"
    )
    assert scan(ingest_const, money) == {
        "<module>": {"dataset:ADS_HOUR_SEGMENTS"},
    }
    ingest_attr = "def g2(mapping):\n    return mapping.ads_hour_segment(3)\n"
    assert scan(ingest_attr, money) == {"g2": {"dataset:ads_hour_segment"}}
    sql_text = (
        "def h(s):\n"
        "    q = \"select gmv from platform_daily_metrics where dataset = 'ads_hourly'\"\n"
        "    return s.execute(q)\n"
    )
    assert scan(sql_text, money) == {"h": {"dataset:ads_hourly"}}
    for planted in (attribute, ingest_const, sql_text):
        scoped = reads_of({BE + "services/planted.py": ("L4", planted)}, money)
        assert _new_and_gone(scoped)[0] != []
        assert reads_of({BE + "facts/planted.py": ("L1", planted)}, money) == set()


def test_a_docstring_that_names_the_dataset_is_not_a_read() -> None:
    """t3 LOW-C: prose about ``ads_hourly`` in a module, class or function docstring is not a read;
    the same text as a value still is."""
    money = _money()
    prose = (
        '"""Reads Shopee ads by hour (the ads_hourly dataset) through the loader."""\n'
        "class C:\n"
        '    """ads_hourly rows, shaped by facts.ads_hours."""\n'
        "def f():\n"
        '    """Never reads ads_hourly itself."""\n'
        "    return 1\n"
    )
    assert scan(prose, money) == {}
    value = 'def f():\n    """Doc."""\n    return "ads_hourly"\n'
    assert scan(value, money) == {"f": {"dataset:ads_hourly"}}
