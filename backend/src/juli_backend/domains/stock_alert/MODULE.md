# Stock alert (module 8)

The daily 07:00 (GMT+7) stock e-mail, its unsubscribe link, the per-SKU "Theo dõi" switch and the
restock plan. Tables: `shopee_sku_tracking`, `shopee_stock_alert_unsubscribes`,
`shopee_stock_alert_sends`. `stock_history` is defined in `models/stock_alert.py` but owned by
module 3 (ingest). Task: `juli_backend.stock_alert_daily`. Routes: `api/demo_stock_alert.py`,
`api/ops_stock_alert.py` (mounted by `api/app.py` through the old paths).

## Domain move pattern (split Phase 2; M12 and M13 copy it)

1. `git mv` the code to `domains/<name>/{services,models,api,workers}/` (same file names); rewrite only its imports of itself.
2. Old path = shim: `from <new pkg> import <mod> as _moved; sys.modules[__name__] = _moved` (one per old module; the old package `__init__` stays a plain docstring, never aliased).
3. `domains/<name>/__init__.py` stays empty; `facade.py` re-exports only what outside code uses today.
4. `.importlinter.toml`: one `[forbidden.<name>]` block (internals = new subpackages + old paths; ignore_importers = shims, composition roots, today's consumers; allowed; outbound_baseline). The lists only shrink.
5. `api/app.py`, `models/__init__.py` and `workers/tasks/__init__.py` stay unchanged (they import the shims), so the routers, the metadata and the task names stay the same.
6. Route keys stay the same: `api/reviewer.endpoint_key` maps `juli_backend.domains.<d>.api.<mod>` to `juli_backend.api.routes.<mod>`.
7. Tests move to `tests/domains/<name>/` (`parents[2]` becomes `parents[3]`); update the path pins in other tests (ratchets, grant sites) and the `domains/<name>/**` glob in `components.toml` and `architecture.toml`.
8. Proof: the shim identity test, `generate.py --check`, `test_models_split`, `test_components_map`, the autogenerate guard and `test_forbidden_import_contracts`.
