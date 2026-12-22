"""``ams.get_shop_performance`` -> the gateway's ``affiliate_shop_period`` rows (SAPI-R2, Q209
owner A: the shop's affiliate totals only; product / KOL performance, conversions, campaign lists
and GMV Max are SAPI-R2-affiliate-detail).

One row per Vietnam day, asked as period ``Day``, ``PlacedOrder``, ``AllChannel``, under the
Connector row's field names (``dashboard/seller_daily``, one post per day):

=====================  =====================
API field              ``ShopeeAffiliateShopPeriodRow``
=====================  =====================
``sales``              ``sales``
``gross_item_sold``    ``units``
``orders``             ``orders``
``clicks``             ``clicks``
``total_buyers``       ``buyers``
``new_buyers``         ``new_buyers``
``est_commission``     ``est_commission``
``roi``                ``roi`` (the programme's own figure, as the Connector posts it)
=====================  =====================

Shopee shifts an invalid range silently (``fetched_date_range``); a day whose effective range is
not exactly the day asked is counted, never posted under the wrong day. The days run from the
last API post's day to Shopee's latest data date (``get_performance_data_update_time``,
``AmsMarker``), at most :data:`AFFILIATE_DAYS`. Field set and date formats from the API reference
(the sandbox grant had not accepted the AMS terms): live check in SAPI-V1.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta
from typing import Any

from juli_backend.ingest.adapters.shopee_api.fields import amount, count, put

#: the request's dates; ``fetched_date_range`` is ``<start>-<end>`` in the same form
REQUEST_FORMAT = "%Y%m%d"
#: ``last_report_date``
REPORT_FORMAT = "%Y-%m-%d"
#: the most days one pull reads (Q209)
AFFILIATE_DAYS = 7
SHOP_PERFORMANCE_PARAMS = {
    "period_type": "Day",
    "order_type": "PlacedOrder",
    "channel": "AllChannel",
}

_COUNTS = {
    "gross_item_sold": "units",
    "orders": "orders",
    "clicks": "clicks",
    "total_buyers": "buyers",
    "new_buyers": "new_buyers",
}
_MONEY = {"sales": "sales", "est_commission": "est_commission"}


def request_date(day: date) -> str:
    return day.strftime(REQUEST_FORMAT)


def parse_report_date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value.strip(), REPORT_FORMAT).date()
    except ValueError:
        return None


def affiliate_days(last_post_day: date | None, latest: date) -> list[date]:
    """The days to read, oldest first: from the last API post's day (the first pull: the
    :data:`AFFILIATE_DAYS` newest) to ``latest``, never more than :data:`AFFILIATE_DAYS`. A last
    post on or after ``latest`` re-reads ``latest`` (Shopee updates a day late)."""
    floor = latest - timedelta(days=AFFILIATE_DAYS - 1)
    start = floor if last_post_day is None else max(min(last_post_day, latest), floor)
    return [start + timedelta(days=n) for n in range((latest - start).days + 1)]


def _ratio(value: Any) -> str | None:
    number = amount(value)
    return None if number is None else str(number)


def map_shop_day(answer: Mapping[str, Any] | None, day: date) -> dict[str, Any] | None:
    """``answer``: the ``response`` object; ``None`` when its effective range is not ``day``."""
    if not isinstance(answer, Mapping):
        return None
    ymd = request_date(day)
    if answer.get("fetched_date_range") != f"{ymd}-{ymd}":
        return None
    row: dict[str, Any] = {}
    for source, target in _COUNTS.items():
        put(row, target, count(answer.get(source)))
    for source, target in _MONEY.items():
        put(row, target, amount(answer.get(source)))
    put(row, "roi", _ratio(answer.get("roi")))
    return row
