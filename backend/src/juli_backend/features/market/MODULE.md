# Market (W3: moved from `domains/market_forecast`; the forecast half is still there until phase 2)

Public door: `facade.py`. Everything else under this folder is internal.

## Contents
- `services/market_stats.py` order statistics for the public market lane. Pure.
- `services/keywords/` market side of the Từ khóa board: collection format, public metrics, the board.
- `models/market.py` the three market tables (public lane).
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
- No migration; the tables are untouched. Feature-frozen while moving (D453).
