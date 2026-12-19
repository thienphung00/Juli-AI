# Module: integrations/shopee

## Responsibility
Shopee Open Platform v2 for Juli's three Shopee apps, run as one backend service (spec
G-1218-shopee-api v3 §6.1, D529): `erp` (ERP System, required), `ads` (Ads Service), `ams`
(Affiliate Marketing Solution). App registry, request signing, token exchange and refresh calls,
the one API client with its error mapping, and the grant handle the client uses. Level L0 (X for
`apps` / `signing` / `errors`, D459).

## Public Interface
- package root (`juli_backend.integrations.shopee`): `APPS`, `DEFAULT_ENVIRONMENT`, `REGISTRY`,
  `credentials_from_env`, `ShopeeError`, `env_auth_for_app`, `open_client`, `probe_ams_terms`,
  `read_grant_expiry`, the depth-2 surface outside callers use (via `services.shopee_connect`)
- `apps`: `APPS`, `REGISTRY` (app -> partner env names, owned modules, VN label, required),
  `DEFAULT_ENVIRONMENT` (`sandbox` until Go Live), `ShopeeAppCredentials` (key hidden from
  `repr`), `credentials_from_env(app, environment)`, `module_of`, `app_for_path`,
  `ensure_app_owns(app, path)`, `authorize_host(environment)`, `api_base_url(environment)`
  (`SHOPEE_TEST_API_BASE_URL` overrides the sandbox host)
- `signing`: `sign`, `sign_public`, `sign_shop`, `public_base_string`, `shop_base_string`
- `errors`: `ShopeeError` (`error`, `message`, `request_id`, `transient`) and its subclasses
  `ShopeeAuthError`, `ShopeeBusyError`, `ShopeeTransportError`, `ShopeeTermsPendingError`,
  `ShopeeApiError`; `ShopeeModuleNotOwnedError`, `ShopeeNotConfiguredError`; `error_from_body`
- `auth`: `ShopeeAuth(app, credentials, environment, base_url)`: `authorize_url`,
  `cancel_authorization_url`, `exchange_code`, `refresh_access_token` (synchronous; callers run
  it in a thread)
- `client`: `ShopeeClient(app, credentials, base_url, grant).call(path, params=, body=)` ->
  `ShopeeResponse(body, request_id)`; `GrantHandle` protocol
- `grants`: `open_client(session, shop_id, app)` (`None` when the app is unknown, not configured
  or the shop has no active grant), `StoredGrant`, `env_auth_for_app`, `read_grant_expiry`
  (`erp` `shop.get_shop_info` `expire_time`), `probe_ams_terms` (`ams.get_shop_suggested_rate`)

## Dependencies
- `httpx` (sync in `auth`, async in `client`), timeouts 10 s / connect 5 s
- `core.security.shopee_credential_refresh` (the one refresh door), `core.security.credential_refresh.RefreshStatus`
- `repositories.shopee_credentials`, `models.shopee_credentials`

## Invariants
- A call is made with the app that owns the endpoint's module: `ads.*` -> `ads`, `ams.*` ->
  `ams`, every other module -> `erp`; the client refuses anything else before any HTTP
- `error_param` naming the refresh token ("Invalid refresh_token") maps to `ShopeeAuthError`;
  only errors with `needs_reauth` (the `ShopeeAuthError` family) end a grant, and any other
  refresh failure leaves it `active` for the next beat
- `error_auth` / `invalid_acceess_token` -> one reactive refresh and one retry, never more;
  `error_system_busy` / `error_inner` / transport 5xx -> backoff 1 s, 2 s, max 3 tries;
  AMS "agree to the AMS T&C" -> `terms_pending` on the grant, status stays `active`
- `request_id` is logged on every call (`shopee_api_call`, `shopee_auth_call`)
- Tokens, codes and partner keys never reach a log line, an error message or a response.
  Shopee takes `access_token` and `sign` in the query string, and `httpx` logs URLs at INFO:
  `client.install_httpx_redaction()` masks them on the `httpx` logger
- Partner ids and keys come from env only; live names do not exist until Go Live

## Owners
- domain: integrations
- tests: `tests/unit/test_shopee_*.py`, `tests/integration/test_shopee_credentials_pg.py`
- docs: spec `design/grills/G-1218-shopee-api/v3.md` (workspace), Shopee developer guide
  https://open.shopee.com/developer-guide/20
