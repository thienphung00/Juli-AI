# backend/src/juli_backend/services/product_history

## Purpose

Product history (fast track P23, D30.1a / D30.4): product snapshots when a
product's state changed, promotion activities, the `external_changes` log of
what changed on a product and who changed it, run baselines, and the overlap
annotation of a measurement window. Since P60-1b (ADR-107 "Amendment
2026-10-20" §6, §8; migration 096) every change is attributed **per field**.

## Public API

| Where | What |
|---|---|
| `normalize.field_value_hash(field, value)` | sha256 of a listing field in the form `product_snapshots` hashes it (title / description stripped text, ordered image URIs, sorted `[sku_id, list_price]`). The one helper the recorder, the attribution, the revert check and migration 096 share. |
| `normalize.ProductFields` | a read (`ProductFields.of(normalized)`) or a snapshot (`store.product_fields_of_snapshot`) hashable per field; `price` is hashed over the SKUs a write named. |
| `attribution.label_fields(kind, fields, state, writes, *, occurred_at, known_at)` | pure: `{field: juli / seller_revert / seller_change}`; `summarize` -> the row's `attribution` (or `mixed`). |
| `store.attribute_fields(session, ...)` | loads the product's `run_write_values` and labels a `Change`. |
| `store.matches_juli_write(...)` | unchanged signature: `all(label == 'juli')`. |
| `store.record_read(...)` / `store.record_change(...)` | store a read / one change with `attribution` + `field_attribution`; a change not entirely Juli's also writes its `seller_change` `card_events` row (`card_events.natural.record_seller_change`, never raises). |
| `store.record_title_change(...)` | D665: one title change read outside a TikTok product read (the Shopee product list), labelled with `juli_writes` + `enrich_writes` + `label_fields` and stored by `record_change` (same row shape, same readers). Called by the shop chain's facts step (`jobs/shop_chain.record_title_edits`, Q261) for each item-level `platform_item_snapshots` row a committed `item_snapshot` post wrote with a new title. |
| `runs.record_run(...)` / `runs.record_fanout(...)` / `runs.silent_shops(...)` | b0102: one `ops_audit_log` row (`system_product_history_run`) per daily run per shop on every exit path (ran / skipped / locked / timeout / failed, plus listed, to_read, read, failed, snapshots, deferred); the fan-out's shops / enqueued. Writing never raises. `silent_shops` (read by `services/ingest/freshness` alert) flags a polled shop with no run in 2 days or a latest run with listed 0 / failed reads; a quiet catalogue is clean. `reconcile_products` reads and commits per `job.WRITE_BATCH`. |
| `normalize.attribute_values_of(raw)` / `normalize.sku_stock_of(raw)` | D665 (migration 167): the attributes as read `{name: [values]}` and per-SKU total stock `{sku_id: qty}` (a quantity of 0 counts); stored on `product_snapshots.attribute_values` / `sku_stock`, never part of `state_hash`. |

## Attribution (§8)

Juli's writes are its `run_write_values` (TikTok) plus, for `title`, the Shopee title fill jobs the
person saved (`store.shopee_fill_title_writes`: `shopee_fill_jobs` kind `title`, status `saved` /
`captured`, `target_key` `title:<item id>` or its Hoàn tác `revert:title:<item id>`, the typed
title in `payload.fields`; D665 t2, verifier F1 / R2-1). `fill_queue.report` re-stamps
`updated_at` on every report, so a job counts when `updated_at` is at most `JULI_WRITE_LOOKAHEAD`
past the read, dated `min(updated_at, read)` (R2-3). Shopee writes no `run_write_values`; this is the record its
fill flow leaves.

Per field: the value now on TikTok hashes to the `after_hash` of a Juli write
of that product and field recorded in `[occurred_at - JULI_WRITE_LOOKBACK (72 h),
occurred_at + JULI_WRITE_LOOKAHEAD (1 h)]` -> `juli`; else it hashes to the
`before_hash` of the most recent Juli write of that (product, field), any age ->
`seller_revert`; else, or a field Juli never writes (attributes, category,
status, creation, promotion) -> `seller_change`. A price change is attributed on
Juli's one `price` field. Only writes known when the change was detected count
(`known_at`), so the live path and the backfill agree. A write older than the
look-back still counts while its card is open (`tiktok_cards.match.open_card_at`:
approved, not closed, under 14 days since approval, D524 item 2). A description is
compared with what Juli sent as plain text (TikTok re-wraps it in HTML, Q163) only
until the first read labelled `juli` for that write (`store._with_read_backs`, from
`external_changes.details.description_hash.after`); after that a read is Juli's only
when its raw `description_hash` equals that read-back, so a seller edit of wording or
formatting is `seller_change` (D524 item 3). Both the live path and the
card_events backfill relabeller (`card_events.natural`, for a row with no stored labels) call
`store.enrich_writes`, so the card state and the read-back are read the same way. A read dated
inside the window of a Juli write run (start .. completion, 1 h skew) that sends the value is
Juli's although its `run_write_values` row landed later (`match.open_run_writes(at=)`); a
creation webhook that comes before the ledger row is marked succeeded is Juli's only when it
matches an in-flight creation call's intended values (`run.state.pending_confirmation.arguments`:
the product title, case and spacing ignored, or the discount's product ids) of exactly one card
(`match.open_creation`). No intended values, no match, or matches on two cards stay
`seller_change`. Accepted ambiguity: a seller creation with the same title as the one in-flight
Juli creation (case and spacing ignored) is labelled `juli`; the webhook carries nothing else to
tell them apart before the ledger row succeeds. A promotion row is all
`juli` or all `seller_change` by `promotions.is_juli_activity`.

## Invariants

- `external_changes` and `product_snapshots` stay append-only for `juli_app`
  (SELECT, INSERT); attribution is computed before the INSERT, never updated.
  Pre-096 rows were filled by migration 096's owner-run data step.
- `juli_write` is kept and equals "every field `juli`" for existing readers
  (`overlap.py`, measurement bodies).
- Nothing commits; under Postgres the caller holds the shop's scope (ADR-089).

## Dependencies

`models.history`, `models.run_changes`, `services.card_events.natural` (lazy, for
`seller_change`), TikTok reads only in `job.py`.
