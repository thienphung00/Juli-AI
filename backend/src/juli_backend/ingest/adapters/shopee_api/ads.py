"""``ads.get_product_campaign_daily_performance`` -> the gateway's ``ads_campaign_daily`` rows
(spec v3 §6.3 ads row, §6.5; brief §7 D1: through the gateway's Shopee ads dataset, into
``platform_daily_metrics`` stream ``ads``, never the campaign-level metrics table).

One row per CPC product campaign per finished Vietnam day, under the row model's own field names
(the Connector's row of the same campaign and day, keyed by the same Shopee campaign id):

=====================  =====================  ===============================================
API ``metrics_list``   ``ads_campaign_daily``  meaning (Shopee API reference)
=====================  =====================  ===============================================
impression             impression             times shoppers saw the ad
clicks                 click                  clicks on the ad
expense                cost                   the amount spent
broad_gmv / _order     broad_gmv / _order     sales / orders of any shop product, 7-day click
direct_gmv / _order    direct_gmv / _order    sales / orders of the advertised product
ad_name                campaign_name          the seller's own campaign name
=====================  =====================  ===============================================

Not posted: the ratios (``ctr``, ``*_roi``, ``*_cir``, ``cr``: the registry derives ROAS from
the counts and money, G-ONE-CALC); ``cpc``, which this API defines as cost per *conversion*
while the row's ``cpc`` is cost per click; ``ad_type`` (``auto`` / ``manual``), a different
vocabulary from the Connector's. The post's order type is ``placed``: the ads section counts
placed orders (D85.3). Field set and the ``DD-MM-YYYY`` date from the API reference (the
sandbox had no campaign): live check in SAPI-V1.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from juli_backend.ingest.adapters.shopee_api.fields import (
    amount,
    count,
    id_text,
    put,
    records,
    text,
)

ADS_ORDER_TYPE = "placed"
DATE_FORMAT = "%d-%m-%Y"

#: API metric -> ``ShopeeAdsCampaignDailyRow`` field (counts)
_COUNTS = {
    "impression": "impression",
    "clicks": "click",
    "broad_order": "broad_order",
    "direct_order": "direct_order",
}
#: API metric -> ``ShopeeAdsCampaignDailyRow`` field (money)
_MONEY = {"expense": "cost", "broad_gmv": "broad_gmv", "direct_gmv": "direct_gmv"}


def api_date(day: date) -> str:
    return day.strftime(DATE_FORMAT)


def parse_api_date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value.strip(), DATE_FORMAT).date()
    except ValueError:
        return None


@dataclass
class MappedAds:
    rows: list[dict[str, Any]] = field(default_factory=list)
    #: metric entries whose date is unreadable or outside the days asked for (never guessed)
    off_days: int = 0


def map_campaign_days(shops: Iterable[Mapping[str, Any]], days: frozenset[date]) -> MappedAds:
    """``shops``: the ``response`` list of the performance answer; ``days``: the days asked."""
    out = MappedAds()
    seen: set[tuple[date, str]] = set()
    for shop in shops:
        for campaign in records(shop.get("campaign_list")):
            campaign_id = id_text(campaign.get("campaign_id"))
            if campaign_id is None:
                continue
            name = text(campaign.get("ad_name"), 255)
            for metrics in records(campaign.get("metrics_list")):
                day = parse_api_date(metrics.get("date"))
                if day is None or day not in days:
                    out.off_days += 1
                    continue
                if (day, campaign_id) in seen:
                    continue
                seen.add((day, campaign_id))
                row: dict[str, Any] = {"date": day.isoformat(), "campaign_id": campaign_id}
                put(row, "campaign_name", name)
                for source, target in _COUNTS.items():
                    put(row, target, count(metrics.get(source)))
                for source, target in _MONEY.items():
                    put(row, target, amount(metrics.get(source)))
                out.rows.append(row)
    return out
