# backend/src/juli_backend/services/webhook

## Purpose

Receives TikTok Shop webhooks, verifies HMAC-SHA256 signatures, dispatches through
the Phase 2 catalog (#354), and hands validated raw payloads to the ingest pipeline
(ETL) via an injected `handoff_fn`.

## Public Interface

Import from the package root only:

```python
from juli_backend.services.webhook import create_app, WEBHOOK_PATH, ...
```

### Package facade (`__init__.py`)

Matches ``__all__`` — re-exports only:

- ``create_app(*, app_key, app_secret, handoff_fn, raw_event_recorder=None, ...) -> FastAPI``
  — standalone application factory
  - ``handoff_fn: Callable[[str, str, bytes], Awaitable[None]]`` — async function
    invoked with ``(channel, shop_key, payload_bytes)`` for each verified in-scope event
  - ``raw_event_recorder`` — optional ``RawWebhookEventRecorder``; when ``session_factory``
    is set, the app constructs ``DatabaseRawWebhookEventRecorder(session)`` per request
- ``build_webhook_service(*, app_key, app_secret, handoff_fn, side_effects=None, raw_event_recorder=None) -> TikTokWebhookService``
  — shared verify+dispatch+handoff (+ optional raw audit) assembly, reused by
  ``create_app`` and by ``juli_backend.api.routes.webhook_tiktok`` (the deployed mount)
- ``handle_tiktok_webhook_delivery(*, session, app_key, app_secret, body, signature, headers) -> WebhookProcessResult``
  — production HTTP wiring for the main API mount: assembles ETL handoff, DB side
  effects, and raw-event recorder on the request-scoped session, then commits
- ``HandoffFn`` — type alias (re-exported from ``juli_backend.services.ingest_dispatch``)
- ``EVENT_CATEGORY_ROUTES`` — legacy category → ingest channel map (re-exported from
  ``juli_backend.services.tiktok``)
- ``WEBHOOK_PATH`` — ``/webhooks/tiktok``

## Dependencies

- `juli_backend.services.tiktok` — signature verify, catalog dispatch, channel routing,
  raw-log recorder protocol (`webhook_raw_log`)
- FastAPI, httpx (via test client)
- No direct database imports in this module — handoff, side effects, and the raw-event
  recorder are injected by the deploy wiring layer

## Key Behaviors

- Returns `{"code": 0}` within TikTok's 3-second ACK window; persistence is async
  via ETL after handoff
- Every inbound delivery (including 401/400) is recorded via the injected
  `RawWebhookEventRecorder` when present — allowlisted body (no buyer field, D16),
  fail-safe (never blocks ACK)
- Missing or invalid `Authorization` header → HTTP 401 without handoff
- Malformed JSON or missing `type` / shop key → HTTP 400 without handoff
- Phase 2 catalog types route to catalog-specific ETL channels (see `webhook_catalog.py`)
- Deferred Phase 3+ types (Affiliate, Livestream, etc.) → ACK without handoff
- Account webhooks (#6 deauthorization, #7 auth expiration) → side effects only
- Shop key for handoff: top-level `shop_id`, or `data.seller_id` for inventory
  `#68 INVENTORY_CHANGED` (live TikTok deliveries omit `shop_id`)
- Numeric Partner Center `type` ids (e.g. `68`) resolve through the catalog the
  same as named type strings (e.g. `INVENTORY_CHANGED`)
- Duplicate webhook delivery is expected; deduplication is in `juli_backend.services.etl`

## Related modules

- `juli_backend.services.tiktok.webhook_catalog` — Phase 2 registry (#1–#68 subset)
- `juli_backend.services.tiktok.webhook_handlers` — workflow signals + account lifecycle
- `juli_backend.services.tiktok.webhook_raw_log` — `RawWebhookEventRecorder` + DB impl (#392)
- `juli_backend.services.tiktok.webhook_redaction` — per-kind field allowlist before archive (D16)
- `juli_backend.models.models.WorkflowWebhookSignal` — durable workflow-intent records
- `juli_backend.models.models.WebhookRawEvent` — redacted delivery archive (`webhook_raw_events`)

## Wiring (production)

`WEBHOOK_PATH` (`/webhooks/tiktok`) is registered on **two** ASGI apps that share
the `build_webhook_service` assembly:

1. **`juli_backend.api.app`** (deployed) — `api/routes/webhook_tiktok.py` mounts
   the route directly on the main API via `app.include_router(...)`, delegating
   to `handle_tiktok_webhook_delivery` with the request-scoped `get_session`
   dependency (same as every other `/v1/*` route). This is what TikTok Partner Center
   actually reaches at `https://api.app-juli.com/webhooks/tiktok` — Nginx and
   `juli-api` (systemd) require no changes since both already proxy/serve every
   path on port 8000 (see `docs/runbooks/backend-deploy-runbook.md`).
2. **`create_app(...)`** below (standalone, not deployed) — a dedicated FastAPI
   app kept for isolated testing (`tests/unit/test_webhook.py`,
   `test_webhook_main.py`) and as a future extraction point if webhook traffic
   ever needs its own process:

```python
from juli_backend.services.etl.consumer import EtlConsumer
from juli_backend.services.ingest_dispatch import make_etl_handoff

consumer = EtlConsumer(session=session, dlq_handoff=dlq_fn)
handoff = make_etl_handoff(consumer)
app = create_app(app_key=..., app_secret=..., handoff_fn=handoff)
```

## Co-existence with polling

Webhooks provide low-latency workflow gates; client shop A polling (≤15 min) remains the
authoritative reconciliation backstop per `docs/architecture/data-sources.md`.
