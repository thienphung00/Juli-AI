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
- `writer.py`: the one writer of the three tables. Until R6 drops them (W6) it also writes the
  legacy mirror of each card (`shop_proposals` and the Shopee `action_cards` row, Q272); a caller
  makes one call per card write. `create_bottleneck_card` (the bottleneck engine's path, S4) is
  the one place that writes `key_enforced = true` (D714; `test_key_enforced_one_setter` scans
  for a second).
- `reader.py`: the reads of the W5 surfaces (Quyết định, Ops proposals, Chat cards; D708 ask 5)
  and `mirrored`: a shop reads the new tables only once every legacy card of it has its row.
- `backfill.py` / `jobs.py`: the copy of a shop's legacy cards and plans, all or nothing per
  shop; every card is kept and written `key_enforced = false` (D714), with its counts per
  status. Triggered by the per-shop
  chain's Shopee `cards` step (`jobs/shop_chain._cards`) and by the off-beat task
  `juli_backend.decisions_backfill` (`workers/tasks/decisions_backfill.py`, dry run:
  `fasttrack/bin/dryrun_job.py decisions_backfill`).

The D690 key `(shop, platform, level, item, metric)` is unique among open `key_enforced` cards
only (D714): the bottleneck engine's cards. Queued reco-engine cards on one key, manual and Chat
cards are not enforced; the index guards nothing until S4's path writes cards. `platform` admits `tiktok`
but nothing writes a TikTok row in W5 (D395 fence).

Not yet routed through the writer (after t1-single-writers lands, the coordinator rebases):
`store.save_card` and the status-move call sites (cycle, plans, measurement, stale, service
reopen / detach / replan, lifecycle_sweep, `store.set_meta`).
