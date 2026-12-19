"""ETL-B12 (G-LINKED): every consumer of ``campaign_metrics_daily`` is listed, and every reader keys
on ``platform``, so a Shopee reader never sees the TikTok rows the daily job writes (migration 158)
and the TikTok status never counts a Shopee row.

On the tip no Shopee reader exists (layers.md: the table had no writer before R0), so the guard is
a registry: a new module that names the table fails here until it is classified, and a module
classified as a reader must filter on ``platform``. Synthetic shops and campaign ids only.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from pathlib import Path

import pytest

from juli_backend.models.shopee_metrics import CampaignMetricsDaily
from juli_backend.repositories.tiktok_business import TikTokAdsLinkRepo, TikTokBusinessGrantRepo
from juli_backend.services.ingest import tiktok_ads
from tests.support.builders import make_tenant

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "backend/src/juli_backend"
NAMES = ("campaign_metrics_daily", "CampaignMetricsDaily")

#: every production module that names the table, by role. ``reader`` modules must filter on
#: ``platform``; the others never select rows for display.
CONSUMERS: dict[str, str] = {
    "models/shopee_metrics.py": "model",
    "models/__init__.py": "export",
    "database/tenant_scoped_tables.py": "rls_registry",
    # per-shop reset of the sample shop: deletes every row of that shop, all platforms
    "services/sample_shop/reset.py": "reset",
    "workers/tasks/tiktok_ads_daily.py": "job_docstring",
    # the TikTok writer and the TikTok status reader (``ads_status``)
    "services/ingest/tiktok_ads.py": "reader",
}
PLATFORM_FILTERS = ("CampaignMetricsDaily.platform ==", "platform = ")


def _modules_naming_the_table() -> set[str]:
    found = set()
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        if rel.startswith("database/migrations/"):
            continue
        text = path.read_text("utf-8")
        if any(name in text for name in NAMES):
            found.add(rel)
    return found


def test_every_module_naming_the_table_is_classified():
    """A new reader (a Shopee ads view, a gold job) must be added here, with its platform filter."""
    assert _modules_naming_the_table() == set(CONSUMERS)


def test_every_reader_filters_on_platform():
    readers = [rel for rel, role in CONSUMERS.items() if role == "reader"]
    unfiltered = [
        rel
        for rel in readers
        if not any(f in (SRC / rel).read_text("utf-8") for f in PLATFORM_FILTERS)
    ]
    assert len(readers) >= 1
    assert unfiltered == [], f"read without a platform filter: {unfiltered}"


@pytest.mark.asyncio
async def test_the_tiktok_status_ignores_a_newer_shopee_api_row(session):
    user, shop = await make_tenant(session)
    grant = await TikTokBusinessGrantRepo(session).add_advertiser(
        shop.id, "synthetic-advertiser-token", authorized_by_user_id=user.id
    )
    await TikTokAdsLinkRepo(session).add_if_missing(
        shop.id, "7000000000000000002", grant_id=grant.id, linked_by=str(user.id)
    )

    def row(day: dt.date, platform: str) -> CampaignMetricsDaily:
        return CampaignMetricsDaily(
            id=uuid.uuid4(),
            shop_id=shop.id,
            day=day,
            campaign_id=f"cmp-{platform}-{day.isoformat()}",
            ad_type=tiktok_ads.AD_TYPE_GMV_MAX_PRODUCT,
            spend=Decimal("10"),
            source="api",
            platform=platform,
            derivation_version=tiktok_ads.DERIVATION_VERSION,
        )

    session.add_all([row(dt.date(2026, 12, 12), "tiktok"), row(dt.date(2026, 12, 14), "shopee")])
    await session.flush()

    status = await tiktok_ads.ads_status(session, shop.id)
    assert status.last_sync_day == dt.date(2026, 12, 12)
