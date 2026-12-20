# Module: services/shopee_connect

## Responsibility
The Shopee connect facade (spec G-1218-shopee-api v3 §6.1, SAPI-C1). The connect route
(`api/routes/auth_shopee.py`) and the grant jobs (`workers/tasks/shopee_credential_refresh.py`,
`workers/tasks/shopee_grant_expiry_notice.py`) import Shopee through this package only:
`.importlinter.toml` has no `workers -> integrations` edge and caps a cross-package import at
depth 2. No behaviour of its own.

## Public Interface
Re-exports of `juli_backend.integrations.shopee` (the same objects, nothing to drift):
- `APPS`, `DEFAULT_ENVIRONMENT`, `REGISTRY`, `credentials_from_env`
- `ShopeeError`
- `env_auth_for_app`, `open_client`, `probe_ams_terms`, `read_grant_expiry`

## Dependencies
- `juli_backend.integrations.shopee` (package root only)

## Invariants
- Adds no logic: anything with behaviour belongs in `integrations/shopee` or
  `core/security/shopee_*`; `tests/unit/test_shopee_connect_facade.py` pins the import shape

## Owners
- domain: integrations
- tests: `tests/unit/test_shopee_connect_facade.py`
