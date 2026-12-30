# backend/src/juli_backend/services/metrics

## Purpose

The metric registry (owner decisions T5, T6, T8): every number a seller, Ops, a reviewer, the
recommender, the measurement, an export or an agent tool sees is one id here with one formula
over canonical components. Design: `docs/architecture/metric-registry.md` (draft 2; owner
decisions §11). Pure: no DB, no I/O, no clock.

Who evaluates it today: `shopee_profit/ladder.py` (profit ladder, margins, cost lines; feeds the
Tổng quan KPIs through `shopee_analytics/channel_split.py`), `shopee_analytics/cost_rules.py`, and
`analytics_agent/{registry_reads,chains,entities}.py` (Chat). Since R3 (W4) no module divides a
registry ratio by hand: CTR / CTOR / AOV / margin everywhere go through `compute.ratio_value` /
`ratio_float` (or `shopee_profit/registry_ratios.py`), and `compute.required_ratio` where the
caller's own guard already rules out a zero denominator (it raises `RatioInvariantError` naming
that guard, never a 0). `tests/unit/test_registry_single_source.py` is the CI guard: it derives the
registry's ratios and `PARAMS` from `registry.py` and fails on any hand-written copy outside this
package; its allowlist is empty (`ALLOWED_RATIOS = ()`). Read a metric through this package (see
`analytics_agent/registry_reads.py`), never re-divide.

## Layers

| Module | Role |
|---|---|
| `registry` | `MetricDef`, `SourceSpec`, `METRICS` (every §5 id), `PARAMS`, `DERIVATION_VERSION`; formulas as data (`("div", "gmv", "orders")`); `ADS_HOUR_SOURCES` / `ADS_HOUR_SOURCE` name Shopee's ads-by-hour sources and their one loader `facts.ads_hours.load_ads_by_hour` (outside `METRICS`, no contract change) |
| `components` | `COMPONENTS` (§4 ids + the ones a §5 metric needs, `in_doc=False`), the `Components` value type |
| `compute` | `evaluate(metric_id, components) -> MetricValue`; `change`, `per_day`; `kol_status` |
| `capabilities` | owner #115: the ONE capability table: scope -> metrics measurable (`SCOPES`, `measurable`), card kind -> metrics moved (`MOVES`, `moves`), section 8 (`SECTION8` = `kinds.WIRING`), and the refusal lines Chat shows. `tests/unit/test_metric_capabilities.py` fails when a registry key or a card kind has no row |
| `promo_rows` | TD-22: `flash_product_totals` (product row, else model rows, never both) and `voucher_totals` (shop-funded only) feed the `flash_sale_product_*` / `voucher_*` ids |
| `allocation` | `channel_partition` (§6), `shop_lines` (§7 "Cả shop" lines), `channel_overlap`, `channel_day` (one day's capped Quảng cáo and the overlap line, v10 §6.7 rule 2); the window's overlap đơn is the registry's `channel_overlap_orders` = ads đơn − `ads_orders_capped` (the stored capped Quảng cáo đơn), evaluated by `channel_split.channel_figures` (G-ONE-CALC) |
| `copy_vi` | D580/D604: `COPY_VI` -- the owner-approved Vietnamese copy per metric id (`short_vi`, `aliases_vi`, `formula_text`); `registry._with_copy` applies it when `METRICS` is built and raises on a missing or unknown id |
| `entities` | ETL-R3: `ENTITIES` -- one row per (business, platform, level, id field) a metric can be read at; `entity(platform, level)`. `tests/unit/test_r3_metric_guards.py` fails when a metric's `levels` or `sources` do not resolve to a row |
| `discounts` | ETL-G1 gap 21 (D609): `DISCOUNT_TYPES`, the dimension of `channel_profit_before_discount_<ch>`; `discount_amounts` gives each type's amount from components a view already holds (combo = `offer_combo`; shop / product / smart voucher `None` with a reason code: the stored data cannot tell them apart, never 0) |
| `window_sum` | R3 (D468b): `sum_days` -- a window's components are the sum of its gold day rows (missing is not zero; days without order data are out; profit unknown without a known-cost order), `window_value` -- a rate of the window from the summed components, `METRIC_WINDOW_DAYS` (7/30/90, named apart from the Connector read windows), `days_with_data`; ETL-B18: `WINDOW_FIELDS` (what a stored window holds) and `windows_for_end_days` -- the windows of many end days as differences of cumulative sums, equal to `sum_days` on every end day (`tests/unit/test_b18_window_cumsum.py`) |
| `top_categories` | ETL-I2 (D753): `GoldTopCategories` -- the shop's main leaf categories for the Connector's plan: the 30-day gold `units` (then `gmv`) per product via `MetricWindowsRepo.units_by_item`, summed per leaf and ranked by `services.ingest.market.main_categories`. The one DB-reading module here: it implements the L0 `services.ingest.top_categories.TopCategories` Protocol and is bound at the app wiring (`api/app.create_app`) |

## Stored windows (ETL-B18, migration 162)

`models/metric_windows.py` (`MetricWindow`, `MetricBaseline`) and `repositories/metric_windows.py`
(`MetricWindowsRepo`, the one writer) belong to this module (L3). `metric_windows` holds the
7 / 30 / 90-day sums of the gold day rows per (shop, item or NULL = the shop, window, end day);
`metric_baselines` the engine's `floor_of` baseline / σ / floor or ceiling per engine metric.
A window starting before the item's (or the shop row's) first gold day with order data is stored
`partial` and is never a baseline window (`bottleneck_engine/MODULE.md`, input contract).
Gold basis `confirmed` only. The writer is the per-shop chain's `windows` step
(`jobs/metric_windows`) and `scripts/rebuild_metric_windows.py`; nothing reads them yet
(shadow, D453 2; B4 in W5). Ratios are never stored.

Generated TS contract: the web app's generated metrics registry, written by
`scripts/gen_metric_contract.py`; `tests/unit/test_metric_contract.py` fails when it is stale.

## Chat ratios (D10-registry-chat-ratios-x, D432)

Chat reads these through `compute.raw_value`, passing derived parts via `given=`; each is `None`
when a part is unknown or the denominator is 0. Test: `tests/unit/test_d10_registry_chat_ratios.py`.

| id | formula | caller passes |
|---|---|---|
| `profit_per_order` | profit ÷ orders | given `profit` = Σ per-order profit × đơn, `orders` = Σ đơn (order-weighted) |
| `profit_rate_order_value` | profit_per_order ÷ aov | given `profit_per_order`, `aov` (or `gmv` + `orders`) |
| `voucher_cost_pct` | voucher_cost ÷ voucher_gmv | `voucher_gmv` = the GMV of the orders the cost was measured on (the known ones), not net revenue |
| `voucher_cost_per_order` | voucher_cost ÷ voucher_orders | components, or given directly |
| `cpa` | cost_ads ÷ ads_orders (≤ 0 → `None`) | `ads_orders` = the campaign's own-product orders; spend with no own order is a stated loss in Chat, not a ratio |
| `break_even_added_basket` | voucher_cost_per_order ÷ profit_rate_order_value (rate 0 → `None`) | given both parts; a rate < 0 means no basket pays the voucher back, so the caller shows none (it is a figure the registry still divides) |

## Rules (each has a test in `tests/unit/test_metric_registry.py`)

- A bare id in a formula is a component when one exists by that id, else a metric.
- Ratios from summed components; a summable metric is a sum / difference of summable ids.
- Missing is not zero: a `None` operand makes the metric `None`; ÷ 0 or ÷ `None` is `None`.
- Rounding once, on the metric asked for (`shopee_profit/money.py` helpers).
- Cost-dependent metrics carry `coverage` (`cost_coverage`) and `partial` below 100 %.
- A formula change bumps `DERIVATION_VERSION`, and the TS file is regenerated.

## TikTok traffic sources and reason codes (W3, decision #7)

`TRAFFIC_SOURCES` says which sources a platform has. TikTok has Thẻ sản phẩm, Video, LIVE (Organic)
and Tiếp thị liên kết (TTLK), which add up to the shop total, and Tab cửa hàng (`trang_shop`), which
is a row beside them (`counts_in_total` is False; orders / CTOR / AOV are `None`, see
`SOURCE_METRIC_GAPS`). Quảng cáo and the Shopee residual are `None`. `source_reason` /
`metric_reason` give the reason code a screen shows beside a `None` (`ads_scope_missing`,
`source_not_on_platform`, `tab_reports_no_orders`); a missing value is never 0. A change here bumps
`DERIVATION_VERSION`.

## Must not

- Read the database or the clock (a later step wires `components` to layer-4 tables).
- Hold an `if shopee:` -- a platform's source is data in `sources`.
