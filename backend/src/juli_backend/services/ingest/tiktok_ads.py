"""TikTok ads per campaign per day, from the Business API into ``campaign_metrics_daily`` (R0.T6).

Every night (Celery beat ``tiktok-ads-daily``) and once per newly linked advertiser (the 90-day
backfill the OAuth callback queues), for each shop with an active advertiser grant and at least
one active ``tiktok_ads_links`` row:

1. read the advertiser's currency (``/advertiser/info/``) and the TikTok Shop stores it runs
   GMV Max for (``/gmv_max/store/list/``, exclusive advertiser only);
2. keep the store that IS this shop (owner Q155): the link's ``store_id`` (set by the callback),
   else the store whose id is the shop's ``tiktok_numeric_shop_id``. Every other store belongs to
   another TikTok shop: it is counted (``unmapped_stores``, logged as a count, never an id) and
   never read. An advertiser whose GMV Max stores are all another shop's writes nothing; one with
   no GMV Max store writes its auction ads;
3. read GMV Max per campaign x day for PRODUCT and LIVE once per kept store
   (``/gmv_max/report/get/`` with ``store_ids=[store]``: the documented parameter is a list and
   no ``store_id`` dimension is documented) and auction ads per campaign x day
   (``/report/integrated/get/``, ``AUCTION_CAMPAIGN``);
4. upsert one row per (shop, day, campaign) with ``source='api'``, ``platform='tiktok'``, the
   shop's ``business_id`` and the advertiser's currency, NOT converted (D471: a currency other
   than the shop's is stored as TikTok reports it, never guessed into VND).

Rows are stored only for a day the campaign spent or sold (the table's grain since 140). A row
the Connector wrote (``source`` NULL) is never overwritten. All reads are GET; nothing here
writes to TikTok. One shop's failure never stops the others; a throttle that lasts until UTC
midnight (the daily quota) stops the run, and the next run reads the same window again.

An invalid token marks the grant that carried it ``needs_reauth`` (owner Q153; ``juli_app`` holds
``UPDATE (status, last_error)`` from migration 158), is counted, and the seller's status read
answers ``needs_reauth`` ("Kết nối lại") until a new grant replaces it.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.integrations.tiktok.business import (
    BASE_URL_ENV,
    GMV_MAX_PROMOTION_LIVE,
    GMV_MAX_PROMOTION_PRODUCT,
    REPORT_MAX_DAYS,
    MinuteRateBucket,
    RedisRateBucket,
    TikTokBusinessAPIError,
    TikTokBusinessClient,
    TikTokBusinessThrottledError,
    TikTokBusinessTokenInvalidError,
)
from juli_backend.models.platform_kernel import Shop
from juli_backend.models.shopee_metrics import CampaignMetricsDaily
from juli_backend.repositories.tiktok_business import (
    NEEDS_REAUTH,
    TikTokAdsLinkRepo,
    TikTokBusinessGrantRepo,
)
from juli_backend.services.businesses import shop_business_id_expr
from juli_backend.services.ops import ops_role
from juli_backend.services.ops.overview import list_shops

logger = logging.getLogger(__name__)

DERIVATION_VERSION = "r0_tiktok_ads_v1"
SOURCE_API = "api"
PLATFORM_TIKTOK = "tiktok"
AD_TYPE_GMV_MAX_PRODUCT = "gmv_max_product"
AD_TYPE_GMV_MAX_LIVE = "gmv_max_live"
AD_TYPE_AUCTION = "auction"
#: the nightly window: TikTok restates the last days (late attribution), so a week is re-read
DAILY_WINDOW_DAYS = 7
#: the first read after a new advertiser link (DESIGN §5); ETL-B17: the walk then goes on
#: back past it, see :func:`backfill_shop`
BACKFILL_DAYS = 90
#: ETL-B17: the backfill ends after this many report days in a row with no campaign activity
#: (the same 60 empty days as the shop history walk); there is no fixed look-back cap.
BACKFILL_EMPTY_DAYS_TO_STOP = 60

SessionFactory = Callable[[], Any]
ClientFactory = Callable[[str], TikTokBusinessClient]


@dataclass(frozen=True)
class CampaignDay:
    """One campaign on one day, as TikTok reported it (amounts in ``currency``)."""

    campaign_id: str
    day: dt.date
    ad_type: str
    spend: Decimal | None
    gmv: Decimal | None
    orders: int | None
    impressions: int | None = None
    clicks: int | None = None
    roas_target: Decimal | None = None
    currency: str | None = None

    @property
    def has_activity(self) -> bool:
        return bool(self.spend) or bool(self.gmv)


@dataclass
class TikTokAdsRunSummary:
    scanned: int = 0
    synced: int = 0
    skipped_not_linked: int = 0
    needs_reauth: int = 0
    failed: int = 0
    rows_written: int = 0
    #: GMV Max stores of a linked advertiser that are another TikTok shop (Q155), never read
    unmapped_stores: int = 0
    throttled_until: dt.datetime | None = None
    shop_ids_synced: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class AdvertiserRead:
    """One advertiser's campaign days for this shop, and its stores that are another shop's."""

    days: list[CampaignDay]
    unmapped_stores: int = 0


@dataclass(frozen=True)
class ShopSync:
    written: int
    unmapped_stores: int = 0
    #: report days on which some campaign spent or sold (what TikTok answered, whatever was
    #: stored): the backfill walk's "this window had data" (ETL-B17)
    active_days: int = 0


def client_factory_from_env() -> ClientFactory:
    """Business API clients for advertiser tokens: ``TIKTOK_BUSINESS_API_BASE_URL`` (optional)
    overrides the host; the per-app minute budget is shared through Redis when ``REDIS_URL`` is
    set."""
    base_url = os.getenv(BASE_URL_ENV, "").strip() or None
    redis_url = os.getenv("REDIS_URL", "").strip()
    bucket: Any
    if redis_url:
        import redis

        bucket = RedisRateBucket(redis.from_url(redis_url))
    else:
        bucket = MinuteRateBucket()

    def build(token: str) -> TikTokBusinessClient:
        return TikTokBusinessClient(token, base_url=base_url, bucket=bucket)

    return build


def stores_for_shop(store_ids: Sequence[str], target: str | None) -> tuple[list[str], int]:
    """Split an advertiser's GMV Max stores into this shop's (``target``) and a count of the
    others (Q155). No target: none of them is this shop's."""
    mine = [store for store in store_ids if target is not None and store == target]
    return mine, len(store_ids) - len(mine)


def window(today: dt.date, days: int) -> tuple[dt.date, dt.date]:
    """``days`` report days ending ``today`` (the job runs 23:13 UTC: for an advertiser on UTC+7
    that is the next morning, so ``today`` UTC is its whole yesterday)."""
    return today - dt.timedelta(days=days - 1), today


# -- parsing (pure) --------------------------------------------------------------------------


def _decimal(value: Any) -> Decimal | None:
    if value is None or value == "" or value == "-":
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _int(value: Any) -> int | None:
    number = _decimal(value)
    return int(number) if number is not None else None


def _day(value: Any) -> dt.date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _key(row: dict[str, Any]) -> tuple[str, dt.date] | None:
    dims = row.get("dimensions") or {}
    campaign_id = str(dims.get("campaign_id") or "").strip()
    day = _day(dims.get("stat_time_day"))
    if not campaign_id or day is None:
        return None
    return campaign_id, day


def gmv_max_rows(
    report: Iterable[dict[str, Any]], *, ad_type: str, currency: str | None
) -> list[CampaignDay]:
    """GMV Max report rows -> campaign days (spend = ``cost``, GMV = ``gross_revenue``)."""
    out: list[CampaignDay] = []
    for row in report:
        key = _key(row)
        if key is None:
            continue
        metrics = row.get("metrics") or {}
        out.append(
            CampaignDay(
                campaign_id=key[0],
                day=key[1],
                ad_type=ad_type,
                spend=_decimal(metrics.get("cost")),
                gmv=_decimal(metrics.get("gross_revenue")),
                orders=_int(metrics.get("orders")),
                roas_target=_decimal(metrics.get("roas_bid")),
                currency=currency,
            )
        )
    return out


def auction_rows(report: Iterable[dict[str, Any]], *, currency: str | None) -> list[CampaignDay]:
    """Integrated (auction) report rows -> campaign days (GMV = onsite shopping value)."""
    out: list[CampaignDay] = []
    for row in report:
        key = _key(row)
        if key is None:
            continue
        metrics = row.get("metrics") or {}
        out.append(
            CampaignDay(
                campaign_id=key[0],
                day=key[1],
                ad_type=AD_TYPE_AUCTION,
                spend=_decimal(metrics.get("spend")),
                gmv=_decimal(metrics.get("total_onsite_shopping_value")),
                orders=_int(metrics.get("onsite_shopping")),
                impressions=_int(metrics.get("impressions")),
                clicks=_int(metrics.get("clicks")),
                currency=currency,
            )
        )
    return out


# -- reading TikTok (sync client, run in a thread) -------------------------------------------


def read_advertiser(
    client: TikTokBusinessClient,
    advertiser_id: str,
    start: dt.date,
    end: dt.date,
    *,
    store_id: str | None,
) -> AdvertiserRead:
    """One advertiser's campaign days in ``[start, end]`` for the shop whose GMV Max store is
    ``store_id`` (Q155); GET calls only. The GMV Max report is read once per kept store."""
    info = client.advertiser_info([advertiser_id])
    currency = next(
        (str(r["currency"]) for r in info if r.get("currency")),
        None,
    )
    store_ids = client.gmv_max_store_ids(advertiser_id)
    mine, unmapped = stores_for_shop(store_ids, store_id)
    if store_ids and not mine:
        # every GMV Max store of this advertiser is another shop's: none of its ads are ours
        return AdvertiserRead(days=[], unmapped_stores=unmapped)
    days: list[CampaignDay] = []
    for store in mine:
        for promotion, ad_type in (
            (GMV_MAX_PROMOTION_PRODUCT, AD_TYPE_GMV_MAX_PRODUCT),
            (GMV_MAX_PROMOTION_LIVE, AD_TYPE_GMV_MAX_LIVE),
        ):
            report = client.gmv_max_report(
                advertiser_id, [store], start, end, promotion_type=promotion
            )
            days.extend(gmv_max_rows(report, ad_type=ad_type, currency=currency))
    days.extend(
        auction_rows(client.integrated_report(advertiser_id, start, end), currency=currency)
    )
    return AdvertiserRead(days=days, unmapped_stores=unmapped)


async def shop_numeric_id(session: AsyncSession, shop_id: uuid.UUID) -> str | None:
    """The shop's numeric TikTok shop id: the GMV Max ``store_id`` that is this shop (Q155)."""
    async with ops_role(session):
        return (
            await session.execute(select(Shop.tiktok_numeric_shop_id).where(Shop.id == shop_id))
        ).scalar_one_or_none()


async def shop_business_id(session: AsyncSession, shop_id: uuid.UUID) -> uuid.UUID | None:
    """The shop's business, read as ``juli_ops`` (Postgres) or from the column (SQLite)."""
    async with ops_role(session):
        return (
            await session.execute(select(shop_business_id_expr(session, shop_id)))
        ).scalar_one_or_none()


async def upsert_campaign_days(
    session: AsyncSession,
    shop_id: uuid.UUID,
    days: Sequence[CampaignDay],
    *,
    business_id: uuid.UUID | None,
) -> int:
    """Insert or update one ``campaign_metrics_daily`` row per (shop, day, campaign) that spent
    or sold. Idempotent: a second run with the same report writes the same values. On an update
    a stated value replaces the stored one and an unstated (None) value keeps it. A row the
    Connector owns (``source`` NULL) is left alone. The caller holds the shop scope."""
    active = {(d.campaign_id, d.day): d for d in days if d.has_activity}
    if not active:
        return 0
    campaign_ids = sorted({cid for cid, _ in active})
    first, last = min(day for _, day in active), max(day for _, day in active)
    existing = {
        (row.campaign_id, row.day): row
        for row in (
            await session.execute(
                select(CampaignMetricsDaily).where(
                    CampaignMetricsDaily.shop_id == shop_id,
                    CampaignMetricsDaily.campaign_id.in_(campaign_ids),
                    CampaignMetricsDaily.day >= first,
                    CampaignMetricsDaily.day <= last,
                )
            )
        ).scalars()
    }
    written = 0
    for key, item in sorted(active.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        values = {
            "ad_type": item.ad_type,
            "spend": item.spend,
            "gmv": item.gmv,
            "orders": item.orders,
            "impressions": item.impressions,
            "clicks": item.clicks,
            "roas_target": item.roas_target,
            "currency": item.currency,
            "source": SOURCE_API,
            "platform": PLATFORM_TIKTOK,
            "business_id": business_id,
            "derivation_version": DERIVATION_VERSION,
        }
        row = existing.get(key)
        if row is None:
            session.add(
                CampaignMetricsDaily(
                    id=uuid.uuid4(), shop_id=shop_id, campaign_id=key[0], day=key[1], **values
                )
            )
        elif row.source != SOURCE_API:
            logger.warning("tiktok_ads_daily_connector_row_kept", extra={"shop_id": str(shop_id)})
            continue
        else:
            # A value the report states replaces the stored one (0 included). None means the
            # report did not state it (a missing or '-' metric, an unknown currency or
            # business): it keeps the stored value and never wipes it (S5 t6c audit).
            for name, value in values.items():
                if value is not None:
                    setattr(row, name, value)
        written += 1
    await session.flush()
    return written


# -- status (seller button, Ops line) -------------------------------------------------------

STATUS_CONNECTED = "connected"
STATUS_NOT_CONNECTED = "not_connected"
#: TikTok rejected the newest grant's token (Q153): the seller connects again ("Kết nối lại")
STATUS_NEEDS_REAUTH = "needs_reauth"
#: the newest grant is revoked or has no linked ad account: the seller connects again
STATUS_ERROR = "error"
#: a Shopee shop: no TikTok ads apply, so no TikTok name is shown on it (D399)
STATUS_NOT_TIKTOK = "not_tiktok"


@dataclass(frozen=True)
class TikTokAdsStatus:
    status: str
    advertiser_count: int
    last_sync_day: dt.date | None
    connected_at: dt.datetime | None


async def ads_status(
    session: AsyncSession, shop_id: uuid.UUID, *, platform: str = PLATFORM_TIKTOK
) -> TikTokAdsStatus:
    """The shop's TikTok ads connection, read only: the newest advertiser grant's status (tokens
    stay sealed), its active links and the newest day the daily job stored. The caller has
    already scoped the session to ``shop_id`` (``get_active_shop`` / Ops ``_view_shop``) and
    passes the shop's platform: a Shopee shop answers ``not_tiktok`` without a read (D399)."""
    if platform != PLATFORM_TIKTOK:
        return TikTokAdsStatus(
            status=STATUS_NOT_TIKTOK, advertiser_count=0, last_sync_day=None, connected_at=None
        )
    grant = await TikTokBusinessGrantRepo(session).latest(shop_id, "advertiser")
    links = await TikTokAdsLinkRepo(session).active(shop_id) if grant is not None else []
    last_day = (
        await session.execute(
            select(func.max(CampaignMetricsDaily.day)).where(
                CampaignMetricsDaily.shop_id == shop_id,
                CampaignMetricsDaily.source == SOURCE_API,
                CampaignMetricsDaily.platform == PLATFORM_TIKTOK,
            )
        )
    ).scalar_one_or_none()
    if grant is None:
        status = STATUS_NOT_CONNECTED
    elif grant.status == NEEDS_REAUTH:
        status = STATUS_NEEDS_REAUTH
    elif grant.status != "active" or not links:
        status = STATUS_ERROR
    else:
        status = STATUS_CONNECTED
    return TikTokAdsStatus(
        status=status,
        advertiser_count=len(links),
        last_sync_day=last_day,
        connected_at=grant.created_at if grant is not None else None,
    )


# -- one shop, every shop --------------------------------------------------------------------


async def sync_shop(
    session_factory: SessionFactory,
    shop_id: uuid.UUID,
    *,
    start: dt.date,
    end: dt.date,
    client_factory: ClientFactory,
    advertiser_ids: Sequence[str] | None = None,
) -> ShopSync | None:
    """Read and store one shop's TikTok ads for ``[start, end]``; ``None`` when the shop has no
    active advertiser grant or link. ``advertiser_ids`` narrows the read (the backfill of new
    links). Raises the client's typed errors to the caller; a rejected token first marks the
    grant that carried it ``needs_reauth`` (Q153)."""
    async with session_factory() as session, with_shop_scope(session, shop_id):
        grant = await TikTokBusinessGrantRepo(session).active(shop_id, "advertiser")
        links = await TikTokAdsLinkRepo(session).active(shop_id)
        token = grant.access_token if grant is not None else None
        grant_id = grant.id if grant is not None else None
    linked = {link.advertiser_id: link.store_id for link in links}
    if advertiser_ids is not None:
        wanted = set(advertiser_ids)
        linked = {adv: store for adv, store in linked.items() if adv in wanted}
    if not token or not linked or grant_id is None:
        return None
    async with session_factory() as session:
        numeric_id = await shop_numeric_id(session, shop_id)

    client = client_factory(token)
    days: list[CampaignDay] = []
    unmapped = 0
    try:
        for advertiser_id, link_store in linked.items():
            target = link_store or numeric_id
            read = await asyncio.to_thread(
                read_advertiser, client, advertiser_id, start, end, store_id=target
            )
            days.extend(read.days)
            unmapped += read.unmapped_stores
    except TikTokBusinessTokenInvalidError as exc:
        await mark_needs_reauth(session_factory, shop_id, grant_id, exc.code)
        raise
    if unmapped:
        # a count only: a store id names another seller's shop
        logger.info(
            "tiktok_ads_daily_unmapped_stores",
            extra={"shop_id": str(shop_id), "unmapped_store_count": unmapped},
        )

    async with session_factory() as session:
        business_id = await shop_business_id(session, shop_id)
        async with with_shop_scope(session, shop_id):
            written = await upsert_campaign_days(session, shop_id, days, business_id=business_id)
        await session.commit()
    return ShopSync(
        written=written,
        unmapped_stores=unmapped,
        active_days=len({d.day for d in days if d.has_activity}),
    )


@dataclass
class BackfillResult:
    """How one shop's ads backfill walk ended (ETL-B17 A6)."""

    written: int = 0
    windows: int = 0
    #: ``out_of_range`` (TikTok refused an old range), ``no_data``, ``not_linked`` or
    #: ``throttled`` (resumes at ``resume_before``).
    reason: str | None = None
    earliest: dt.date | None = None
    resume_before: dt.date | None = None
    throttled_until: dt.datetime | None = None


#: Business API codes that are never a refusal of the range (ETL-B17 N3): the 401xx family is
#: rate limit, auth and permission (40100 throttle, 40102 expired token, 40104 no permission,
#: 40105 invalid token); 5xxxx is a failure on TikTok's side; 0 is a transport failure.
_AUTH_OR_LIMIT_CODES = range(40100, 40200)
_CLIENT_ERROR_CODES = range(40000, 50000)


def is_backfill_refusal(exc: TikTokBusinessAPIError) -> bool:
    """TikTok refused the requested range itself: a 4xxxx client error that is not the rate
    limit, auth or permission family. Anything else (transport, a 5xxxx server failure, an
    unknown code, a rejected or expired token, the throttle) is raised, never read as "no data
    this far back", the same rule as the shop side's ``_is_out_of_range``."""
    if isinstance(exc, (TikTokBusinessThrottledError, TikTokBusinessTokenInvalidError)):
        return False
    return exc.code in _CLIENT_ERROR_CODES and exc.code not in _AUTH_OR_LIMIT_CODES


async def backfill_shop(
    session_factory: SessionFactory,
    shop_id: uuid.UUID,
    *,
    client_factory: ClientFactory,
    today: dt.date | None = None,
    before: dt.date | None = None,
    advertiser_ids: Sequence[str] | None = None,
    window_days: int = REPORT_MAX_DAYS,
    empty_days_to_stop: int = BACKFILL_EMPTY_DAYS_TO_STOP,
) -> BackfillResult:
    """ETL-B17 A6: walk one shop's ads back, newest window first, until TikTok refuses.

    The first window (ending ``today``, or the day before ``before`` when a throttled walk
    resumes) is read like the nightly job: its errors are real errors and are raised. Every
    OLDER window that TikTok answers with a refusal ends the walk (``out_of_range``); a refusal
    is never a rejected token, so the grant is not marked ``needs_reauth`` for it. The walk
    also ends after ``empty_days_to_stop`` days in a row with no activity (``no_data``). The
    daily cap (``TikTokBusinessThrottledError``) stops it with ``resume_before`` set, so the
    task re-queues itself for after ``throttled_until`` and continues there.
    """
    result = BackfillResult()
    end = (
        (before - dt.timedelta(days=1))
        if before is not None
        else (today if today is not None else dt.datetime.now(dt.UTC).date())
    )
    empty_days = 0
    first = before is None
    while True:
        start = end - dt.timedelta(days=window_days - 1)
        try:
            synced = await sync_shop(
                session_factory,
                shop_id,
                start=start,
                end=end,
                client_factory=client_factory,
                advertiser_ids=advertiser_ids,
            )
        except TikTokBusinessThrottledError as exc:
            result.reason = "throttled"
            result.resume_before = end + dt.timedelta(days=1)
            result.throttled_until = exc.retry_at
            break
        except TikTokBusinessAPIError as exc:
            if first or not is_backfill_refusal(exc):
                raise
            result.reason = "out_of_range"
            logger.info(
                "tiktok_ads_backfill_refused",
                extra={"shop_id": str(shop_id), "code": exc.code, "end": end.isoformat()},
            )
            break
        first = False
        if synced is None:
            result.reason = "not_linked"
            break
        result.windows += 1
        result.written += synced.written
        result.earliest = start
        empty_days = 0 if synced.active_days else empty_days + window_days
        if empty_days >= empty_days_to_stop:
            result.reason = "no_data"
            break
        end = start - dt.timedelta(days=1)
    logger.info(
        "tiktok_ads_backfill_done",
        extra={
            "shop_id": str(shop_id),
            "reason": result.reason,
            "windows": result.windows,
            "rows_written": result.written,
            "earliest": result.earliest.isoformat() if result.earliest else None,
        },
    )
    return result


@dataclass(frozen=True)
class CappedBackfill:
    """A shop whose ads the old fixed 90-day read stopped at (ETL-B17 N2): walk on from
    ``before`` (its oldest stored day) for ``advertiser_ids``."""

    shop_id: uuid.UUID
    advertiser_ids: list[str]
    before: dt.date


def old_backfill_cap(linked_at: dt.datetime) -> dt.date:
    """The first day the old fixed read of ``BACKFILL_DAYS`` stored for a link made then."""
    return linked_at.date() - dt.timedelta(days=BACKFILL_DAYS - 1)


async def capped_backfills(session_factory: SessionFactory) -> list[CappedBackfill]:
    """Shops linked under the old fixed 90-day read whose ads were never walked further back.

    No stop reason was stored, so the shape decides: the shop's oldest stored TikTok ads day
    is the old read's first day (``old_backfill_cap`` of its earliest active link, one day of
    slack for the report time zone). Such a walk resumes from that day; once it stores an
    older day the shop is no longer due. A shop whose stored ads start later had no spend at
    the cap and is not due."""
    due: list[CappedBackfill] = []
    for shop_id in await tiktok_shop_ids(session_factory):
        async with session_factory() as session, with_shop_scope(session, shop_id):
            grant = await TikTokBusinessGrantRepo(session).active(shop_id, "advertiser")
            links = await TikTokAdsLinkRepo(session).active(shop_id)
            if grant is None or not links:
                continue
            oldest = (
                await session.execute(
                    select(func.min(CampaignMetricsDaily.day)).where(
                        CampaignMetricsDaily.shop_id == shop_id,
                        CampaignMetricsDaily.source == SOURCE_API,
                        CampaignMetricsDaily.platform == PLATFORM_TIKTOK,
                    )
                )
            ).scalar_one_or_none()
        if oldest is None:
            continue
        cap = min(old_backfill_cap(link.linked_at) for link in links)
        if abs((oldest - cap).days) <= 1:
            due.append(
                CappedBackfill(
                    shop_id=shop_id,
                    advertiser_ids=sorted(link.advertiser_id for link in links),
                    before=oldest,
                )
            )
    return due


async def mark_needs_reauth(
    session_factory: SessionFactory, shop_id: uuid.UUID, grant_id: uuid.UUID, code: int
) -> None:
    """Mark the grant TikTok rejected (Q153). The error kept is the code only, never the
    message or the token."""
    async with session_factory() as session:
        async with with_shop_scope(session, shop_id):
            await TikTokBusinessGrantRepo(session).mark_needs_reauth(
                grant_id, f"token_invalid code={code}"
            )
        await session.commit()


async def tiktok_shop_ids(session_factory: SessionFactory) -> list[uuid.UUID]:
    """Every shop, in a stable order; ``sync_shop`` skips one with no advertiser grant."""
    async with session_factory() as session:
        return sorted((s.shop_id for s in await list_shops(session)), key=str)


async def run_tiktok_ads(
    session_factory: SessionFactory,
    *,
    client_factory: ClientFactory,
    today: dt.date | None = None,
    days: int = DAILY_WINDOW_DAYS,
    shop_ids: Sequence[uuid.UUID] | None = None,
    advertiser_ids: Sequence[str] | None = None,
) -> TikTokAdsRunSummary:
    """Sync every shop (or ``shop_ids``) in its own sessions; one shop never aborts the others."""
    end = today if today is not None else dt.datetime.now(dt.UTC).date()
    start, end = window(end, days)
    targets = list(shop_ids) if shop_ids is not None else await tiktok_shop_ids(session_factory)
    summary = TikTokAdsRunSummary(scanned=len(targets))
    for shop_id in targets:
        try:
            synced = await sync_shop(
                session_factory,
                shop_id,
                start=start,
                end=end,
                client_factory=client_factory,
                advertiser_ids=advertiser_ids,
            )
        except TikTokBusinessThrottledError as exc:
            summary.throttled_until = exc.retry_at
            logger.warning("tiktok_ads_daily_throttled", extra={"shop_id": str(shop_id)})
            break
        except TikTokBusinessTokenInvalidError:
            summary.needs_reauth += 1
            logger.warning("tiktok_ads_daily_needs_reauth", extra={"shop_id": str(shop_id)})
            continue
        except Exception as exc:
            summary.failed += 1
            # Type only: a message can carry report values (client data).
            logger.error(
                "tiktok_ads_daily_shop_failed",
                extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
            )
            continue
        if synced is None:
            summary.skipped_not_linked += 1
            continue
        summary.synced += 1
        summary.rows_written += synced.written
        summary.unmapped_stores += synced.unmapped_stores
        summary.shop_ids_synced.append(str(shop_id))
    logger.info(
        "tiktok_ads_daily_complete",
        extra={
            "scanned": summary.scanned,
            "synced": summary.synced,
            "skipped_not_linked": summary.skipped_not_linked,
            "needs_reauth": summary.needs_reauth,
            "failed": summary.failed,
            "rows_written": summary.rows_written,
            "unmapped_stores": summary.unmapped_stores,
            "throttled": summary.throttled_until is not None,
        },
    )
    return summary
