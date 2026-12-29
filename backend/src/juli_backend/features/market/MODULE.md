# Market (W3: moved from `domains/market_forecast`; the forecast half is still there until phase 2)

Public door: `facade.py`. Everything else under this folder is internal.

## Contents
- `services/market_stats.py` order statistics for the public market lane. Pure.
- `services/keywords/` market side of the Từ khóa board: collection format, public metrics, the board.
- `services/market_tool/csv_export.py` the ShopeeAnalytics market-tool CSV parser (ETL-I1). Pure.
- `services/raw_intake.py` the raw (L0) market intake: one `market_upload_raw` row per upload (ETL-I1). Since w4-r4 (D646 / D655) a `sys.modules` alias of `services/ingest/market_raw.py` (L0, beside its Connector callers).
- `services/market_groups.py` Market Search product groups (ETL-I3, D495/D597): brand + normalised model + pack count + net size (`core.net_size`), keyword demand and the category price band over group prices. Pure.
- `services/market_gold.py` the ONE writer of the market gold tables (`market_product_groups`, `market_keyword_demand`, `market_category_bands`, migration 166), run by the chain's `market` step (`jobs/shop_chain.py`); rebuilds a day when the shop's keywords have new listing rows, or (SCA-M1, D671) when the shared Cạnh Tranh facts (`sc_competitor_facts` / `sc_competitor_products`, read through `repositories/sc_advisor.py` `ScCompetitorsRepo.fact_read_days` / `newest_facts`) have a new read day, for every Shopee shop. Merges them by shop id + item id (the I2 card wins; SC-only = own group, price via `core.money.micro_to_vnd`, no sold/month, no keyword); seller JSON `source` = `sc` / `both` (absent = I2 only).
- `services/competitors.py` `competitors_for` (ETL-I2, D494/D495/D735): the ONE choice of the market price pool: per keyword the 10 best-ranked distinct product groups of the eligible page-1 cards, plus the shop's pinned cards (an earlier card of a pin missing from today's page, up to `PIN_MAX_AGE_DAYS`), minus its removals; `stance` / `is_removed` for the Cạnh Tranh matches; `loss_cause` labels the A8 diff. Pure; `services/shopee_builder/market_price.py` reads and shapes, this chooses.
- `repositories/pinned_cards.py` `PinnedCardsReadRepo.earlier_cards` (public lane, Ops-only, caller's `ops_role`): the earlier page-1 cards of the pinned shops/items, one query.
- `repositories/raw_uploads.py` `MarketUploadRawRepo` (public lane, on `repositories/_base.py`), re-exported from `services/ingest/market_raw.py` since w4-r4.
- `repositories/gold_groups.py` `MarketGroupsReadRepo.group_keys_by_item` (public lane, Ops-only, caller's `ops_role`): the gold product groups an item id sits in (`sellers[].items`), one query. Read by the market price block (SCA-U1) to count a Cạnh Tranh match once.
- `repositories/competitor_pins.py` `CompetitorPinsRepo` (client lane, `ShopScopedRepo`): a shop's competitor pins and removals, set in place (ETL-I2, migration 163), and `competitor_overrides(shop)` for t3. Its Ops route is `api/routes/ops_competitor_pins.py`.
- `models/market.py` the market tables (public lane) plus the old names of `market_upload_raw` and its constants (defined at L0 in `juli_backend/ingest/market_raw_model.py` since w4-r4) and the per-shop `shop_competitor_pins` (migration 161; written by `repositories/competitor_pins.py`), and the three market gold tables (migration 166; written by `services/market_gold.py`).
- `api/` market price and range read endpoints (Demo, Ops) and the keyword board read endpoint.

## Not here
- Keyword seeds, roles, decompose, the model call, role job, seed write endpoints: module 7 (`services/shop_keywords`).
- Market ingest (`services/ingest/market.py`, `api/routes/ingest_market.py`): module 2.
- `services/shopee_builder/market_price.py` and the analytics loaders: still with their owners.
- The per-shop Cạnh Tranh matches (`sc_competitor_matches`): never read by the gold writer (gold has no shop, D568); the pricing reader (`services/shopee_builder/market_price.py`, SCA-U1) reads them in the shop's own scope.

## Old paths
The former `domains/market_forecast/{facade,services/market_stats,services/keywords/*,models/market,api/*}` are shims too. `services/forecast/{noise,triggers}`, `services/market_stats`, `services/shop_keywords/{collection,dashboard,metrics}`,
`models/market` and the three market route files are `sys.modules` aliases of the files here (same module object) until Phase 5.
`api/routes/ops_shopee_keywords.py` keeps its router and registers the board handler from `api/ops_shopee_keywords.py` at its original position.

## Rules
- Boundary: `[forbidden.market_forecast]` in `.importlinter.toml`.
- Feature-frozen while moving (D453); migrations 161 (ETL-I1, D596/D599), 163 (ETL-I2 pins UPDATE grant, Q232) and 166 (ETL-I3 market gold, D602) are the schema changes since the move.
