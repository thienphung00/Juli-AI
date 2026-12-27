# backend/src/juli_backend/services/shopee_profit

## Purpose

Pure profit arithmetic for the Shopee "broad -> precise" pipeline, aligned with
`fasttrack/contracts/p90-metrics.md` (the authority; a change there is a change here): fee
formula by date, per-order waterfall, traffic flows from aggregates, price levers, product and
shop profit, floor price / max discount, what-if scenarios, the five numbers. No DB, no I/O,
no clock; `Decimal` VND; frozen dataclasses.

## Public API

- `as_of_list_price` (batch-1204 T1): `resolve_list_price(snapshot, ordered_at, paid)`, `pick_snapshot`,
  `paid_unit_price`, `is_eligible` -- the strict accept rule for the list price of a Connector line
  (catalogue snapshot as of the order, 3-day stale limit `registry.OFFER_PRICE_STALE_DAYS`, campaign
  window / type / price when present), else UNKNOWN (never a 0 discount). Pure.
- `as_of_store` (the one DB-bound module here): `resolve_rows` (read-only, used by
  `shopee_analytics.loaders.load_order_lines`), `recompute_as_of_prices` (the job: writes
  `original_price`, `promo_kind` discount, `price_source` as_of_snapshot; idempotent; triggered by a
  snapshot post and `recompute_shop` in the daily rebuild), `dry_run_read_path` (dryrun_job.py).
- `fees`: `FeeComponent`, `FeeFormula.fee(line, fixed=)`, `FeeFormula.split_fixed(weights)`,
  `FeeSchedule.formula_on(date)`. Fixed per-order fees are charged once per order.
- `order_profit`: `OrderLine`, `SkuCost`, `AdsPool`, `line_profit(...)`,
  `profit_lines(...)` -> `ProfitBreakdown` (`contribution` = before ads; `profit` = after the
  DISPLAY line-level ad split). `profit_lines` takes whole orders (splits fixed fees).
- `flows`: `build_flow_tables(rows, shop_gmv=, shop_orders=, product_totals=, ads=)` ->
  `FlowTables(shop, products)`; five flows (`the_san_pham_khac` = Thẻ sản phẩm - Trang shop, D-4; `shopee_kpi` keeps `the_san_pham` = incl. Trang shop,
  `trang_shop`, `live`, `video`, `lien_ket`) + `chenh_lech_nguon` residual row; CTR / CTOR /
  AOV, exact identity `gmv_by_identity()`, ads as an overlay (`FlowMetrics.ads`).
- `sources`: `build_source_matrix(...)`, `assert_additive(...)` -- price lever only
  (`combo` > `khuyen_mai` > `voucher` > `khong_uu_dai`) from order lines.
- `shop_profit`: `product_profits`, `shop_profit(pairs, campaigns=, product_ad_spend=,
  other_marketing_costs=, export_gmv=)` -> `ShopProfit` (contribution, total / unattributed ad
  spend, profit, margin, cost coverage, GMV reconciliation, break-even ROAS per product);
  `pools_from_product_spend` reconciles the display line ad split to the ads report.
  The R1 profit gate (D747, `profit_is_reliable`): `profit_reliability(...)` -> `Reliability` (cost
  coverage = known / delivered lines >= 70 %; line completeness = kept lines / (headline GMV -
  cancelled GMV) over the days whose headline is Seller Centre's total, >= `MIN_LINE_COMPLETENESS_PCT`
  95 %); `delivered_line_net` / `day_completeness` are the day-row figures (ROWS_VERSION 24); a
  window without them keeps `share_passes` (70-100 % of known / headline).
- `floor`: `FloorInputs`, `compute_floor(...)` -> `FloorResult`.
- `five_numbers`: `snapshot_from(pairs, ad_spend, ...)`, `five_numbers(before, after,
  spend_cap=)` -> discount, dGMV / dchi (+ `giam_chi`), margin, orders, AOV, spend/day vs cap.
- `whatif`: `voucher_whatif` (usage model of contract 7: `VoucherRule(usage_limit, per_user_limit)`,
  `usage_rate` u, `voucher_days` / `window_days`; `per_user_limit` is accepted and reported as
  `per_user_limit_status="not_enforceable"` (no buyer key exists), never changes a number; returns used, cost, per-order organic vs
  ad-attributed, floor breaches, break-even, spend per day, and the five numbers),
  `price_change_whatif`, `ads_whatif` -> `{certain, predicted}`.

## Contract 10 additions

- `fees`: bases `item_after_seller_promo` (phí cố định, per item) and
  `order_after_seller_promo_plus_shipping` (phí xử lý giao dịch, per order; needs optional
  `OrderLine.buyer_shipping_fee` / `bank_promo`, NULL = 0, summed over the order's lines);
  `shopee_vn_non_mall(fixed_fee_rate, effective_from)` = fixed % per item + 6 % per order +
  3.000đ per order. Per-order components are computed once on the whole order and split by value.
- `OrderLine.status` (`OrderStatus`, default delivered): cancelled / in transit / refund "not
  received" -> no fee, no profit, outside buyer_paid and coverage (GMV and order counts stay);
  accepted "Hoàn tiền ngay" keeps the fee (revenue 0, goods and packaging lost, no commission).
- `shop_profit`: `AdsFigures(spend, gmv, direct_gmv)`; `ProductProfit.roas_broad` /
  `roas_direct` / `ads_below_break_even` (break-even compared with ROAS trực tiếp);
  `AdCampaign.roas_broad` / `roas_direct`.

## Rules (see each module docstring)

- Rates are fractions, `*_pct` outputs are percent points (0.1). Fees/ads/floors round to
  đồng half up; offered discounts round down to 1.000đ. Missing input -> `None` + reason,
  never 0. `predicted` only multiplies a caller range; nothing here forecasts.
- Margin = profit / buyer_paid everywhere. Cost coverage < 100 % (contract 9) -> margin =
  (covered contribution - (covered products' ad spend + unattributed x covered share) - other
  x covered share) / covered buyer_paid, flagged, never extrapolated; shop `profit` in dong is
  `None` unless coverage is 100 % (components `covered_ad_charge`, `covered_margin_profit`
  stay); below 100 % the one shop figure is `known_cost_profit` (whole known orders; ETL-G1
  gap 2 removed the per-line `profit_on_covered`).
- Product profit = sum(contribution) - ads-report spend by product; shop profit = sum(contribution)
  - total spend of all campaigns - other marketing costs. The line-level ad split is display only.
- Flows come from aggregates, not order lines; they add up to shop GMV via the residual row.
- Voucher number 2 is `None` (`chi_status="needs_volume"`) in the certain layer; it appears
  in `predicted.extra_revenue_per_extra_spend_low/high` only when a `PredictedRange` is passed.
- Voucher: used = min(Q x u, usage_limit), Q scaled to the voucher's days; cost = used x average
  discount of a qualifying order. u defaults to 1 (`usage_rate_source == "default_1"`).
- Affiliate cost (D695, v10 §6.7 rules 1 and 7): `ladder.affiliate_cost` = the settlement
  commission (`pb.commission`) of every covered, known line, flagged or not, the one figure on
  every surface; `ladder.unflagged_commission_orders` counts the orders whose commission it holds
  without the affiliate flag (the TTLK row names them; Q15 open on their cause).

## Must not

- Touch a database, network or clock; import from routes or repositories.
- Hard-code which base a Shopee fee uses -- it is `FeeComponent.base`.
- Derive traffic flows from order lines or add ads as a row of the flow sum.
