# Module: api

## Responsibility
FastAPI REST API with versioned routing (/v1/*), auth middleware integration,
and shop-scoped request context. Phase 1 (Creator ↔ Shop Matching) surface only —
decision-focused, not dashboard/reporting.

## Public Interface

No package-root ``__all__`` yet. Deploy and tests import entry points from submodules:

```python
from juli_backend.api.app import create_app
from juli_backend.api.dependencies import get_active_shop
```

- `create_app(*, lifespan=None) -> FastAPI` — builds the application with routers wired
  (`juli_backend.api.app`)
- `get_active_shop(x_shop_id, user, session) -> Shop` — FastAPI dependency resolving
  X-Shop-Id header to an owned Shop (`juli_backend.api.dependencies`)

### HTTP surface

- `GET /health` — unauthenticated liveness probe: `{"status": "ok", "sha": <40-hex commit or "unknown">}`; the sha is resolved once at import by `build_info.py` (`JULI_COMMIT_SHA`, else the checkout's git HEAD read from disk)

- `GET /v1/shops` — list authenticated user's shops
- `GET /v1/shops/me` — get the shop identified by X-Shop-Id header
- `get_current_shop_onboarding` → `GET /v1/shops/me/onboarding` — fast track P17
  (D26 / D25.12): the shop's onboarding progress (quick scan, 60-day backfill +
  diagnosis, history) and `history_days_available`; read-only, no TikTok call
- `OnboardingResponse` / `OnboardingStep` — that endpoint's response model
- `DemoDecisionQuickScan` — a quick-scan card's label block on `GET /v1/demo/decisions`
- `tiktok_oauth_start` → `GET /v1/auth/tiktok/start` — begin a seller-initiated TikTok
  Shop connect (issue #1970, ADR-094 decision 3's named follow-up). **Requires the
  Supabase JWT**: `get_current_user` is the only identity input, and the user id it
  yields is sealed into the signed OAuth `state` that the callback binds the shop to.
  The route accepts no caller-supplied user id — one would let any caller name a victim
  and bind their own shop to that account. Answers `{authorize_url, state_expires_in}`
  rather than a 302, because the caller is a browser XHR carrying a bearer token a
  top-level navigation cannot hold. 503 when TikTok OAuth is unconfigured.
  Delegates to `services/tiktok/oauth.begin_tiktok_oauth`; see `api/routes/auth_tiktok.py`.
- `GET /v1/auth/tiktok/callback` — public TikTok Partner Center redirect. No Juli
  session exists here (TikTok is the caller), so the signed state minted at /start is
  the sole thing identifying the seller. Answers a 303 to the seller web app
  (`SELLER_APP_BASE_URL`, default demo.app-juli.com): `/auth/connect-shop?connected=<shop id>`
  (the page selects the shop and opens Tổng quan) or `?error=shop_claimed|state_invalid|
  exchange_failed|missing_code|unavailable`. The Location never takes a request value.
  `Accept: application/json` (without `text/html`) keeps the JSON body and 4xx/5xx.
- `GET /v1/creators` — creators with attribution + commission efficiency (matching signal)
- `GET /v1/creators/{id}/content` — content-to-conversion funnel for a creator
- `GET /v1/products` — products (product nodes for matching)
- `GET /v1/orders` — shop-scoped orders
- `GET /v1/recommendations` — decision-focused recommendations: match/justification + CTA;
  empty shop triggers legacy persist via `services/action_cards.persist_legacy_recommendations`
  (read-only route — no direct `RecommendationsRepo.create`)
- `GET /v1/demo/analytics` — unauthenticated masked Analytics envelope for the
  server-configured reference shop (Issue #531, ADR-037). No visitor `shop_id`;
  read-through Redis → Postgres SoT; masking applied before response.
- `POST /v1/demo/decisions/{action_card_id}/approve` — authenticated
  approve-is-run-creation (ADR-075 decision 1, ADR-082, #1222).
  `get_current_user` + `get_active_shop`, shop scope from the caller's
  `X-Shop-Id` header. Originally (#717, B-5, ADR-037/038 §9) this route was
  unauthenticated, server-configured-reference-shop-bound, and created a
  local `DemoExecutionRecord` dry-run only; #1222 retired that behaviour
  and made this the sole way a real `workflow_runs` row comes into
  existence. See `api/routes/demo_execution.py`'s own docstring and
  `services/demo_execution/MODULE.md`'s "Retired call site" section for
  the full history (that module is left in place, registered but
  unreachable from HTTP, rather than deleted).
- `GET /v1/demo/decisions` / `GET /v1/demo/decisions/{action_card_id}` —
  authenticated Demo Decisions read (originally #718, B-6, ADR-037/038; auth
  posture updated by #1283, AGT-W5A, ADR-075 decision 3). `get_current_user`
  + `get_active_shop`, same as every other authenticated route — shop scope
  resolves from the caller's `X-Shop-Id` header, never a server-bound
  reference shop. Returns the ranked, emission-gated
  (`ActionCard.surfaced_at`-gated) active Decision set for the caller's own
  shop only — a suppressed candidate, or a card belonging to any other shop,
  404s identically to a nonexistent id on detail lookup; a shop with zero
  cards gets an empty list, never another shop's. See
  `services/demo_decisions/MODULE.md`.
- `POST /v1/demo/decisions/{action_card_id}/reject` `{reason_code, note?}` — "Từ chối"
  (fast track P10-A; contract `fasttrack/contracts/p10-quyet-dinh.md` §2): stores the
  reason, closes the card, writes the `dismissed` card event; 422 bad reason, 404 another
  shop's / unknown / off-desk card. **Idempotent since P61-D**: repeating a reject this
  shop already made answers 200 with the first reject's body and writes nothing (row lock
  on the card; another shop still gets 404).
- `GET /v1/ops/runtime-env` — Juli Ops (viewer+): the API process's boot env report
  (fast track P61-D, `core/config/runtime_env.py`) — missing required variables, flags
  off; names and booleans only, never a value.
- `POST /webhooks/tiktok` — TikTok Shop webhook ingress (Issue #381), not under `/v1`.
  Mounted from `juli_backend.services.webhook`; see `api/routes/webhook_tiktok.py` and
  `services/webhook/MODULE.md`.

### Partner reviewer (fast track P32-A, D42; contract `fasttrack/contracts/p32-reviewer-access.md`)

- `api/reviewer.py` — `reviewer_gate` (bound into `get_current_user` by `install`):
  `ALLOWED_ENDPOINTS` (method + `module:function`, matched by `endpoint_key` / `is_allowed`),
  account state, sign-in audit; `ReviewerContext` on `request.state` (`STATE_KEY`,
  `reviewer_context`); `enter_reviewer_shop` (alias-only `X-Shop-Id`, pinned shop through
  the ops view-as scope); `ReviewerMaskMiddleware` / `masked_body` (identity mask, fail closed).
  P32-D (D42 amendment): `REVIEWER_SHOP_ID` is optional. Unset, the context has no shop:
  `/v1/reviewer/me` → `shop: null`, `/v1/shops` → `[]`, every shop-scoped route 403 `shop`;
  the allowlist and the write barrier are the same in both modes.
  batch-1201 (owner #177 / #180 / #181): route classification. `ALLOWED_ENDPOINTS` = every pin
  (the masked pin gets only these); `LIVE_PIN_ROUTES` = every other day-to-day seller route, on
  Juli's writable sandbox and the sample pin; `CLOSED_ROUTES` (connect a shop, account
  deletion / privacy / consents, business invites and members, shop invites, Connector pairing
  codes and tokens) and `HELD_ROUTES` (owner asks, board reset / external import, "Đối chiếu
  ngay") = refused on every pin. A new route with `get_current_user` must join one list
  (`tests/unit/test_reviewer_seller_routes.py`). `live_pin_reviewer`, `refuse_llm_quota`,
  `refuse_queued_draft`: the one-live-AI-draft-per-product-per-type refusal.
- `reviewer_me` — `GET /v1/reviewer/me`, and `simulate_decision` / `SimulateRequest` —
  `POST /v1/reviewer/decisions/{id}/simulate` (both in `api/routes/reviewer.py`).

## Removed in the matching pivot
`orders`, `inventory`, `settlements`, `analytics`, `livestreams`, and `alerts`
routers were deleted as misaligned with Phase 1 (inventory/finance/order management,
analytics, and threshold alerting). See `docs/adr/006-matching-pivot.md`.

## Dependencies
- `core/security` — `get_current_user` for JWT-based authentication
- `database` — repos and models for shop-scoped persistence
- `services/action_cards` — legacy recommendation persist delegate (MMU-11); scoring refresh enqueue
- `services/demo_execution` — Demo approve → dry-run execute (#717, B-5); reads
  `ActionCard` directly, never imports `services/execution` or `integrations/tiktok`
- `services/demo_decisions` — Demo Decisions read (#718, B-6); reads
  `ActionCard` directly, read-only, allowlist-masks the response for the
  authenticated caller's own shop (#1283)
- `ai/recommendations` — engine functions consumed by action_cards owner (not API writes)

## Invariants
- All /v1/* endpoints require a valid Supabase JWT (401 on failure), except
  `GET /v1/demo/analytics`, which is intentionally public (ADR-037).
  `GET /v1/demo/decisions`, `GET /v1/demo/decisions/{id}`, and
  `POST /v1/demo/decisions/{id}/approve` are all authenticated
  (`get_current_user` + `get_active_shop`) — the last of the three demo
  routes to fall under this rule was `GET /v1/demo/decisions` /
  `GET /v1/demo/decisions/{id}` (#1283, ADR-075 decision 3; approve was
  already authenticated as of #1222)
- X-Shop-Id header is validated against user ownership (403 on mismatch); a partner
  reviewer (P32-A) may send only a pinned shop's alias id (or the real id of an unmasked pin)
  and reaches only the routes of its pin's list (above); it never writes a real shop
- No endpoint leaks data across tenants — all queries scoped by authenticated user
- All list endpoints use cursor-based pagination with `limit` + `after` params

## Owners
- domain: api
- code: backend/src/juli_backend/api/
