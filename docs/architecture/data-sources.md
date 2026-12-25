# Data Sources

> **Tier 1 — data phase gates.** Read [`EXECUTION.md`](../../EXECUTION.md) first;
> module planning context in [`MODULES.md`](MODULES.md).  
> **Owns:** which external sources are allowed in which phase; forbidden sources; operational polling rules.  
> **Does not own:** module goals (`MODULES.md`), entity schemas (`data-models/`),
> ingestion field maps (`tiktok_api/endpoints.md`), subsystem envelopes (`system-design.md`).

**Authority:** `EXECUTION.md` > `MODULES.md` > `system-design.md` > this file.  
This is the **only** file that assigns a phase to a data source.

## Phase legend

| Phase | Meaning |
|-------|---------|
| **P2** | Phase 2 Pipeline Validation — live polling + **rules-based** scoring (internal only) |
| **P2-ML** | Pre-Phase 2 historical ML backtest — **not required** for Phase 2 exit; trained models in Phase 4 |
| **P2.5** | Phase 2.5 Deployment Architecture — no new data sources |
| **P3** | Phase 3 Landing + Demo — mock data only in public apps |
| **P3.5** | Phase 3.5 Full Web App — real backend integration |
| **P4** | Phase 4 ML + LLM — cloud LLM copy layer live |
| **P4.5** | Phase 4.5 Real-Time — webhooks, polyglot, event streams |
| **Completed** | Pre-MVP mock — [`phase-1-completed.md`](../product/phases/phase-1-completed.md) |
| **Forbidden** | Never in any PR |

## Source matrix

| Source | P2-ML | P2 | P3 (demo) | P3.5 | P4 | P4.5 | Powers | Notes |
|--------|-------|----|-----------|------|----|------|--------|-------|
| **TikTok Orders** | Backtest only | Live polling | — | Live | Live | Live | Loss-prevention workflows | ~90d history |
| **TikTok Products (incl. inventory)** | Backtest only | Live polling | — | Live | Live | Live | NPL, Product Scaling, Stockout | Products API |
| **TikTok Affiliate** | Backtest only | Live polling | — | Live | Live | Live | Policy alerts (rules in P2) | ADR-008 |
| **TikTok Promotion API (Shop Ads)** | Backtest only | Live polling | — | Live | Live | Live | ROAS threshold rules in P2; T2 regressor in P4 | Promotion API |
| **TikTok Shop Account (SPS / health)** | Backtest only | Live polling (if verified) | — | Live | Live | Live | SPS + proxy rules in P2 | `health_data_source` gate |
| **Shopee Connector (Chrome extension)** | — | — | — | Live | Live | Live | Shopee reads and guided card fills; extension-only datasets: traffic, funnel, Seller Centre day totals, search keywords, livestream, video, market search | D491: main Shopee source; reads Seller Centre in the seller's own browser, the seller confirms each fill |
| **Shopee Seller Centre: Top Từ Khóa** (Quân Sư Bán Hàng; Connector dataset `sc_top_keywords`) | — | — | — | Live | Live | Live | Weekly rising keywords per main category (Chat `rising_keywords`, ETL-I3 merge) | Spec G-1221-sc-advisor (SCA-B1). Read by the Connector 0.3.52+ (D654) in the seller's own session, one call a VN week; the shop's top 3 L1 categories x 30 keywords, `search_cnt` and a 0-100 `score` stored as read (no window claimed; the period is unconfirmed). Dated by the VN read day only. Every connected Shopee shop, no `market.enabled` gate (D567). Table `sc_keyword_snapshots`, read log `sc_read_log`. Sample shop: fixed fixture, never calls Shopee |
| **Shopee Seller Centre: Sản Phẩm Cạnh Tranh** (Quân Sư Bán Hàng; Connector dataset `sc_competing_products`) | — | — | — | Live | Live | Live | Shopee-matched similar products per own product (market price comparison, Chat `own_vs_similar`, ETL-I3 merge) | Spec G-1221-sc-advisor (SCA-B1). Connector 0.3.52+ (D654), one call per due own product (server due list on `GET /v1/ingest/market/keywords`, per-run cap 10, each product at most every 7 days); at most 5 matches; public listing data only (competitor shop and item id, title, image hash, price, units sold); prices stored as read in micro-units (x100000), no scale applied at ingest. Tables `sc_competitor_products` / `sc_competitor_facts` (shared, Ops-only), `sc_competitor_matches`, `sc_read_log`. Not read: trending, live board, `similar-product/item` |
| **Shopee API** (`source="api"`; apps `erp` / `ads` / `ams`) | — | — | — | Planned | Planned | Planned | Orders, settlements, products, promotions, returns, account health (`erp`); CPC and GMV Max ads (`ads`); affiliate (`ams`) | Second source beside the Connector, same pipeline; ranks above it (D523 Q1, v3 Q1); sandbox only until Go Live (SAPI-V1); no buyer fields (payload allowlist) |
| **Supabase Postgres** | — | Live | — | Live | Live | Live | OLTP + OLAP | ADR-002 |
| **Redis** | — | Live | — | Live | Live | Live | Action cards, view cache, sessions | [`phase-2-mvp.md`](../product/phases/phase-2-mvp.md) |
| **Claude Haiku 3.5** | — | — | — | — | Live | Live | Copy layer | Deferred from P2; rules-only in P2 |
| **Kalodata / Shoplus** | Optional | — | — | — | Optional | Optional | Validation only | Never user-facing |
| **ClickHouse / S3 / SQS** | — | — | — | — | — | Deferred | Polyglot plane | **Rejected for Phase 3.5** — ADR-046 / ADR-047 chose Postgres medallion schemas |
| **Demo mock fixtures** | — | — | Live | — | — | — | `apps/demo` storytelling | Hardcoded; no API calls |

## Operational rules

- No real TikTok API before Milestone A (live data pipeline); pre-Phase 2 ML backtest is historical only.
- Phase 2 uses **rules-based scoring** — no trained model inference at 08:00 UTC.
- Phase 3 public apps (`apps/landing`, `apps/demo`) use **mock data only** — no TikTok connection.
- Datum → workflow traceability required (ADR-013).
- Display-grade **rules-based** scoring at **08:00 UTC** in P2.
- Rules-based copy in P2; Haiku is copy-layer only in P4+; rules fallback must pass CI when unreachable.
- ML promotion thresholds: `system-design.md` §3 + `thresholds.py` — **Phase 4 only**.
- SPS / shop health: verify via Partner Center API Reference + API Testing Tool at P2-A1.
  If no official contract, set `health_data_source: unavailable` or `proxy` — do not scrape
  Seller Center. VP/AHR dual-read (ADR-005, ADR-006) is platform-policy context for Phase 4+,
  not a Phase 2 operational gate.

## Forbidden (permanent)

Server-side Seller Centre scraping (a Juli server logging in or replaying a session) · buyer PII · unofficial livestream websockets · buyer chat/review text in MVP.

The Juli Connector is the main Shopee source and is not scraping: it reads Seller Centre in the seller's own browser and the seller confirms each fill (D491). The Shopee Open API is a second source ranked beside it in the same pipeline.
