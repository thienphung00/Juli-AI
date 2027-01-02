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

import pytest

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


MIXED = (
    "SELECT platform_source, stream, source, gmv::int, extra ? 'unique_product_clicks' "
    "FROM public.platform_daily_metrics WHERE dataset = 'item_by_source' AND day = :day "
    "ORDER BY platform_source"
)
ADS_SOURCE = "psd_label_shopee_ads"
CARD_SOURCE = "psd_label_product_card"


@pytest.mark.parametrize(
    ("day", "order"),
    [("2026-10-27", [ADS_SOURCE, CARD_SOURCE]), ("2026-10-28", [CARD_SOURCE, ADS_SOURCE])],
    ids=["ads_first", "card_first"],
)
async def test_d560_a_mixed_post_merges_extra_on_its_ads_rows_only(shopee_tenants, day, order):
    """Verifier check 4: ``item_by_source`` mixes streams. Each ads row merges ``extra``,
    whichever row the post lists first. S1 ruling 2026-12-30 (t6a point 1): each other row merges
    too, so the card row keeps the Connector key."""
    a, _b = shopee_tenants
    on = date.fromisoformat(day)
    assert await _query(a.shop_id, MIXED, day=on) == []  # the key starts empty

    def post(source: str, captured_at: str, **metrics) -> dict:
        rows = [{"date": day, "item_id": "424242", "source": s, **metrics} for s in order]
        return _body(rows, source=source, day=day, captured_at=captured_at, order_type="confirmed")

    await _post(
        a.shop_id,
        "item_by_source",
        post("extension", "2026-10-29T07:00:00+07:00", sales=100, unique_product_clicks=9),
    )
    await _post(a.shop_id, "item_by_source", post("api", "2026-10-29T10:00:00+07:00", sales=120))
    rows = {r[0]: tuple(r[1:]) for r in await _query(a.shop_id, MIXED, day=on)}
    assert rows[ADS_SOURCE] == ("ads", "api", 120, True)
    card_stream, card_source, card_gmv, card_kept = rows[CARD_SOURCE]
    assert (card_stream != "ads", card_source, card_gmv, card_kept) == (True, "api", 120, True)
