# Decisions (ETL-R5, spec v10 §6.4 L4 / L5a)

One card table and one plan state table, one status set and one writer. Tables (migration 169):
`decision_cards`, `decision_plans`, `decision_plan_cards`, all tenant-direct with RLS and
`business_id` (D684 rule 5). Outside code imports `facade` only (D684 rule 1).

- `states.py`: the ten statuses (the `shop_proposals.status` values), every named transition
  today's writers make (`send`, `plan_add`, `plan_remove`, `approve`, `reject`,
  `request_change`, `revise`, `withdraw`, `reset`, `reopen_expired`, `execute`, `measure`), the
  lifecycle markers (`mark_overdue`, `replan`, `close`: typed columns over the status, never a
  status: a closed measured card stays `measured`), the origin map (Q274: engine / manual /
  chat, an unknown origin raises) and the level map (item = product; shop and campaign = shop).
  Pure.
- `writer.py`: the one writer of the three tables, and of nothing else (t1's one-writer gate). The
  legacy tables keep their own one writer until R6 (W6): `shop_proposals` = `services/shop_proposals/
  cycle.py`, the Shopee `action_cards` row = `shopee_recommendations.store` (and `result_store`,
  `stale`), `shop_reco_plans*` = the plans service. Each calls this writer for the same move (Q272,
  as routed after t1): `cycle`'s every move -> `transition` / `set_fields` / `measure` /
  `mirror_new`, `store.save_card` -> `create_card` (its one call), the metadata writers ->
  `follow_meta`, `lifecycle_sweep` -> `mark`, the plans service -> `mirror_plan` (`plans.mirror`).
  A move the transition table does not name is refused before the legacy row moves (`cycle`
  answers 409); this closed GAP-plan-approve-no-guard. `create_bottleneck_card` (the bottleneck
  engine's path, S4) is the one place that writes `key_enforced = true` (D714;
  `test_key_enforced_one_setter` scans for a second).
- `reader.py`: the reads of the W5 surfaces (Quyết định, Ops proposals, Chat cards; D708 ask 5)
  and `mirrored`: a shop reads the new tables only once its read switch
  (`decision_read_switches`) is set (GAP-decision-read-switch, Q278 answer A).
- `card_sync.py` (ETL-B5, spec G-1217-bottleneck-engine v3 rule 6, S1-S17): the bottleneck
  engine's cards by key from one judged signal day and the day before (passed in by
  `jobs/card_sync`): create + send through `create_bottleneck_card`, numbers updated in place
  (`writer.refresh_bottleneck_card`, tagged "nặng hơn" when worse), `withdrawn` with reason
  `resolved` (2 clear days in a row), `expired` (one window length unanswered; stale days do not
  count) or `window_changed` (`writer.move_bottleneck_card`). No new card on stale data, on a key
  whose card is running (`approved` / `planned` / `executed`: what `lifecycle.derive` calls
  running or measuring) or held by another open card (manual / Chat, rule 9, or an old generator's
  card). No new status, no migration. Reads its open cards through `reader.open_keyed_cards`.
  `shadow=True` (D690, D853: the owner switch `bottleneck_engine` is off) writes the same cards hidden:
  `meta["engine"]["shadow"]` true (`reader.is_shadow`); never on a seller screen or in Chat (no
  `workflow_key`, no code), left out of the backfill comparison. Once the shop is switched on the
  next run writes false on its open engine cards (`revealed`), except on a key another open card
  holds (`kept_hidden`, D853 (4) / F3). Held keys (`holds`, D690 (C)): an old generator's card
  holds keys only when the old bottleneck path made it (its `proposed` payload names a critical
  metric), and then those of the bottleneck it answered (the union of `wiring_key` and
  `critical_kpi` through `ANSWERED_TO_ENGINE`), not its kind's target metric, on the level and
  item its `critical_id` names (`answered_at`) as well as on its own subject; other old cards hold
  nothing; an unreadable one holds every key, and an unparseable `critical_id` holds on its own
  level and item and on the shop. A manual or Chat card holds by its own
  metric (`OLD_TO_ENGINE` / `old_holds`, rule 9). An unchanged run rewrites no card's meta. Every reader a screen, Chat or Ops reads (`shopee_cards`, `cycle_cards`, `card`,
  `card_by_code`, `expired_ids`; Chat's SQL `_OPEN_CARDS_DECISIONS`) leaves shadow cards out;
  only `open_keyed_cards` (card sync's own view) returns them.
- `backfill.py` / `jobs.py`: the copy of a shop's legacy cards and plans, all or nothing per
  shop; every card is kept and written `key_enforced = false` (D714), with its counts per
  status. It is the one writer of the read switch: after a complete run whose `decision_cards`
  per status (the bottleneck engine's key-enforced cards left out: they have no legacy row) equal the shop's `shop_proposals` per status (TikTok rows included) and whose plans
  all have their rows, it inserts the shop's switch row; a dry run, a raise or a mismatch leaves
  it unset, and a later run never moves it. Triggered by the per-shop
  chain's Shopee `cards` step (`jobs/shop_chain._cards`) and by the off-beat task
  `juli_backend.decisions_backfill` (`workers/tasks/decisions_backfill.py`, dry run:
  `fasttrack/bin/dryrun_job.py decisions_backfill`).

The D690 key `(shop, platform, level, item, metric)` is unique among open `key_enforced` cards
only (D714): the bottleneck engine's cards. Queued reco-engine cards on one key, manual and Chat
cards are not enforced; the index guards nothing until S4's path writes cards. `platform` admits `tiktok`
but nothing writes a TikTok row in W5 (D395 fence). Which platforms are mirrored is asked of the
capability registry (`states.mirrors` / `mirrored_platforms`: `reads_seller_centre`), never a
platform-name comparison (`tests/unit/test_platform_layering.py`).

A card whose shop is not backfilled yet may have no row: the writer checks the move and leaves
the row to the backfill. A new card gets its row from `store.save_card`, but the shop keeps the
legacy read until its backfill sets the switch.
