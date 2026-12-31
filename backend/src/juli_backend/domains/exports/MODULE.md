# Exports (module 13)

The Excel reports of the demo app: Tổng quan (`services/tong_quan_xlsx.py`), Kế hoạch
(`services/ke_hoach_xlsx.py`), the sheets they share (`report_sheets`, `notes_sheet`,
`profit_bridge`, `sku`, `_style`, `_cached_values`) and `services/collect.py`, which reads every
figure through the app's service functions. The builders hold no database access and invent no
number: every figure is an input or a formula over the sheet's own cells (the metric registry is
the source of truth, D456). No order-line read here (w4-r4 ETL-R4): the "Lợi nhuận" sheet's
figures are `shopee_analytics.revenue_lines` (D673, the ladder from gold days); the SKU actuals
stay a line-level split of the view's own loaded lines (gold has no SKU grain), net of
`RawLine.returned_qty`.

Moved in split Phase 2 (ETL-M13, D453) by the pattern in `domains/stock_alert/MODULE.md`: the old
`services/exports/*` paths are `sys.modules` shims with a `.pyi` beside each, until Phase 5.
Stock alert is read through `domains/stock_alert/facade.py` only (`data`, `forecast`,
`stock_basis`, `restock`). Routes stay in `api/routes/shopee_analytics_common.py`.
`scripts/exports/make_examples.py` builds the two example reports from the sample shop.

The critical items (product cause / fix and "Phân tích & đề xuất", ETL-B5) are the stored
bottleneck signals of the shop's Settings window (`services.bottleneck_signals.read_signals`,
`collect.critical_item_of`), in the engine's rank order: the bottleneck every screen names, never
re-picked here; nothing judged -> no rows. D690 / D853: only for a shop whose `bottleneck_engine`
switch is on (`collect_tong_quan(signals_switch=...)`, the routes pass
`shop_rules.rules.bottleneck_engine_on`); any other shop, or no switch given, keeps today's
`queries.critical` read.

A Tổng row never sums over a "—" cell (GAP-walk-e4): on Theo sản phẩm and Theo ngày, a column
with an unknown row takes the period's own figure (the overview's), else "—"; a product row whose
GMV and a channel are unknown, and "Cả shop" of a period with an incomplete cancelled total (owner
Q95), show "—" rather than a sum of their channels. Theo ngày's shop days read
`channel_split.load_channel_day_cells` (the screen's per-day channel answer; a day without a
current cell is "—", never re-split on the traffic basis) and `gold_window.day_profit_shown` (the
day's profit as the screen shows that day as its window).
