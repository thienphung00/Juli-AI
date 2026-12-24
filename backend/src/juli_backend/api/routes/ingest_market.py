"""``GET /v1/ingest/market/keywords`` -- which public Shopee searches the Connector should read
this week (P92 B-10). Ingest-token auth like the rest of the Connector's calls; shop-scoped,
read-only. See ``services.ingest.market``. The searches themselves are posted as the
``market_search`` dataset. Only Connector 0.3.38 or newer (``X-Connector-Version``) is given
keywords; every other caller gets the switched-off answer, which the Connector reads as
"nothing to search".

ETL-I4 phase 2 (D601, Q240): ``sa_enabled`` and ``sa_due_keywords``, the ShopeeAnalytics market
reader's own switch and due list (``services/ingest/shopeeanalytics_market.py``): on only for
Connector 0.3.48 or newer with the market switch on and ``CONNECTOR_SA_MARKET`` not off; due =
the shop's own keywords with no SA market raw row in the last ``DUE_AFTER_DAYS`` days, never-read
first, at most ``SA_MAX_KEYWORDS_PER_RUN``. Every other answer carries ``false`` / ``[]``.

ETL-I4 keyword half (Q249, Q236): ``sa_keyword_enabled`` and ``sa_keyword_due``, the keyword-page
reader's own switch and due list (``services/ingest/shopeeanalytics_keyword.py``): on only for
Connector 0.3.51 or newer with the market switch on and ``CONNECTOR_SA_KEYWORD`` not off; due = the
shop's own keywords with no keyword-page raw row in the last ``DUE_AFTER_DAYS`` days, never-read
first, at most ``SA_KEYWORD_MAX_PER_DAY`` (4). Every other answer carries ``false`` / ``[]``."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.routes.ingest import get_ingest_principal
from juli_backend.database import get_session
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.repositories import utc_now_naive
from juli_backend.services import ingest as ingest_service
from juli_backend.services.ingest import gateway, market
from juli_backend.services.ingest import shopeeanalytics_keyword as sa_keyword
from juli_backend.services.ingest import shopeeanalytics_market as sa_market

router = APIRouter(prefix="/ingest/market", tags=["ingest"])


@router.get("/keywords")
async def get_market_keywords(
    x_connector_version: str | None = Header(default=None),
    principal: ingest_service.IngestPrincipal = Depends(get_ingest_principal),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if principal.platform != "shopee":
        raise HTTPException(status_code=403, detail={"code": "platform_not_allowed"})
    if not (market.reads_market(x_connector_version) and market.enabled(principal.shop_id)):
        return {
            "enabled": False,
            "max_per_product": market.MAX_KEYWORDS_PER_PRODUCT,
            "products": [],
            "due_keywords": [],
            "last_collected": {},
            "sa_enabled": False,
            "sa_due_keywords": [],
            "sa_keyword_enabled": False,
            "sa_keyword_due": [],
        }
    sa_on = sa_market.enabled(principal.shop_id, x_connector_version)
    keyword_on = sa_keyword.enabled(principal.shop_id, x_connector_version)
    async with with_shop_scope(session, principal.shop_id):
        per_item = await market.shop_keywords(session, principal.shop_id)
        every = sorted({k for ks in per_item.values() for k in ks})
        last = await market.last_collected(session, every)
        sa_last = await market.sa_last_collected(session, every) if sa_on else {}
        kw_last = await market.sa_keyword_last_collected(session, every) if keyword_on else {}
    await session.commit()
    today = gateway.platform_today(utc_now_naive())
    return {
        "enabled": True,
        "max_per_product": market.MAX_KEYWORDS_PER_PRODUCT,
        "due_after_days": market.DUE_AFTER_DAYS,
        "products": [{"item_id": i, "keywords": ks} for i, ks in per_item.items() if ks],
        "due_keywords": market.due(every, last, today),
        "last_collected": {k: d.isoformat() for k, d in sorted(last.items())},
        "as_of": today.isoformat(),
        "sa_enabled": sa_on,
        "sa_due_keywords": market.sa_due(every, sa_last, today) if sa_on else [],
        "sa_keyword_enabled": keyword_on,
        "sa_keyword_due": market.sa_keyword_due(every, kw_last, today) if keyword_on else [],
    }
