# backend/src/juli_backend/services/shopee_analytics

## Purpose

P90 step 7: the stored Shopee data wired to the pure `services/shopee_profit` package, and the
read APIs for the shop screens -- Tong quan, Phan tich, San pham, Xep hang. Definitions are
`fasttrack/contracts/p90-metrics.md` (the authority; a change there is a change here).
Read-only: nothing here writes.

## Layers

| Module | Role |
|---|---|
| `windows` | 7 / 30 / 90 days, calendar month, custom window; the previous period (same length, the days before); `choose_periods` (exact > contained > approx) |
| `fee_table` | fee formula when the order export has no actual fee: `platform_fee_formulas` row for the category > code-level seed for client shop B's categories (contract 10a, `shopee_vn_non_mall`) > shop default (flagged) |
| `catalog`, `rules_view` | items and the SKU -> item resolution; the seller's cost / packaging / target rules |
| `loaders` | repositories -> detached dataclasses per shop and window; says which stored rows stand in for the window (`basis`, `days_covered`) |
| `engine` | order lines -> `OrderLine` + cost + fee context -> waterfall; cost coverage split real / assumed |
| `compute` | one window's `PeriodView` (profit, flows, ads allocation, levers) shared by every builder |
| `overview`, `matrix`, `product`, `critical`, `rankings` | pure builders -> JSON-ready dicts |
| `cost_rules` | pure: Chi phí marketing and its three parts, unknown vs true 0 (the Tổng quan screen and its workbook) |
| `revenue_lines` | pure: the Tổng quan workbook's "Lợi nhuận" sheet figures (D673, w4-r4): the Doanh thu block (cancelled / in transit / refunds / delivered / unknown status / offers / payout) from the lines and Shopee's totals, and the ladder's lines from the window's gold days; the export copies them and holds no line maths |
| `queries` | one async function per screen (the routes call these) |
| `agent_lines` | ETL-G4: the order lines of some days as the agent tables read them (`domains/agent_tables` `AgentLine`), through `engine.to_shop_lines`; called by the chain's `windows` step and `scripts/rebuild_agent_tables.py` (here so line money stays the engine's, R4 guard) |

Routes: `api/routes/demo_shopee_analytics.py` (seller scope, `/v1/demo/shopee/*`) and
`api/routes/ops_shopee_analytics.py` (Ops viewer, `/v1/ops/shops/{id}/shopee/analytics/*`).
Repositories: `repositories/shopee_analytics.py`.

Beyond the screens' numbers: `matrix` rows carry numbers 1 and 2 against the previous period and
the Thẻ sản phẩm children (only when `item_traffic_sources` day rows exist), and the matrix has an
`unassigned` row of its own ("Chưa gán sản phẩm" = shop GMV − Σ product GMV, absent when 0;
never inside `products`), so products + unassigned = the shop GMV (ETL-G1 gap 5); the product page
carries `header.versions` (snapshot changes), `daily` (GMV / orders / views / clicks by day),
`ads.campaigns` and `freshness`; the overview carries `freshness` (newest stored day per dataset).
`critical` adds a product-level Lượt xem (search) item against the shop median when the per-source
day rows exist. Card references are attached by the routes (`services/shopee_recommendations/refs`),
never here.

## Rules (from the contract; each has a test)

- Order basis: confirmed = has a payment time (14). GMV, orders and AOV use every confirmed line;
  profit uses delivered / accepted-refund lines only. A line never paid is not an order.
- Flows come from aggregates, never order lines; five flows + `chenh_lech_nguon` add up to the
  shop GMV; Thẻ sản phẩm children are a drill-down, not a sum.
- Ads are an overlay ("trong do"), labelled `đơn đã đặt`, never added to a confirmed total. The ads
  report is allocated to the window (per campaign the best-fitting report window, prorated by days)
  and scaled so the total equals the daily ads figures; the basis is in `ads.allocation`.
- Costs: imported SKU / product cost wins, else gia von = 1/3 of list price (`assumed`); packaging
  falls back to 0 (`assumed`). Every profit figure carries `cost_coverage` (real / assumed / unknown).
- Fees: actual (order export) wins; per-order components are charged once per order.
- Rankings: rows + `few` + `others` + `mix` == the cell's change for additive measures
  (`gmv_per_day`, `profit_per_day`, `orders`); ratio measures say they do not add up.
- A missing input is `None` with a reason, never 0. A missing target is no item, never a default.

## Must not

- Write to the database, or call the network or the clock (the caller passes `as_of`).
- Put a buyer field, an `order_ref`, a voucher code or any key starting with `buyer` in a payload
  (the Ops masking layer would blank it; tests scan every payload).
- Import from routes. Read tables through `repositories`, not raw SQL.
- Re-derive a number `services/shopee_profit` already computes.


## KOL (P91 D-9, D-11)

`kol` builds KOL x sản phẩm x kênh rows from the affiliate-marked order lines (migration 118 keeps
`kol_key`, public handle, channel, campaign type, MCN flag on the line). Commission per line:
the report's `Chi phí(₫)` (`ingest/affiliate_commission`, G-15), else the product's targeted-campaign
rate, else its open-campaign rate (`kol_rates`), on the line's `buyer_paid` (order value after the
shop's discounts, shipping excluded); the profit waterfall is re-run with it. Per row: orders, units,
GMV, commission, net profit, sample cost (Mẫu KOL), profit after samples, ROI incl. samples =
(net - sample) / (commission + sample), `roi_shopee` = Shopee's creator-export ROI as exported,
payback orders, `low_data` below 10 pair orders. Clicks exist per creator only (`kol_clicks`). `KolPool`
carries the same facts for the KOL cards. Entry points `queries.kol_table` / `queries.kol_product_tab`;
`kol.pair_daily` is the KOL x product daily series the measurement reads.

## WindowTotals and the materialized daily tables (P97 D85.2)

- Product-row cost components (ETL-B8 / B11): every `product_metrics_daily` row (both platforms)
  carries the nine ladder components (`net_revenue_known`, `cogs`, `packaging`, `fees`,
  `shipping_net`, `affiliate_commission`, `offer_promo`, `offer_voucher`, `offer_combo`) from the one
  `components_of` the shop row uses, over the product's pairs (`materialize.product_components`,
  `basis=view.pairs`). The `__residual__` row takes the pairs of no product row, so products +
  residual = the shop row per component. A product-day with no known order stores 0 (not NULL), with
  `net_revenue_known = 0` as the not-known marker.

- `metrics.py` -- `WindowTotals`: headline GMV / đơn = Shopee shop totals, views / clicks, ads,
  profit, biên, and the product splits (order lines scaled to the totals, whole đồng, residual
  kept). AOV / CTR / CTOR hold no formula: they are metrics-registry reads over those totals (R3,
  D456). `view.window_totals` is what every screen reads: the stored daily rows when every day of
  the window is complete, else the raw tables. `ShopMetrics` / `view.metrics` are a shim kept
  only for the exports (`profit_bridge`, `collect`) until w4-r4;
  `tests/unit/test_r3_shopmetrics_ratchet.py` names exactly the files that still read them.
  D610 (amends D606): a screen window with no Seller Centre day whose order lines do not cover
  it (`PeriodView.window_gmv_unknown`, the sparse shop) shows GMV / đơn / AOV as missing, and
  `cost_rules.runs_no_ads` gives it no "runs no ads" 0 (GAP-live-sparse-shop-missing-as-zero). A
  window with at least one Seller Centre day keeps D469 D6 ("n/m ngày có dữ liệu").
- `gold_window.py` (R3-window-profit-not-day-sum, D468b) -- a screen window's profit, Biên lợi
  nhuận, the known-cost share and the profit ladder (Lãi gộp, Lãi đóng góp, the three margins, the
  TTLK / Ưu đãi cost lines) are the SUM of its stored gold days, through
  `metrics.window_sum.sum_days` + the registry (`window_value`), never a second one-pass line
  computation (a one-pass window could sit thousands of dong away from Σ days while every single
  day matched).
  `stored.load_stored` fills `StoredWindow.components` (each day by `stored.day_components`;
  `other_marketing` is NULL in every stored day, so a day with orders counts it 0, the same 0
  `shop_profit` charges) and `profit_withheld` (a TikTok day stored without profit). The gold path
  applies when `rows_policy != "raw"`, the window has stored rows, no day withholds profit and no
  data day lacks its stored row outside the S6 partial window (`rows_missing`: GMV comes from the
  lines there, so profit does too); the
  raw policy (the materializer itself, fee backtests) keeps the line computation that writes the
  days. `shared.shop_profit_raw` and `channel_split._kpis` (shop scope) read it; a product scope
  stays on the lines.
- `stored.py` (read), `materialize.py` (build) -- `shop_metrics_daily` /
  `product_metrics_daily` (migration 123; the `shopee_*` names until 134). `after_ingest` is the
  gateway hook (tag 4: the payload period, the order days of the orders a post wrote, and the
  days stamped `detail.fee_rate` with an older learned phí dịch vụ rate; past `HOOK_MAX_DAYS`
  they are marked outdated for `rebuild_outdated`); `nightly.py` (`shopee-layer4-rebuild` beat)
  rebuilds every active Shopee shop's last 14 data days;
  `scripts/backfill_shopee_metrics.py` backfills a shop.
- `stored.load_gold_days` / `stored.window_gmv` (w4-r4, ETL-R4, D667) -- the two gold readers
  decision code outside this package reads money through (it may not select the L1/L2 money
  columns itself). `load_gold_days(session, shop_id, first, last, *, item_id=None,
  products=True)` gives `GoldDays`: per day the shop row with order data (`GoldShopDay`: GMV,
  orders, `known_profit`, buyer-paid, line GMV, no-costed-order flag) and per item and day the
  item row (`GoldProductDay`: scaled `gmv` / `orders` / `units`, unscaled kept-paid
  `line_gmv` / `line_orders`, profit), variation rows and `RESIDUAL_ITEM` out, product rows only
  on data days; `data_days` = the days whose shop row has `orders` not NULL (a day without one
  is no day, not 0). Readers: `shopee_recommendations.measure` / `running`,
  `shop_diagnosis_daily.gold_source`. `window_gmv(session, shop_id, days)` is the registry's
  `days`-day GMV ending on `facts.anchor.last_complete_day`, summed by
  `metrics.window_sum.sum_days` (`(None, None)` without a complete day); the Ops summary
  (`ops.overview`) reads it.
- `juli_backend.facts.anchor` (R1.F5) -- the one window end: `load_anchor` (the last day with
  `shop_overview`, replaced by the last complete materialized day when that differs), `anchor_day`
  (+ the layer-4 fallback), `default_as_of`, `anchor_for` (the payload's anchor). `windows.choose_anchor`
  and `loaders.load_anchor` are shims; the payload names the day.

## Missing days and unknown costs (P100-A, B.17)

- A day whose order data never arrived (`shop_overview` without đơn, or all-zero with no visitor
  and no click: `loaders.order_day`) is NULL in `shop_metrics_daily`, never 0. Window sums
  (`stored.load_stored`), the funnel base (`funnel.load_rows`) and the spread series leave it out;
  `WindowTotals.coverage()` says "N/30 ngày có dữ liệu" on Tổng quan, Sản phẩm and Luồng.
- A day with orders and no costed line has a NULL profit (shop and product), never 0.
- Tổng quan screen (`channel_split` `kpis` / `kpis_prev`) and Excel (`services/exports`), one
  rule (`cost_rules`): Chi phí marketing is unknown ("—") when any of its three parts is unknown,
  and so are the workbook's ratios and totals on it. Ads of a window without ad-cost data are
  unknown. True zeros only (`cost_rules.true_zero_costs`, Shopee): no affiliate-marked order line
  in the scope, a covered day without an order, a product without an order in a covered period
  (no line, no stored order, no Shopee product total inside the period), a shop that runs no ads
  over the periods read. Tổng chi phí, ROI, profit and margins keep the ladder's own inputs.
- A product row never counts more đơn / GMV than its shop's day; rows on days without order data
  (stale pre-P99 stamps) are ignored on read and rewritten by the backfill.

## Unavailable days of a product (F2, forecast grill 2026-11-16)

- `unavailable_days` (pure, stdlib only, so TikTok can call it later): from stock reads, a product's
  out-of-stock days (every read of the day sums to sellable 0; variation rows summed, item row only
  when there are no variations; unknown sellable ignored) and unlisted days (any read
  `listing_status == "unlisted"`). A day with no read is available; nothing is carried forward.
- `funnel.load_rows` fills `FunnelRows.unavailable` (`{item_id: days}`, GMT+7 days via
  `stock_alert.stock_basis.local_day`) from `stock_history`; the default is empty.
- `forecast_base.adaptive_base` with `item_ids` drops a day when ANY product of the scope is
  unavailable: its rows leave the sums, the day leaves every day count and the F3 `daily` series.
  A metric with no event left is `low_data`. Shop scope (no `item_ids`) is unchanged.
- The stock-history read filters on `(shop_id, read_at)`: index `ix_stock_history_read`
  (migration 134).
- `forecast_base.own_conversion` (new ads, batch 1201-f F1): one product's orders (product day rows) over its
  source-row clicks on the same days (days with a stored click count, unavailable days out), on the shortest
  14 / 30 / 60-day window with `MIN_EVENTS` such orders. Never the product table's clicks (they miss no-sale
  days). It reads the source rows as stored: a product-day stored twice by the two traffic datasets halves the
  conversion until the loader de-duplicates.

## Canonical tables and the order day (T5, migration 134)

- The fact tables are platform-neutral: `order_lines`, `order_settlements`, `affiliate_lines`,
  `stock_history`, `shop_metrics_daily`, `product_metrics_daily`, `source_metrics_daily` (the ORM
  classes keep their `Shopee*` names; the old table names are `security_invoker` views for one
  release). Renamed columns: `platform_subsidy`, `ship_platform_subsidy`, affiliate `status` and
  `variation_id`, stock `variation_id`.
- Times are `timestamptz` (`models.shopee_profit.CanonicalTime`): order times come back aware in
  GMT+7, `read_at` aware UTC. Every per-day reader groups and windows by the stored `day` (the
  GMT+7 day of `ordered_at`), never by `ordered_at.date()` / `func.date(ordered_at)`; a line built
  in memory falls back to `RawLine.order_day`.
- Order-line statuses are `models.shopee_profit.ORDER_LINE_STATUSES` (CHECK on the table); the
  writer stores an unknown value as `in_transit` when paid, else `pending`.

## One calculation (batch-1117b R11, R12, C4)

- **R11 profit counts all ads** (b1202-ads, owner 02/12: "only real ad spend"). `shop_profit.known_cost_profit`
  charges ALL the ad spend of the window: the sum of the `ads_days` per-day spend (every day, with or
  without orders, known costs or not, in transit, order data missing), else the ads report's total. The
  per-day known-cost share, the 25/11 C1 in-transit share and the `ads_no_order_days` line are retired
  (the key stays in the payload at 0). A stored day without a known-cost profit stores `-spend`
  (`materialize._no_order_day_profit`, ROWS_VERSION 10), so the days sum to the window.
- **R12 one ads source.** `ads_days.resolve_ad_days`: a day the daily Shopee report (CSV) has takes the
  report; the Connector fills only days the report lacks; then the period spread. A day after the newest
  Connector read with no report row stays missing (B.3). `day_sources` says which source each day used.
  A type stored twice (raw `o:productgmvmax_` beside `ads_auto_bid` / `ads_roas_custom` of the same
  day and order type) counts once via `loaders.unique_ad_rows`, in the loaders and in materialize: the
  raw row is dropped only when the listed row states every figure the raw row states, equal (cost to
  the đồng); a raw row with a figure of its own stays, so no stated figure is lost.
- **C4 product channels.** `Catalog.name` never returns "unknown" (`sku:unknown` = "Đơn không khớp sản
  phẩm"); the picker (`channel_split_products`) and Phân tích product list drop unmatched `sku:` ids
  (picker returns them as `unmatched`, `selectable: false`). Product channel GMV partitions the product
  GMV via `channel_split.partition_channels` (ads capped at GMV as a placed-order overlay, TTLK next,
  Organic the rest); the raw ads figure stays as `ads_overlay_gmv` / `overlay_gmv`.
- **One calculation per channel (batch 1224 owner-screen-1226, D695 / D696, v10 §6.7).** The
  materializer is the ONE writer of `shop_channel_metrics_daily` / `product_channel_metrics_daily`
  (`materialize.channel_cells`, `_write_channels`, ROWS_VERSION 23: the triggered backfill is
  `rebuild_outdated`) and of gold `affiliate_gmv` (the flagged lines, `channel_split.flagged_affiliate`).
  A shop day's cells: TTLK = the flagged lines, Quảng cáo = the ads report capped by the rule
  (`metrics.allocation.channel_day`; `capped_gmv` = the overlap the cap took off), Organic the rest;
  ads / organic cells only when known. Quảng cáo reads through the ONE named input
  (`channel_split.channel_ads_input`, registry `CHANNEL_ADS_GMV` / `CHANNEL_ADS_ORDERS`, Q276).
  Shop-level readers (`channel_split._figures` → funnel rows, `profit_split`, export day rows, Chat)
  take the window from `channel_split.load_channel_window` (folded by the pure `facts.channel_days`): Quảng cáo the platform figure, the
  `channel_overlap` row (registry `channel_overlap_gmv` / `channel_overlap_orders`) the named line,
  so organic + ads + TTLK − overlap = the total row = the headline (`close_total`). A data day
  without a cell makes that channel unknown for the window, never a partial sum. Rows carry
  `label` (`ROW_LABELS`, per platform). The TTLK row's `cost_affiliate` is the settlement deduction
  on every covered line (`ladder.affiliate_cost`, D695) and it names `unflagged_orders`.
- **Rule 9 at product level (D696).** A product's TTLK đơn / GMV are its flagged, kept lines
  (`channel_split.flagged_affiliate(view.pairs, item)`) on the Kênh rows (`split_rows(...,
  affiliate_lines=)`), the product picker, Phân tích (`metric_view.assemble(..., affiliate_now=,
  affiliate_before=)`), the KOL flow cell, the Phân tích KOL cell (`rankings._cell_other("kols")`),
  the KOL compare strip (`kol_compare.stream_strip`, basis `BASIS_LINES`) and the overview's
  affiliate block; the traffic report keeps the views / clicks (funnel-only). Organic child rows
  stay on the traffic basis.
- **Untrusted overview days (D712, narrows D708 ask 7).** One handler, at the gold writer:
  `materialize.rebuild_days` asks S5's marker (`services.ingest.read_days.untrusted_overview_days`:
  a one-day pre-0.3.54 Connector placed / confirmed row with no 0.3.54+ row of that type) and writes those days' gold `gmv` / `orders` / `aov` NULL,
  `complete` false (`with_unknown_overview`; line figures and the TTLK cell stay). Gold readers
  (windows, the anchor via `last_complete_day`) need no call of their own; the raw shop_overview
  reads of `shopee_recommendations.measure` and `shopee_kpi.job.load_series` (`ca_shop`) call the
  same function. `channel_split.load_channel_window` takes only days with a known gold `gmv`, so
  the channel sums cover the headline's days and add up to it. No line-vs-overview band.
- **TikTok TTLK (rule 9, coordinator ruling 2026-12-26).** TikTok's channel table has no flagged
  affiliate lines: its TTLK đơn / GMV (and the product picker's `affiliate_gmv`) read unknown, as
  Chat's affiliate entity does (`analytics_agent` `UNKNOWN_ENTITY`); the analytics `lien_ket`
  source keeps only the row's views / clicks (funnel-only).
- **Capped Quảng cáo share (G-ONE-CALC).** `channel_figures` returns the stored capped cell
  (`ADS_CAPPED`); the funnel's Quảng cáo row and the profit split's carry it as `capped_gmv`
  (additive; `gmv` stays the platform figure) and `channel_components` reads it: the table,
  the export, the product allocation and Chat take the ads' profit on one share, no
  platform − overlap arithmetic.
- **One commission (GAP-walk-n1..n3, e2/e3).** `channel_split.gold_commission(view, product_id)`
  is the affiliate cost of a stored window: the shop's gold days' `affiliate_commission`, a
  product's own `product_metrics_daily` rows (`StoredProduct.affiliate_commission`). The TTLK
  tile (`_kpis`), the table's Hoa hồng TTLK column and its total (`_on_gold_commission`), the
  registry channel profit (`channel_components`), the product allocation's own cost and the
  export's Theo ngày days (the stored channel cell's commission) all read it; the lines' figure
  stands only on a view without gold days.
- **Late ads report, one per-day answer (GAP-walk-n5, K2, e3).** `channel_split.load_channel_day_cells`
  is the ONE per-day channel read: the stored cells of each data day, and for a day built before
  its ads report (a TTLK cell, no Organic / Quảng cáo) the registry channel rule over that gold
  day with the day's ads figure (`loaders.load_ad_days`), what a rebuild would write. The screen's
  window (`load_channel_window`) sums it; the export's Theo ngày reads the same days, and a data
  day without a cell stays unknown there (never re-split on the traffic basis). A Theo ngày shop
  day's profit is `gold_window.day_profit_shown`: that day as the screen shows it as its window.
- **A window with a day an older rule built (GAP-rebuild-22-23).** The channel read path checks
  `detail.rows_v`: a data day below `materialize.ROWS_VERSION` has no current channel cell (its
  table row, if any, is ignored) and sets `ChannelCells.old_rule` on the window. `_split_of(...,
  old_rule=True)` then shows every channel row "—" (GMV / đơn and every money column, the overlap
  line, a product's rows and Khác), and the total row is the scope's card: never the #49 split
  shown as current, never figures of two rules. The days are rebuilt by
  `measure.rebuild_outdated_isolated` (shop chain `_learning`, every Shopee chain run).
- **Unknown ad sales on a product's Quảng cáo row (GAP-walk-n4).** Under the 2026-12-03
  allocation a product whose ad sales are unknown has a 0 Quảng cáo weight; `_apply_allocation`
  shows its Quảng cáo DT thực, đóng góp and lợi nhuận ròng "—" (its cost stays). The allocation,
  Khác and every total keep the allocated figures (`allocate_to_products`' `ads_unknown`).
- **Channel tables' one writer.** `materialize._write_channels` writes `shop_channel_metrics_daily`
  and `product_channel_metrics_daily`, one statement per table model (the writer map's
  extractor sees each; pinned in `tests/unit/test_one_writer.py`).
- **TTLK basis (b1203; superseded by D696 above, shop and product).** TTLK GMV / đơn are Shopee's traffic-report affiliate figure everywhere: the
  channel cards, the Kênh table (`profit_split` gets them as `streams` from `_split_of`), the product rows
  and the workbook. A product with no report figure shows a dash (no order-line fallback). Commission and
  profit stay line based; shop profit does not change. GMV / đơn of Organic and Quảng cáo are no longer blanked
  by `UNKNOWN_WITHOUT_AD_SALES` (only the cost / profit cells are), as in the workbook.
- **Theo tháng (b1203).** The months of the period take profit and Chi phí marketing from the Theo ngày
  rows; a last row "Chưa chia theo ngày" holds what the period counts and no day shows, so months + that row
  = the period. The month before the period is read on its own window.

## TikTok days in layer 4 (P101 W3 t1)

- `materialize.rebuild_days` builds TikTok days with the same one-day view (canonical order lines
  + settlements → profit, both margin terms, cost coverage; delivered-only, refund cost rule, no
  tax). `tiktok_days.overlay` then puts the A-34 analytics on the rows of a day they cover:
  headline GMV / đơn / units = the shop-grain analytics row (one đơn per order), views / clicks =
  the products' A-34 totals (sources `analytics`, `complete` True); product rows = each product's
  A-34 total (the residual row holds the gap to the shop total); source rows from the
  channel blocks the poll keeps (`traffic_breakdown.A34_BLOCKS`, read via
  `shop_diagnosis.channels`): Thẻ sản phẩm / Video / LIVE / Tiếp thị liên kết split by
  `split_sources` over the shop total (the gap to it in `chenh_lech_nguon`); `trang_shop` (Tab cửa
  hàng) stored with its own views / clicks / GMV, orders 0 (NOT NULL column;
  `detail.trang_shop_orders_known` False, routes return None), in no sum. Ads stay NULL.
  W3.1: a day without A-34 blocks stores the residual row alone (the five source rows are absent,
  never 0; a rebuild deletes rows an earlier build stored). Readers (`channel_split.breakdown_missing`)
  show every source "—" with `source_breakdown_missing` when no day of the window has the breakdown;
  a mixed window sums the sources over the days that have it, and `chenh_lech_nguon` (TikTok row
  only when non-zero) holds the rest, so sources + gap = the shop total.
- A day without a shop-grain row (lag), or all-zero analytics beside order lines, keeps the order-line
  numbers and stores `detail.analytics_through` (the newest covered day before it).
- Profit for `tiktok_days.SETTLEMENT_ONLY_PLATFORMS` shops: no fee formula rows reach the view;
  a day with a delivered order that has no settlement has profit / margin terms NULL (its products
  and sources too), never a formula estimate. Owner W3-Q5 = a: while such a shop has no ads spend
  source (TikTok before the Business API scope) its stored profit / margin_profit (shop, product,
  source) are NULL with `detail.profit_reason = "ads_scope_missing"`; the before-ads figures sit in
  `detail.profit_before_ads` / `margin_profit_before_ads` and the components (`buyer_paid_known`,
  `cogs_coverage`, `line_gmv`) stay.
- Shops without analytics rows (every Shopee shop) are unchanged byte for byte
  (`tests/unit/test_w3_t1_shopee_unchanged.py`). `rebuild_recent` is the nightly rebuild
  (`tiktok-layer4-rebuild` beat) of the shop's own last 90 days: the window ends on the shop's newest
  data day (never after today), not on today, so a shop whose data ends long ago keeps the span its
  screens show; a TikTok hook run longer than `HOOK_MAX_DAYS` marks the older days outdated; the TikTok day hook (`record_touched_days`) runs `after_ingest`
  for platform `tiktok` (`MATERIALIZED_PLATFORMS`).
- The engine sees a TikTok shop's lines once `repositories.shopee_analytics` reads the shop's
  own platform (t2, `own_platform(shop_id, table)`: the shop's platform when it holds rows of it in
  that table, else `shopee`, so a Shopee read never changes); the W3 tests stand in for it.

## TikTok on the seller routes (W3 t2)

The seller analytics routes (`/demo/shopee/overview` ... `kol-section`, not the two exports) are open
to TikTok shops (`capability_gate.ANALYTICS_DATA_PLATFORMS`) and read the platform-neutral layer-4
rows. A shop with no raw anchor anchors on its newest complete layer-4 day (`queries.resolve_window`,
`facts.anchor.anchor_day`; a Shopee shop resolves as before). `channel_split` / `metric_view` take
`platform`: on TikTok the shop total leaves out Tab cửa hàng (`channel_split.total_base`), Organic =
Thẻ sản phẩm + Video + LIVE, Quảng cáo is `None`, and a row / luồng whose cell is missing carries
`unavailable` (metric -> registry reason code). Shopee payloads gain no field. No data answers 409
`no_tiktok_data` (Shopee: `no_shopee_data`).

## Default period, ad-type rows, one GMV (batch-1126 r2-ana, owner #85/#94/#99)

- `default_period`: a request with `period=auto` (what the seller / Ops routes get when no
  `period` is sent) opens on the newest 30-day window whose known-cost share of GMV passes the
  profit gate (D747: `shop_profit.profit_reliability`, cost coverage >= 70 % and line completeness >= 95 %
  on the day rows' line figures; a window with a day built before ROWS_VERSION 24 keeps
  `shop_profit.share_passes`, 70-100 %), stepping the end back one day at a time, at
  most `MAX_STEP_BACK_DAYS` = 30; none passing keeps the newest window. One stored-row query
  (`shop_metrics_daily.gmv` + `detail.known_cost_gmv`, ROWS_VERSION 5); a row without the key
  makes its windows unknown. `queries.resolve_screen_window` is the one entry point; overview,
  matrix, critical, ranking, product page, channel split (+ products), metric view and the
  Tổng quan export call it, and the payload names the window in `default_period`
  (`from` / `to` / `days` / `moved_days` / `max_back_days` / `profit_shown`). The whole view
  uses that window. A chosen period (7d / 30d / 90d / month / custom) is never moved.
- Tổng quan's channel rows (shop level): `ads_livestream` ("Livestream") and `ads_other` ("Khác":
  unknown types + the spend no type explains) after DVHT Sản phẩm / DVHT Shop+, only when their
  spend > 0. Every ads-report row carries `spend`; the four add up to `kpis.cost_ads`.
- `overview.kpi_strip.gmv` / `.orders` and `gmv.shopee_gmv` / `.shopee_orders` are WindowTotals
  (`shop_metrics.gmv`), never the raw window total `PeriodView.shop_gmv`.

## TikTok product names, product page price and stock, partial periods (batch-1201-b, #70 / #72)

- No TikTok job writes `platform_items`. `load_context` fills `Catalog.product_names` from the
  shop's `products` rows (`PlatformItemsRepo.listed_names`; empty for any other platform).
  `PeriodView.names` uses them where the catalogue has no name (`Catalog.display_name`), so Phân
  tích, the rankings, the product picker and the product page share one name. These ids are not
  catalogue items: no listing, cost or fee rule changes.
- Product page header of a TikTok shop (`load_item_header`, `ItemHeader.source = "products"`):
  stock = the sum of the product's `inventory_items` rows; price = `products.price` only for a
  product with exactly one SKU row (it is the first variation's price). Nothing stored is `None`,
  never 0; no order-line price stands in. A listed product opens even when it sold nothing.
- `queries.product_page` loads a TikTok shop's selected windows with `compute.ROWS_PARTIAL`: a
  data day without a stored row does not raise `RowsNotMaterialized`. Such a window
  (`PeriodView.stored_days_only`) sums only the stored rows (GMV, đơn, AOV, line GMV / đơn, the
  daily series); the previous-period figures, profit, five numbers, price range, price levers and
  the SKU / cost rows are `None` / empty, and a partial 30-day window gives no "Biên cuối". The
  Shopee gate, every other screen and the Ops route are unchanged.
- **Fee learning (batch-1203b).** `fee_table` learns from the shop's own settlements: the phí cố định
  rate per item (settled single-item orders, newest weigh most, under 10 orders = not learned, order of
  authority DB row > learned > seed category > name hint > default 10.5 %) and a flat per-order PiShip
  line with an effective date (`fee_piship`; no such rows = no component). Settled orders keep their
  actual fees; only the estimate for unsettled orders moves. Every constant is in
  `services/metrics/registry.py` (`FEE_*`). Known open item, HELD (owner 2026-12-03): Shopee charges the
  fixed fee and the 6 % payment fee on the price after round-amount shop vouchers but before irregular
  (percent-type) vouchers; the formula takes every voucher off. Not implemented until the voucher type
  is confirmed from raw order data.
