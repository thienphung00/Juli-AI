# Market (W3: moved from `domains/market_forecast`; the forecast half is still there until phase 2)

Public door: `facade.py`. Everything else under this folder is internal.

## Contents
- `services/market_stats.py` order statistics for the public market lane. Pure.
- `services/keywords/` market side of the Từ khóa board: collection format, public metrics, the board.
- `services/market_tool/csv_export.py` the ShopeeAnalytics market-tool CSV parser (ETL-I1). Pure.
- `services/raw_intake.py` the raw (L0) market intake: one `market_upload_raw` row per upload (ETL-I1).
- `repositories/raw_uploads.py` `MarketUploadRawRepo` (public lane, on `repositories/_base.py`).
- `repositories/competitor_pins.py` `CompetitorPinsRepo` (client lane, `ShopScopedRepo`): a shop's competitor pins and removals, set in place (ETL-I2, migration 163), and `competitor_overrides(shop)` for t3. Its Ops route is `api/routes/ops_competitor_pins.py`.
- `models/market.py` the market tables (public lane) plus `market_upload_raw` and the per-shop `shop_competitor_pins` (migration 161; written by `repositories/competitor_pins.py`).
- `api/` market price and range read endpoints (Demo, Ops) and the keyword board read endpoint.

## Not here
- Keyword seeds, roles, decompose, the model call, role job, seed write endpoints: module 7 (`services/shop_keywords`).
- Market ingest (`services/ingest/market.py`, `api/routes/ingest_market.py`): module 2.
- `services/shopee_builder/market_price.py` and the analytics loaders: still with their owners.

## Old paths
The former `domains/market_forecast/{facade,services/market_stats,services/keywords/*,models/market,api/*}` are shims too. `services/forecast/{noise,triggers}`, `services/market_stats`, `services/shop_keywords/{collection,dashboard,metrics}`,
`models/market` and the three market route files are `sys.modules` aliases of the files here (same module object) until Phase 5.
`api/routes/ops_shopee_keywords.py` keeps its router and registers the board handler from `api/ops_shopee_keywords.py` at its original position.

## Rules
- Boundary: `[forbidden.market_forecast]` in `.importlinter.toml`.
- Feature-frozen while moving (D453); migrations 161 (ETL-I1, D596/D599) and 163 (ETL-I2 pins UPDATE grant, Q232) are the schema changes since the move.
