# TikTok API for Business: scopes Juli uses

Scope name: **Ads management** (campaign / ad group / ad). The app-level scope is already granted; the
advertiser connect flow needs no code change for it.

## Write endpoints the client may call (`WRITE_ENDPOINTS`)

- `/campaign/gmv_max/update/` (GMV Max budget, `roas_bid`)
- `/campaign/status/update/` (ENABLE or DISABLE only)
- `/campaign/update/` (manual campaign budget)
- `/adgroup/budget/update/` (lifetime budget, up to 20 ad groups)

Every write needs the production-write capability (B15) or the exact sandbox host
(`SANDBOX_BASE_URL`); it is never retried.

## Not allowed

- `/gmv_max/exclusive_authorization/create/` (grants a shop's exclusive GMV Max account; changes
  which account's campaigns run and carries a guidelines agreement; the owner does it, not Juli).
- Any `*/delete/` path, the `DELETE` campaign status, campaign create, and `/bc/*`, `/file/*`,
  `/creative/*`.

## Numeric scope ids

The token exchange returns `scope[]` (numeric ids). `advertiser_oauth_store` stores them as a comma
string in `tiktok_business_grants.scopes` (for example `[4, 7]` -> `"4,7"`). The ids for "Ads
management" are filled in here from the first real grant: not known yet.
