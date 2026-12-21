# Module: services/sample_shop

## Responsibility
The synthetic Shopee sample shop ("Dữ liệu mẫu", P100 Session 2) shared by the loader
(`scripts/sample_shop`, a thin CLI that imports this package; the backend never imports
`scripts/`), the worker's nightly reload and the API. Contract: `fasttrack/contracts/p100-s2-demo.md`.

## Public Interface
- `catalog` — the six synthetic products (`PRODUCTS`), the reserved Seller Centre id range
  (`SAMPLE_SHOPEE_SHOP_ID_MIN..MAX`, `in_reserved_range`), the decision seeds' constants
  (voucher, title change, keywords: one "Chính" keyword per product since S2-D2).
  `scripts/sample_shop/catalog.py` re-exports it.
- `seed` — `plan_for(end_date)` → `SeedPlan` (plain values); the steps that make the Quyết định
  cards through the app's own services (`seed_keywords`, `seed_history`, `read_back`, `propose`,
  `approve_cover`, `seed_content`), each on the caller's session, no commit; `seed_all` runs them
  in one transaction for a shop whose data rows are already in place.
- `content_specs` (P100 S2-D) — the pre-written `card_content_specs` rows (`seed_content_specs`:
  style profile, 3 titles per product, banners on the open voucher / cover cards) and the title
  route's sample helpers (`latest_title`, `live_titles_used`, `llm_title_row`,
  `SAMPLE_LIVE_TITLES_PER_PRODUCT`).

- `generator` (moved from `scripts/`, b5) — `generate(end_date)` → `SampleShop`: the 30 days of
  Connector-shaped posts, pure and deterministic.
- `loader` (b5) — `load(factory, sample, shop_id=, now=, replace=)`: ensure the shop (the safety
  rules: `check_target`, `SampleShopRefused`), replace its generated data, write costs and the `pack_count` rows (`SampleShop.pack_counts`: 1 for each variation whose name states no pack while a sibling's does, D488; the cost-editor path) , ingest
  through `services.ingest`, `materialize.backfill_shop`, `decisions.run`. The CLI
  (`python -m scripts.sample_shop`) and the job call it.
- `reset` (moved, b5) — `GENERATED_TABLES` / `REVIEWER_TABLES` / `SEED_TABLES` / `KEEP_TABLES`,
  `replace_generated` (a reload, owner connection) and `wipe` (the operator's `--reset`).
- `decisions` (moved, b5) — the loader's session handling around `seed`.
- `reload` (b5) — `reload_sample_shop(factory, now=)`, the beat task
  `juli_backend.sample_shop_reload` (17:30 UTC = 00:30 GMT+7): the window moves to end yesterday
  (GMT+7), a no-op when already current ("current" = the `loader.LOADED_MARKER` row in
  `ingest_dataset_status` that `loader.load` writes as its LAST step, so a run that stops midway
  runs again; `loader.loaded_through`); on Postgres it deletes through migration 150's
  `public.sample_shop_replace_generated(p_delete, p_expected)` (SECURITY DEFINER, EXECUTE for
  `juli_app` only, takes no shop id to write, finds and checks THE sample shop itself; a delete
  must name the shop its find returned). Cards stay. `preview(session, now=)` (batch 8) is the
  read-only form for `fasttrack/bin/dryrun_job.py sample_shop_reload`: shop, last finished load, stale or
  not, and `reset.count_generated` (the rows the delete would remove).

## Rules
- No LLM, no network, no platform call: arithmetic and fixed strings only. (The one live title
  draft a sample reviewer may run is the route's call, `api/routes/shopee_builder_common.py`;
  this package only stores and counts it.)
- Writes only the shop it is handed; the callers guarantee it is a sample shop (the loader's
  `check_target`).
