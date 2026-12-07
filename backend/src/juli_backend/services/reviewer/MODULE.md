# Module: services/reviewer

## Responsibility
Partner reviewer trial accounts (fast track P32-A, DECISIONS D42): accounts in
`ops_reviewer_accounts` (via `juli_ops`), the identity mask of every reviewer response,
the pinned shop's mask dictionary, the pure Duyệt → Thực thi simulation and the
provisioning command. The HTTP gate is `api/reviewer.py`. Contract:
`fasttrack/contracts/p32-reviewer-access.md`.

## Public Interface
- `accounts` — `ReviewerAccount`, `load_account` (cached `REVIEWER_ACCOUNT_CACHE_SECONDS`,
  default 30 s since P69), `claim_sign_in`, `upsert_account` / `renew_account` / `revoke_account` /
  `find_by_email` (audited, no commit), `DEFAULT_LIFETIME_DAYS` (30).
- `masking` — `MaskDictionary`, `ReviewerMasker`, `mask_payload`, `brand_terms`, `title_alias`,
  `id_alias`, `REVIEWER_SHOP_LABEL`. P74-A (D77): the reviewer mask's own labels, never "demo"
  (Shopee reads it as not live): shop `Shop TikTok (ẩn danh)`, `Sản phẩm NNN` / `Video NNN` /
  `LIVE NNN` / `Nhà sáng tạo NNN` / `Tệp NNN`, ids `an-<kind>-<hash8>` / `id-<hash8>` (own HMAC
  key, stable). The seller / ops analytics mask keeps ADR-038's "Demo …" / `demo-<kind>-…`.
  P75: structural and fail closed -- every identity field is aliased by its KEY (title / SKU
  keys, entity-record `title`/`name`, the report's `titles` / `seller_skus` maps, ranking rows by
  their table's `stream`) whatever the dictionary holds; the dictionary is the free-text layer. A
  product's alias is keyed on its TikTok product id (else SKU, else raw title) via
  `MaskDictionary.product_refs`, so one product reads one alias on every page.
- `catalog` — `load_dictionary` (products, SKUs, LIVE titles of the shop; 10 min cache). P75: also
  `product_refs` (Juli product id / TikTok SKU id / seller SKU / title → TikTok product id), from
  the same two statements (more columns, no extra round trip). P75c: a title or seller SKU code several
  listings share is left out of `product_refs` (ambiguous), so it never resolves to the first
  listing.
- `pin_cache` — P69: the pinned shop's row + `PinMode`, cached for the account TTL (30 s), per
  pin id (P74-A: several pins, each classified and cached on its own);
  `api/reviewer.enter_reviewer_shop` still applies the shop's tenant scope on every hit.
- `identity` — P69b: `load_identity(session, sub, pin)` → `ReviewerIdentity` (account, own
  `users` row values, pinned shop + `PinMode`). Cached (30 s); on a miss ONE load per
  concurrent burst per `(sub, pin)` (`core.security.SingleFlight`), three statements on
  Postgres (ops role switch; account + role restore + GUCs; users + shops + pin facts), no
  COMMIT. Writes (users provisioning/backfill, sign-in claim, audits) stay exact elsewhere.
- `config` — `reviewer_shop_ids` (P74-A, D77: `REVIEWER_SHOP_IDS`, comma-separated, default
  first; else `REVIEWER_SHOP_ID`), `reviewer_shop_id` (the default pin), `select_pin` (the pin an
  `X-Shop-Id` names by alias or real id, else the default -- selection only; the shop entry
  decides acceptance), `shop_alias_id`, `extra_mask_terms` (`REVIEWER_MASK_TERMS`), `reviewer_sample_shop_ids`
  (P100 S2-B: `REVIEWER_SAMPLE_SHOP_IDS` ∩ the pins -- never adds a pin), `NEVER_SAMPLE_SHOP_IDS`
  (client shop A, refused as sample whatever the env says).
- `simulation` — `simulate(card_item, step)`; imports no TikTok code.
- `sandbox` (fast track P64, D73) — the live sandbox pin: `classify_pin` → `PinMode`
  (`sandbox` only when the pin IS the sandbox credential's shop and holds no `production_read`
  row and no `production_write_shops` row; else masked, writes off, `reviewer_pin_production_shop`
  logged), `connection_info` (connection + synced at, no token), `claim_sync_slot` (one
  `poll_shop` per 60 s per shop). Writes (D73.4): the reviewer's Duyệt is the seller's own
  agent-run approve (`api/reviewer.py` `SANDBOX_RUN_ENDPOINTS`, sandbox pin only); the run
  writes through `SandboxWriteClientFactory` (`services/agent/composition`). P70 (owner,
  2026-10-28): "Hoàn tác" (`start_run_revert`) is on the same list, for a run the reviewer
  started only; the revert run stops at the same confirmation and writes through the same
  sandbox leg. P100 S2-B: a third mode `sample` (the synthetic Shopee shop "Dữ liệu mẫu"):
  listed in `REVIEWER_SAMPLE_SHOP_IDS`, not client shop A, no `tiktok_credentials` row of any
  capability, no `production_write_shops` row, not the sandbox credential's shop, `platform`
  shopee with no TikTok shop id (an ingest token is fine: it cannot write to Shopee), and (batch-1201
  s4) `shops.kind = 'sample'`. Mask off,
  platform writes off (batch-1201: the seller routes write Juli rows only; the audit-only
  simulation stays answerable); any failing check → masked + `reviewer_pin_sample_refused`.
- `brands` — P86: pure brand-word helpers for the mask's free-text pass: `derive_from_titles`
  (recurring capitalised words across product titles; computed by `catalog` from the titles it
  already reads, stored in `MaskDictionary.catalog_brands`), `GENERIC_WORDS` guard list, `fold`
  (diacritics-insensitive, length-preserving), `compile_terms`, `scrub` (whole-word →
  `Thương hiệu`). No I/O.
- `gotrue` — `GoTrueAdmin` (service-role admin calls; CLI only).
- `cli` — `python -m juli_backend.services.reviewer.cli create|renew|revoke|reset|show`. `reset` (P67, D75 Q4) retires the account (Supabase user banned and renamed `local+retired-<stamp>@domain`, ops row revoked under that address) and creates a fresh one: new user id, new `created_at`, so the sandbox reviewer's run history starts empty (`create` on an existing address keeps the same user and row).
- `worker_mark` (batch-1201, #174) — `stamp_task_headers` / `enter_task_scope` /
  `leave_task_scope` carry the reviewer mark of a request onto the tasks it queues (connected by
  `workers/reviewer_mark`); `reviewer_work_allowed(session, shop_id)`: inside a reviewer's work,
  true only for Juli's writable sandbox shop. batch-1201 s4: also consulted before any TikTok
  credential is resolved by the card refresh (catalog sync and poll), the content analysis's
  product read and the "Hoàn tác" live read, so the sample pin never touches a credential.
- `draft_quota` (batch-1201, #181; s4 #52 / #57) — `claim` / `succeeded` / `used` / `left` /
  `release` / `product_ref` / `is_quota_rule`: per reviewer ACCOUNT, per product, per type
  (`title`, `cover`, `description` on the sample pin; `content_upload`, `content_redraft`,
  `content_draft` -- the first draft a Duyệt queues -- on a live pin): at most `MAX_ATTEMPTS` (3)
  model calls, and a success ends it. One `shop_rules` row per attempt (`reviewer_draft_<type>`,
  scope `<account hex>:<product>:<n>`) and one for the success (`…:ok`): the unique key holds the
  cap under concurrency, and `claim` first takes a transaction-scoped advisory lock per (shop, type,
  account, product), so a concurrent claim sees the first one's success (s4 fix). A provider error
  or an unusable answer counts as an attempt; only a refusal before the call is released. A queued draft counts as its success. A new account (`cli reset`) starts
  fresh; `scripts.sample_shop --reset` clears the sample shop's rows. The data export leaves them
  out.
- `enter_shop_read_scope` — re-export of `services/ops/view_as`.

## Invariants
- P75: on a masked pin no string under a product / SKU / shop / video / LIVE / creator key leaves
  unaliased, whether or not the catalog knows it (`tests/unit/test_p75_reviewer_structural_mask.py`
  builds each reviewer-reachable response shape from titles / SKUs outside the dictionary).
- P86: free text is scrubbed of brand words (catalog-derived, shop name, `REVIEWER_MASK_TERMS`,
  payload `brand` values) behind the structural mask; generic product words never are
  (`tests/unit/test_p86_reviewer_brand_scrub.py`). Reviewer display only.
- b1207: a brand matches whole-word (letters/digits are word edges, any script) with its own
  diacritics, or unaccented when the term is accented. A token that differs from the term only
  by accents and is a Vietnamese syllable (`lam` vs `làm`, `Dương` vs `dượng`) stays visible;
  a non-syllable accent variant (`Lumióra`) still masks. Rule-based (syllable shape), not a
  stop-list, so it needs no upkeep; `GENERIC_WORDS` still blocks derivation of common words
  (`tests/unit/test_b1207_reviewer_overmask.py`).
- batch-1201: the JSON reads of Tổng quan / Phân tích / Sản phẩm are on every pin
  (`api/reviewer.ANALYTICS_READ_ENDPOINTS`); the Excel exports are not. On a masked pin the mask
  also covers `item_id`, `kol_key`, `kol_handle`, `voucher_code`, ranking rows' `id` / `label`,
  and `name` inside `vouchers` / `campaigns` lists; `catalog.item_id_for_alias` turns a product
  alias the reviewer sends back into the shop's own id
  (`tests/unit/test_reviewer_analytics_reads.py`).
- The only tenant rows written here are `draft_quota`'s `shop_rules` markers of a live pin;
  the other writes are `ops_reviewer_accounts` and `ops_audit_log`. A live pin's seller routes
  write that shop's own Juli rows (batch-1201); a platform write reaches only Juli's TikTok
  sandbox -- never a seller's shop, never from the sample shop.
- No password is stored, logged or returned except the CLI's one-time stdout line.
- P74-A (D77): with several pins, everything a request does follows the pin `X-Shop-Id` selects
  (`api/reviewer.reviewer_gate`): a masked pin (client shop A) is read-only with the simulation, every
  run / rule route, every `LIVE_PIN_ROUTES` entry and "Đồng bộ ngay" refuse there (`tests/unit/test_reviewer_two_pins.py`);
  `classify_pin` logs `reviewer_pin_production_shop` as a warning for an expected production pin
  and as an error only when the sandbox credential's own shop turned production.
