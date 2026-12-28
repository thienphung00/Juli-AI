# backend/src/juli_backend/services/shopee_recommendations

## Purpose

P90 step 8 (ADR-121, `fasttrack/contracts/p90-metrics.md` sections 8, 11, 12): the Shopee
recommendation cards. Generators per family on top of `services/shopee_analytics` (critical
list, product pages, floors) and `services/shopee_profit` (the certain layer), ranking, the
predicted range, the learning loop, the simulation priors. Shape copied from `services/agent_runs`:
a service package behind a thin route (`api/routes/demo_shopee_recommendations.py`,
`api/routes/ops_shopee_recommendations.py`).

## Layers

| Module | Role |
|---|---|
| `kinds` | families, change kinds, section 8 wiring (`WIRING`), ADR-118 proposal kind, read-back kind, simulation kind, Seller Centre page, sliders |
| `env`, `loader` | `RecoEnv`: the analytics `PeriodView` of the last 30 days + live ads / voucher settings, locks, calibration, acceptance, simulation. `loader.load_env` is the only reader. `loader.forecast_stale(env)` is the one old-data rule for a forecast (builder and Chat): it takes `env.today`, so load with the real clock as `now` |
| `evaluate` | the certain layer per family, all arithmetic from `shopee_profit` (`voucher_whatif`, `price_change_whatif`, `profit_lines`, `five_numbers`, floors) |
| `generators` | candidates per family, driven by the critical list + an opportunity pass; fitted to the floors |
| `mega` | `mega_sale`: children re-priced ONCE on the same orders, one lever per line, floors across the stack, one cap; `fit_children` |
| `prediction` | lift = preset prior x calibration factor (shop evidence shrunk, `MIN_SHOP_RESULTS` 5, `K` 5) x coverage scale; simulation prior weighted by its gate; lift -> dGMV / dprofit P10-P90 |
| `plan` | ADR-107 measurement plan: MDE (alpha 5 %, power 80 %) -> 14 / 28 days / "khó kết luận" |
| `sheet` | execution sheet and the `change = {change_kind, target, expected}` the `executed` event carries (`card_events/verification.py`) |
| `cards` | one card = the frozen proposal payload |
| `listing` | the listing family's pure core: title audit (missing / late / > MAX_TITLE_CHARS), deterministic title rewrite from the shop's own words + core keywords, keyword promotion within five "Chính", unit price |
| `refs` | `attach_card_refs`: `card {id, family, title, at_stake_per_month}` on the analytics payloads (seller: published cards; Ops: drafts too) |
| `ranking` | contract 11: hard filters, gap-share score at P25, fallback dGMV/tháng, "đáng thử" slot |
| `learning`, `impact`, `measure` | calibration, coverage, acceptance statistics; ADR-077 ratio-form DiD; readings at the plan end and the natural-experiment backfill |
| `sim_priors` | the `juli-sim/priors/v1` loader (schema: `~/juli-sim-pilot/funnel/README.md`) |
| `fill_queue` | P97 D85.6: `enqueue_for_approval` queues `shopee_fill_jobs` (migration 124) for an approved card version; `jobs_for_shop` / `report` serve the Connector (token's shop only); `captured_ref_of` feeds `mark_executed`. Kill switch `CONNECTOR_FILL_LISTING`. Combo is not queued (TODO, T4's tier spec) |
| `product_queue` | P91 D-1: the per-product queue of open cards (`shop_proposals.product_queue`), pure `assign`, `requeue_products` / `requeue_shop`, `measuring` (`product_measuring`) |
| `versions` | P91 D-2: 2-4 versions per card; `ALTERNATIVES` = the one place that says which inputs per change_kind |
| `codes` | P91 D-5: `JC-<yymm>-<seq4>`, per-shop counter, `backfill_codes` |
| `store`, `service`, `stale` | persistence, use cases, staleness |
| `card_source` | ETL-R5 (D708 ask 5): where the Quyết định / Ops / Chat reads take a card from: `decision_cards` (`domains/decisions`) once the shop is mirrored, `store`'s legacy rows before; the same row and payload contract |
| `sheet` / `mark_reverted` | batch-1117b X2/U2: `sheet.build_sheet` writes Vietnamese-labelled steps (every field of voucher / combo / deal sốc / shop programme, real dates, the product's own edit page; a NEW object reverts by "xoá hoặc kết thúc"); `with_job_before` completes each unknown before from the Connector's `before_values` (fill job, priority: card, then capture, else the field is named in `unknown_before`). `service.mark_reverted` ("Đã hoàn tác", seller + ops route) writes one `reverted` event + `reverted` card meta, drops the card from its change set (`change_sets.drop_card(reverted=True)`) and joins `store.reset_card_ids` so `measure.run_learning` leaves it out; read-back (`verification.pending_changes`) and Đo lường skip it; Thực hiện no longer lists it (F1.4; the card detail carries `reverted {at, by}`); a withdrawn / reverted / superseded card's open fill jobs are cancelled and `fill_queue` serves only jobs of approved / planned cards (`SERVABLE_CARD_STATUSES`). The card stays `executed` (no migration) |
| `board_reset` | owner 2026-11-16: "reset the Thực hiện board" -- every open card (draft, sent, changes_requested, approved, planned, executed with its window still open) is withdrawn with `reason_code = "reset"`; a reset executed card leaves its change set (`change_sets.drop_card`) and never calibrates (`measure.run_learning` drops its observations, so the pooled store never sees them). `require_owner`: shop owner or any active person (owner or member) of its business (`businesses.in_shop_team`, owner 2026-11-17), never a reviewer or the sample shop (also used by the outside-Juli import, `services/planned_changes/external`) |
| `result_store` | one card, one number (2026-11-14): each version's engine result (`integrate.evaluate`, Tự tạo's figure) stored as `result`; frozen in the payload at creation, recomputations in `action_cards.metadata_json` (`results`, `result_at_approval`) laid over by `store`; every list, page, plan, export and measurement reads it; `refresh_shop` (the refresh job, `scripts/recompute_card_results.py`) |

## Listing family (contract 8: Lượt xem / CTR)

`title`, `keyword`, `cover_image`, `price_display` are traffic levers: no certain layer (the card
says so), a predicted range from the lift model on views / CTR over the product's search or
Thẻ sản phẩm GMV. A title never exceeds 100 characters (P91 D-4) and never holds a seller banned term or a
generic claim pattern (`content_cards.guardrails.check_banned`). Read-back: `title` through
`platform_items.name`; `cover_image` / `price_display` through the cover URL changing
(`expected = {"image_urls": {"changed_from": [url]}}`, `card_events/verification`); `keyword`
lives in Juli's own key list and has no read-back. A cover or price card needs the snapshot's
cover URL; a keyword card needs the market volumes the owner uploads.

### P91 D-13: description, variations, hide, relist (and the import)

`description_first_line`, `variation_restructure`, `listing_hide`, `listing_relist` join the listing
family. Only the description has a prior (small, on CTOR); the others say "Không ước tính". The
sheet carries the product's own edit page (`page.item_deep_link`, shape not recon-verified, flagged),
`dependencies` (`depends_on` refs), `downloads` (cover image, https only) and the read-back kinds:
`listing_status` (item snapshot `unlisted`), `variations` (catalogue rows still listed + their newest
snapshot, an expected row names only the fields it fixes), `description_first_line` (no Connector
reader exists yet: `verification.DESCRIPTION_READBACK_ACTIVE = False`, the person confirms by hand).
An `executed` event with `payload.readback = False` is never read back (an imported, backdated
execution). `services/planned_changes` imports a list of these changes from an `.xlsx`
(`rows` = columns, parsing, checks; `importer` = preview / apply / versions); each valid row is a
`manual.create_manual(origin="import")` card with `external_ref`; tables in migration 120.
`fill.py` is the server half of the Connector's fill-in (`GET /v1/ingest/fill/{code}`, off unless
`CONNECTOR_FILL_LISTING`): the approved text, never a write.

## Persistence (ADR-118 reused, migration 115 for the rest)

A card is **one id** in three rows: `action_cards` (status `shopee_reco`, so the TikTok Decision
feed, which reads `active`, never shows it), `shop_proposals` (+ approvals / executions) and a
`proposed` event in `card_events` whose payload freezes inputs, certain numbers, the predicted
range and model version, the simulation run, the measurement plan and the execution sheet.
Migration 115 adds only `shopee_sim_prior_runs` and `shopee_reco_calibrations` (tenant-direct, RLS).

Status: `draft` (Ops) -> `sent` (Ops publishes) -> `approved` / `changes_requested` / `rejected`
(the client in Demo) -> `executed` ("Đã làm") -> measured. Events: `proposed`, `whatif_adjusted`,
`accepted` (carries the final inputs when the client moved them), `edited` (request a change),
`dismissed` (ADR-107 reason), `expired` (7 days, see "Expiry and the daily run"), `executed` (one per change in the sheet, with
`change`), `impact_preliminary` (T+7, never calibrates), `impact_final`; `verified` / `mismatch` / `not_seen` come from the Connector read-back.

## P91: all cards, versions, codes

- Ranking keeps every card that passes the other hard filters; `duplicate_product` is the queue.
  Quyết định (`list_cards` default) shows `product_queue` 1 per product; `product_id=` / `queue=all`
  return all. A card leaves the queue at once when dismissed, withdrawn, expired, superseded or
  executed (a `planned` card, D-6, too); `product_measuring = {until, change_set}` says a running
  measurement is still open on the product. Every status path calls `requeue_products`;
  `requeue_shop` is the idempotent entry for the beat / measurement job.
- `card["versions"]`: version 1 = default (the only ranked one); refused / floor-breaching ones are
  kept and marked. What-if takes `version`; approve takes `chosen_version` (snapshot + events).
- Codes are assigned in `store.save_card`; `service.card_by_code` is the read for the later export.

## Expiry and the daily run (batch-1201-d, owner #184 / #185)

- A `sent` card with no decision for 7 days expires (`service.expire_old`): one `expired` event, and
  the proposal closes as `withdrawn` with `withdrawn.reason_code = "expired"`
  (`store.EXPIRED_REASON`; there is no `expired` proposal status). Every reader of open cards (Đề
  xuất, locks, duplicates, product queue, plan, refresh job) therefore drops it with no check of its
  own. `service.list_cards` / `card_detail` / `card_by_code` report it as `status = "expired"` and
  show it to the seller as history; a card Ops withdrew stays hidden. `planned`, `approved` and
  `changes_requested` cards never expire. The same change can be proposed again afterwards
  (ADR-107 d.4), but not within 7 days (owner #276): `generate_cards` drops a candidate whose
  `store.cooldown_key` (change kind + its products; campaign / shop for a card without one) matches
  an engine card that expired less than `store.EXPIRED_COOLDOWN_DAYS` ago, before ranking, so the
  next candidate moves up (`skipped.expired_recently`). Imported and manual cards hold nothing back.
- The seller's own import still answers an expired card (b1201d-fix1 D3): a planned-changes row with
  a decision or "hoàn thành" calls `service.reopen_expired` (back to `sent` from now; the `expired`
  event stays) and is then recorded as before (`rows[].reopened`); `planned_changes.external`
  `existing_refs` does not count an expired card as live, so its ref can be imported again. A card
  withdrawn for any other reason is never reopened.
- Chat's lookup by code (`analytics_agent.cards_service.stored_card`) finds an expired card and
  marks its title with the status label "Hết hạn".
- `daily_generation.run_shop` calls it on every run of a real shop, before generating, and writes one
  `ops_audit_log` row per run (`system_shopee_daily_cards`: day, trigger, status, generated, sent,
  expired, `skipped` counts per reason, `held_products`, reason). Expiry and generation each have
  a SAVEPOINT. Candidates on a held product are never built (`generators.generate`), so a held
  day shows in `held_products`, not in `skipped`.
- Hover text (#185): `result_store.apply` re-reads every stored `reason_text` (and the
  `profit_unknown` warning message) from its saved `reason_code`
  (`shopee_builder.reasons.current_texts`). Changing a sentence needs no recompute and no
  `ENGINE_VERSION` bump; an unknown code keeps its stored text.

## KOL cards (P91 D-9, D-11)

`kol_cards`: `affiliate_sample` "Gửi mẫu cho KOL" (creators with a sample on record) and
`affiliate_invite` "Mời KOL" (none yet), one card per creator, at most 8 per run. Version 1 = the
product with the best expected profit per sample; the other versions pitch the next products
(`kol_cards.product_alternatives`, hooked in `versions._alternative_candidates`) and move the sample
count / rate (`versions.ALTERNATIVES`). What-if: `item_id`, `qty`, `commission_pct`. Expected orders
come from the creator's clicks and conversion, the product's affiliate conversion and the channel
fit, shrunk toward the shop average with weight n / (n + 10) while the pair has few orders, with a wide
range below 10 orders ("Ít dữ liệu"); the formulas are in the module docstring. `cards.build_card`
hands these kinds to `kol_cards.build_kol_card` (same payload keys plus `card["kol"]`); the evaluator
`eval_kol` serves `evaluate`. Measurement scope = `card["kol"]["measurement"]` (KOL x product pair,
orders before / after the send date; series `shopee_analytics.kol.pair_daily`). Never a mega_sale child.

## P92 additions

- `combo_multi` takes 2-6 products; `add_on` 1-5 add-ons (price or % off, per-order limit, attach rate
  that pays the discount back); `gift` is a listing or a typed-cost "quà không bán" with a buy-X /
  min-spend trigger; `product_discount` / `price` / `flash_sale` take per-variation rows
  (`inputs.variations = [{sku, discount_pct | final_price | new_price_pct}]`); `ads_keywords` lists
  keywords + bids with no invented lift. `unit_cost` reads the seller's giá vốn / pack / VAT straight
  from the rules ("chưa tính" when none). `env.response_by_item` / `response_shop` let
  `prediction.predict_lift` use the product's own response to a price cut (`Lift.source`
  `product_history` / `shop_products`). `env.excluded` drops excluded listings from `item_ids`, the
  generators and `manual.build_variant`. The builder that drives all of this is `services/shopee_builder`.

## Rules

- Certain ("chắc chắn") is arithmetic on the shop's real orders; predicted ("dự kiến") is a
  range. Number 2 of the five is never taken from a certain layer without volume.
- Ads are labelled "đơn đã đặt" and never mixed into confirmed totals.
- Gate weight 0 leaves every range byte-identical to the no-simulation path (tested).
- Acceptance statistics (approve / dismiss / expire / what-if) move slider defaults and break
  ranking ties only; `prediction` has no path to them.
- A stacked / `mega_sale` change is measured as one bundle and excluded from per-kind calibration;
  a reading without a control series (tier Thấp) is kept but feeds neither factor nor coverage.
- No client value in the repo: the simulation file and every report are counts / hashes.

## Staleness hook for the seller import (Step 4)

`stale.mark_stale_for(session, shop_id, product_ids=None, sku_ids=None, *, shop_wide=False)` flags
open cards (`draft` / `sent` / `changes_requested` / `approved`) whose products or SKUs changed
(`"item"` or `"item:variation"` ids both match), or, `shop_wide=True` (margin target / marketing
cap), every card of a target-sensitive family. It returns the number flagged and writes only
`action_cards.metadata_json`. Importing this package registers `stale.on_stale_request` with
`shop_inputs.register_recompute_hook`, so `shop_inputs.mark_stale` calls it. `rerun_stale` then
recomputes only the flagged cards (draft: replaced; sent / changes_requested: ADR-118 `revise`,
the client's text is never edited; approved: kept and left flagged for a person).

## Must not

- Write to Seller Centre of any kind (assisted execution only).
- Read rules except through `services/shopee_analytics` (`load_context`, `rules.for_month`).
- Re-derive a number `shopee_profit` already computes.
- Put a key starting with `buyer`, an order ref or a voucher code in a payload.

## P97 T4 additions

| Module | Role |
|---|---|
| `targets` | one card, many targets (D85.13): merges single-target cards (money, floors, spend), `targets` + `fill` on the payload |
| `bundle_tiers` | `bundle_deal` over a product list with tiers "Mua N" (D85.15) |
| `listing_combo` | a new listing that sells existing products together (D85.16) |
| `plan_groups` | groups of a plan (D85.14, P94): placing versions, exclusive fields, periods, entries, export rows / `.xlsx` |
| `fill_queue_port` | the single call into T3's fill queue (`enqueue_for_approval`); a stub until `fill_queue` exists |

## month_plan (P100 canvas)

`month_plan.month_plans` / `month_plan` is the ONE computation of Kế hoạch's month figures (goal_gmv,
goal_profit, baseline_*, uplift_*, mtd_*, day, days_in_month) for scope `running` (executed plans) or
`running+draft`. Tổng quan's month card (`channel_split._plan_block`, scope running) and the Kế hoạch screen
(`GET /plan` answer's `month`, both scopes) read only this. Rules are in the module docstring.

## batch-1118g F3 (revert-fill, read-back)

- b1201d-t3: "Đã làm" on an `affiliate_commission` change now queues its read-back job (`readback:affiliate:<first item>`, open campaign, every product of the filled form); before, `_readback_of_change` read only `product_ids`, which an executed change does not carry.
- `revert_fill`: `revert_fill()` queues the undo of an EXECUTED card (`target_key` `revert:<kind>:<id>`, `payload.mode = "revert"`; text kinds keep their kind, `voucher_end` / `combo_end` only highlight Kết thúc / Xóa, affiliate puts the before commission back; no before value = `failed` `revert_value_unknown`). `queue_readback_after_executed` / `_after_revert` queue `readback:` jobs (`payload.mode = "readback"`, datasets `item_catalog` / `voucher_list` / `combo_list` (batch-1124-a C4)). `revert_state` is `card_detail.revert` `{jobs, ready}`; `mark_reverted` refuses 409 `revert_not_confirmed` while `ready` is false unless `manual`. `fill_queue._servable_card_jobs` is the one serving rule (executed cards serve only `revert:` / `readback:` jobs); `auto_execute` ignores both.
- The read-back ingest (`item_catalog`, `voucher_settings`) calls `verification.verify_objects` at once; `connector_state.request_reconcile` also queues read-backs of every pending executed card. `item_catalog` rows may carry `description_first_line` / `commission_pct` -> `platform_items.extra` (`description_first_line`, `affiliate_commission_pct` + `_at`), shown as `current_first_line` / `current_commission_pct` on the builder picker (`GET .../builder/products`) and used as the card's before.

## batch-1124-a C3 / C4 (Connector 0.3.35)

- C3: `fill_queue.release_token_leases` frees the fill-job leases of a token that just died (revoked, superseded by a re-pair of the same install) at once; on a rotation it moves them to the new token (same browser). `services/ingest/pairing.py` calls it from `revoke_token`, `revoke_inactive`, `_supersede_install` and `rotate_token`.
- C4: Combo Khuyến Mãi is read back. `READBACK_OF_KIND["combo"] = "combo_list"`; `revert_fill._readback_of_change` queues `readback:combo:<id or name>` for `combo` / `bundle_deal` / `combo_multi` changes (open path the bundle list, dataset `combo_list`, `forward_kind` `combo`); a saved combo shows "Đã lưu · chờ xác minh" until it is read. The Connector's read-back-only `combos` reader (the discount list's Combo tab plus each upcoming / running combo's detail) posts ingest `combo_settings`, which lands in `platform_promotions` (`bundle`, `extra` `{combo_id, tiers [{qty, value}], discount_type, product_count, usage_limit}`). `readback_compare.observed_row` reads a combo only from rows that carry `combo_id`, the newest id first among same-name combos (the save path is not captured, so a new combo is usually found by its name). `job_view.readback_result` gives Khớp / Lệch (`Mức ưu đãi`, `Thời gian`, `Số sản phẩm`).

## Đo lường: one start rule (batch-1201-d, owner 2026-12-01)

`verification.clocks` is the ONE start of a card's measurement; the screen
(`execution_state.measurement_states`), the measuring job (`measure`), the running Thực tế
(`running`) and learning read it. Do not read `change_sets.started_at` or an `executed` event as a
start.

| Executed change | Start | Learns |
|---|---|---|
| kind without a Connector reading (not `verification.confirmable`) | "Đã làm" | yes |
| combo (`bundle_deal`, `combo_multi`, `combo`) or `affiliate_commission` (owner #270; `verification.SAVED_ONLY_KINDS`), done in Juli or imported | first saved Connector reading showing the new setting; else none. Never "Đã làm" | yes, once confirmed |
| read-back kind, `verified` | the Connector's confirming reading | yes |
| read-back `mismatch` / `not_seen` | first later saved reading showing the new setting; else none | never |
| import (`readback = False`) | first saved Connector reading showing the new setting; else none. Never the recorded date | yes, once confirmed |
| read-back pending | none (the card is in Thực hiện) | -- |
| import, `title` / `images`, saved reading ambiguous (owner #308) | "Đã làm" (`HOW_UNPROVEN`); `Clock.unproven`, row field `start_unproven`; no screen text | never |

- Saved readings, "matches" and every "ambiguous" case: the `verification` module docstring. The
  daily job (`measure.run_learning` -> `verification.confirm_saved_readings`) searches them and
  stores the answer in the card's metadata (`saved_readings`; bump `verification.RULE` to search
  again). No migration.
- Combo readings: `platform_promotions` bundle rows with a `combo_id`, compared by the combo read-back's own rule (`readback_compare.confirms` = `compare` says `match` on the tiers) against the filled form (`filled_form`, `job_view.forward_payload`), else the change's tiers / type / product count. Commission readings: `item_catalog` posts that read `commission_pct`, compared by `readback_compare.same_commission` (also the revert read-back's), on every product of the card. Neither kind gets a `verified` / `mismatch` / `not_seen` event, so it is never "pending" in Thực hiện: it is listed here unmeasured until a reading confirms it. The `combos` reader and the open-campaign read run only for a read-back job (queued at "Đã làm", also for an imported combo that names no id / name: `revert_fill.queue_readback_after_executed` uses the card code), not daily. Details and ambiguous cases: the `verification` docstring.
- Unconfirmed card: listed in Đo lường with `started` / `ends` / `days_measured` null, verdict
  `chua_ket_luan`, no figure; left out of its change set's and group's reading; no observation.
- Đo lường rows = every executed card not still being read back (`tabOfCard`); a reverted one is
  a row with dashes (`reverted: true`), never measured nor learned from.
- `measurement_view.views` is the ONE filter of what a card may show of its set's stored state
  (label, running Thực tế, group, ads figure, closed window, `impact_*` readings): nothing for an
  unconfirmed or reverted card, only what was read from a covering confirmed start otherwise. Đo
  lường, Thực hiện, `service.list_cards` / `card_detail` (`measurement`, `status`, the journey's
  `impact_*` rows) all read it, so an unconfirmed card never reads "Đã đo xong".
- A change set is measured from the latest start of its confirmed cards; groups
  (`running.group_sets(sets, starts)`) overlap on those days. A figure or finished reading stored
  from a day that is no covering card's start is withdrawn (`running.regroup`), a finished set
  runs again, a new `impact_final` gets a dated dedup key, and observations stored from the old
  reading are dropped (`measure.unlearnable`). A reading over another window from the same start
  (a group read again over a longer window after a late confirmation) gets `:<start>:<days>d`, so
  every member holds the new reading; the same reading again is deduplicated. A different figure
  over the same start and window (restated days) adds `:<impact>` to the key, so it is written
  too. A card shows the final reading that matches its set's current result (window and impact),
  not the newest by end day (a set re-read alone over a shorter window after its group split).
  The Excel export's Đang đo / Đã đo follow the card's own Đo lường row: a dash for an
  unconfirmed or reverted card.
- A group of newly executed cards shows from the next daily run: `service.mark_executed` calls
  `running.regroup` before it writes the `executed` events, so the new card has no start yet.
- A card confirmed after its set closed (the finished reading lacks it) reopens that set, or its
  whole group, in the same run; it is grouped again and read from the later start.
- Group members are read over their OWN window: `running._refresh_target` computes each member
  set's running Thực tế from its own confirmed start and `window_days` (never the group's), so a
  member that starts late shows nothing from before its start (`measurement_view._own_figures`
  has no group exemption) and one that ends first is done at its own end
  (`execution_state.member_done`: the figure is `final`). The group block (`from` / `to` / `days`)
  and the joint reading stay the group's.
- A result frozen at approval before owner #291 lacks `core.campaign_spend`; the daily learning
  job (`measure.run_learning`, step `rebase_frozen_results`) copies it from the card's current
  stored result (`result_store.rebase_frozen`: approved and executed cards only, and never one whose
  change set is closed (done or cut; the proposal stays `executed`, so
  `service.measurement_states` `window_closed` is the test), so a closed verdict keeps its
  expected spend; idempotent, 25 cards per run, never raises).
- A `joint` reading (multi-card set or group) is the GMV change: chip `gmv`; no verdict from the
  card metric's range (the running Thực tế's profit verdict, else "Chưa kết luận").
- Do luong reads one ad spend and one stored-day profit rule (single source). A Connector
  campaign-day's spend is `extra.cost` through `loaders.campaign_day_spend` (the dashboards'
  Connector figure; no `ads_expense` fallback). A stored day's profit is `stored.known_profit` /
  `stored.no_costed_order`. On days the daily CSV report covers, the dashboards use
  `resolve_ad_days` (report day first, then Connector, then period spread, plus the income
  top-up) while Do luong still sums the Connector campaigns, so the two can differ until the
  per-campaign-day resolver and the registry `ads_spend` metric land.
