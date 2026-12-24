"""The AMS (affiliate) reads -> the gateway's Connector datasets (SAPI-R2 Q209 owner A, and
SAPI-R2-affiliate-detail D639). GMV Max is not read (SAPI-V1).

``ams.get_shop_performance`` -> ``affiliate_shop_period`` (the shop's affiliate totals).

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

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from juli_backend.ingest.adapters.shopee_api.fields import (
    amount,
    count,
    id_text,
    put,
    records,
    text,
)
from juli_backend.ingest.adapters.shopee_api.windows import VN, wall_clock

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


# -- SAPI-R2-affiliate-detail (D639) --------------------------------------------------------------
#
# ``ams.get_conversion_report`` -> ``affiliate_order_lines`` (``affiliate_lines``), one row per
# order item, on the Connector's basis (D639 a): the day is the order's placed time and ``valid``
# is the platform's validation (``Valid`` true, ``Invalid`` false, anything else unknown, which
# the readers count like a Connector row). The order number leaves only as the shop's keyed
# ``order_ref``. Dropped (spec §6.5, Q251): the affiliate's name and username, the buyer status,
# the item name.
#
# =================================  =================================
# API field                          ``ShopeeAffiliateOrderLineRow``
# =================================  =================================
# ``order_sn``                       ``order_ref`` (keyed hash)
# ``place_order_time``               ``ordered_at``
# ``order_completed_time``           ``completed_at``
# ``conversion_completed_time``      ``conversion_at``
# ``verified_status``                ``valid``
# ``order_status``                   ``order_status`` (as stated)
# ``linked_mcn``                     ``mcn``
# ``channel``                        ``channel``
# ``order_type``                     ``order_kind``
# ``campaign_partner``               ``campaign_partner``
# ``items[].item_id`` / ``model_id`` ``item_id`` / ``model_id``
# ``items[].price`` / ``qty``        ``price`` / ``qty``
# ``items[].purchase_value``         ``order_value``
# ``items[].refund_amount``          ``refund_amount``
# ``items[].item_brand_commission``  ``cost`` (the seller's commission; Q251)
# ``items[].seller_campaign_type``   ``campaign_type``
# =================================  =================================
#
# ``ams.get_product_performance`` / ``get_affiliate_performance`` -> ``affiliate_product_period``
# / ``affiliate_partner_period``, one post per Vietnam day (the shop rows' days and parameters);
# ``items_sold`` -> ``units``, ``total_buyers`` -> ``buyers``, the rest under the same name.
# ``ams.get_targeted_campaign_list`` -> ``affiliate_shop_campaigns``, a snapshot of the capture day.

#: the place-order window of one pull: re-reads a month of validation changes; one gateway post
#: (at most 31 days) and inside Shopee's three-month span
CONVERSION_DAYS = 30
#: ``page_size`` at most 500 and ``page_no * page_size`` at most 10000
CONVERSION_PAGE_SIZE = 500
CONVERSION_MAX_PAGES = 20
#: product / affiliate performance: ``page_size`` 1..20
PERFORMANCE_PAGE_SIZE = 20
#: targeted campaign list: ``page_size`` 1..100
CAMPAIGN_PAGE_SIZE = 100
#: the conversion report's times, Seller Centre's wall clock (``2025/8/10 15:36:22``)
REPORT_TIME_FORMAT = "%Y/%m/%d %H:%M:%S"
#: a campaign end at or after this (Shopee answers 2999-12-31 23:59:59) has no end
NO_END = 32503651199
#: the gateway's ``Ratio`` ceiling (the Connector drops a larger ROI the same way)
MAX_ROI = 100_000
_VALID = {"valid": True, "verified": True, "invalid": False}
_PERFORMANCE_COUNTS = {
    "items_sold": "units",
    "orders": "orders",
    "clicks": "clicks",
    "total_buyers": "buyers",
    "new_buyers": "new_buyers",
}
_PERFORMANCE_MONEY = {"sales": "sales", "est_commission": "est_commission"}


@dataclass(frozen=True)
class ConversionWindow:
    first: date
    last: date
    #: Unix seconds: ``first`` 00:00:00 and ``last`` 23:59:59, Vietnam
    start: int
    end: int


def conversion_window(latest: date) -> ConversionWindow:
    """:data:`CONVERSION_DAYS` Vietnam days ending on Shopee's latest data date; a window ending
    later is refused ("place_order_time_end too late", sandbox 2026-12-19)."""
    first = latest - timedelta(days=CONVERSION_DAYS - 1)
    start = datetime.combine(first, time.min, VN)
    end = datetime.combine(latest, time(23, 59, 59), VN)
    return ConversionWindow(first, latest, int(start.timestamp()), int(end.timestamp()))


def report_time(value: Any) -> str | None:
    """A conversion report time -> the wall clock, ISO without offset (Unix seconds also read)."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        return wall_clock(value)
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value.strip(), REPORT_TIME_FORMAT).isoformat()
    except ValueError:
        return None


@dataclass
class MappedConversions:
    rows: list[dict[str, Any]] = field(default_factory=list)
    #: orders without an order number or a placed time, items without an item id
    incomplete: int = 0


def map_conversions(
    orders: Sequence[Mapping[str, Any]], ref: Callable[[str], str]
) -> MappedConversions:
    """``orders``: the allowlisted ``response.list`` of every page read."""
    out = MappedConversions()
    seen_orders: set[str] = set()
    twins: dict[tuple[str, str, str], int] = {}
    for order in orders:
        order_sn = text(order.get("order_sn"), 64)
        ordered_at = report_time(order.get("place_order_time"))
        if order_sn is None or ordered_at is None:
            out.incomplete += 1
            continue
        if order_sn in seen_orders:  # the same order on two pages
            continue
        seen_orders.add(order_sn)
        order_ref = ref(order_sn)
        head = _conversion_head(order)
        for item in records(order.get("items")):
            item_id = id_text(item.get("item_id"))
            if item_id is None:
                out.incomplete += 1
                continue
            model_id = _model_id(item.get("model_id"))
            line_no = twins.get((order_sn, item_id, model_id), 0)
            twins[(order_sn, item_id, model_id)] = line_no + 1
            row: dict[str, Any] = {
                "order_ref": order_ref,
                "line_no": line_no,
                "affiliate": True,
                "item_id": item_id,
                "ordered_at": ordered_at,
                **head,
            }
            if model_id:
                row["model_id"] = model_id
            put(row, "price", amount(item.get("price")))
            put(row, "qty", count(item.get("qty")))
            put(row, "order_value", amount(item.get("purchase_value")))
            put(row, "refund_amount", amount(item.get("refund_amount")))
            put(row, "cost", amount(item.get("item_brand_commission")))
            put(row, "campaign_type", text(item.get("seller_campaign_type"), 64))
            out.rows.append(row)
    return out


def _model_id(value: Any) -> str:
    """The model id exactly as the Connector keys it (``affiliate-map.ts`` ``digits``): any
    non-negative integer, 0 included, as its digits; a digit string as sent; else ``""``. The
    model is part of the ``affiliate_lines`` key, so a different form would store the line twice."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return str(value)
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 32:
        return value
    return ""


def _valid(verified: Any) -> bool | None:
    """``Valid`` true, ``Invalid`` false; ``Unverified`` or anything else unknown (absent)."""
    return _VALID.get(verified.strip().casefold()) if isinstance(verified, str) else None


def _conversion_head(order: Mapping[str, Any]) -> dict[str, Any]:
    """The order-level fields every line of the order carries."""
    head: dict[str, Any] = {}
    put(head, "order_status", text(order.get("order_status"), 64))
    put(head, "valid", _valid(order.get("verified_status")))
    put(head, "completed_at", report_time(order.get("order_completed_time")))
    put(head, "conversion_at", report_time(order.get("conversion_completed_time")))
    put(head, "mcn", text(order.get("linked_mcn"), 120))
    put(head, "channel", text(order.get("channel"), 64))
    put(head, "order_kind", text(order.get("order_type"), 64))
    put(head, "campaign_partner", text(order.get("campaign_partner"), 120))
    return head


def _roi(value: Any) -> str | None:
    number = amount(value)
    return None if number is None or float(number) > MAX_ROI else str(number)


def _performance_rows(
    answer: Mapping[str, Any] | None, day: date, id_key: str
) -> list[dict[str, Any]] | None:
    """One page of a performance read; ``None`` when its effective range is not ``day``."""
    if not isinstance(answer, Mapping):
        return None
    ymd = request_date(day)
    if answer.get("fetched_date_range") != f"{ymd}-{ymd}":
        return None
    rows: list[dict[str, Any]] = []
    for entry in records(answer.get("list")):
        entry_id = id_text(entry.get(id_key))
        if entry_id is None:
            continue
        row: dict[str, Any] = {id_key: entry_id}
        for source, target in _PERFORMANCE_COUNTS.items():
            put(row, target, count(entry.get(source)))
        for source, target in _PERFORMANCE_MONEY.items():
            put(row, target, amount(entry.get(source)))
        put(row, "roi", _roi(entry.get("roi")))
        rows.append(row)
    return rows


def map_product_page(answer: Mapping[str, Any] | None, day: date) -> list[dict[str, Any]] | None:
    """``affiliate_product_period`` rows of one page (``ShopeeAffiliateProductPeriodRow``)."""
    return _performance_rows(answer, day, "item_id")


def map_partner_page(answer: Mapping[str, Any] | None, day: date) -> list[dict[str, Any]] | None:
    """``affiliate_partner_period`` rows of one page: the affiliate id, never a name."""
    return _performance_rows(answer, day, "affiliate_id")


def _rate(value: Any) -> float | None:
    """A campaign rate in percent (``10.0`` = 10 %) -> a fraction; anything past 100 % is none."""
    number = amount(value)
    if number is None or float(number) > 100:
        return None
    return round(float(number) / 100, 6)


def _vn_day(seconds: Any) -> str | None:
    clock = wall_clock(seconds)
    return None if clock is None else clock[:10]


def map_campaigns(campaigns: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``affiliate_shop_campaigns`` rows (``ShopeeAffiliateShopCampaignRow``). A single rate is
    ``commission_rate``; a range stays two numbers in ``extra``, no rate is picked."""
    rows: list[dict[str, Any]] = []
    for campaign in campaigns:
        campaign_id = id_text(campaign.get("campaign_id"))
        if campaign_id is None:
            continue
        name = text(campaign.get("campaign_name"), 255) or f"Chiến dịch {campaign_id}"
        row: dict[str, Any] = {"campaign_id": campaign_id, "campaign_name": name}
        put(row, "status", text(campaign.get("campaign_status"), 64))
        put(row, "starts_on", _vn_day(campaign.get("period_start_time")))
        end = campaign.get("period_end_time")
        if not (isinstance(end, int | float) and end >= NO_END):
            put(row, "ends_on", _vn_day(end))
        low, high = _rate(campaign.get("min_rate")), _rate(campaign.get("max_rate"))
        if low is not None and low == high:
            row["commission_rate"] = str(low)
        elif low is not None or high is not None:
            extra: dict[str, Any] = {}
            put(extra, "min_rate", low)
            put(extra, "max_rate", high)
            row["extra"] = extra
        rows.append(row)
    return rows
