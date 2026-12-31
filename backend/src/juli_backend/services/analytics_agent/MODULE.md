# backend/src/juli_backend/services/analytics_agent

## Purpose

The analytics agent engine (batch-1120 T1): a Vietnamese seller question, or one of 5 templates,
becomes an intent, a Jev routing decision, a deterministic chain or data answer, a gated card draft
from Juli's recommendation engine, an explanation, and a stream of events. Public API:
`run(req, *, read_session_factory, llm, jev, sink, labels)`; contract in the batch notes
(`CONTRACT.md`). Pure read-only.

## Layers

| Module | Role |
|---|---|
| `types` | `AskRequest`, `Template` / `TEMPLATES`, ports (`LLMPort`, `JevPort`, `EventSink`, `DataPort`, `CardEnginePort`), `LabelTable`, `AnswerResult` |
| `routing` | intent parse (strict tool schema, restatement guard, cap 3), Jev routing questions, thresholds, cross-checks, lookup rules, `needs_choice` + resume from `pending`, product resolution |
| `applies` | owner #115: before routing, a metric the named scope cannot carry or a card kind asked to move a metric it does not move gets ONE line + buttons for what applies (`metrics.capabilities`), stop `not_applicable` |
| `chains` | orders / CTR / CTOR / GMV / profit+margin / ads / `cost_change`; step 0 freshness + coverage, formula (LMDI, rate/mix), scope, time, bottom-up fallback; `within_noise` decided at the bottom |
| `lookup` | data answers rendered by code (metric_total, top_products, daily_trend, channel_breakdown). A decline ranking of an ORDERS question ranks by orders lost; with none it says so (`lead_vi`) and no why chain runs. ETL-G4 kinds `basket_mix`, `order_value_bands`, `product_pairs`, `sales_by_hour`, `pack_prices` (`gold_reads.AGENT_KINDS`) render `DataPort.agent_read` through `agent_answer`: title = the D700 short name (`labels.AGENT_NAMES_VI`), `notes_vi` carry the basis (`labels.AGENT_BASIS_VI`), the channel (TikTok: said unknown) and for the hour kind Shopee's shop-level ads beside the lines (a product has none, said), `fresh_vi` is the newest day the agent tables themselves hold for the shop (`AgentRead.last_day`, read in the same statement), the window is named without any "so với"; a window with no stored row is "Chưa có dữ liệu ...", never 0. Routed by code (`routing.agent_question`, phrases in `AGENT_PHRASES`, decided in `routing.decide` after the traffic table) |
| `now_answers` | B2 (2026-12-08): the two now-figure code routes, decided in `routing.decide` before the Jev `fits` check (`routing.now_route`, `NOW_LOOKUPS`). `lookup="stock"`: `DataPort.stock_needs` = `stock_alert.restock.shop_needs` grouped as `restock.to_json` (+ `days_left` = runs_out_on - today), the Kế hoạch "Tồn kho" numbers: a named product (+ its variations when it has several) or the shop's products running out within `LEAD_DAYS + COVER_DAYS` / needing stock, soonest first, at most 5. `lookup="market_price"` (Shopee, a named product): `DataPort.market_price` = `market_price.market_price` then `seller_view`: median / average per unit, similar listings, unit, keyword, collected date, "cũ" when stale, own price and position; `available: false` = ONE line, the reader's `reason_text`, no number |
| `now_answers` (B10) | two more now-routes: `lookup="open_cards"` (`DataPort.open_cards`, cards not executed) and `lookup="plan_month"` (`DataPort.plan_month` = `month_plan.month_plans`, the Kế hoạch goal / month to date / forecast, called not copied). `routing.card_explain_asked` turns a card code or a pasted card into `explain_card` (stored card, never "unsupported") |
| `traffic_table` | B10 (2026-12-11): "chỉ số hiển thị và chuyển đổi" / "traffic" (or "dữ liệu / số liệu" of named products with no other metric) over any window, answered by code, decided in `routing.decide` before the now routes (`routing.traffic_question`, `lookup="traffic_table"`). One row per product (no product named: one "Cả shop" row + "Gửi tên sản phẩm để xem từng sản phẩm."), five cells (views, clicks, ctr, orders, ctor; labels from `LabelTable.metric`), each with the previous equal window and the change. Reads `DataPort.shop_daily(end, item)`; ratios come from window sums (`chains.RATIO_COMPONENTS`); days with no traffic rows are missing, not 0 (counted in a note). Short history: the window starts at the first traffic day, with "Shop chỉ có số liệu hiển thị từ dd/mm/yyyy (N ngày)."; no comparison column when the previous window has no data. Windows: `windows.long_days_of` ("N ngày" up to 730, "N tháng" = 30 days), `windows.explicit_range_of` ("dd/mm–dd/mm", year optional). Emitted as `metric_list` rows plus `columns` / `cells` (the demo renders label / value / detail only) |
| `metric_tools`, `tool_loop` | B9 tool-loop Chat, behind `JULI_CHAT_TOOL_LOOP` (OFF unless true/1/yes; OFF = the path above, unchanged; `engine.run` is the only switch). `metric_tools.tool_schema()` is generated from `metrics.registry.METRICS` x `capabilities.SCOPES` (a new registry metric reaches Chat with no Chat change); `run_tool` reads components through the `DataPort` readers (`DataPortReader`), evaluates the registry formula through `compute.raw_value` + `round_value` (no formula lives in Chat) and returns the value, the per-day series for summable metrics, or the one refusal line `Juli chưa có số liệu ‹chỉ số› cho ‹phạm vi› ‹kỳ›.` (G2). The shop's three margins (`margin`, `margin_gross`, `margin_contribution`) are handed in as `given` from the figures Tổng quan shows (overview `shop_profit.margin_pct`, the kpis' `margin_*_pct`), so the tool equals the default path; per day and per product they still need `net_revenue_known`/`cogs` (Fields needed). Not reachable yet: programme, KOL, campaign scopes. `tool_loop.run_chat` = `llm.agent` loop (<= 6 turns) over `read_metric`, `read_stock`, `read_market_price` (the B2 readers); an answer carrying a number no tool result carries, or a tool's number under another metric, period or scope (`facts.numbers_check` over `facts.facts_of_results`, Q133), is replaced by the code text (routing `figure_check: blocked` with the issues); every `read_metric` result carries `window`, `scope_key`, `platform` and `business_id` (D467); there is no free-SQL tool (`sql_query` stays off until the SQL guard, D469 D13); when every call had no data the text is exactly the refusal line. `read_agent_table` (`metric_tools.agent_tool_schema` / `run_agent_tool`): the five ETL-G4 kinds through the same `lookup.agent_answer`, emitted as the same data_answer card, the text for the model beside; a period past the newest complete day or with no stored row is the one `no_data` line |
| `entities` | answers about a named voucher, affiliate, campaign, ads line or the whole ads. Whole ads "lãi hay lỗ" (`ads_total`): spend, ads GMV, ROAS, profit after ads, both periods (`DataPort.ads_period`), never the shop profit; a campaign answer adds the Shop+ / Livestream / Khác lines and the shop's ads cost. The shop's affiliate đơn / GMV are the Tổng quan TTLK row, the flagged order lines (`ServiceData.affiliate_figures`: the stored channel days the funnel's TTLK row reads, `channel_split.load_channel_window`, without the whole channel-split payload (G-SPEED); `affiliate_row` only when no day is stored; D696 rule 9; missing = no answer, never 0); the shop's commission is gold's `cost_affiliate`, the settlement deduction (D670, D695); one product's đơn / GMV / commission keep its affiliate lines (`ServiceData.product_affiliate_from_lines`, D677: product gold has no affiliate figures yet; the R4 guard's one allowlist row here). `entity_totals` reads only `affiliate` (D674: voucher / no_voucher / all removed) |
| `advisor`, `levers` | the advise loop (#52/#53): `emit_plan` = lead + actions {lever, card_ref, why}; `levers` is the finding -> lever table as data (enum from `kinds.py` minus the out-set, tool-result tags); code validates schema, refs, card kind == lever and numbers only |
| `cards` | G1-G5, Jev picks actionable / kind / product / version, engine values via `CardEnginePort` |
| `writer` | writer prompt, alignment check, sanitiser, code template |
| `facts` | what the writer is given and the numbers check: a number must trace to a given value; a value given with its metric / window / scope (`Fact`, `writer_input`, `facts_of_results`) traces only a number whose clause names that metric, period and scope, if it names one (Q133: no figure under a nearby metric's name). Untagged values (contribution shares, advisor / summary digests) trace on value alone |
| `step4` | owner #128: every figure a frame shows, built by code in the contract's names and carried as `figures` (with `frame`) on the data answer / advisor tool result: `ads` (own vs Shopee ROAS, own orders = Shopee direct_order, profit / order, CPA, ads profit #121, under-budget days, F6 Δ / day per change; `lines` + `total_spend` = the ads cost outside the campaigns and the shop's ads cost), `ads_total` (the whole ads, two periods), `voucher_plan` (thresholds on `adapters.order_values`, groups from the engine's one draw #116, options), `voucher_analysis` (the tabs' voucher view); the model never reads them |
| `frames/` | step 5 (owner #128, layout #137): `contract` (the `Step4` record + the step-4 `figures` field names), `blocks` (the block library + the code leads), `writer` (the QUESTION picks the frame: `question_type`; fixed orders; lead first, one headed table, details folded, cards, one assumptions line; the model's checked pick for other answers; `step5`), `validator` (number / metric / window / role / claim checks; single dates outside the window, a sale day or "tuần trước / này" on the wrong side, a claim with no handed evidence) |
| `followup` | owner #136/#138: `keep` = the answer's step-4 result (topic, scope, entities, period, metrics, card refs, the figures the frame showed), emitted as a `kept` event and stored with the answer (never streamed); `classify` picks the kept result a question refers to (question-scoped: another topic / scope / metric / period, "phân tích lại" or unsure -> fresh); `answer` = 1-3 sentences from it by code, a small table only for a breakdown |
| `followup` (carry, D435) | a continuation ("còn lợi nhuận thì sao?") with no product and no period of its own takes the last answered turn's: each answered why / lookup intent emits one private `kept` record (`v` = `CARRY_VERSION`: resolved item, product phrase, period slots, window); `carry_into` (engine, after the parse) fills the one intent's slots, `carry_dec` the resolved item / preset window. Only the newest record, only a phrase that continues (`còn`, `thế còn`, `vậy còn`, `và`); an own product or period wins; an unrelated question inherits nothing |
| `present` | path row, stop labels, status lines |
| `fmt`, `windows`, `mathx`, `labels` | Vietnamese formats + direction, comparison windows, formulas, per-platform labels |
| `gold_reads` | D670 (t2-chat-gold): Chat's typed reads of gold. `read_days(session, ids, ReadWindow, ReadScope)` / `read_window(...)`: registry ids (a `METRICS` id or a stored gold component such as `line_gmv`), a window and a scope (shop, platform, business, level shop / product / channel, product); ORM selects over `shop_` / `product_` / `source_metrics_daily`, no `text()` SQL; `read_window` sums the stored days (days without order data out) and the registry evaluates (`window_sum.window_value`). An id gold does not store at a level raises `UnreadableId` (never 0); SKU-only and residual product rows are not products. Every result carries its scope, business and platform included (D467) |
| `gold_reads` (ETL-G4) | the five agent day tables (D693; migration 170) read by typed functions, one grouped query per table: `read_basket_mix` (variations merged to products, orders / units / GMV, known pack units + orders left out), `read_order_value_bands` (50k bands, the shop or one product; AOV and multi-product share from the registry; `orders_from_threshold` = `registry.orders_at_or_above`), `read_product_pairs` (top pairs, or the pairs of one product), `read_sales_by_hour` (GMT+7 hour, channels summed, split kept in `totals`), `read_ads_by_hour` (a thin adapter over the one typed loader `facts.ads_hours.load_ads_by_hour`, which the registry names as `ADS_HOUR_SOURCE`: Shopee's own shop-level ads by hour, one order_type per shop-day (placed, else paid, D715), never subtracted; a day whose placed rows hold only the hour-00 segment is skipped and counted; this module holds no hourly-ads dataset key, the R4 guard flags one) and `read_pack_prices` (price per single unit from the registry over the known-pack units only; unknown units counted). `read_agent(session, kind, window, scope)` is the one dispatch (`AGENT_KINDS`); an `AgentRead` carries rows, totals and the scope (platform and business). The basis is written once in the module docstring: product basis (paid, not cancelled, not refunded), TikTok channel unknown, unknown pack NULL and counted, no stored row = no data (never 0 đơn). No view, no `sql_query`, no role change (D670) |
| `data_service`, `cards_service` | the real adapters over the analytics services and the recommendation engine. `ServiceData`'s day readers (`shop_daily`, `_item_daily`, `source_daily`, `product_daily`, `ads_known`) read through `gold_reads`; `last_complete_day(end)` is `facts.anchor.last_complete_day(as_of=end)` (R1: the one latest-day query; no inline copy, `test_facts_anchor`); `scope_ids()` = platform and business for the tool results |
| `engine` | `run`: wires everything and emits the events |

## Rules

- Read-only: no write, no materialize, no `choose` / `create_manual`; sessions come from the caller's
  read-only factory and are rolled back. A card is a draft until T3's send creates it.
- No second formula: money and rates come from `shopee_analytics` (overview, channel split,
  metric-view, critical) and `shopee_recommendations` (generators, versions, result store).
- NULL is never 0; a source with data on < 50 % of the days is missing; unknown `o:*` sources render "Khác".
- Frames change ONLY step 5: a frame reads the intent's `Step4` record (events, advisor tool
  results, drafts, chain JSON) and nothing else: no session, no engine, no window of its own
  (`tests/unit/analytics_agent/frames/test_frames.py` fails if one does). A sentence the
  validator rejects is dropped; the frame stays. Refusals / unsupported / questions get no frame.
- The LLM only writes the explanation from pre-formatted values; every explanation passes the sanitiser;
  seller-facing numbers use `fmt` (8,728,160 đ, 42.8 %, 3.07 %).
- One card path (owner #112, every kind): a Chat card is the daily job's card -- the daily
  candidate of exactly that kind, else the kind's generator (`generators.candidates_for`), then
  `service.build_one` + `service.store_results`; kind == lever, title by the kind's own rule.
  At most 3 cards, estimable by Δ profit first; a card with no estimate reads "—" + one
  line of why (#151); a kind with no spec builder is text with the Shopee steps
  (`levers.steps_vi`), never a card (#124 Q5-Q7). A draft is Nháp until "Gửi vào Đề xuất".
- Whole-ads profit after ads (#121 on every credited order) = ads GMV x (1 − cancel rate) ÷ ROAS
  hoà vốn of that window − spend (registry `channel_profit_ads`, read by
  `data_service.ads_period`; the total cost ratio is the registry's `cost_marketing_pct`). Lãi / lỗ
  is read from its sign only, never from ROAS vs ROAS hoà vốn. A window with a day the ads report does not cover shows
  no ads figure ("—"), never a partial sum.
- Days compared: every period reader clips to the newest complete day (`windows.clip_to_freshness`,
  lookup, entities, chains, advisor), the same number of days both sides.
- A lead-in ("…:") goes with the content it introduced (`frames.validator.orphan_leadins`); a row
  combining several vouchers shows no date range.
- Stock and market price (B2): answered by code from the screens' readers, no second formula, no card,
  no model for the numbers; unknown = "—", never 0; a stock question about a past period keeps today's
  stop (stock is a now-figure); no P25 / P75 and no other shop's listing, title or id; TikTok has
  neither (`stock_needs` -> [], `market_price` -> None: one "no data" line).
- Stock-outs are mentioned, never a card. COGS, fees, shipping and packaging are mentioned in
  `cost_change`, never a card.

## TikTok data layer (T2, platform-aware; the engine uses it since T3, below)

- `ServiceData(factory, shop_id, platform="shopee")`: the default is Shopee and every Shopee path,
  query and body is unchanged. Only a port built with `platform="tiktok"` takes the paths below;
  the engine admits a platform through `_platform_has_analytics` (`services/capabilities`).
- Ads gate (W3-Q5): `ads_known(a, b)` is true only when EVERY day of the period has an ads
  figure (not "any day"). Closed: `overview`, `critical` (the `ads_gate.SPECS` fields), the margin
  cells of `metric_view`, `cost_lines` / `cost_lines_pair` (all None), `product_profit` (a dict of
  None with `reason_code` `ads_scope_missing`) and `product_profit_rows` ([]) give no number.
  `shop_daily` keeps its ads columns only when every row up to `end` has one (the raw rows carry
  no period, so a partial series would add up to a partial spend).
- No TikTok source: `voucher_figures`, `ad_lines`, `ads_period` -> None; `campaign_rows`,
  `budget_days`, `open_cards`, `stock_events`, `stock_needs` -> []; `market_price` -> None; `entity_totals` -> `UNKNOWN_ENTITY`
  (`unknown` = `TIKTOK_UNKNOWN_REASON`). Unknown is never 0. `open_cards` is [] by design, not a
  gap: every card mode (advise / weekly / explain / create) stops at `NO_TIKTOK_CARD_VI` before it
  is read (T3, below), so no TikTok answer matches or overlaps a card.
- Tab cửa hàng (`trang_shop`): `source_daily` rows get `orders` None and `in_total` False;
  `chains` leaves a row with `in_total` False out of every source sum and rate / mix. Label
  "Tab cửa hàng" (`labels.tiktok_labels`); TikTok kinds carry no Shopee wording.
- Names: a TikTok port adds the `products` names (`PlatformItemsRepo.listed_names`, the same read
  as `Catalog.display_name`) to the listing map.

## TikTok Chat ON (T3)

- Platform questions go to `services/capabilities` (layering rule R9): a platform has Chat when
  `can(p, "read_shop_totals")` is not `none`; `reads_seller_centre(p)` (orders read from the
  Seller Centre pages) decides cards, the ads gate, the templates and the data paths.
  `ServiceData` gets the request's platform.
- Gate: an ads-dependent metric (`ADS_DEPENDENT_METRICS`) on TikTok is "—" (`ads_scope_missing`)
  unless `data.ads_known` is true on EVERY day of the current AND comparison period; it runs
  before any product is resolved, and ads entities (`ADS_ENTITIES`) get one "no data" line.
- Advise / weekly analysis / explain / create on TikTok: one label line (`NO_TIKTOK_CARD_VI`),
  no draft; the Jev router is not asked for plan / create / explain intents. A follow-up never
  reads ads money out of a kept result.
- Templates: `templates_for(platform)`; TikTok = GMV, conversion, visibility
  (`API_SHOP_TEMPLATE_KEYS`); the others are refused before any model call. The route lists them
  through `juli_agent_api.templates_for`.
- Prompts: a TikTok ask wraps the model port (`_PlatformLLM`): "Shopee" reads "TikTok Shop";
  a Shopee ask uses the port as is (byte-identical).
