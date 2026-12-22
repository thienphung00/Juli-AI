"""SAPI-R2 D560 on real Postgres, as ``juli_app`` under RLS, through the gateway: an ads-stream
post merges ``extra`` key by key (``jsonb ||``, the ``platform_promotions`` rule). The Connector
posts a campaign day with cpc and budget, then the API (rank 4 over 3) posts counts and money
only: the API's values win and the Connector's keys stay. The SQLite twin is
``test_d560_rank_connector_then_api_keeps_the_connector_extra_keys`` in
``tests/unit/test_shopee_api_ads.py``.

Synthetic tenants, campaign ids and values only; the test writes its OWN day.
"""

from __future__ import annotations

from datetime import date

from tests.integration.test_shopee_precedence_db import _body, _post, _query
from tests.support.postgres import requires_postgres

pytestmark = [requires_postgres]

DAY = "2026-10-26"
ROW = (
    "SELECT source, impressions::int, add_to_cart::int, (extra->>'cpc')::int, "
    "(extra->>'daily_budget')::int FROM public.platform_daily_metrics "
    "WHERE dataset = 'ads_campaign_daily' AND day = :day AND stream = 'ads'"
)


def _campaign(source: str, captured_at: str, **fields) -> dict:
    row = {"date": DAY, "campaign_id": "9001", "campaign_name": "Synthetic campaign", **fields}
    return _body(
        [row],
        source=source,
        day=DAY,
        captured_at=captured_at,
        order_type="placed",
    )


async def test_d560_the_api_post_keeps_the_connector_extra_keys(shopee_tenants):
    a, _b = shopee_tenants
    day = date.fromisoformat(DAY)
    assert await _query(a.shop_id, ROW, day=day) == []  # the key starts empty
    await _post(
        a.shop_id,
        "ads_campaign_daily",
        _campaign(
            "extension",
            "2026-10-27T07:00:00+07:00",
            impression=1100,
            click=38,
            cpc=1300,
            atc=6,
            daily_budget=200000,
        ),
    )
    await _post(
        a.shop_id,
        "ads_campaign_daily",
        _campaign("api", "2026-10-27T10:00:00+07:00", impression=1200, click=40, cost=52000),
    )
    (row,) = await _query(a.shop_id, ROW, day=day)
    assert tuple(row) == ("api", 1200, 6, 1300, 200000)
