# backend/src/juli_backend/services/tiktok_cards

## Purpose

The lifecycle of an approved TikTok card (batch 9, D418 / D419, owner Q111): its plan, its
write, and the state the seller sees in Đang thực hiện and Đo lường. The state machine itself
is `services/shop_proposals/lifecycle.py` (read only here, shared with Shopee); this module
feeds it TikTok facts and stores the result.

- **Plan.** Duyệt takes an optional planned start (default: the approval's VN day, never
  earlier); end = start + 7 days. Stored in `ActionCard.metadata_json["lifecycle"]`.
- **Write method.** `api` for listing and image cards (Juli writes through the agent run);
  `verify` for promotion cards (the seller applies it; Juli reads TikTok).
- **Start-time job** (`jobs.tick`). Q187 (owner 2026-12-20): hourly beat `tiktok-card-retry`
  runs it `retry_only` (start-time writes and write retries, plus the stored fields of the cards
  it moved) for ACTIVE shops only (`fleet.run_all`, owner 2026-12-20: no start-time write and no
  retry for an inactive shop; the 02:00 catch-up closes its cards); the full tick, with the daily rules and every card's fields, is the card step of the
  shop's chain (after each ingest and in the 02:00 GMT+7 catch-up), via
  `workers/tasks/tiktok_card_lifecycle.py`.
  A future-start `api` card's run is parked (`waiting_external`, reason `scheduled_start`) at
  approval and released at 00:00 VN of the start (content cards too). A failed write is read
  back from TikTok (`compare`: title, description, per-SKU `tax_exclusive_price`, cover URI
  from Juli's own upload): landed means executed; otherwise a new run retries it 30 minutes
  later, 3 tries in all, then `failed`, with a fresh read-back right before each retry (D420
  F5). An undecidable read (read error, no credential, unreadable body, nothing comparable)
  never re-writes: it is read again at the next tick, and after 3 such reads the card is
  `failed` with `failed_reason: "unconfirmed"` (F3). CONFIRM is unchanged.
- **Row lock (D420 F4).** The tick, the external-change hook, `mark_executed`, `guard_run` and
  `refresh_fields` move a card under `store.lock_card` (`SELECT ... FOR UPDATE`, id order), so a
  start cannot go out after the card was marked executed. Marking executed also cancels an
  `api` card's queued run no worker has taken yet. `tests/unit/test_tiktok_cards_lock_postgres.py`
  races the tick and `mark_executed` on two Postgres connections (`fasttrack/bin/pg-test.sh`).
- **Promotion cards** are never `executing` or `failed`: executed when the promotion is seen
  (button path, or L11 below), `overdue` after the planned end otherwise.
- **Daily rules** (`jobs.sweep`): overdue after the planned end; `khong_ket_luan` close 7 days
  after the planned end; `finished` close 14 days after the measurement end; `overdue` close 14
  days after the approval of a never executed card (below). VN days (UTC+7);
  stored timestamps are naive UTC.
- **Early execution (Q111).** `mark_executed` sets the real TikTok date as `executed_at`
  (measurement day 0) and cancels the parked start, before the planned start too. A closed card
  is refused (409 `lifecycle_illegal_transition`).
- **Seller changes on TikTok (D419).** `match.on_external_change` is called by
  `product_history.store.record_change` for every new row:
  - L10: a `seller_change` title / description / cover / price equal to the card's target
    (stored `lifecycle.target`, else the latest drafted write) executes the card at TikTok's
    time.
  - F1 (Q114, detect, don't block): a `seller_change` with no value match on a field an open,
    not-yet-started card would change is stored in `lifecycle.outside_changes` (value, TikTok
    time, Juli's planned value) and returned as `outside_changes`; nothing is cancelled or held.
  - L11: a new promotion of the card's type (begin on or before the planned end) executes a
    `verify` card at its begin date and fills the flow's `found` / `measurement_start`.
- **Open card for attribution (D524 item 2).** `match.open_card_at(card, at)`: approved
  (`approved_at` set), not closed, and `at` less than `match.OPEN_CARD_EXPIRY` (14 days) after
  the later of the approval and 00:00 VN of the planned start (Q185: `lifecycle.overdue_clock_start`,
  the overdue close's clock; the approval alone with no plan). `match.open_execution_runs(..., at=)` uses it for
  `product_history`'s open-card rule; after the 14 days the 72 h look-back applies again. A close dated after `at` does not reach back.
- **Overdue close (D524 F3 / D526).** `jobs.sweep` closes an approved, never executed card as
  `closed_reason = "overdue"` ("Quá hạn") 14 days after its planned start (`lifecycle.overdue_close_due`,
  Q185: the later of the approval and 00:00 VN of the planned start; the approval alone when the card has no planned start),
  cancelling its parked run, in the same tick that does the other daily rules (`closed_overdue`
  in `SweepCounts` / `TickResult`). An executed card keeps D221. A card due for the D387 close
  at the same sweep closes as `khong_ket_luan`. The Shopee sweep (`shop_proposals/lifecycle_sweep`) applies the same
  `overdue_close_due` rule, except it holds a card while a Connector fill job for it is open
  (`shopee_fill.OPEN_STATUSES`) and closes it on the first sweep after the job ends.
- **Stored fields (D419 L12).** Jobs and handlers write the API fields to
  `lifecycle.fields`; routes read them with `stored_fields` (one query, no computation). A
  legacy card with no stored fields is listed with the `NO_STATE` shape (D420 F7).

## Public API

`plan_for`, `write_method`, `on_approved`, `starts_now`, `tick`, `sweep`, `mark_executed`,
`guard_run`, `refresh_fields`, `stored_fields`, `fields_by_card`, `run_ids_by_card`,
`executed_day`, `on_external_change`, `api_fields`, `card_facts`, `state`, the read-back
verdicts `LANDED` / `NOT_LANDED` / `UNDECIDABLE` (see `__init__.py`).

## Callers

`services/agent/approval.py` (`on_approved`), `api/routes/demo_execution.py` (approve body,
fields), `api/routes/demo_decisions.py` (`GET /v1/demo/decisions/lifecycle`),
`api/routes/demo_run_flows.py` (run fields, `guard_run` on "Tôi đã áp dụng"),
`services/lever_flows/measurement.py` (`executed_day` as listing day 0),
`services/product_history/store.py` (`on_external_change`), the beat task.

## Out of scope

No migration (everything lives in `metadata_json`). No Shopee code. "Sửa kế hoạch" (replan) is
shown but not wired. A price row names its SKU by the run's opaque `sku_ref` (the agent's ledger
row; TikTok gets `{"skus": [{"id", "price"}]}`); `compare.resolve_sku` maps it to the GetProduct
SKU by TikTok SKU id, else a unique `seller_sku`, else the only SKU of a one-SKU product written
in one row. A row none of these resolves reads undecidable (the ledger does not keep the
`sku_ref` -> SKU id map of the run).
