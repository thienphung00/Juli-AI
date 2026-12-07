# backend/src/juli_backend/services/ingest_dispatch

## Purpose

Shared contracts and wiring helpers for the validation → ETL → Postgres ingest path.
Producers (webhook, polling) do not import broker clients; they call an injected
`HandoffFn` that typically delegates to `EtlConsumer.ingest`.

## Public API

- `HandoffFn` — `async (channel, shop_key, payload: bytes) -> None`
- `DlqHandoffFn` — same signature for DLQ envelopes
- `make_etl_handoff(consumer, *, clock=time.time) -> HandoffFn`
- `BootstrapDispatcher` — port: `enqueue(shop_id, *, connect_committed_at, enqueued_at) -> task id`; the Celery adapter is bound by `workers/dispatch_binding.py` (fast track P1-B)
- `set_bootstrap_dispatcher(dispatcher)` / `get_bootstrap_dispatcher()` — bind / read the port
- `enqueue_shop_bootstrap(shop_id, *, connect_committed_at=None) -> str | None` — called by the OAuth callback AFTER its commit; never raises (an enqueue failure is logged as `shop_bootstrap_enqueue_failed` and the fan-out beat bootstraps the shop later)

## Dependencies

- `juli_backend.services.etl.consumer.EtlConsumer` (lazy import inside `make_etl_handoff` only)
- `juli_backend.services.etl.record.IngestRecord`

## Key Behaviors

- Keeps webhook/polling modules free of SQLAlchemy and transform logic
- Production wiring: one `EtlConsumer` per session + `make_etl_handoff` passed into
  `create_app` and polling runners
