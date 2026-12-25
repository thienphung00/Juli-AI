# backend/src/juli_backend/services/bottleneck_engine

## Purpose

ETL-B1 (spec G-1217-bottleneck-engine v3 §6.1): the pure bottleneck engine. A shop's window and
baseline rolling windows go in; ranked signals come out (rules 1-5, strategies and trade-offs
per rule 7). Shadow: nothing writes signals or cards, and no route or screen imports it.
Pure: no database, no I/O, no clock. Level L4 (module `cards`); it imports `core` and the L3
registry (`services.metrics`) only.

## Layers

| Module | Role |
|---|---|
| `inputs` | `PeriodSums` (additive sums, `None` = unknown, never 0), `ItemSeries`, `EngineInput`, `EngineParams` (the owner's constants), `Signal`, `EngineResult` |
| `values` | the ONE place ratios are computed (registry ids over sums via `window_value`), count noise, spread |
| `floors` | floor / ceiling = baseline -/+ z·σ from the item's own rolling windows (D507) |
| `chain` | rule 1 (critical, (a), (b), thin blend), rule 2 (1 % materiality), rule 3 (shop cards) |
| `cost` | rule 5 (ads vs break-even ROAS and drift) and the margin-drop cost signal |
| `profit` | Δprofit formulas (the grill's approved dry run); one function each |
| `conflicts` | rule 4 (hide a strategy that worsens another open signal on the product) and rule 7 |
| `strategies` | `platform-matrix-v3.md` §3 as data: 26 rows, W / W* / R per platform, trade-off tags |
| `adapters` | ETL-B2: stored windows (`metric_windows` rows, plain mappings) -> `EngineInput`; `baseline_end_days` (the contract below), `baseline_rows` (the `metric_baselines` rows through `floor_of`). Unknown stays None; `net_revenue_known` NULL or 0 = cost parts unknown (D662 1); pseudo items and gift products (orders, GMV 0) dropped (D662 3); TikTok ads unknown (D393); partial windows never baseline windows (`window_is_partial`, `partial_marks`). Pure: the caller (`jobs/metric_windows`) reads the rows |
| `engine` | `run_engine(EngineInput) -> EngineResult`: ONE list ranked by ΔGMV; a cost signal enters as Δprofit ÷ the shop's baseline profit per GMV (owner Q230) |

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

## Rules

- Unknown is not zero: a missing sum gives a `Skipped` row, never a signal or an error.
- Funnel signals carry ΔGMV only; Δprofit belongs to cost signals.
- Ranking (owner Q230): one list by ΔGMV; cost items enter as Δprofit ÷ profit per GMV over the
  baseline; with profit unknown they follow the funnel signals; two cost items within 10 % of each
  other's Δprofit go in ΔGMV order.
- Floors come from the item's own history; `EngineParams` holds every constant.
