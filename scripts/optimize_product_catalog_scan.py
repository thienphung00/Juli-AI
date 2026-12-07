#!/usr/bin/env python3
"""CLI for the read-only Optimize Product catalog scan (ADR-106).

The pipeline lives in ``juli_backend.services.optimize_product.catalog_scan``.
This wrapper makes the backend package importable from a checkout that has not
installed it and owns the **live fetcher** (TikTok read-only client + DB
credential lookup), which the services package may not import under the
import-boundary gate; it is handed to ``catalog_scan.main`` as ``live_fetcher``.
The snapshot layout is documented in the ``catalog_scan`` module docstring.
Examples::

    # live — needs DATABASE_URL, TIKTOK_APP_KEY, TIKTOK_APP_SECRET; read-only
    python scripts/optimize_product_catalog_scan.py --source live \
        --snapshot-dir out/client-shop-a-2026-10-05 --out-dir out/client-shop-a-2026-10-05

    # replay a saved snapshot, no network
    python scripts/optimize_product_catalog_scan.py --source snapshot \
        --snapshot-dir out/client-shop-a-2026-10-05 --out-dir out/client-shop-a-2026-10-05
"""

from __future__ import annotations

import sys
import time
import uuid
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from juli_backend.services.optimize_product.config import StageDiagnosisConfig

_DIAGNOSES_CHUNK = 50


async def _build_resources() -> Any:
    """Production-read TikTok resources (guard rejects any non-read method)."""
    from juli_backend.core.async_db import async_database_url
    from juli_backend.core.config import require_env
    from juli_backend.core.security import resolve_read_credential_for_shop
    from juli_backend.database.database import ensure_worker_session_factory
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.integrations.tiktok.factories import (
        ClientFactoryConfig,
        ProductionReadClientFactory,
    )

    app_key, app_secret = require_env("TIKTOK_APP_KEY"), require_env("TIKTOK_APP_SECRET")
    # Resolve the URL here rather than via ``workers.tasks.database``: importing
    # ``workers.tasks`` boots the Celery app and asserts the full runtime
    # config (SUPABASE_URL, broker), which a read-only scan has no business
    # requiring.
    factory = ensure_worker_session_factory(async_database_url(require_env("DATABASE_URL")))
    # Merchant identity comes from the shop's own credential row (P61-G, D71.6): name the
    # shop with JULI_SHOP_ID; nothing about a merchant is hardcoded or configured.
    shop_id = uuid.UUID(require_env("JULI_SHOP_ID"))
    async with factory() as session, with_shop_scope(session, shop_id):
        credential = await resolve_read_credential_for_shop(session, shop_id)
    return ProductionReadClientFactory().create_resources(
        ClientFactoryConfig(
            app_key=app_key,
            app_secret=app_secret,
            access_token=credential.access_token,
            merchant_auth_id=str(credential.merchant_authorization_id),
            credential_capability=credential.capability,
            shop_cipher=credential.shop_cipher,
        )
    )


async def _fetch_live(
    snapshot: Path,
    as_of: date,
    config: StageDiagnosisConfig,
    *,
    max_products: int,
    sleep_s: float,
) -> None:
    """Pull A-34 (three windows), GetProduct and diagnoses per product. Read-only."""
    from juli_backend.services.optimize_product.catalog_scan import dump_json, windows

    resources = await _build_resources()
    scan_windows = windows(as_of, config)
    a34: dict[str, list[dict]] = {}
    for name, (start, end) in scan_windows.items():
        a34[name] = resources.analytics.list_product_performance_all(
            start_date_ge=start, end_date_lt=end
        )
        dump_json(snapshot / f"a34_{name}.json", {"products": a34[name], "window": [start, end]})
        time.sleep(sleep_s)

    def _gmv(item: dict) -> Decimal:
        total = item.get("total_performance") or {}
        return Decimal(str((total.get("gmv") or {}).get("amount") or "0"))

    ranked = sorted(a34["current"], key=_gmv, reverse=True)
    product_ids = [str(p["id"]) for p in ranked if p.get("id")][:max_products]
    active_ids: list[str] = []
    for product_id in product_ids:
        detail = resources.products.get_details(product_id)
        dump_json(snapshot / "products" / f"{product_id}.json", detail)
        if str(detail.get("status") or "") == "ACTIVATE":
            active_ids.append(product_id)
        time.sleep(sleep_s)
    # Diagnoses need the product.read scope and ACTIVATE products. A TikTok
    # error here (e.g. a missing scope) must not kill an otherwise good scan.
    try:
        for offset in range(0, len(active_ids), _DIAGNOSES_CHUNK):
            chunk = active_ids[offset : offset + _DIAGNOSES_CHUNK]
            payload = resources.products.get_diagnoses(chunk)
            for entry in payload.get("products") or []:
                if isinstance(entry, dict) and entry.get("id"):
                    dump_json(snapshot / "diagnoses" / f"{entry['id']}.json", entry)
            time.sleep(sleep_s)
    except Exception as exc:
        dump_json(
            snapshot / "diagnoses" / "_error.json",
            {"error_class": type(exc).__name__, "message": str(exc)},
        )
    dump_json(
        snapshot / "meta.json",
        {
            "as_of": as_of.isoformat(),
            "windows": scan_windows,
            "products_fetched": len(product_ids),
            "fetched_at": datetime.now().isoformat(timespec="seconds"),
            "source": "live (production_read, read-only guard)",
        },
    )


def _run() -> int:
    repo_root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(repo_root / "backend" / "src"))
    from juli_backend.services.optimize_product.catalog_scan import main

    return main(live_fetcher=_fetch_live)


if __name__ == "__main__":
    raise SystemExit(_run())
