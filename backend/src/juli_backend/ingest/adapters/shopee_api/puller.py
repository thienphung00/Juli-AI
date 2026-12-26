"""The Shopee API puller (spec G-1218-shopee-api v3 §6.1 row 4, §6.3 rows 2-6).

``pull(session, shop_id, job, client=..., now=...)`` reads one job's endpoints for one shop with
the C1 client, passes each answer through its payload allowlist (``api.<module>.<call>``) before
anything maps it, and posts the mapped rows through the one ingest gateway with
``source="api"``, platform ``shopee``. The gateway ranks them (API > Connector, a NULL never
clears), keeps the allowlisted raw copy and emits ``shop.ingested`` after the commit, which runs
the shop's chain. Nothing here computes a number.

Never raises for the platform (G-NOBLOCK, ADR-081): a Shopee error after the client's own retry,
a rejected post or a missing order-ref key ends that job for that shop with a logged state; the
caller's beat goes on with the next shop. A call budget per job keeps a cycle within the rate
limit (G-SPEED); a job stopped by it posts what it read with ``complete=false``.

The caller holds the shop's scope and owns the transaction (commit after a successful job).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any, Protocol

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.ingest.adapters.shopee_api import endpoints as ep
from juli_backend.ingest.adapters.shopee_api.ads import (
    ADS_ORDER_TYPE,
    api_date,
    map_campaign_days,
)
from juli_backend.ingest.adapters.shopee_api.affiliate import (
    CAMPAIGN_PAGE_SIZE,
    CONVERSION_MAX_PAGES,
    CONVERSION_PAGE_SIZE,
    PERFORMANCE_PAGE_SIZE,
    SHOP_PERFORMANCE_PARAMS,
    affiliate_days,
    conversion_window,
    map_campaigns,
    map_conversions,
    map_partner_page,
    map_product_page,
    map_shop_day,
    parse_report_date,
    request_date,
)
from juli_backend.ingest.adapters.shopee_api.fields import records, response_of
from juli_backend.ingest.adapters.shopee_api.income import map_order_income
from juli_backend.ingest.adapters.shopee_api.orders import map_order_lines
from juli_backend.ingest.adapters.shopee_api.products import map_catalog, map_item_snapshots
from juli_backend.ingest.adapters.shopee_api.promotions import (
    map_combos,
    map_flash_sales,
    map_follow_prizes,
    map_programmes,
    map_vouchers,
)
from juli_backend.ingest.adapters.shopee_api.returns import map_returns
from juli_backend.ingest.adapters.shopee_api.windows import (
    OVERLAP,
    VN,
    Window,
    as_utc,
    finished_ads_days,
    update_window,
    vn_today,
)
from juli_backend.integrations.shopee import ShopeeError
from juli_backend.models.ingest import IngestRawPayload
from juli_backend.services.ingest import IngestRejected, ingest
from juli_backend.services.ingest.order_ref import OrderRefKeyUnavailable, master_key, shop_key
from juli_backend.services.ingest.order_ref import order_ref as keyed_order_ref
from juli_backend.services.ingest.schemas import MAX_ROWS, IngestBody
from juli_backend.services.privacy.payload_allowlist import (
    SHOPEE,
    allowlist_payload,
    shopee_api_endpoint,
)

logger = logging.getLogger(__name__)

PLATFORM = SHOPEE
SOURCE_API = "api"
SOURCE_VERSION = "shopee-api-1"
PAGE_SIZE = 100
#: ``get_order_detail`` / ``get_item_base_info`` take at most 50 ids
DETAIL_BATCH = 50
#: ``get_escrow_detail_batch``: 1..50, Shopee recommends up to 20
ESCROW_BATCH = 20
#: ``get_product_campaign_daily_performance`` takes at most 100 campaign ids
ADS_CAMPAIGN_BATCH = 100
#: calls one job may make for one shop in one cycle (G-SPEED)
CALL_BUDGET = 120
#: the promotion lists read: what runs now and what is planned (ended ones change nothing)
PROMOTION_STATUSES = ("ongoing", "upcoming")
#: the combo list's ``time_status`` codes of the same two (API reference: upcoming 2, ongoing 3)
COMBO_TIME_STATUS = {"ongoing": 3, "upcoming": 2}
#: the flash sale list's ``type`` filter of the same two (API reference: upcoming 1, ongoing 2)
FLASH_SALE_TYPE = {"ongoing": 2, "upcoming": 1}
#: the flash sale list's largest ``offset`` (API reference: 0..1000)
MAX_OFFSET = 1000

STATE_OK = "ok"
STATE_PARTIAL = "partial"
STATE_SHOPEE_ERROR = "shopee_error"
STATE_REJECTED = "rejected"
STATE_NO_ORDER_REF_KEY = "no_order_ref_key"

#: job -> the datasets it posts (the cursor reads the first)
JOB_DATASETS: dict[str, tuple[str, ...]] = {
    "orders": ("order_lines",),
    "income": ("order_income",),
    "products": ("item_catalog", "item_snapshot"),
    "promotions": ("promotions", "voucher_settings", "combo_settings"),
    "returns": ("order_returns",),
    "ads": ("ads_campaign_daily",),
    "affiliate": (
        "affiliate_shop_period",
        "affiliate_order_lines",
        "affiliate_shop_campaigns",
        "affiliate_product_period",
        "affiliate_partner_period",
    ),
}


class ShopeeCaller(Protocol):
    """The one method of ``integrations.shopee.client.ShopeeClient`` the puller uses."""

    async def call(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> Any: ...


@dataclass(frozen=True)
class Post:
    dataset: str
    rows: list[dict[str, Any]]
    complete: bool = True
    #: a daily dataset's days (first, last); None = a snapshot of today (granularity period)
    days: tuple[date, date] | None = None
    order_type: str | None = None
    #: the body's granularity when ``days`` is set (a per-day period dataset posts "period")
    granularity: str = "day"


@dataclass(frozen=True)
class PullOutcome:
    shop_id: uuid.UUID
    job: str
    state: str
    calls: int = 0
    posts: int = 0
    rows: int = 0
    #: counted, never posted (combo orders, incomplete answers)
    left_out: dict[str, int] = field(default_factory=dict)
    error: str | None = None


class _Calls:
    """The client behind a call budget; every answer comes back allowlisted."""

    def __init__(self, client: ShopeeCaller, budget: int) -> None:
        self._client = client
        self._budget = budget
        self.made = 0

    @property
    def left(self) -> bool:
        return self.made < self._budget

    async def get(self, path: str, params: Mapping[str, Any]) -> dict[str, Any]:
        return await self._call(path, params=params)

    async def post(self, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        return await self._call(path, body=body)

    async def _call(self, path: str, **kwargs: Any) -> dict[str, Any]:
        self.made += 1
        response = await self._client.call(path, **kwargs)
        return allowlist_payload(PLATFORM, shopee_api_endpoint(path), response.body)


@dataclass
class _Read:
    posts: list[Post] = field(default_factory=list)
    left_out: dict[str, int] = field(default_factory=dict)
    #: False when a read the job owes was skipped or refused (the outcome is ``partial``)
    complete: bool = True


RefFn = Callable[[str], str]
JobFn = Callable[[_Calls, Window, "RefFn | None", datetime], Awaitable[_Read]]


def _chunks(values: Sequence[Any], size: int) -> list[list[Any]]:
    return [list(values[i : i + size]) for i in range(0, len(values), size)]


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(v for v in values if v))


async def _paged_cursor(
    calls: _Calls, path: str, params: dict[str, Any], list_key: str
) -> tuple[list[Mapping[str, Any]], bool]:
    found: list[Mapping[str, Any]] = []
    cursor = ""
    while True:
        answer = response_of(await calls.get(path, {**params, "cursor": cursor})) or {}
        found.extend(records(answer.get(list_key)))
        cursor = str(answer.get("next_cursor") or "")
        if not answer.get("more") or not cursor:
            return found, True
        if not calls.left:
            return found, False


async def _paged_numbers(
    calls: _Calls, path: str, params: dict[str, Any], list_key: str, *, first: int = 1
) -> tuple[list[Mapping[str, Any]], bool]:
    found: list[Mapping[str, Any]] = []
    page = first
    while True:
        answer = response_of(await calls.get(path, {**params, "page_no": page})) or {}
        found.extend(records(answer.get(list_key)))
        if not answer.get("more"):
            return found, True
        if not calls.left:
            return found, False
        page += 1


async def _paged_offset(
    calls: _Calls, path: str, params: dict[str, Any], list_key: str
) -> tuple[list[Mapping[str, Any]], bool]:
    """An ``offset`` / ``limit`` list that answers ``total_count`` and no ``more`` flag."""
    found: list[Mapping[str, Any]] = []
    offset = 0
    while True:
        answer = (
            response_of(await calls.get(path, {**params, "offset": offset, "limit": PAGE_SIZE}))
            or {}
        )
        page = records(answer.get(list_key))
        found.extend(page)
        total = answer.get("total_count")
        if not page or not isinstance(total, int) or len(found) >= total:
            return found, True
        offset += len(page)
        if not calls.left or offset > MAX_OFFSET:
            return found, False


# -- jobs ---------------------------------------------------------------------------------------


async def _orders(calls: _Calls, window: Window, ref: RefFn | None, now: datetime) -> _Read:
    assert ref is not None
    listed, complete = await _paged_cursor(
        calls,
        ep.ORDER_LIST,
        {
            "time_range_field": "update_time",
            "time_from": window.start,
            "time_to": window.end,
            "page_size": PAGE_SIZE,
            "response_optional_fields": "order_status",
        },
        "order_list",
    )
    order_sns = _unique([str(o.get("order_sn") or "") for o in listed])
    details: list[Mapping[str, Any]] = []
    for part in _chunks(order_sns, DETAIL_BATCH):
        if not calls.left:
            complete = False
            break
        answer = await calls.get(
            ep.ORDER_DETAIL,
            {"order_sn_list": ",".join(part), "response_optional_fields": "item_list,pay_time"},
        )
        details.extend(records((response_of(answer) or {}).get("order_list")))
    mapped = map_order_lines(details, ref)
    return _Read(
        [Post("order_lines", mapped.rows, complete)],
        {"combo_orders": mapped.combo_orders, "incomplete": mapped.incomplete},
    )


async def _income(calls: _Calls, window: Window, ref: RefFn | None, now: datetime) -> _Read:
    assert ref is not None
    listed, complete = await _paged_numbers(
        calls,
        ep.ESCROW_LIST,
        {
            "release_time_from": window.start,
            "release_time_to": window.end,
            "page_size": PAGE_SIZE,
        },
        "escrow_list",
    )
    order_sns = _unique([str(e.get("order_sn") or "") for e in listed])
    details: list[Mapping[str, Any]] = []
    for part in _chunks(order_sns, ESCROW_BATCH):
        if not calls.left:
            complete = False
            break
        answer = await calls.post(ep.ESCROW_DETAIL_BATCH, {"order_sn_list": part})
        for entry in records(response_of(answer)):
            if isinstance(entry.get("escrow_detail"), Mapping):
                details.append(entry["escrow_detail"])
    mapped = map_order_income(details, ref)
    return _Read([Post("order_income", mapped.rows, complete)], {"incomplete": mapped.incomplete})


async def _products(calls: _Calls, window: Window, ref: RefFn | None, now: datetime) -> _Read:
    items: list[Mapping[str, Any]] = []
    offset, complete = 0, True
    while True:
        params: dict[str, Any] = {
            "offset": offset,
            "page_size": PAGE_SIZE,
            "item_status": ["NORMAL", "UNLIST"],
        }
        if not window.first:  # the first pull reads the whole catalogue
            params.update(update_time_from=window.start, update_time_to=window.end)
        answer = response_of(await calls.get(ep.ITEM_LIST, params)) or {}
        page = records(answer.get("item"))
        items.extend(page)
        if not answer.get("has_next_page") or not page:
            break
        if not calls.left:
            complete = False
            break
        offset = int(answer.get("next_offset") or offset + len(page))
    item_ids = _unique([str(i.get("item_id") or "") for i in items])
    base: list[Mapping[str, Any]] = []
    for part in _chunks(item_ids, DETAIL_BATCH):
        if not calls.left:
            complete = False
            break
        answer = await calls.get(ep.ITEM_BASE_INFO, {"item_id_list": ",".join(part)})
        base.extend(records((response_of(answer) or {}).get("item_list")))
    models: dict[str, list[Mapping[str, Any]]] = {}
    for item in base:
        if item.get("has_model") is not True:
            continue
        if not calls.left:
            complete = False
            break
        item_id = str(item.get("item_id"))
        answer = await calls.get(ep.MODEL_LIST, {"item_id": item_id})
        models[item_id] = records((response_of(answer) or {}).get("model"))
    # the catalogue first: the snapshot writer takes the titles from this read's own catalog
    # post (same capture time); then price, stock and gallery from the same two reads (D666)
    return _Read(
        [
            Post("item_catalog", map_catalog(base, models), complete),
            Post("item_snapshot", map_item_snapshots(base, models), complete),
        ]
    )


async def _promotions(calls: _Calls, window: Window, ref: RefFn | None, now: datetime) -> _Read:
    discounts: list[Mapping[str, Any]] = []
    add_ons: list[Mapping[str, Any]] = []
    vouchers: list[Mapping[str, Any]] = []
    combos: list[Mapping[str, Any]] = []
    follow_prizes: list[Mapping[str, Any]] = []
    flash_rows: list[dict[str, Any]] = []
    complete = True
    for status in PROMOTION_STATUSES:
        for path, key, param, value, sink in (
            (ep.DISCOUNT_LIST, "discount_list", "discount_status", status, discounts),
            (ep.ADD_ON_DEAL_LIST, "add_on_deal_list", "promotion_status", status, add_ons),
            (ep.VOUCHER_LIST, "voucher_list", "status", status, vouchers),
            (
                ep.BUNDLE_DEAL_LIST,
                "bundle_deal_list",
                "time_status",
                COMBO_TIME_STATUS[status],
                combos,
            ),
            (ep.FOLLOW_PRIZE_LIST, "follow_prize_list", "status", status, follow_prizes),
        ):
            if not calls.left:
                complete = False
                break
            found, whole = await _paged_numbers(
                calls, path, {param: value, "page_size": PAGE_SIZE}, key
            )
            sink.extend(found)
            complete = complete and whole
        if not calls.left:
            complete = False
            continue
        flash_sales, whole = await _paged_offset(
            calls, ep.FLASH_SALE_LIST, {"type": FLASH_SALE_TYPE[status]}, "flash_sale_list"
        )
        flash_rows.extend(map_flash_sales(flash_sales, status))
        complete = complete and whole
    return _Read(
        [
            Post("promotions", map_programmes(discounts, add_ons) + flash_rows, complete),
            Post(
                "voucher_settings",
                map_vouchers(vouchers) + map_follow_prizes(follow_prizes),
                complete,
            ),
            Post("combo_settings", map_combos(combos), complete),
        ]
    )


async def _returns(calls: _Calls, window: Window, ref: RefFn | None, now: datetime) -> _Read:
    assert ref is not None
    listed, complete = await _paged_numbers(
        calls,
        ep.RETURN_LIST,
        {
            "update_time_from": window.start,
            "update_time_to": window.end,
            "page_size": PAGE_SIZE,
        },
        "return",
        first=0,
    )
    return _Read([Post("order_returns", map_returns(listed, ref), complete)])


async def _ads(calls: _Calls, window: Window, ref: RefFn | None, now: datetime) -> _Read:
    days = finished_ads_days(now)
    campaign_ids: list[str] = []
    offset, complete = 0, True
    while True:
        answer = (
            response_of(
                await calls.get(
                    ep.ADS_CAMPAIGN_ID_LIST,
                    {"ad_type": "all", "offset": offset, "limit": PAGE_SIZE},
                )
            )
            or {}
        )
        page = records(answer.get("campaign_list"))
        campaign_ids.extend(str(c.get("campaign_id") or "") for c in page)
        if not answer.get("has_next_page") or not page:
            break
        if not calls.left:
            complete = False
            break
        offset += len(page)
    shops: list[Mapping[str, Any]] = []
    for part in _chunks(_unique(campaign_ids), ADS_CAMPAIGN_BATCH):
        if not calls.left:
            complete = False
            break
        answer = await calls.get(
            ep.ADS_CAMPAIGN_DAILY,
            {
                "start_date": api_date(days[0]),
                "end_date": api_date(days[-1]),
                "campaign_id_list": ",".join(part),
            },
        )
        shops.extend(records(response_of(answer)))
    mapped = map_campaign_days(shops, frozenset(days))
    return _Read(
        [
            Post(
                "ads_campaign_daily",
                mapped.rows,
                complete,
                days=(days[0], days[-1]),
                order_type=ADS_ORDER_TYPE,
            )
        ],
        {"off_days": mapped.off_days},
    )


def _last_post_day(window: Window) -> date | None:
    """The Vietnam day of the dataset's last API post (``update_window`` starts there minus
    :data:`OVERLAP`); ``None`` on the first pull."""
    if window.first:
        return None
    return (datetime.fromtimestamp(window.start, UTC) + OVERLAP).astimezone(VN).date()


async def _affiliate(calls: _Calls, window: Window, ref: RefFn | None, now: datetime) -> _Read:
    """The latest data date first; then the shop totals per day, the conversions, the campaign
    list and the product / KOL performance per day (in that order, so the call budget cuts the
    least used reads first). A refused detail read is logged with its code and counted; the
    pages it already answered are posted (``complete=false``) and the other reads go on."""
    answer = response_of(await calls.get(ep.AMS_DATA_UPDATE_TIME, {"marker_type": "AmsMarker"}))
    latest = parse_report_date((answer or {}).get("last_report_date"))
    if latest is None:
        return _Read()
    days = affiliate_days(_last_post_day(window), latest)
    read = _Read(left_out={"shifted_days": 0})
    for day in days:
        if not calls.left:
            break
        ymd = request_date(day)
        performance = await calls.get(
            ep.AMS_SHOP_PERFORMANCE,
            {**SHOP_PERFORMANCE_PARAMS, "start_date": ymd, "end_date": ymd},
        )
        row = map_shop_day(response_of(performance), day)
        if row is None:
            read.left_out["shifted_days"] += 1
            continue
        read.posts.append(
            Post("affiliate_shop_period", [row], days=(day, day), granularity="period")
        )
    for detail in (_conversions, _campaigns, _performances):
        await detail(calls, read, latest, days, ref)
    read.left_out = {key: n for key, n in read.left_out.items() if n}
    return read


def _count(read: _Read, key: str, n: int = 1) -> None:
    read.left_out[key] = read.left_out.get(key, 0) + n


async def _detail_get(
    calls: _Calls, read: _Read, path: str, params: Mapping[str, Any]
) -> Mapping[str, Any] | None:
    """One page of a detail read: its ``response`` (``{}`` when absent), or ``None`` when Shopee
    refused it (logged with the read and Shopee's code, counted, the job made ``partial``)."""
    try:
        answer = await calls.get(path, params)
    except ShopeeError as exc:
        logger.warning(
            "shopee_api_refused_read",
            extra={"read": shopee_api_endpoint(path), "shopee_error": exc.error},
        )
        _count(read, "refused_reads")
        read.complete = False
        return None
    found = response_of(answer)
    return found if isinstance(found, Mapping) else {}


async def _conversions(
    calls: _Calls, read: _Read, latest: date, days: list[date], ref: RefFn | None
) -> None:
    if ref is None:  # the shop's order-ref key is missing: no order row may be posted
        _count(read, "no_order_ref_key")
        read.complete = False
        return
    span = conversion_window(latest)
    orders: list[Mapping[str, Any]] = []
    complete = True
    for page in range(1, CONVERSION_MAX_PAGES + 1):
        if not calls.left:
            complete = False
            break
        answer = await _detail_get(
            calls,
            read,
            ep.AMS_CONVERSION_REPORT,
            {
                "page_no": page,
                "page_size": CONVERSION_PAGE_SIZE,
                "place_order_time_start": span.start,
                "place_order_time_end": span.end,
            },
        )
        if answer is None:  # the pages already read are still posted
            complete = False
            break
        orders.extend(records(answer.get("list")))
        if not answer.get("has_more"):
            break
    else:
        complete = False  # Shopee's ceiling: page_no * page_size <= 10000
    mapped = map_conversions(orders, ref)
    _count(read, "incomplete_conversions", mapped.incomplete)
    read.posts.append(
        Post(
            "affiliate_order_lines",
            mapped.rows,
            complete,
            days=(span.first, span.last),
            granularity="period",
        )
    )


async def _campaigns(
    calls: _Calls, read: _Read, latest: date, days: list[date], ref: RefFn | None
) -> None:
    found: list[Mapping[str, Any]] = []
    page, complete = 1, True
    while True:
        if not calls.left:
            complete = False
            break
        answer = await _detail_get(
            calls,
            read,
            ep.AMS_TARGETED_CAMPAIGN_LIST,
            {"page_no": page, "page_size": CAMPAIGN_PAGE_SIZE},
        )
        if answer is None:
            complete = False
            break
        listed = records(answer.get("campaign_list"))
        found.extend(listed)
        total = answer.get("total_count")
        if not listed or not isinstance(total, int) or len(found) >= total:
            break
        page += 1
    read.posts.append(Post("affiliate_shop_campaigns", map_campaigns(found), complete))


async def _performances(
    calls: _Calls, read: _Read, latest: date, days: list[date], ref: RefFn | None
) -> None:
    for path, dataset, mapper in (
        (ep.AMS_PRODUCT_PERFORMANCE, "affiliate_product_period", map_product_page),
        (ep.AMS_AFFILIATE_PERFORMANCE, "affiliate_partner_period", map_partner_page),
    ):
        refused = False  # a refused read skips its later days; the other read still runs
        for day in days:
            if refused:
                break
            ymd = request_date(day)
            rows: list[dict[str, Any]] = []
            page, complete = 1, True
            while True:
                if not calls.left:
                    complete = False
                    break
                answer = await _detail_get(
                    calls,
                    read,
                    path,
                    {
                        **SHOP_PERFORMANCE_PARAMS,
                        "start_date": ymd,
                        "end_date": ymd,
                        "page_no": page,
                        "page_size": PERFORMANCE_PAGE_SIZE,
                    },
                )
                if answer is None:
                    refused, complete = True, False
                    break
                mapped = mapper(answer, day)
                if mapped is None:
                    rows = []
                    _count(read, "shifted_detail_days")
                    break
                rows.extend(mapped)
                if not answer.get("has_more"):
                    break
                page += 1
            read.posts.append(Post(dataset, rows, complete, days=(day, day), granularity="period"))


JOBS: dict[str, JobFn] = {
    "orders": _orders,
    "income": _income,
    "products": _products,
    "promotions": _promotions,
    "returns": _returns,
    "ads": _ads,
    "affiliate": _affiliate,
}
#: the jobs whose rows carry an order (they need the shop's order-ref key)
_NEEDS_ORDER_REF = frozenset({"orders", "income", "returns"})
#: the jobs that post order rows among others: without the key they skip those rows only
_OPTIONAL_ORDER_REF = frozenset({"affiliate"})


# -- the pull -----------------------------------------------------------------------------------


async def last_api_post(session: AsyncSession, shop_id: uuid.UUID, dataset: str) -> datetime | None:
    """When this shop's newest API post of ``dataset`` was read (the pull's cursor)."""
    found = (
        await session.execute(
            select(func.max(IngestRawPayload.captured_at)).where(
                IngestRawPayload.shop_id == shop_id,
                IngestRawPayload.platform == PLATFORM,
                IngestRawPayload.dataset == dataset,
                IngestRawPayload.source == SOURCE_API,
            )
        )
    ).scalar_one_or_none()
    return found.replace(tzinfo=UTC) if found is not None and found.tzinfo is None else found


def _ref_fn(shop_id: uuid.UUID) -> RefFn:
    key = shop_key(master_key(), shop_id)
    return lambda order_sn: keyed_order_ref(order_sn, key)


def _body(post: Post, rows: list[dict[str, Any]], now: datetime) -> IngestBody:
    today = vn_today(now)
    if post.days is None:
        period = {"start": today.isoformat(), "end": today.isoformat(), "granularity": "period"}
    else:
        first, last = post.days
        period = {
            "start": first.isoformat(),
            "end": last.isoformat(),
            "granularity": post.granularity,
        }
    return IngestBody.model_validate(
        {
            "source": SOURCE_API,
            "source_version": SOURCE_VERSION,
            "captured_at": as_utc(now).isoformat(),
            "period": period,
            "order_type": post.order_type,
            "rows": rows,
            "complete": post.complete,
        }
    )


def _log(outcome: PullOutcome) -> PullOutcome:
    logger.info(
        "shopee_api_pull",
        extra={
            "shop_id": str(outcome.shop_id),
            "job": outcome.job,
            "state": outcome.state,
            "calls": outcome.calls,
            "posts": outcome.posts,
            "rows": outcome.rows,
            "left_out": outcome.left_out,
            "shopee_error": outcome.error,
        },
    )
    return outcome


async def pull(
    session: AsyncSession,
    shop_id: uuid.UUID,
    job: str,
    *,
    client: ShopeeCaller,
    now: datetime,
    budget: int = CALL_BUDGET,
) -> PullOutcome:
    """Read ``job`` for one shop and post it through the gateway (see the module doc)."""
    run = JOBS[job]
    ref: RefFn | None = None
    if job in _NEEDS_ORDER_REF:
        try:
            ref = _ref_fn(shop_id)
        except OrderRefKeyUnavailable:
            return _log(PullOutcome(shop_id, job, STATE_NO_ORDER_REF_KEY))
    elif job in _OPTIONAL_ORDER_REF:
        try:
            ref = _ref_fn(shop_id)
        except OrderRefKeyUnavailable:
            ref = None
    window = update_window(await last_api_post(session, shop_id, JOB_DATASETS[job][0]), now)
    calls = _Calls(client, budget)
    try:
        read = await run(calls, window, ref, now)
    except ShopeeError as exc:
        return _log(PullOutcome(shop_id, job, STATE_SHOPEE_ERROR, calls.made, error=exc.error))
    posts = rows = 0
    complete = read.complete
    gateway_now = as_utc(now).replace(tzinfo=None)
    for post in read.posts:
        complete = complete and post.complete
        for part in _chunks(post.rows, MAX_ROWS):
            try:
                await ingest(
                    session,
                    shop_id=shop_id,
                    platform=PLATFORM,
                    dataset=post.dataset,
                    body=_body(post, part, now),
                    token_id=None,
                    now=gateway_now,
                )
            except IngestRejected as exc:
                return _log(
                    PullOutcome(
                        shop_id,
                        job,
                        STATE_REJECTED,
                        calls.made,
                        posts,
                        rows,
                        read.left_out,
                        error=exc.code,
                    )
                )
            posts += 1
            rows += len(part)
    state = STATE_OK if complete else STATE_PARTIAL
    return _log(PullOutcome(shop_id, job, state, calls.made, posts, rows, read.left_out))
