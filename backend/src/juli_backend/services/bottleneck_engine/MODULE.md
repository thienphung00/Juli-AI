# backend/src/juli_backend/services/bottleneck_engine

## Purpose

ETL-B1 (spec G-1217-bottleneck-engine v3 §6.1): the pure bottleneck engine. A shop's window and
baseline rolling windows go in; ranked signals come out (rules 1-5, strategies and trade-offs
per rule 7). ETL-B4: the chain's `bottleneck` step stores its result in `bottleneck_signals`
(`jobs/bottleneck_signals`, stamped `ENGINE_VERSION`); nothing writes cards from it yet, and no
route or screen imports it.
Pure: no database, no I/O, no clock. Level L4 (module `cards`); it imports `core` and the L3
registry (`services.metrics`) only.

## Layers

| Module | Role |
|---|---|
| `inputs` | `PeriodSums` (additive sums, `None` = unknown, never 0; ETL-B3 adds `affiliate_gmv`, `affiliate_orders`), `SkuPrice` and `ItemSeries.sku_prices` (ETL-B3: a product's SKU price after discounts, floor and window units, current window only), `ItemSeries`, `EngineInput`, `EngineParams` (the owner's constants), `Signal`, `EngineResult` |
| `values` | the ONE place ratios are computed (registry ids over sums via `window_value`), count noise, spread |
| `floors` | floor / ceiling = baseline -/+ z·σ from the item's own rolling windows (D507); `COST_RATIO` (stored in `metric_baselines`) and `COST_CEILING` (`COST_RATIO` plus the ETL-B3 shop ratios `affiliate_ratio`, `offers_ratio`, judged at run time only) |
| `chain` | rule 1 (critical, (a), (b), thin blend), rule 2 (1 % materiality), rule 3 (shop cards) |
| `dips` | ETL-B5 t5 (D846): the (a) single-day check. `leave_one_out(series, metric)`: removes the worst day the caller's read picked (`ItemSeries.worst_days`, `WorstDay`: one per metric, the day whose removal raises the window value most, ties to the earliest) and gives the window value without it (ratios through `values.metric`; views scaled by D/(D-1)); `too_few_days` under 3 data days (edge 2), `unavailable` when there is no row or the read's window sums differ from the stored window (edge 5) |
| `cost` | rule 5 (ads vs break-even ROAS and drift), the margin-drop cost signal and ETL-B3's rows (below); rule 3 for cost (`shop_cost_cards`, `EXPLAINED_BY`) |
| `profit` | Δprofit formulas (the grill's approved dry run); one function each |
| `conflicts` | rule 4 (hide a strategy that worsens another open signal on the product) and rule 7 |
| `strategies` | `platform-matrix-v3.md` §3 as data: 26 rows, W / W* / R per platform, trade-off tags |
| `adapters` | ETL-B2: stored windows (`metric_windows` rows, plain mappings) -> `EngineInput`; `baseline_end_days` (the contract below), `baseline_rows` (the `metric_baselines` rows through `floor_of`). Unknown stays None; `net_revenue_known` NULL or 0 = cost parts unknown (D662 1); pseudo items and gift products (orders, GMV 0) dropped (D662 3); TikTok ads unknown (D393); partial windows never baseline windows (`window_is_partial`, `partial_marks`). `with_worst_days` (ETL-B5 t5) puts the worst-day rows on the asked products as `worst_days`. Pure: the caller (`jobs/metric_windows`) reads the rows |
| `engine` | `a_candidate_items(EngineInput)`: the products whose rule 1 reaches (a) (the caller reads their worst days only). `run_engine(EngineInput) -> EngineResult`: ONE list ranked by ΔGMV; a cost signal enters as Δprofit ÷ the shop's baseline profit per GMV (owner Q230). `ENGINE_VERSION` (ETL-B4) stamps the stored rows: bump it when a rule or what a Signal carries changes (the deploy backfill rewrites the stored end days) |

## Input contract (B2 / B18 fill it)

`ItemSeries.baseline_windows`: rolling windows of the window's length (7, 30 or 90 days),
stepped by 7 days, newest last, covering 84 days for windows 7 and 30 and 180 days for 90, with no
overlap with the current window (set `PeriodSums.end_day` on them and an overlap is skipped with
`baseline_overlaps_window`). Fewer than 6 windows with the metric known: the item is thin for it.

Partial windows (round 2 of ETL-B2/B18): a window whose range starts before the item's first gold
day with order data (the shop row's, for the shop) is partial: it covers days the item had no
history for, so its sums are low. A partial window is never a baseline window and never reaches
`floor_of` (it would bias the floor low): `adapters.engine_input` leaves out every stored row with
`partial` set (`adapters.window_is_partial` decides it at write time), and
`adapters.partial_marks` / `baseline_rows` record what was left out (`partial_windows`,
`current_partial` on the `metric_baselines` row). A partial current window stays the window (it
is marked, not dropped; every baseline window before it is partial too, so the item is thin). A
gap day in the middle of history is not partial: it keeps the registry convention
(`window_sum.sum_days`: a day without order data is no day of the window).

## Single-day dips (ETL-B5 t5, D846)

An (a) candidate must survive leaving out the window's worst day for its metric: when the
window value without that day is no longer below baseline by a material ΔGMV (1 % of the period
GMV), the candidate is dropped and the next one is tried; with none left, rule 1 goes on to (b)
as when (a) is empty. The stored window value stays the one the floor, the baseline and the
signal's figures use (G-ONE-CALC); the worst day only is removed. The worst
days come from `product_metrics_daily` (gold, confirmed), read by
`jobs/metric_windows.load_engine_input` in one statement for `a_candidate_items` over the current
window's days, one row per product and metric (egress S1, D684 option B: never every day), none
when there is no candidate. Not applied: critical (the window value decides), (b), cost rows (no (a) path) and the
shop level (no (a) branch). `EngineResult.a_leave_one_out_unavailable` counts the candidates whose
check could not run (kept as before); the job logs it. `ENGINE_VERSION` b4.2.

## Cost rows (design note §6.2, ETL-B3, D688)

| Row | metric key | trigger | Δprofit (`profit`) |
|---|---|---|---|
| Shop / Product · Ads | `ads_ratio`, `ads_roas` | ads ratio over its ceiling; direct ROAS under break-even | `cost_ratio_drift`; `ads_under_break_even` |
| Shop · Affiliate | `affiliate_ratio` | `cost_affiliate_pct` over its ceiling AND affiliate orders at or below their baseline (mean of the baseline windows' totals); orders unknown: `Skipped` | `cost_ratio_drift` |
| Product · Affiliate | `affiliate_rate` | `channel_cost_pct_affiliate` (commission ÷ the affiliate share of net revenue) >= `margin_contribution` (before ads and commission); no affiliate sale: no signal | `channel_loss` of `channel_profit_affiliate` |
| Shop · Discount | `offers_ratio` | `cost_offers_pct` over its ceiling | `cost_ratio_drift` |
| Product · Discount | `margin`, `price_floor` | margin under its floor; a SKU's price after discounts under its floor price | `margin_drop`; `floor_shortfall` = Σ (floor − price) × that SKU's window units (units unknown: `Skipped`, never GMV-scaled) |

- **Ratio basis.** Every cost ratio is the registry `cost_*_pct`, a share of NET REVENUE, as the
  ads ratio. The design note writes "÷ GMV"; the engine keeps the registry's one definition
  (G-ONE-CALC). Δprofit back to the baseline ratio is then (current − baseline) × net revenue.
- **ROAS basis (D688 1).** Shopee's per-product direct ads GMV counts PLACED orders, as reported
  (B9); the `ads_roas` signal carries the note `roas_basis:placed`. Break-even comes from the
  confirmed margin. The spend is the gold one ad cost per product (decision #39).
- **Shop ROAS is unknown in ETL-B3** (`Skipped`): the shop row has no direct ads GMV (gold
  NULL), and the products' B9 rows cover product campaigns only while the shop spend covers all.
  The Shop Ads card comes from the ads ratio and rule 3.
- **Floor (D688 2).** The floor price is the existing rule (`shopee_recommendations`
  `RecoEnv.floor_price`: operating floor, else absolute), read by the caller through
  `loader.floor_prices` and handed in as `SkuPrice`; the engine never computes a floor price.
- **Rule 3 for cost.** A Shop cost card is shown only for the part the product cards on the
  metrics in `EXPLAINED_BY` don't explain (`ads_ratio` <- `ads_ratio`; `affiliate_ratio` <-
  `affiliate_rate`; `offers_ratio` <- `margin`, `price_floor`); the new shop rows carry S-level
  strategies only.

## Stored windows

The windows step (`jobs/metric_windows.update_shop`) stamps every `metric_windows` row with
`WINDOWS_STAMP` (the registry version + `WINDOWS_VERSION`). ETL-B3 bumped it (`b3.1`: the
affiliate columns of migration 168 and the B9 ads fill): rows are rebuilt automatically by the
windows step on the first chain run after deploy (windows version bump), baselines with them; no
manual step.

## Rules

- Unknown is not zero: a missing sum gives a `Skipped` row, never a signal or an error.
- Funnel signals carry ΔGMV only; Δprofit belongs to cost signals.
- Ranking (owner Q230): one list by ΔGMV; cost items enter as Δprofit ÷ profit per GMV over the
  baseline; with profit unknown they follow the funnel signals; two cost items within 10 % of each
  other's Δprofit go in ΔGMV order.
- Floors come from the item's own history; `EngineParams` holds every constant.
