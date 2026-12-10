# backend/src/juli_backend/services/kpi_cache

## Purpose

The single copy of the Redis machinery both KPI envelope caches use
(`gold_kpi_cache`, `analytics_kpi_cache`). Before this package each cache
carried its own client lifecycle and read-through loop, and the copies drifted:
gold had the per-loop client (#871) but no socket timeouts, analytics had the
timeouts (#927) but a per-process client. Both fixes now live here, once.

## Public API

- `get_shared_redis_client(redis_url=None)` → `Redis | None` — one client per
  `(url, running event loop)`; `None` when `REDIS_URL` is unset. Created with
  explicit `socket_timeout` / `socket_connect_timeout` (2s).
- `close_shared_redis_client()` — awaitable, best-effort; API lifespan shutdown.
- `reset_shared_redis_client_for_tests()` — forget without closing; tests only.
- `resolve_redis_url(redis_url=None)` → `str` — explicit URL, else `REDIS_URL`, stripped.
- `EnvelopeCodec(key_prefix, payload_of, from_payload)` — how one envelope type
  crosses the Redis boundary.
- `EnvelopeCache(name, codec, load)` — fail-open read-through:
  `get(session, shop_id, redis_client=)`, `refresh(shop_id, envelope, redis_client=)`,
  `read_payload(shop_id, redis_client)`, `key(shop_id)`.

## Adding a cache

Name the key prefix, the repository read and the envelope constructor, build one
module-level `EnvelopeCache`, and export thin functions that call it. See
`analytics_kpi_cache/cache.py` for the minimal shape and `gold_kpi_cache/cache.py`
for one that adds behaviour (last-good fallback) on top.

## Must not

- Treat Redis as a source of truth — `load` is always Postgres.
- Raise on a Redis outage — every Redis call is caught and logged.
- Cache the client per process — worker tasks enter through `asyncio.run()`
  and a cross-loop client fails every call after the first run (#871).

## B8 additions: per-shop read cache (`data_version`, `read_cache`)

`read_cache.cached_read(shop, route, params, compute)` stores a whole response body under
`shopee:rc:<shop>:<route>:<params digest>:<data_version>` (TTL 60 s safety net; 300 s on-the-fly and at most 1 h
for precomputed Đề xuất results; the keys of card-dependent reads also hold the hour, because card
expiry is time-based). `data_version` is a per-shop Redis `INCR` counter bumped
AFTER the writing transaction commits (`bump_after_commit`) by: the ingest hook
(`materialize.after_ingest`, which gateway + TikTok canonical ingest both call), the rebuild jobs
(`nightly`, `rebuild_recent` / `rebuild_outdated` in `shop_ingestion`, `measure`), rule edits
(`shop_inputs.versions.rules_changed`), the reco refresh, and any ORM write to a table in
`data_version.WATCHED_PREFIXES` (cards, plans, rules, stored daily rows). A missing counter is re-seeded with a fresh random integer (`SET NX`), so entries stored under an
earlier counter never match. One request spends at most 0.3 s on Redis in total (`RedisBudget`),
then computes (fail open). Bumps fire only after the OUTERMOST transaction commits (a released or
rolled-back SAVEPOINT neither bumps nor drops the bump). The ingest gateway bumps once per accepted
post (every dataset, duplicates and status stamps too). A session holding its own
uncommitted watched write never reads the cache (read-your-writes). No Redis or a Redis error =
compute (fail open). `shopee_recommendations/precompute.py` stores the default Đề xuất reads after
each bump (5 s coalesced) and in the daily refresh.

## B9 additions: leftovers of the per-shop read cache

- **Closed session.** The pending bump set is dropped when the ROOT transaction ends without a commit
  (`after_transaction_end`, `after_soft_rollback`), so `close()` or a rollback never bumps, and a reused
  session neither bumps twice nor bypasses the cache.
- **Read after write, same process.** A commit schedules the bump as a task and records it per shop
  (`data_version.wait_inflight`). `cached_read` waits for that shop's running bump (inside the 0.3 s
  `RedisBudget`) before it reads the counter, so a read right after a write in this process never takes the
  pre-write counter; no synchronous bump is added to the write path.
- **Not covered, bounded instead.** A write in ANOTHER process (a worker) is not seen by the API's in-flight
  record: the API can serve the previous body until the worker's async bump lands, at most the entry TTL
  (60 s; 300 s on-the-fly Đề xuất reads, 1 h precomputed, card-dependent keys also end with the hour). A
  commit in a thread or loop with no running event loop schedules no bump at all (the TTL bounds it).
- The matrix key holds the hour like the other card-dependent keys (`precompute.matrix_params`).
