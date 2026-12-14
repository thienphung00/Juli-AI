# contracts/

Files generated from the backend code. Never edit them by hand.

| File | What it is | Source |
|---|---|---|
| `openapi.json` | the API's OpenAPI document | `app.openapi()` of `juli_backend.api.main` |
| `metric-registry.json` | every metric: id, label, unit, rounding, formula, sources | `services/metrics/registry.py` |
| `agent-events.json` | the agent event types and their JSON schema | `services/agent/events/` |
| `banned-patterns.json` | banned seller-copy patterns | `packages/contracts/seller-copy-banned-patterns.json` |

Regenerate after changing any source: `python scripts/contracts/generate.py`
(needs the backend installed or `PYTHONPATH=backend/src`).
Check without writing: `python scripts/contracts/generate.py --check` (exit 1 names each stale,
missing or orphan file). CI and `tests/unit/test_contracts_fresh.py` run the check.

Each producer is a module in `scripts/contracts/producers/` with `OUTPUT` and `build()`.
