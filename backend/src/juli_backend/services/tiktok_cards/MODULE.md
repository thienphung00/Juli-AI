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
- **Start-time job** (`jobs.tick`, every 15 min via `workers/tasks/tiktok_card_lifecycle.py`).
  A future-start `api` card's run is parked (`waiting_external`, reason `scheduled_start`) at
  approval and released at 00:00 VN of the start. A failed write is read back from TikTok: if
  the change landed, the card is executed; otherwise a new run retries it 30 minutes later, 3
  tries in all, then `failed`. CONFIRM is unchanged (every try is a normal run).
- **Promotion cards** are never `executing` or `failed`: executed when the promotion is seen
  (button path, or L11 below), `overdue` after the planned end otherwise.
- **Daily rules** (`jobs.sweep`): overdue after the planned end; `khong_ket_luan` close 7 days
  after the planned end; `finished` close 14 days after the measurement end. VN days (UTC+7);
  stored timestamps are naive UTC.
- **Early execution (Q111).** `mark_executed` sets the real TikTok date as `executed_at`
  (measurement day 0) and cancels the parked start, before the planned start too. A closed card
  is refused (409 `lifecycle_illegal_transition`).
- **Seller changes on TikTok (D419).** `match.on_external_change` is called by
  `product_history.store.record_change` for every new row:
  - L10: a `seller_change` title/description equal to the card's target (stored
    `lifecycle.target`, else the latest drafted write) executes the card at TikTok's time.
  - L11: a new promotion of the card's type (begin on or before the planned end) executes a
    `verify` card at its begin date and fills the flow's `found` / `measurement_start`.
- **Stored fields (D419 L12).** Jobs and handlers write the API fields to
  `lifecycle.fields`; routes read them with `stored_fields` (one query, no computation).

## Public API

`plan_for`, `write_method`, `on_approved`, `starts_now`, `tick`, `sweep`, `mark_executed`,
`guard_run`, `refresh_fields`, `stored_fields`, `fields_by_card`, `run_ids_by_card`,
`executed_day`, `on_external_change`, `api_fields`, `card_facts`, `state` (see `__init__.py`).

## Callers

`services/agent/approval.py` (`on_approved`), `api/routes/demo_execution.py` (approve body,
fields), `api/routes/demo_decisions.py` (`GET /v1/demo/decisions/lifecycle`),
`api/routes/demo_run_flows.py` (run fields, `guard_run` on "Tôi đã áp dụng"),
`services/lever_flows/measurement.py` (`executed_day` as listing day 0),
`services/product_history/store.py` (`on_external_change`), the beat task.

## Out of scope

No migration (everything lives in `metadata_json`). No Shopee code. "Sửa kế hoạch" (replan) is
shown but not wired. The read-back compares title and description only.
