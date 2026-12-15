# contracts/

Files generated from the backend code. Never edit them by hand.

| File | What it is | Source |
|---|---|---|
| `openapi.json` | the API's OpenAPI document | `app.openapi()` of `juli_backend.api.main` |
| `metric-registry.json` | every metric: id, label, unit, rounding, formula, sources | `services/metrics/registry.py` |
| `agent-events.json` | the agent event types and their JSON schema | `services/agent/events/` |
| `banned-patterns.json` | banned seller-copy patterns | `packages/contracts/seller-copy-banned-patterns.json` |
| `web-client/openapi.ts` | the web app's typed client (types only) for the whitelisted operations | `scripts/contracts/producers/web_client.py`, from the same OpenAPI document |

Regenerate after changing any source: `python scripts/contracts/generate.py`
(needs the backend installed or `PYTHONPATH=backend/src`).
Check without writing: `python scripts/contracts/generate.py --check` (exit 1 names each stale,
missing or orphan file). CI and `tests/unit/test_contracts_fresh.py` run the check.

Each producer is a module in `scripts/contracts/producers/` with `OUTPUT` and `build()`.

A producer's `build()` returns a dict or list (written as sorted JSON) or a `str` (written verbatim,
as for the web client).

## Generated web client

`web-client/openapi.ts` holds openapi-typescript-shaped `paths`, `components` and `operations`
types for the operations in `OPERATIONS` of `scripts/contracts/producers/web_client.py`, plus every
schema they reference. The web app imports them with `import type` through
`apps/demo/src/shared/api` (`getJson`, `GetResponse`), so a schema change in the backend fails
`--check` here and `tsc` in the web app.

To let the web app call another operation, add one line to `OPERATIONS`, its `operationId` from
`openapi.json`:

```python
OPERATIONS: tuple[str, ...] = (
    "get_current_shop_sync_status_v1_shops_me_sync_status_get",
    "<the new operationId>",
)
```

then run `python scripts/contracts/generate.py`. Only routes whose response is a typed schema are
worth adding; an untyped object generates `Record<string, unknown>`.
