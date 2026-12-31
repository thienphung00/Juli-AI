# backend/src/juli_backend/services/bottleneck_signals

## Purpose

ETL-B5 (spec G-1217-bottleneck-engine v3 §6.4, G-ONE-CALC, A1): the one read of the stored
bottleneck engine result (`bottleneck_signals`, written by `jobs/bottleneck_signals` only). Every
screen that names a bottleneck reads it here: TikTok Phân tích (`/v1/demo/analysis`), Shopee
Phân tích (`/v1/demo/shopee/metric-view`), the builder's "Điểm nghẽn"
(`/channel-split/products` `weakest_metric`), their Ops twins, and the exports' critical items.
Level L4 (module `cards`).

D690 / D853: only a shop whose `bottleneck_engine` switch is on (an Ops-only shop rule, off by
default: `shop_rules.rules.bottleneck_engine_on`, passed in by the caller as a `SwitchRead`)
reads the signals. Any other shop gets state `off` and its screens keep today's picker (builder
`weakest_metric` from `channel_split`, exports' `queries.critical`). The switch is looked up once
per request and nothing else is read for an unswitched shop. It is not `decision_read_switches`
(the ETL-R5 cut-over, set by the decisions backfill). Its one writer is
`shop_rules.rules.set_bottleneck_engine`, called only by `PUT /v1/ops/shops/{id}/bottleneck-engine`,
which writes an Ops audit row (`bottleneck_engine_set`) for every change.

## Public API

| Name | Role |
|---|---|
| `read_signals(session, shop_id, *, window_days=None, level=None, item_id=None)` | `ShopSignals` of the shop's Settings window (or `window_days`) on the newest judged end day; request-memoised (`core.request_memo`) |
| `settings_window(session, shop_id)` | the shop's `engine_window` rule (ETL-B7), 7 when unset or invalid |
| `ShopSignals` | `state` (`judged` / `not_judged`), `window_days`, `end_day`, `stale`, `signals` (rank order); `top`, `weakest_metric_by_product()`, `as_json()` (the routes' `bottleneck` block), `state_json()` (without the list) |
| `StoredSignal` | rank, level, item (`None` = shop), metric, kind, path, current, reference, drop, ΔGMV, Δprofit, strategies, stale (floats, JSON-ready) |
| `switched_on(session, shop_id, switch)` | D690: the shop's switch, once per request (request memo); `None` = off |
| `screen_signals(session, shop_id, switch, *, item_id=None)` | `read_signals` for a switched-on shop, else `OFF_SIGNALS` with no further read |
| `SwitchRead`, `OFF`, `OFF_SIGNALS` | the switch callable type; the `off` state and its answer (no window, no signals) |
| `FUNNEL_METRICS`, `JUDGED`, `NOT_JUDGED` | constants |
| `with_signals(session, shop_id, body, *, switch, item_id=None)` | the Phân tích body plus `bottleneck` (`as_json`; `off` when not switched on) |
| `with_weakest_metric(session, shop_id, body, *, switch)` | switched on: `weakest_metric` from the signals; else the body's own; plus `bottleneck` (`state_json`) |

## Must not

- Recompute or re-rank a signal, or fall back to an old picker when nothing is judged (the
  "not judged" state is the answer).
- Write or commit.
- Be read inside a screen's read cache (`kpi_cache.read_cache`): the writer's Core DELETE +
  INSERT bumps no `data_version`, so the routes add the block after the cached body.
