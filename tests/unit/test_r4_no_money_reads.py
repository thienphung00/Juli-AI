"""R4 guard: no L4-L6 module reads L1/L2 money (ETL-R4; D667, D668, D669).

Terms (internal engineering terms, defined here and not in GLOSSARY.md; batch-r4-money-reads Q7):
- **L1/L2 money**: a raw money column of source data: an order line, a report row, an entity or
  legacy total; gold (the precomputed per-tab tables) is where readers should go instead.
- **R4 money read**: a read of L1/L2 money by L4, L5a, L5b or L6 code (ETL-R4). The profit
  engine is exempt (D667), and so is a pair's ``ProfitBreakdown``: a number the engine computed,
  not a source column (``pb`` in ``for ln, pb in view.pairs``; ``ln`` stays a line).
- **shrink-only allowlist**: ``ALLOWED`` and ``FOUND_1228``, exact lists of the reads that may
  stay, each row with its reason; a row may be deleted, never added, and a ceiling only lowered
  (D702).
- **typed line parameter**: a function parameter annotated with a line or row model
  (``lines: Sequence[ShopeeOrderLine]``); its reads count as reads of that model (GAP-r4-typed-
  lines-param). A dict row (``r["deal_price"]``, ``combo_lines.from_payload``) is not visible
  to this scan.
- **module-alias read**: ``import juli_backend.models.shopee_profit as _sp`` then
  ``_sp.ShopeeOrderLine.deal_price``; read like the bare model name.

Import-linter cannot say this (the line models sit in ``models.shopee_profit``, an L4 package),
so D667 makes it a name scan of the source: AST plus SQL strings.

What counts as a read, in a file at level L4, L5a, L5b or L6, or a level-X file under
``services/ops/`` (D667):
- a money column of a line or legacy model: ``ShopeeOrderLine``, ``ShopeeAffiliateLine``,
  ``ShopeeOrderIncome``, the TikTok ``OrderItem`` / ``Order`` / ``Return`` / ``Settlement`` (D669)
  and the three gold daily tables, plus (2026-12-28) the report rows
  ``AnalyticsPerformanceInterval``
  (TikTok A-34) and ``PlatformDailyMetric`` / ``PlatformPeriodMetric`` / ``PlatformPromotion``
  (Seller Centre) and the legacy TikTok totals ``Product.revenue``, ``Livestream.revenue``,
  ``Creator.total_gmv``, read as ``Model.column``;
- ``select(Model)`` (or ``join``, ``session.get``, ...) or one of the repositories or loaders
  (``ShopeeOrderLinesRepo``, ``ProductsRepo``, ``load_order_lines``, ...), counted in a function
  that also reads a money column there;
- a money column read off a row of a source model (not gold): a local name annotated with the
  model, or bound from its query or repository, or from such a name (``order.total_amount``,
  ``[r.gmv for r in rows]``), or handed whole into or out of a function of the same file
  (see ``_row_names`` for what that follows and what not), reported as ``row.<column>``;
- a report row's money kept in its ``extra`` JSON (``cost``, ``ads_expense``, ``direct_gmv``,
  ``voucher_cost``) in a function that reads ``extra`` off such a row, as ``extra:<key>``;
- a line money attribute (``.deal_price``, ``.order_value``, ``.commission``, ``.fee_*``, ...) in
  a file that holds engine line types or reads ``.pairs`` / ``.lines``;
- a SQL string that selects from or joins one of the line, legacy or gold tables, or a report or
  entity table when the string also names its money column.
``getattr(x, "col")`` with a constant name counts as ``x.col``.
Not a read: a model, repository or loader named without its money column (a row count, a
status read); a money column used only as an ``order_by`` sort key; a write (an attribute in
store context: at f7af5eb08 this leaves out one site, ``measure.load_item_days``
``a.gmv += ...`` on its own ``DayAgg``). There is no ``self`` rule: ``self.gmv`` is not
counted only because ``self`` is never bound from a model; in a line-reader file
``self.order_value`` would count as ``line.order_value``.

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
``getattr`` with a name built at run time, a helper that returns lines under another name, a
row handed to a function in another file or kept on an object, a dict row ``r["gmv"]``, SQL
on a schema other than ``public`` or built in an f-string), or a read in a file at L0-L3. A
money read in an engine function counts as the engine's.

``ALLOWED`` is exact and shrink-only: every row names a file, the enclosing function (or
``<module>``) and the findings there, with its reason. A new read fails; a row whose read is gone
fails too, so the list only shrinks.

Two lists, both exact and shrink-only, each under a ceiling that may only be lowered. ``ALLOWED``
did not grow: it holds the rows the scan found before the 2026-12-28 widening (42 at f7af5eb08,
39 now). ``FOUND_1228`` records existing debt that the wider scan made visible at f7af5eb08;
no reader was added. Each of its rows names the ledger item that removes it. A row may not be
in both lists. Each list must equal its ceiling, so a removal lowers the ceiling in the same
change; raising a ceiling with a new row stays green here and is left to review.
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
    # widened 2026-12-28 (batch-1228-w4-money-scan t1): report rows (TikTok A-34, Seller Centre
    # day/period/promotion exports) and the legacy TikTok entity totals; counts, rates and
    # catalogue prices are not money totals and are left out
    "AnalyticsPerformanceInterval": frozenset({"gmv"}),
    "PlatformDailyMetric": frozenset({"gmv"}),
    "PlatformPeriodMetric": frozenset({"gmv"}),
    "PlatformPromotion": frozenset({"gmv"}),
    "Product": frozenset({"revenue"}),
    "Livestream": frozenset({"revenue"}),
    "Creator": frozenset({"total_gmv"}),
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
    "ProductsRepo": "Product",
    "CreatorsRepo": "Creator",
    "LivestreamsRepo": "Livestream",
    "AnalyticsPerformanceRepo": "AnalyticsPerformanceInterval",
    "PlatformDailyMetricsRepo": "PlatformDailyMetric",
    "PlatformPeriodMetricsRepo": "PlatformPeriodMetric",
    "PlatformPromotionsRepo": "PlatformPromotion",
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
        # widened 2026-12-28: the line's commission, fees and subsidies (``RecoEnv.lines_for``)
        "commission",
        "fee_fixed",
        "fee_service",
        "fee_payment",
        "fee_other",
        "seller_subsidy",
        "platform_subsidy",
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
#: tables whose rows also hold counts and traffic: a SQL string is a money read only when it
#: selects and names the money column too (``SELECT max(day) FROM platform_daily_metrics`` is not)
_REPORT_TABLES = {
    "platform_daily_metrics": "gmv",
    "platform_period_metrics": "gmv",
    "platform_promotions": "gmv",
    "analytics_performance_intervals": "gmv",
    "products": "revenue",
    "livestreams": "revenue",
    "creators": "total_gmv",
}
REPORT_SQL_RX = re.compile(rf"\b(?:from|join)\s+(?:public\.)?({'|'.join(_REPORT_TABLES)})\b", re.I)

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
_PRODUCT_AFFILIATE = (  # re-checked 2026-12-28: ETL-B8 writes product gold affiliate_commission
    "returns one product's affiliate đơn, GMV and commission on the line basis; product gold "
    "stores only affiliate_commission (known-orders basis), affiliate_gmv is never written and "
    "gold has no affiliate đơn; moves when gold writes them and the owner picks the basis (D677)"
)
_CHAT_VOUCHER = (
    "Chat voucher-use đơn/GMV split from engine view lines; gold has no voucher-use split "
    "(D677 precedent: keep lines until gold fills); W5 item GAP-chat-voucher-split-gold"
)
_SKU_SPLIT = "per-SKU revenue split; gold has no SKU grain (D667); W5 item GAP-sku-grain-gold"
_RANK_IDS = (  # re-checked 2026-12-28: only ids leave the function, no amount
    "ranks item ids by line GMV (the order only, no amount returned); replaceable by a gold "
    "product-day GMV sort (D668)"
)
_A34_BASIS = (
    "TikTok A-34 report GMV (Shopee-style placed basis, cancelled and refunded included); gold's "
    "TikTok GMV is order-line based, so a move changes the number: the owner picks the basis "
    "(D669)"
)
_LEGACY_TIKTOK = (
    "legacy TikTok rule engine scores from the stored entity total (products/livestreams "
    "revenue); live through api/routes/recommendations.py -> legacy_recommendations; gold has "
    "no livestream grain (D669)"
)
_SC_ADS_SPEND = (
    "the Seller Centre ads report's per-campaign day spend (extra cost) read from "
    "platform_daily_metrics, not gold campaign rows"
)

Key = tuple[str, str, frozenset[str]]

#: (file under backend/src/juli_backend, enclosing function, findings) -> reason. The rows the
#: scan found before the 2026-12-28 widening, frozen at f7af5eb08 and shrink-only: 42 rows then,
#: 39 now. Three left because the wider scan reports their read under another key (the reader
#: did not change); that key is in FOUND_1228.
ALLOWED_CEILING = 39  # may only be lowered
ALLOWED: dict[Key, str] = {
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
    ): _RANK_IDS,
    (
        "services/shopee_recommendations/env.py",
        "RecoEnv.listing_item_ids",
        frozenset({"line.order_value"}),
    ): (
        "ranks listing-audit candidates by max(line GMV, Seller Centre product total); ids only, "
        "no amount returned; replaceable by a gold product-day GMV sort (D668)"
    ),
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

_A34_ITEM = "GAP-r4-a34-basis"
_SC_ADS_ITEM = "GAP-r4-sc-ads-extra"
_COMBO_DAYS = (
    "the shop's combo days, found as days with a line whose combo discount (bundle_discount, read "
    "by getattr) is above 0, for the combo-reach evidence and its backtest: a line money column "
    "used as a flag (D668)"
)
_LEGACY_ITEM = "GAP-r4-legacy-tiktok-entity"
_COMMISSION_ITEM = "GAP-r4-line-commission-readers"

#: Existing debt the 2026-12-28 widening made visible at f7af5eb08 (batch-1228-w4-money-scan
#: t1): reads the scan could not see before. No reader was added. Key -> (successor ledger
#: item, reason). A separate list so ALLOWED does not grow; frozen at 32 rows, shrink-only (28
#: since batch-r4-money-reads t4).
FOUND_1228_CEILING = 28  # may only be lowered
FOUND_1228: dict[Key, tuple[str, str]] = {
    (
        "ai/ranking/anomaly.py",
        "detect_anomalies",
        frozenset({"Livestream.*", "row.revenue"}),
    ): (
        _LEGACY_ITEM,
        "legacy TikTok livestream anomaly scan over stored livestreams.revenue; no production "
        "caller (ai/ranking/__init__ re-export and tests only) (D669)",
    ),
    ("ai/ranking/scorer.py", "_shop_averages", frozenset({"Livestream.*", "row.revenue"})): (
        _LEGACY_ITEM,
        _LEGACY_TIKTOK,
    ),
    ("ai/ranking/scorer.py", "score_livestream", frozenset({"Livestream.*", "row.revenue"})): (
        _LEGACY_ITEM,
        _LEGACY_TIKTOK,
    ),
    (
        "ai/recommendations/engine.py",
        "_get_average_fee_ratio",
        frozenset({"Settlement.*", "row.amount", "row.platform_commission", "row.shipping_fee"}),
    ): (
        _LEGACY_ITEM,
        "TikTok Settlement fee ratio (amount, platform_commission, shipping_fee) for legacy "
        "recommendations; dead: its only caller get_price_direction_suggestion has no "
        "production caller (tests and ai/recommendations/__init__ only); was ALLOWED row "
        "{Settlement.*} (D669)",
    ),
    (
        "ai/recommendations/engine.py",
        "get_host_product_matching",
        frozenset({"Livestream.*", "Product.*", "row.revenue"}),
    ): (_LEGACY_ITEM, _LEGACY_TIKTOK),
    (
        "ai/recommendations/engine.py",
        "get_product_push_suggestions",
        frozenset({"Product.*", "row.revenue"}),
    ): (_LEGACY_ITEM, _LEGACY_TIKTOK),
    ("api/routes/orders.py", "_order_to_response", frozenset({"row.total_amount"})): (
        _LEGACY_ITEM,
        _SINGLE_ORDERS + "; was ALLOWED row list_orders {OrdersRepo}, the read is here",
    ),
    ("api/routes/products.py", "list_products", frozenset({"ProductsRepo", "row.revenue"})): (
        _LEGACY_ITEM,
        "legacy TikTok product list (GET /v1/products) shows each product's stored revenue; no "
        "frontend in apps/ calls it (D669)",
    ),
    ("repositories/combo_lines.py", "_total", frozenset({"row.deal_price"})): (
        "GAP-r4-typed-lines-param",
        "C9 (E150) line repair: a combo's deal-price total (deal_price x qty) of the rows its same-"
        "file callers hand in, to check a collapsed combo against its siblings (D668)"
        "; the row stays until an owner decision: typed line parameter (GAP-r4-typed-lines-param)",
    ),
    ("repositories/combo_lines.py", "collapsed_parent", frozenset({"row.bundle_discount"})): (
        "GAP-r4-typed-lines-param",
        "C9 (E150) line repair: finds a collapsed combo parent by its zero combo discount before "
        "lines are counted; a per-line correction, not a total (D668)"
        "; the row stays until an owner decision: typed line parameter (GAP-r4-typed-lines-param)",
    ),
    (
        "repositories/combo_lines.py",
        "from_settlement",
        frozenset({"row.bundle_discount", "row.deal_price"}),
    ): (
        "GAP-r4-typed-lines-param",
        "C9 (E150) line repair: rebuilds a collapsed combo's line 0 from its siblings' deal price "
        "and combo discount; a per-line correction, not a total (D668)"
        "; the row stays until an owner decision: typed line parameter (GAP-r4-typed-lines-param)",
    ),
    (
        "services/action_cards/card_groups.py",
        "_before_totals",
        frozenset({"AnalyticsPerformanceInterval.*", "row.gmv"}),
    ): (_A34_ITEM, "group verdict before-launch GMV; " + _A34_BASIS),
    (
        "services/action_cards/optimize_product_cards.py",
        "<module>",
        frozenset({"AnalyticsPerformanceInterval.gmv"}),
    ): (_A34_ITEM, "the product-day column list load_product_days selects; " + _A34_BASIS),
    (
        "services/action_cards/optimize_product_cards.py",
        "load_product_days",
        frozenset(
            {"AnalyticsPerformanceInterval.*", "AnalyticsPerformanceInterval.gmv", "row.gmv"}
        ),
    ): (_A34_ITEM, "Optimize Product card facts (product and SKU day GMV); " + _A34_BASIS),
    (
        "services/analytics_agent/data_service.py",
        "ServiceData._campaign_days",
        frozenset({"extra:cost"}),
    ): (_SC_ADS_ITEM, "Chat campaign rows' budget-idle days: " + _SC_ADS_SPEND),
    (
        "services/analytics_agent/data_service.py",
        "ServiceData.budget_days",
        frozenset({"extra:cost"}),
    ): (
        _SC_ADS_ITEM,
        "Chat per-day ad spend and budget (reconciled after the read): " + _SC_ADS_SPEND,
    ),
    ("services/lever_flows/measurement.py", "window_totals", frozenset({"row.gmv"})): (
        _A34_ITEM,
        "lever-flow pre/post windows and the shop gmv_per_order band; " + _A34_BASIS,
    ),
    (
        "services/ops/shopee_dashboards.py",
        "<module>",
        frozenset(
            {"sql:platform_daily_metrics", "sql:platform_period_metrics", "sql:platform_promotions"}
        ),
    ): (
        "GAP-r4-ops-dashboards-sc",
        "Ops Shopee dashboard pages (flows, products, ads, promotions) show Seller Centre report "
        "figures as reported; feed api/routes/ops_shopee_dashboards.py and demo_shopee_pages.py; "
        "waits for the dashboard PR",
    ),
    ("services/shopee_kpi/job.py", "load_series", frozenset({"PlatformDailyMetric.gmv"})): (
        "GAP-r4-ops-kpi-flow-series",
        "Ops KPI forecasts (ADR-117 G6): day GMV per Seller Centre traffic flow (dataset x stream "
        "x segment); gold has no per-flow day series; Ops-only, never seller-facing",
    ),
    (
        "services/shopee_recommendations/env.py",
        "RecoEnv.lines_for",
        frozenset({"line.commission"}),
    ): (
        _COMMISSION_ITEM,
        "keeps the reported affiliate commission on the lines it hands out: " + _PRICING,
    ),
    (
        "services/shopee_builder/engine_families/backtest.py",
        "_combo_days",
        frozenset({"line.bundle_discount"}),
    ): ("GAP-r4-combo-days-flag", _COMBO_DAYS),
    (
        "services/shopee_builder/engine_families/backtest.py",
        "combo_reach_cases",
        frozenset({"line.bundle_discount"}),
    ): ("GAP-r4-combo-days-flag", _COMBO_DAYS),
    (
        "services/shopee_builder/engine_families/evidence.py",
        "combo_reach",
        frozenset({"line.bundle_discount"}),
    ): ("GAP-r4-combo-days-flag", _COMBO_DAYS),
    (
        "services/shopee_recommendations/ads_readback.py",
        "_day_rows",
        frozenset({"extra:cost", "row.gmv"}),
    ): (
        _SC_ADS_ITEM,
        "ads read-back card figures (G18/G19 entry['actual']): per-campaign day spend (extra "
        "cost) and GMV from the Seller Centre ads rows _load hands to readback_cards",
    ),
    (
        "services/shopee_recommendations/freshness.py",
        "fingerprint",
        frozenset({"line.commission", "line.order_value"}),
    ): (
        "GAP-r4-freshness-fingerprint-row",
        _FINGERPRINT + "; was ALLOWED row {line.order_value}, the wider scan adds line.commission",
    ),
    (
        "services/shopee_recommendations/loader.py",
        "load_campaign_settings",
        frozenset({"extra:cost", "extra:direct_gmv"}),
    ): (
        _SC_ADS_ITEM,
        "recommendation env campaign settings: per-campaign day spend and direct GMV from the "
        "Seller Centre ads report rows, for the ads evaluators",
    ),
    (
        "services/shopee_recommendations/measure.py",
        "campaign_days_of",
        frozenset({"extra:direct_gmv"}),
    ): (
        _SC_ADS_ITEM,
        "per-campaign day direct GMV and spend (spend through loaders.campaign_day_spend_known, "
        "another file) from the Seller Centre ads rows load_campaign_days hands in; feeds Chat "
        "budget_days, backfill_natural and plan measurement",
    ),
    (
        "services/shopee_recommendations/measure.py",
        "load_shop_days",
        frozenset({"PlatformDailyMetricsRepo", "row.gmv"}),
    ): (
        "GAP-r4-measure-shop-days-sc",
        "plan measurement's shop day đơn and Doanh số from the Seller Centre shop overview "
        "(Shopee's own daily figure, cancelled included), not gold shop days",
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


#: Seller Centre report rows keep some money in their ``extra`` JSON: the ads spend, the ads
#: report's own GMV and the voucher cost (other keys there are settings and ids)
REPORT_MODELS = frozenset({"PlatformDailyMetric", "PlatformPeriodMetric", "PlatformPromotion"})
REPORT_JSON_MONEY = frozenset({"cost", "ads_expense", "direct_gmv", "voucher_cost"})
#: gold is where readers should go: a gold row's columns are not a source read
GOLD = frozenset(
    {"ShopeeShopMetricsDaily", "ShopeeProductMetricsDaily", "ShopeeSourceMetricsDaily"}
)


def _row_names(
    tree: ast.AST,
    scopes: dict[ast.AST, str],
    alias: dict[str, str],
    money: dict[str, frozenset[str]],
) -> dict[str, dict[str, set[str]]]:
    """Per scope, the local names that hold rows of a source money model (widened 2026-12-28):
    a name annotated with the model (``order: Order``, ``rows: Iterable[Interval | X]``), bound
    from its query or repository (``select(Model)``, ``session.get(Model, id)``, ``Repo(s)``),
    or bound from, or looping over, such a name.

    Same-file calls (H1, 2026-12-28): a row-holding name passed as an argument to a function
    defined in the same file (``f(rows)`` for a module function, ``self.f(rows)`` /
    ``cls.f(rows)`` for a method of the same class) makes that parameter row-holding, and a
    same-file function that returns a row-holding name makes its call result row-holding
    (``daily, periods = await _load(...)``). Only a bare name counts as passed or returned,
    also inside a tuple or list or through ``list``/``tuple``/``sorted``/``set``/``iter``/
    ``reversed``, ``await`` or ``x or y``; ``r.gmv`` passed on is a value, not a row. Not
    followed: another file, ``*args``/``**kwargs``, a function held in a variable or passed as
    a callback, a row kept on an object (``self.rows = rows``), ``yield``."""

    defs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {
        scopes[n]: n
        for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        and scopes.get(n, "").rsplit(".", 1)[-1] == n.name
    }

    def callee(call: ast.Call, scope: str) -> tuple[str, int] | None:
        """The same-file function a call reaches, and how many leading parameters it skips."""
        f = call.func
        if isinstance(f, ast.Name) and f.id in defs:
            return f.id, 0
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
            method = f"{scope.rsplit('.', 1)[0]}.{f.attr}"
            if f.value.id in ("self", "cls") and "." in scope and method in defs:
                return method, 1
        return None

    def bare(node: ast.AST | None) -> list[str]:
        """The names an expression hands on whole (not ``r.gmv``, not ``f(r)``)."""
        if isinstance(node, ast.Name):
            return [node.id]
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            return [x for e in node.elts for x in bare(e)]
        if isinstance(node, (ast.Await, ast.Starred)):
            return bare(node.value)
        if isinstance(node, ast.BoolOp):
            return [x for v in node.values for x in bare(v)]
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in ("list", "tuple", "sorted", "set", "iter", "reversed"):
                return [x for a in node.args for x in bare(a)]
        return []

    returns: dict[str, set[str]] = {}

    def models_in(node: ast.AST | None, scope: str, held: dict[str, set[str]]) -> set[str]:
        out: set[str] = set()
        for sub in ast.walk(node) if node is not None else ():
            if isinstance(sub, ast.Name):
                out |= held.get(sub.id, set())
                m = REPO_MODEL.get(alias.get(sub.id, ""), alias.get(sub.id))
                if m in money and m not in GOLD:
                    out.add(m)
            elif isinstance(sub, ast.Call) and (c := callee(sub, scope)) is not None:
                out |= returns.get(c[0], set())
            elif isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                out |= {  # a string annotation: ``"Livestream | None"``
                    m
                    for a, m in alias.items()
                    if m in money and m not in GOLD and re.search(rf"\b{a}\b", sub.value)
                }
        return out

    rows: dict[str, dict[str, set[str]]] = {}
    binds: list[tuple[str, ast.AST, ast.AST | None, bool]] = []  # scope, target, source, annotation
    for n in ast.walk(tree):
        scope = scopes.get(n, "<module>")
        if isinstance(n, ast.arg):
            binds.append((scope, ast.Name(id=n.arg), n.annotation, True))
        elif isinstance(n, ast.AnnAssign):
            binds.append((scope, n.target, n.annotation, True))
            binds.append((scope, n.target, n.value, False))
        elif isinstance(n, ast.Assign):
            binds.extend((scope, t, n.value, False) for t in n.targets)
        elif isinstance(n, ast.NamedExpr):
            binds.append((scope, n.target, n.value, False))
        elif isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)):
            binds.append((scope, n.target, n.iter, False))
    rets = [
        (scopes.get(n, "<module>"), n.value) for n in ast.walk(tree) if isinstance(n, ast.Return)
    ]
    calls = [
        (scope, c, n)
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and (c := callee(n, scope := scopes.get(n, "<module>"))) is not None
    ]
    changed = True
    while changed:
        changed = False
        for scope, value in rets:
            held = rows.setdefault(scope, {})
            got = set().union(*(held.get(x, set()) for x in bare(value)))
            if got - returns.get(scope, set()):
                returns.setdefault(scope, set()).update(got)
                changed = True
        for scope, (name, skip), call in calls:
            held = rows.setdefault(scope, {})
            fn = defs[name].args
            params = [a.arg for a in fn.posonlyargs + fn.args][skip:]
            pairs = list(zip(params, call.args, strict=False))
            pairs += [(k.arg, k.value) for k in call.keywords if k.arg is not None]
            for param, arg in pairs:
                got = set().union(*(held.get(x, set()) for x in bare(arg)))
                inner = rows.setdefault(name, {})
                if got - inner.get(param, set()):
                    inner.setdefault(param, set()).update(got)
                    changed = True
        for scope, target, source, annotation in binds:
            held = rows.setdefault(scope, {})
            if annotation:  # an annotation names a type; only a bound value is a row source
                got = models_in(source, scope, {})
            else:
                got = models_in(source, scope, held) if source is not None else set()
                if source is not None and not got:
                    continue
            for t in ast.walk(target):
                if isinstance(t, ast.Name) and got - held.get(t.id, set()):
                    held.setdefault(t.id, set()).update(got)
                    changed = True
    return rows


class _ConstantGetattr(ast.NodeTransformer):
    """``getattr(x, "col")`` / ``getattr(x, "col", default)`` with a constant name is read as
    ``x.col`` (M1, 2026-12-28); a name built at run time (``getattr(x, name)``) is not."""

    def visit_Call(self, node: ast.Call) -> ast.AST:
        self.generic_visit(node)
        name = node.args[1] if len(node.args) >= 2 else None
        if (
            isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and isinstance(name, ast.Constant)
            and isinstance(name.value, str)
            and name.value.isidentifier()
        ):
            read = ast.Attribute(value=node.args[0], attr=name.value, ctx=ast.Load())
            return ast.copy_location(read, node)
        return node


#: names that hand out ``(line, ProfitBreakdown)`` pairs (Q4, 2026-01-02): the second element of
#: such a pair is the profit engine's output, not a line
PAIR_SOURCES = frozenset({"pairs", "sales_pairs", "_sales_pairs", "profit_pairs", "profit_lines"})


class _ModuleAliases(ast.NodeTransformer):
    """``_sp.ShopeeOrderLine`` (``import juli_backend.models.shopee_profit as _sp``, or the full
    dotted path, or ``from juli_backend.models import shopee_profit as _sp``) is read as the bare
    model name, so every rule that knows ``ShopeeOrderLine`` sees a module-alias read too."""

    def __init__(self, roots: set[str], models: set[str]) -> None:
        self.roots, self.models = roots, models
        self.seen: set[str] = set()

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        self.generic_visit(node)
        root: ast.AST = node.value
        while isinstance(root, ast.Attribute):
            root = root.value
        if isinstance(root, ast.Name) and root.id in self.roots and node.attr in self.models:
            self.seen.add(node.attr)
            return ast.copy_location(ast.Name(id=node.attr, ctx=node.ctx), node)
        return node


def _is_pairs(node: ast.AST | None, holders: set[str]) -> bool:
    """An expression that is a sequence of ``(line, breakdown)`` pairs."""
    if isinstance(node, ast.Attribute):
        return node.attr in PAIR_SOURCES
    if isinstance(node, ast.Name):
        return node.id in holders
    if isinstance(node, ast.Call):
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
        if name in PAIR_SOURCES:
            return True
        return name in ("list", "tuple", "sorted") and any(_is_pairs(a, holders) for a in node.args)
    if isinstance(node, (ast.ListComp, ast.GeneratorExp)) and isinstance(node.elt, ast.Tuple):
        gen = node.generators[0]
        same = [e.id for e in node.elt.elts if isinstance(e, ast.Name)]
        target = gen.target
        return (
            isinstance(target, ast.Tuple)
            and len(node.elt.elts) == 2
            and same == [getattr(e, "id", None) for e in target.elts]
            and _is_pairs(gen.iter, holders)
        )
    return False


def _breakdown_names(tree: ast.AST, scopes: dict[ast.AST, str]) -> dict[str, set[str]]:
    """Per scope, the local names that hold the engine's ``ProfitBreakdown`` of a pair (Q4): the
    second name of ``for ln, pb in <pairs>`` (or a comprehension), where ``<pairs>`` is
    ``.pairs`` / ``sales_pairs`` / ``profit_pairs`` / ``profit_lines(...)``, a name bound from
    one of those, or a comprehension that keeps ``(ln, pb)`` whole; a parameter annotated
    ``ProfitBreakdown``; and the parameter of a ``_private`` same-file function that every
    same-file call feeds one of these names. A name also bound any other way in the scope is
    not one (it may be a line). The first name of a pair stays a line."""
    holders: dict[str, set[str]] = {}
    changed = True
    while changed:
        changed = False
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and _is_pairs(
                n.value, holders.get(scopes.get(n, ""), set())
            ):
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        held = holders.setdefault(scopes.get(n, "<module>"), set())
                        if t.id not in held:
                            held.add(t.id)
                            changed = True
    found: dict[str, dict[str, int]] = {}
    for n in ast.walk(tree):
        if isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)):
            scope = scopes.get(n, "<module>")
            if (
                isinstance(n.target, ast.Tuple)
                and len(n.target.elts) == 2
                and isinstance(n.target.elts[1], ast.Name)
                and _is_pairs(n.iter, holders.get(scope, set()))
            ):
                second = n.target.elts[1].id
                found.setdefault(scope, {})[second] = found.get(scope, {}).get(second, 0) + 1
        elif isinstance(n, ast.arg) and n.annotation is not None:
            if "ProfitBreakdown" in ast.unparse(n.annotation):
                scope = scopes.get(n, "<module>")
                found.setdefault(scope, {})[n.arg] = found.get(scope, {}).get(n.arg, 0) + 1
    defs = {
        scopes[n]: n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and scopes.get(n) == n.name and n.name.startswith("_")
    }
    for _ in range(3):  # a private function fed a breakdown by every same-file call
        for name, fn in defs.items():
            calls = [
                c
                for c in ast.walk(tree)
                if isinstance(c, ast.Call) and getattr(c.func, "id", "") == name
            ]
            for i, arg in enumerate(fn.args.posonlyargs + fn.args.args):
                fed = [
                    i < len(c.args)
                    and (a := c.args[i]) is not None
                    and isinstance(a, ast.Name)
                    and a.id in found.get(scopes.get(c, "<module>"), {})
                    for c in calls
                ]
                if calls and all(fed):
                    found.setdefault(name, {}).setdefault(arg.arg, 0)
                    found[name][arg.arg] = max(found[name][arg.arg], 1)
    bound: dict[str, dict[str, int]] = {}  # every binding of a name in a scope
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            scope = scopes.get(n, "<module>")
            bound.setdefault(scope, {})[n.id] = bound.get(scope, {}).get(n.id, 0) + 1
        elif isinstance(n, ast.arg):
            scope = scopes.get(n, "<module>")
            bound.setdefault(scope, {})[n.arg] = bound.get(scope, {}).get(n.arg, 0) + 1
    out: dict[str, set[str]] = {}
    for scope, names in found.items():
        for name in names:
            if bound.get(scope, {}).get(name, 0) == names[name]:  # bound only that way
                out.setdefault(scope, set()).add(name)
    return out


def scan(source: str, money: dict[str, frozenset[str]]) -> dict[str, set[str]]:
    """The money reads of one file, by enclosing function."""
    tree = ast.parse(source)
    roots: set[str] = set()  # a juli_backend module imported under a name (or by its full path)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots |= {
                a.asname or a.name.split(".")[0]
                for a in node.names
                if a.name.startswith("juli_backend")
            }
        elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith("juli_backend"):
            roots |= {a.asname or a.name for a in node.names if a.name not in money}
    via_module = _ModuleAliases(roots, set(money))
    tree = ast.fix_missing_locations(via_module.visit(_ConstantGetattr().visit(tree)))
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
    alias.update({m: m for m in via_module.seen})  # read as ``module_alias.Model``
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
    scopes = _scopes(tree)
    sort_keys = {  # nodes inside ``.order_by(...)``: a rank, no value leaves (widened 12-28)
        id(sub)
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "order_by"
        for arg in n.args
        for sub in ast.walk(arg)
    }
    read = [  # attribute reads that count: not a sort key, not a write
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Attribute)
        and id(n) not in sort_keys
        and not isinstance(n.ctx, (ast.Store, ast.Del))
    ]
    attrs = {n.attr for n in read}
    scope_attrs: dict[str, set[str]] = {}
    for n in read:
        scope_attrs.setdefault(scopes.get(n, "<module>"), set()).add(n.attr)
    rows = _row_names(tree, scopes, alias, money)
    breakdowns = _breakdown_names(tree, scopes)
    found: dict[str, set[str]] = {}

    def add(node: ast.AST, finding: str) -> None:
        found.setdefault(scopes.get(node, "<module>"), set()).add(finding)

    for n in read:
        model = alias.get(n.value.id) if isinstance(n.value, ast.Name) else None
        line = reads_lines and n.attr in LINE_ATTRS and model is None
        if line and isinstance(n.value, ast.Name):  # the engine's breakdown of a pair: not money
            line = n.value.id not in breakdowns.get(scopes.get(n, "<module>"), set())
        if line:
            add(n, f"line.{n.attr}")
        if model is not None and model in money and n.attr in money[model]:
            add(n, f"{model}.{n.attr}")
        if model is None and not line and isinstance(n.value, ast.Name):
            row_of = rows.get(scopes.get(n, "<module>"), {}).get(n.value.id, set())
            if any(n.attr in money[m] for m in row_of):
                add(n, f"row.{n.attr}")
        if n.attr in REPO_MODEL and isinstance(n.value, ast.Name):
            if n.value.id in LOADER_MODULES and money[REPO_MODEL[n.attr]] & attrs:
                add(n, n.attr)
    json_scopes = {  # scopes that read ``extra`` off a report row
        scopes.get(n, "<module>")
        for n in read
        if n.attr == "extra"
        and isinstance(n.value, ast.Name)
        and rows.get(scopes.get(n, "<module>"), {}).get(n.value.id, set()) & REPORT_MODELS
    }
    for n in ast.walk(tree):
        key = None  # ``x.get("cost")`` / ``x["cost"]`` in such a scope
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "get":
            key = n.args[0] if n.args else None
        elif isinstance(n, ast.Subscript):
            key = n.slice
        if isinstance(key, ast.Constant) and key.value in REPORT_JSON_MONEY:
            if scopes.get(n, "<module>") in json_scopes:
                add(n, f"extra:{key.value}")
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("juli_backend"):
            for a in n.names:
                if a.name in DATASET_NAMES:
                    add(n, f"dataset:{a.name}")
        elif isinstance(n, ast.Attribute) and n.attr in DATASET_NAMES:
            add(n, f"dataset:{n.attr}")  # ``ads_hours.ADS_HOURLY``, ``mapping.ADS_HOUR_SEGMENTS``
        elif isinstance(n, ast.Call):
            fn = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
            if fn in QUERY_FUNCS:
                here = scope_attrs.get(scopes.get(n, "<module>"), set())
                for a in n.args:
                    cls = alias.get(a.id) if isinstance(a, ast.Name) else None
                    if cls in money and money[cls] & here:  # the money is read in this scope
                        add(n, f"{cls}.*")
        elif isinstance(n, ast.Name) and alias.get(n.id) in REPO_MODEL:
            here = scope_attrs.get(scopes.get(n, "<module>"), set())
            if money[REPO_MODEL[alias[n.id]]] & here:  # the money is read in this scope
                add(n, alias[n.id])
        elif isinstance(n, ast.Constant) and isinstance(n.value, str):
            in_text = DATASET_KEY in n.value or n.value.startswith(DATASET_PREFIX)
            if in_text and id(n) not in docstrings:  # also inside SQL text, never a docstring
                add(n, f"dataset:{DATASET_KEY}")
            for m in SQL_RX.finditer(n.value):
                add(n, f"sql:{m.group(1).lower()}")
            if re.search(r"\bselect\b", n.value, re.I):
                for m in REPORT_SQL_RX.finditer(n.value):
                    table = m.group(1).lower()
                    if re.search(rf"\b{_REPORT_TABLES[table]}\b", n.value, re.I):
                        add(n, f"sql:{table}")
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
    listed = set(ALLOWED) | set(FOUND_1228)
    new = sorted((r, s, sorted(f)) for r, s, f in reads - listed)
    gone = sorted((r, s, sorted(f)) for r, s, f in listed - reads)
    return new, gone


def test_no_l4_l6_money_read_outside_the_allowlist() -> None:
    new, gone = _new_and_gone(_tree_reads())
    assert new == [], f"money read outside the allowlist (read gold or the registry): {new}"
    assert gone == [], f"allowlist row whose read is gone: remove it (shrink-only): {gone}"


def test_every_allowlist_row_has_a_reason() -> None:
    blank = [key for key, reason in ALLOWED.items() if not reason.strip()]
    blank += [key for key, (_, reason) in FOUND_1228.items() if not reason.strip()]
    assert len(ALLOWED) >= 1
    assert blank == []


def test_every_found_1228_row_names_its_ledger_item() -> None:
    bad = [k for k, (item, _) in FOUND_1228.items() if not item.startswith(("GAP-", "ETL-"))]
    assert bad == []


def test_each_list_is_exactly_its_ceiling() -> None:
    """Spec E5/W4: neither list may grow. A list equals its ceiling, so removing a row means
    lowering the ceiling in the same change; adding one means raising it, a visible two-line
    diff (this test cannot stop that: review must)."""
    assert len(ALLOWED) == ALLOWED_CEILING
    assert len(FOUND_1228) == FOUND_1228_CEILING


def test_no_row_is_in_both_lists() -> None:
    assert set(ALLOWED) & set(FOUND_1228) == set()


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


#: Reader shapes the 2026-12-28 second read found unseen (batch-1228-w4-money-scan t1): one
#: planted source per shape, with the findings the scan must report.
_A34 = "from juli_backend.models.models import AnalyticsPerformanceInterval\n"
_WIDENED_SHAPES = {
    "report-model-column": (
        _A34 + "def f(q):\n    return q(func.sum(AnalyticsPerformanceInterval.gmv))\n",
        {"f": {"AnalyticsPerformanceInterval.gmv"}},
    ),
    "seller-centre-model-column": (
        "from juli_backend.models.platform_data import PlatformPeriodMetric\n"
        "def f(q):\n    return q(PlatformPeriodMetric.gmv)\n",
        {"f": {"PlatformPeriodMetric.gmv"}},
    ),
    "entity-model-column": (
        "from juli_backend.models.models import Creator\n"
        "def f(q):\n    return q(Creator.total_gmv)\n",
        {"f": {"Creator.total_gmv"}},
    ),
    "row-attribute-annotated": (
        "from juli_backend.database import Order\n"
        "def r(order: Order):\n    return str(order.total_amount)\n",
        {"r": {"row.total_amount"}},
    ),
    "row-attribute-fetched-elsewhere": (
        "from juli_backend.models.models import Livestream\n"
        "def rows(s):\n    return s.scalars(select(Livestream))\n"
        "def total(rows: list[Livestream]):\n    return sum(float(x.revenue or 0) for x in rows)\n",
        {"total": {"row.revenue"}},
    ),
    "row-attribute-through-repository": (
        "from juli_backend.database import ProductsRepo\n"
        "def f(s):\n    return [str(p.revenue) for p in ProductsRepo(s).list_by_revenue(1)]\n",
        {"f": {"ProductsRepo", "row.revenue"}},
    ),
    "row-into-same-file-function": (
        "from juli_backend.repositories import PlatformDailyMetricsRepo\n"
        "def per_day(rows: Iterable[Any]):\n"
        "    return [((r.extra or {}).get('cost'), r.gmv) for r in rows]\n"
        "async def load(s, shop):\n"
        "    rows = await PlatformDailyMetricsRepo(s).window(shop)\n"
        "    return per_day(rows)\n",
        {"per_day": {"row.gmv", "extra:cost"}},
    ),
    "row-out-of-same-file-function": (
        "from juli_backend.repositories import PlatformDailyMetricsRepo\n"
        "class Reader:\n"
        "    async def _load(self, s, shop):\n"
        "        daily = await PlatformDailyMetricsRepo(s).window(shop)\n"
        "        return list(daily), []\n"
        "    async def cards(self, s, shop):\n"
        "        daily, _ = await self._load(s, shop)\n"
        "        return sum(d.gmv for d in daily)\n",
        {"Reader.cards": {"row.gmv"}},
    ),
    "getattr-constant-name": (
        "from juli_backend.models.tiktok import Order\n"
        "def f(order: Order, view):\n"
        "    c = sum(getattr(pb, 'commission', None) for pb in view.pairs)\n"
        "    return getattr(order, 'total_amount'), c\n",
        {"f": {"row.total_amount", "line.commission"}},
    ),
    "line-commission-and-fees": (
        "def c(env, pid):\n"
        "    return [(ln.commission, ln.income.commission, ln.fee_service)"
        " for ln in env.lines_for([pid])]\n",
        {"c": {"line.commission", "line.fee_service"}},
    ),
    "report-json-money-key": (
        "from juli_backend.repositories import PlatformDailyMetricsRepo\n"
        "async def spend(s, shop):\n"
        "    rows = await PlatformDailyMetricsRepo(s).window(shop)\n"
        "    return [dict(r.extra or {}).get('cost') for r in rows]\n",
        {"spend": {"extra:cost"}},
    ),
    "report-table-sql": (
        'Q = "SELECT day, sum(gmv) FROM platform_daily_metrics WHERE shop_id = :s"\n',
        {"<module>": {"sql:platform_daily_metrics"}},
    ),
    "entity-table-sql": (
        'Q = "select p.revenue from products p join livestreams l on true"\n',
        {"<module>": {"sql:products", "sql:livestreams"}},
    ),
}


@pytest.mark.parametrize("shape", sorted(_WIDENED_SHAPES))
def test_a_planted_read_of_each_widened_shape_is_found(shape: str) -> None:
    source, expected = _WIDENED_SHAPES[shape]
    assert scan(source, _money()) == expected


#: Shapes batch-r4-money-reads t4 added: a typed line parameter (GAP-r4-typed-lines-param) and
#: a read through a module alias (GAP-r4-guard-module-alias) must be found.
_SP = "juli_backend.models.shopee_profit"
_T4_FOUND = {
    "typed-line-sequence-parameter": (
        f"from {_SP} import ShopeeOrderLine\n"
        "def total(lines: Sequence[ShopeeOrderLine]):\n"
        "    return sum(ln.deal_price for ln in lines)\n",
        {"total": {"row.deal_price"}},
    ),
    "typed-line-single-parameter": (
        f"from {_SP} import ShopeeOrderLine\n"
        "def discount(line: ShopeeOrderLine):\n    return line.bundle_discount\n",
        {"discount": {"row.bundle_discount"}},
    ),
    "typed-line-parameter-into-untyped-helper": (
        f"from {_SP} import ShopeeOrderLine\n"
        "def _total(rows: Iterable[Any]):\n"
        "    return sum(r.deal_price for r in rows)\n"
        "def collapsed(lines: Sequence[ShopeeOrderLine]):\n    return _total(lines)\n",
        {"_total": {"row.deal_price"}},
    ),
    "module-alias-model-column": (
        f"import {_SP} as _sp\ndef f(q):\n    return q(_sp.ShopeeOrderLine.deal_price)\n",
        {"f": {"ShopeeOrderLine.deal_price"}},
    ),
    "module-alias-from-import": (
        "from juli_backend.models import shopee_profit as sp\n"
        "def f(q):\n    return q(sp.ShopeeOrderLine.deal_price)\n",
        {"f": {"ShopeeOrderLine.deal_price"}},
    ),
    "module-full-path-model-column": (
        f"import {_SP}\ndef f(q):\n    return q({_SP}.ShopeeOrderLine.deal_price)\n",
        {"f": {"ShopeeOrderLine.deal_price"}},
    ),
    "module-alias-typed-parameter": (
        f"import {_SP} as _sp\ndef f(line: _sp.ShopeeOrderLine):\n    return line.deal_price\n",
        {"f": {"row.deal_price"}},
    ),
    "line-half-of-a-pair": (  # Q4: the line half of a pair is still L1/L2 money
        "def f(view):\n    return [ln.commission for ln, pb in view.pairs]\n",
        {"f": {"line.commission"}},
    ),
    "line-half-of-a-pair-list": (
        "def f(view):\n"
        "    items = [(ln, pb) for ln, pb in view.pairs if pb.excluded_reason is None]\n"
        "    return [ln.commission for ln, _ in items]\n",
        {"f": {"line.commission"}},
    ),
    "breakdown-name-rebound-as-a-line": (  # a name not only ever the breakdown is not exempt
        "def f(view, env):\n"
        "    for ln, pb in view.pairs:\n        pass\n"
        "    for pb in env.lines_for([1]):\n        return pb.commission\n",
        {"f": {"line.commission"}},
    ),
}


@pytest.mark.parametrize("shape", sorted(_T4_FOUND))
def test_a_planted_typed_line_module_alias_or_pair_line_read_is_found(shape: str) -> None:
    source, expected = _T4_FOUND[shape]
    assert scan(source, _money()) == expected


_T4_NOT_MONEY = {
    "breakdown-half-of-a-pair": (
        "def f(view):\n    return sum(pb.commission for ln, pb in view.pairs)\n"
    ),
    "breakdown-half-through-getattr": (
        "def f(view):\n    return [getattr(pb, 'commission', None) for _, pb in view.pairs]\n"
    ),
    "breakdown-half-of-a-pair-list": (
        "def f(view, sku):\n"
        "    items = [(ln, pb) for ln, pb in view.pairs if ln.sku == sku]\n"
        "    return sum((pb.commission or 0 for _, pb in items), 0)\n"
    ),
    "breakdown-half-of-profit-lines": (
        "from juli_backend.services.shopee_profit.order_profit import OrderLine\n"
        "def f(lines: list[OrderLine], costs):\n"
        "    after = profit_lines(lines, costs)\n"
        "    return sum(pb.commission for ln, pb in after)\n"
    ),
    "breakdown-half-of-sales-pairs": (
        "def f(env):\n    return sum(pb.commission for ln, pb in env.sales_pairs)\n"
    ),
    "private-helper-fed-the-breakdown": (
        "def _organic(pb):\n    return getattr(pb, 'commission', None)\n"
        "def f(env):\n    return [_organic(pb) for ln, pb in env.view.pairs]\n"
    ),
    "parameter-annotated-profit-breakdown": (
        "from juli_backend.services.shopee_profit.order_profit import ProfitBreakdown\n"
        "def f(pb: ProfitBreakdown):\n    return pb.commission\n"
    ),
}


@pytest.mark.parametrize("shape", sorted(_T4_NOT_MONEY))
def test_a_read_of_the_profit_engines_breakdown_is_not_an_l1_l2_money_read(shape: str) -> None:
    assert scan(_T4_NOT_MONEY[shape], _money()) == {}


def test_what_is_not_a_money_read_stays_unflagged() -> None:
    """Guards against over-reach: a sort key, a SQL string naming no money column, a model's
    non-money column and an object's own attribute are not reads."""
    money = _money()
    sort_key = (
        "from juli_backend.models.models import Product\n"
        "def top(s):\n"
        "    return s.scalars(select(Product).order_by(Product.revenue.desc(), Product.id))\n"
    )
    assert scan(sort_key, money) == {}
    latest_day = 'Q = "SELECT max(day) FROM platform_daily_metrics WHERE shop_id = :s"\n'
    assert scan(latest_day, money) == {}
    counts = _A34 + "def f(q):\n    return q(AnalyticsPerformanceInterval.sku_orders)\n"
    assert scan(counts, money) == {}
    setting = (
        "from juli_backend.repositories import PlatformDailyMetricsRepo\n"
        "async def ids(s, shop):\n"
        "    rows = await PlatformDailyMetricsRepo(s).window(shop)\n"
        "    return [(r.extra or {}).get('campaign_id') for r in rows]\n"
    )
    assert scan(setting, money) == {}
    own = _A34 + "class Row:\n    def per_day(self, n):\n        return self.gmv / n\n"
    assert scan(own, money) == {}  # ``self`` is never bound from a model, so not a row
    write = (
        "from juli_backend.models.models import Livestream\n"
        "def reset(rows: list[Livestream]):\n    for r in rows:\n        r.revenue = 0\n"
    )
    assert scan(write, money) == {}  # a write (store context) is not a read
    engine_rows = (  # rows of an engine dataclass (AdsRow), not of a source model
        "def ads(env):\n"
        "    rows = getattr(getattr(env, 'view', None), 'ads', None)\n"
        "    return [getattr(r, 'gmv', 0) for r in rows]\n"
    )
    assert scan(engine_rows, money) == {}
    value_passed = (
        "from juli_backend.repositories import PlatformDailyMetricsRepo\n"
        "def f(v):\n    return v.gmv\n"
        "async def g(s, shop):\n"
        "    return [f(r.extra) for r in await PlatformDailyMetricsRepo(s).window(shop)]\n"
    )
    assert scan(value_passed, money) == {}  # a column handed on is a value, not a row


@pytest.mark.parametrize("listed", ["ALLOWED", "FOUND_1228"])
def test_a_stale_row_in_either_list_fails_the_check(listed: str) -> None:
    """A row whose read is gone (reader removed, or it no longer reads that money) is reported
    as gone, so the real-tree test fails until the row is removed."""
    stale = sorted({"ALLOWED": ALLOWED, "FOUND_1228": FOUND_1228}[listed])[0]
    rest = (set(ALLOWED) | set(FOUND_1228)) - {stale}
    new, gone = _new_and_gone(rest)
    assert new == []
    assert gone == [(stale[0], stale[1], sorted(stale[2]))]
    narrowed = (stale[0], stale[1], frozenset({"line.renamed"}))
    new, gone = _new_and_gone({*rest, narrowed})
    assert new == [(stale[0], stale[1], ["line.renamed"])]
    assert gone == [(stale[0], stale[1], sorted(stale[2]))]


def test_a_planted_file_fails_the_check_and_an_exempt_one_does_not() -> None:
    """The allowlist's own reads pass; a planted scoped file adds a new row; the same source
    in the engine package adds none."""
    money = _money()
    allowed_files = {
        BE + rel: ("L4", (REPO / BE / rel).read_text("utf-8"))
        for rel, _, _ in {*ALLOWED, *FOUND_1228}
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
    # the dataset key and, as the SQL also selects gmv, the report-table read (tip rule)
    assert scan(sql_text, money) == {"h": {"dataset:ads_hourly", "sql:platform_daily_metrics"}}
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
