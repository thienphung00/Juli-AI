# Stock alert (module 8)

The daily 07:00 (GMT+7) stock e-mail, its unsubscribe link, the per-SKU "Theo dõi" switch and the
restock plan. Tables: `shopee_sku_tracking`, `shopee_stock_alert_unsubscribes`,
`shopee_stock_alert_sends`. `stock_history` is defined in `models/stock_alert.py` but owned by
module 3 (ingest). Task: `juli_backend.stock_alert_daily`. Routes: `api/demo_stock_alert.py`,
`api/ops_stock_alert.py` (mounted by `api/app.py` through the old paths).

## Compute here, e-mail in `email/` (ETL-M8, D461)

- The domain computes: `services/day.py` (`compute_day`, `mark_ready`, `ready_today`) builds a
  shop's alert day from `data`, `eligibility`, `settings`. The per-shop chain's `alerts` step
  (`workers/shop_chain.py`, after cards) calls it through `facade.day` and marks the day ready in
  the Ops audit log (`system_stock_alert_ready`). It never sends. The stock-history writer stays at
  facts level (`facts/stock_history.py`).
- `email/` is the surface: `compose`, `mail`, `recipients`, `links`, `unsubscribe`, `job` (the send
  flow and the `shopee_stock_alert_sends` row) and `task` (`stock_alert_daily`, the only sender, 00:00
  UTC = 07:00 GMT+7). It reaches the domain only through `facade` (`[forbidden.stock_alert_email]`);
  nothing in the domain outside `email/` imports it (one baseline: the public unsubscribe route).
  A shop the chain did not compute that day is computed at send time (`ShopRun.source` "catchup").
  The later move to `surfaces/` is one move.

## Domain move pattern (split Phase 2; M12 and M13 copy it)

1. `git mv` the code to `domains/<name>/{services,models,api,workers}/` (same file names); rewrite only its imports of itself. `domains/<name>/models/__init__.py` loads `juli_backend.models` first (`importlib.import_module`), or a cold import re-enters a half-built model file.
2. Old path = shim: `from <new pkg> import <mod> as _moved; sys.modules[__name__] = _moved` (one per old module; the old package `__init__` stays a plain docstring, never aliased). Beside each shim a `.pyi` lists what the moved module defines (`name as name`), so mypy types the old path without any noqa.
3. `domains/<name>/__init__.py` stays empty; `facade.py` re-exports only what outside code uses today.
4. `.importlinter.toml`: one `[forbidden.<name>]` block (internals = new subpackages + old paths; ignore_importers = shims, composition roots, today's consumers; allowed; outbound_baseline). The lists only shrink.
5. `api/app.py`, `models/__init__.py` and `workers/tasks/__init__.py` stay unchanged (they import the shims), so the routers, the metadata and the task names stay the same.
6. Route keys stay the same: `api/reviewer.route_key` maps `juli_backend.domains.<d>.api.<mod>` to `juli_backend.api.routes.<mod>`; every key builder calls it.
7. Tests move to `tests/domains/<name>/` (`parents[2]` becomes `parents[3]`); update the path pins in other tests (ratchets, grant sites) and the `domains/<name>/**` glob in `components.toml` and `architecture.toml`.
8. Proof: the shim identity test, the cold-import test (each path first in a fresh process), `test_ratchets` (no new suppression), `generate.py --check`, `test_models_split`, `test_components_map`, the autogenerate guard and `test_forbidden_import_contracts`.
