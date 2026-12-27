"""F4.2: which days of the last 30 the Connector has not read yet, per daily dataset.

``GET /v1/connector/shopee/read-days`` hands this to the Connector so it re-reads only the holes
(yesterday first, then oldest first). A day counts as read when an accepted extension post
(``ingest_raw_payloads``, source ``extension``) covers it, an empty page included. File imports
do not count: the Connector is asked for the days it has not read itself. A per-day dataset
(:data:`PER_DAY_DATASETS`) counts only 1-day posts: a 3, 7 or 9-day post is one total for its
whole period and holds no single day (batch-1201-c C4); shop totals and shop traffic count a
1-day post or a day the post stored a row for (batch-1202-a1 R6). Payments (``order_income``) are
judged by the settlements, not by post dates (C11): an order day is read when its order list was
read and it holds no order due for its payment with no settlement (fix1 F4: a day whose orders
were never read is not held: unknown stays unknown).
fix1 (F5): the per-day rule (R6) is for the hole list and the "read" side of the status; what Juli
*holds* (``extension_only=False``, the screen's "Số liệu đến ngày") still counts a multi-day post
or file import over its whole period. A ``complete=false`` post (batch-1201-c C14a) marks no day.
``traffic_overview`` is checked against the stored rows: it counts only when
the day has level-2 source rows (Trang shop, Tìm kiếm ...),
so days stored before F4.1 with totals only show as missing. ``flash_sale`` (F6.4) is judged by
its stored ``promotion_daily`` row of segment ``flash_sale``.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import String, cast, exists, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.facts.order_status import OrderStatus
from juli_backend.models.ingest import (
    PLATFORM_SHOPEE,
    SEGMENT_ALL,
    SOURCE_EXTENSION,
    IngestRawPayload,
    PlatformDailyMetric,
)
from juli_backend.models.shopee_connector import ShopeeConnectorState
from juli_backend.models.shopee_profit import (
    ITEM_LEVEL_VARIATION,
    PlatformItemSnapshot,
    ShopeeOrderIncome,
    ShopeeOrderLine,
)
from juli_backend.services.ingest import min_version, oneshot_days
from juli_backend.services.ingest.mapping import KPI_COLUMNS, campaign_segment
from juli_backend.services.ingest.schemas import DatasetFreshnessAnswer
from juli_backend.services.ingest.writers import UNKNOWN_ITEM, UNRESOLVED_ITEM

# ``UNKNOWN_ITEM``: the order line the list page gave with no item and no SKU
# (``writers._line_item``), a re-read hole. ``UNRESOLVED_ITEM``: Connector 0.3.32 (and, batch 7
# G5-1, a 0.3.39 line posted with ``extra.sku_given_up``): a line its order page could not name
# after its last read; no longer handed out for a re-read, but still a hole in the C2 status.

WINDOW_DAYS = 30
#: batch-1203 K3 (contract section 3.2 + amendment 0b): the datasets Shopee was shown to answer for
#: past days to 60 days. A Connector >= 0.3.38 gets this window; the rest (and every older
#: Connector, whatever the dataset) keep :data:`WINDOW_DAYS`.
LONG_WINDOW_DAYS = 60
LONG_WINDOW_DATASETS = frozenset(
    {
        "item_traffic_sources",
        "item_by_source",
        "affiliate_shop_period",
        "affiliate_product_period",
        "affiliate_content_period",
        "affiliate_partner_period",
        "affiliate_commission_period",
        "ads_campaign_daily",
    }
)
#: Snapshot-like datasets: not a per-day hole list for >= 0.3.38 (scope 2.3); "fresh" means a
#: complete post captured today (VN).
SNAPSHOT_DATASETS: tuple[str, ...] = (
    "item_snapshot",
    "item_catalog",
    "voucher_settings",
    "ads_campaign_settings",
    "ads_campaign_detail",
    "shop_health_daily",
    "product_period",
)
CONTRACT = 2
PLATFORM_UTC_OFFSET = timedelta(hours=7)

#: The datasets the Connector posts once per day (or per day-sized period).
DAILY_DATASETS: tuple[str, ...] = (
    "traffic_overview",
    "shop_overview",
    "shop_traffic",
    "item_performance",
    "item_by_source",
    "item_traffic_sources",
    "product_period",
    "product_overview",
    "ads_campaign_daily",
    "ads_campaign_period",
    "affiliate_shop_period",
    "affiliate_commission_period",
    "affiliate_partner_period",
    "affiliate_product_period",
    "affiliate_content_period",
    "promotion_daily",
    "flash_sale",
    "order_lines",
    "order_income",
)
#: batch-1201-c C4: datasets whose post holds one period's totals, not day rows: only a post of
#: exactly one day marks its day read. A multi-day post (the ads page's 3, 7 or 9-day windows)
#: marks none of its days. ``shop_overview`` (7 / 30-day posts with day rows), ``order_lines``
#: (an order list over a range) and the 30-day ``product_period`` table keep counting their span.
PER_DAY_DATASETS = frozenset(
    {
        "ads_campaign_period",
        "item_performance",
        "item_by_source",
        "item_traffic_sources",
        "affiliate_shop_period",
        "affiliate_commission_period",
        "affiliate_partner_period",
        "affiliate_product_period",
        "affiliate_content_period",
    }
)
#: fix1 (F5): datasets the installed Connector (up to 0.3.37) has no re-read path for (C8: the
#: affiliate period pages are read only for the newest report day). Their holes stay in the hole
#: list (R6), but the status never shows them as "being read" (it would stay so for ever).
NO_REREAD_PATH = frozenset(
    {
        "affiliate_shop_period",
        "affiliate_commission_period",
        "affiliate_partner_period",
        "affiliate_product_period",
        "affiliate_content_period",
    }
)
#: batch-1202-a1 R6: shop totals and shop traffic posts (7 / 30-day windows) hold one row per day,
#: so on the "read" side a multi-day post reads only the days it stored a row for (a newest day
#: Shopee had not finished yet is no row and stays a hole); a 1-day post reads its day, an empty
#: one included. The held side (``extension_only=False``) still counts the post's whole period.
_BY_POSTS_AND_ROWS = frozenset({"shop_overview", "shop_traffic"})
#: batch-1201-c C11: payments are judged by the settlements (``order_settlements``), not by the
#: date of the post (a payment post is dated the day it was read, not the order day).
_BY_SETTLEMENTS = "order_income"
#: Datasets judged by their stored rows instead of by the posts.
_BY_ROWS = frozenset({"traffic_overview", "flash_sale"})
#: F6.4 (Connector 0.3.30): ``flash_sale`` is the Connector's name for the Flash Sale day read; it
#: posts as ``promotion_daily`` (segment ``flash_sale``), so a day counts as read by that stored row
#: (an empty day is a zero row), not by the promotion posts, which Shopee's other types also make.
_FLASH_SEGMENT = "flash_sale"


def vietnam_today(now: datetime | None = None) -> date:
    moment = now or datetime.now(UTC)
    return (moment.astimezone(UTC) + PLATFORM_UTC_OFFSET).date()


def window_days(today: date, window: int = WINDOW_DAYS) -> list[date]:
    """The last ``window`` days before ``today``, oldest first."""
    return [today - timedelta(days=n) for n in range(window, 0, -1)]


def window_of(dataset: str, *, long: bool) -> int:
    """The days back a dataset is read: 60 for a long-window dataset when ``long`` (a Connector
    >= 0.3.38), else :data:`WINDOW_DAYS`."""
    return LONG_WINDOW_DAYS if long and dataset in LONG_WINDOW_DATASETS else WINDOW_DAYS


def windows_map(*, long: bool) -> dict[str, int]:
    """``windows`` of the v2 answer: every dataset of the hole list that is not 30 days."""
    return {d: LONG_WINDOW_DAYS for d in sorted(LONG_WINDOW_DATASETS)} if long else {}


def missing_by_dataset(
    covered: dict[str, set[date]],
    today: date,
    datasets: tuple[str, ...] = DAILY_DATASETS,
    *,
    long: bool = False,
    skip: dict[str, set[date]] | None = None,
) -> dict[str, dict[str, list[str]]]:
    """Per dataset the days of its window not in ``covered[dataset]`` (and not in ``skip``, the
    days Juli will not ask for); a dataset with no gap is left out. Oldest first (the Connector
    reads yesterday first by itself)."""
    out: dict[str, dict[str, list[str]]] = {}
    for dataset in datasets:
        have = covered.get(dataset, set()) | (skip or {}).get(dataset, set())
        holes = [
            d.isoformat()
            for d in window_days(today, window_of(dataset, long=long))
            if d not in have
        ]
        if holes:
            out[dataset] = {"missing": holes}
    return out


#: batch 8 (A4): Seller Centre's closed-day totals that keep filling in after the day closes (the
#: shop's day totals; the ads report's spend). A Connector read of such a day counts only when it
#: was captured at least :data:`SETTLED_AFTER_CLOSE` after the day closed (GMT+7); an earlier read
#: is kept (the newest capture wins in the gateway) but leaves the day a hole, so the next run
#: reads it again. One rule for every settling dataset. batch 9 (G2): the voucher performance
#: list (``voucher_daily``) settles the same way, as a re-read-only hole
#: (:data:`REREAD_ONLY_DATASETS`).
SETTLING_DATASETS = frozenset({"shop_overview", "ads_campaign_daily", "voucher_daily"})
#: batch 9 (G2): settling datasets whose days are holes only when an early read exists. A day
#: with no voucher posts nothing (an empty list is no post), so "never read" is not a hole: only a
#: day read before it settled is handed out again. Not in ``DAILY_DATASETS`` (the freshness alert
#: would flag every day without a voucher); listed for Connector >= 0.3.41 only (it reads them
#: with the traffic pass, ``HOLE_READER_V2``).
REREAD_ONLY_DATASETS = frozenset({"voucher_daily"})
REREAD_ONLY_VERSION = min_version.VERSION_0_3_41
#: batch 9 (G1): the datasets whose settled day a newer partial or all-zero capture may not
#: replace (:func:`refuses_capture`): the settling datasets and the Flash Sale product ranking
#: (a slot's ranking read again later can come back empty or partial).
CAPTURE_GUARDED = SETTLING_DATASETS | {"flash_sale_product_daily"}
#: batch 9 (G1): the figures a guarded row carries besides its KPI columns (in ``extra``). The
#: settings (budget, stock, Flash Sale price, times) are not figures: they never make a row "good".
CAPTURE_EXTRA_FIGURES: dict[str, tuple[str, ...]] = {
    "shop_overview": (
        "sales_excl_shopee_subsidy",
        "cancelled_orders",
        "cancelled_sales",
        "returned_orders",
        "returned_sales",
    ),
    "ads_campaign_daily": ("cost", "direct_gmv", "direct_order"),
    "voucher_daily": ("cost", "claims"),
    "flash_sale_product_daily": ("reminder_clicks",),
}
#: N = 24 h, the gateway's existing settle delay (:data:`SETTLE_AFTER`, one day). Evidence: a day's
#: totals read at 11:55 VN the next day (~12 h after close) still showed 0 orders, and a day's ad
#: campaigns read the next day showed 0 spend; a capture from D+2 00:00 VN on (the D+2 06:35 main
#: pass reads it ~30.5 h after close) is past the day's late postings.
SETTLED_AFTER_CLOSE = timedelta(days=1)


#: R0.B6 (D471): every other daily dataset is read again too once Shopee settles, but only for the
#: last N finished days -- the Connector's ``SHOP_TOTALS_REFRESH_DAYS`` (7). An older early read
#: stays read (re-reading the whole 60-day window would cost a request budget for days nobody
#: looks at). ``order_income`` follows ``order_lines`` (its own rule); the settling datasets keep
#: their whole-window rule.
REREAD_SETTLE_DAYS = 7


def settle_from(dataset: str, today: date, first: date) -> date | None:
    """R0.B6: the first window day a read captured before that day settled does not count for
    (``None``: every early read counts). Settling datasets: the whole window; every other daily
    dataset: the last :data:`REREAD_SETTLE_DAYS` finished days."""
    if dataset in SETTLING_DATASETS:
        return first
    if dataset in DAILY_DATASETS and dataset != _BY_SETTLEMENTS:
        return today - timedelta(days=REREAD_SETTLE_DAYS)
    return None


def settled_through(captured_at: datetime) -> date:
    """The last day a capture at ``captured_at`` reads settled: its day closed at least
    :data:`SETTLED_AFTER_CLOSE` before the capture (GMT+7 days)."""
    moment = (
        captured_at
        if captured_at.tzinfo is None
        else captured_at.astimezone(UTC).replace(tzinfo=None)
    )
    return (moment + PLATFORM_UTC_OFFSET - SETTLED_AFTER_CLOSE).date() - timedelta(days=1)


def capture_figures(
    dataset: str, kpis: dict[str, Any], extra: dict[str, Any] | None
) -> dict[str, Any]:
    """The figures a stored or incoming row of a guarded dataset carries: its KPI columns and the
    dataset's figure keys in ``extra`` (:data:`CAPTURE_EXTRA_FIGURES`), absent ones as None."""
    figures = {column: kpis.get(column) for column in KPI_COLUMNS}
    for key in CAPTURE_EXTRA_FIGURES.get(dataset, ()):
        figures[key] = (extra or {}).get(key)
    return figures


def _nonzero(figures: dict[str, Any]) -> bool:
    return any(value not in (None, 0) and not isinstance(value, bool) for value in figures.values())


def refuses_capture(stored: dict[str, Any], *, settled: bool, new: dict[str, Any]) -> bool:
    """batch 9 (G1, D416), the A4 rule's other half: the one capture that may not replace a stored
    row is one with no non-zero figure, over a row read settled (:func:`settled_through`) that
    holds a non-zero figure. Only the figures the rows carry count (None is "not carried"); a
    stored row that is all zero is not good, so it takes the newer capture. Completeness never
    blocks (D416): a partial capture lands and its day is read again
    (:func:`reread_incomplete`)."""
    return settled and _nonzero(stored) and not _nonzero(new)


async def order_lines_posts_since(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: str,
    *,
    period_end_from: date,
    received_from: datetime,
) -> list[tuple[str | None, date, date, datetime]]:
    """``(source_version, period_start, period_end, received_at)`` of the shop's committed
    ``order_lines`` posts ending on or after ``period_end_from`` and received on or after
    ``received_from``. The one-shot re-read days (``oneshot_days``) clear on these. One query."""
    rows = (
        await session.execute(
            select(
                IngestRawPayload.source_version,
                IngestRawPayload.period_start,
                IngestRawPayload.period_end,
                IngestRawPayload.received_at,
            ).where(
                IngestRawPayload.shop_id == shop_id,
                IngestRawPayload.platform == platform,
                IngestRawPayload.dataset == "order_lines",
                IngestRawPayload.period_end >= period_end_from,
                IngestRawPayload.received_at >= received_from,
            )
        )
    ).all()
    return [(r[0], r[1], r[2], r[3]) for r in rows]


async def refused_captures(
    session: AsyncSession, values: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], int]:
    """(values to write, refused count) for one post's ``platform_daily_metrics`` values of a
    :data:`CAPTURE_GUARDED` dataset. D416 (write speed): the incoming figures are checked first;
    only a value with no non-zero figure is checked against the stored row on its key
    (:func:`refuses_capture`), so a post with figures costs no query. The caller logs the refusal
    (the raw copy stays stored)."""
    if not values or values[0]["dataset"] not in CAPTURE_GUARDED:
        return values, 0
    first = values[0]
    dataset = first["dataset"]
    zero = [v for v in values if not _nonzero(capture_figures(dataset, v, v.get("extra")))]
    if not zero:
        return values, 0
    stored = await session.execute(
        select(PlatformDailyMetric).where(
            PlatformDailyMetric.shop_id == first["shop_id"],
            PlatformDailyMetric.platform == first["platform"],
            PlatformDailyMetric.dataset == dataset,
            PlatformDailyMetric.day.in_({v["day"] for v in zero}),
        )
    )
    by_key = {(r.day, r.item_id, r.stream, r.segment, r.order_type): r for r in stored.scalars()}
    refused: set[int] = set()
    for value in zero:
        row = by_key.get(
            (value["day"], value["item_id"], value["stream"], value["segment"], value["order_type"])
        )
        if row is None or row.captured_at is None:
            continue
        held = capture_figures(dataset, {c: getattr(row, c) for c in KPI_COLUMNS}, row.extra)
        if refuses_capture(held, settled=settled_through(row.captured_at) >= value["day"], new={}):
            refused.add(id(value))
    return [v for v in values if id(v) not in refused], len(refused)


#: (captured_at, complete) of each Connector read of one day
DayReads = dict[date, list[tuple[datetime, bool]]]


#: R2-1 (Q113, D417): a settled partial day is read again until this many partial reads captured
#: AFTER the day settled exist; then never again (a read captured before it settled does not count).
REREAD_SETTLED_PARTIALS = 2


def reread_incomplete(reads: DayReads) -> tuple[set[date], set[date]]:
    """D416 + R2-1: (days to read again, days not to) of a :data:`SETTLING_DATASETS` dataset. A
    day whose newest Connector read was partial (``complete=false``) is read again until
    :data:`REREAD_SETTLED_PARTIALS` partial reads captured after the day settled (newer than its
    newest complete read) exist; then it is done for good, whatever the gap between the reads
    (a job that keeps running out of budget stops after a fixed number of tries). A partial read
    captured before the day settled does not count. A later complete read ends it."""
    again: set[date] = set()
    done: set[date] = set()
    for day, seen in reads.items():
        ordered = sorted(seen, key=lambda read: read[0])
        if ordered[-1][1]:
            continue
        since_complete = ordered
        for index in range(len(ordered) - 1, -1, -1):
            if ordered[index][1]:
                since_complete = ordered[index + 1 :]
                break
        settled_partials = sum(1 for at, _ in since_complete if settled_through(at) >= day)
        if settled_partials >= REREAD_SETTLED_PARTIALS:
            done.add(day)
        else:
            again.add(day)
    return again, done


def _add_reads(
    reads: dict[str, DayReads],
    dataset: str,
    days: set[date],
    captured_at: datetime,
    complete: object,
) -> None:
    for day in days:
        reads.setdefault(dataset, {}).setdefault(day, []).append((captured_at, _read(complete)))


def _span(start: date, end: date, first: date, last: date) -> set[date]:
    lo, hi = max(start, first), min(end, last)
    return {lo + timedelta(days=n) for n in range((hi - lo).days + 1)} if lo <= hi else set()


def read_vn_day(captured_at: datetime) -> date:
    """The GMT+7 day of a capture time (naive UTC, or aware)."""
    moment = (
        captured_at
        if captured_at.tzinfo is None
        else captured_at.astimezone(UTC).replace(tzinfo=None)
    )
    return (moment + PLATFORM_UTC_OFFSET).date()


#: D379: affiliate period datasets an early 0-row answer may be wrong for (Shopee's KOL / product /
#: commission pages fill in after the shop's dashboard; the Connector's ``empty_with_data``).
AFFILIATE_EMPTY_CHECKED = frozenset(
    {"affiliate_commission_period", "affiliate_partner_period", "affiliate_product_period"}
)
#: an empty answer read this many days or more after its day is accepted as a real empty day
AFFILIATE_EMPTY_SETTLED = timedelta(days=3)


async def affiliate_data_days(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, first: date, last: date
) -> set[date]:
    """The days the shop's affiliate dashboard (``affiliate_shop_period``) shows orders or sales."""
    rows = await session.execute(
        select(PlatformDailyMetric.day)
        .where(
            PlatformDailyMetric.shop_id == shop_id,
            PlatformDailyMetric.platform == platform,
            PlatformDailyMetric.dataset == "affiliate_shop_period",
            PlatformDailyMetric.day >= first,
            PlatformDailyMetric.day <= last,
            or_(PlatformDailyMetric.orders > 0, PlatformDailyMetric.gmv > 0),
        )
        .distinct()
    )
    return {day for (day,) in rows}


def _read(complete: object) -> bool:
    """C14a: a post with ``complete=false`` marks no day read (SQLite returns the JSON false as
    0); a post without the field (every complete post, file imports) does."""
    return complete is None or bool(complete)


async def _row_days(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: str,
    dataset: str,
    segment: Any,
    rows_by_source: tuple[Any, ...],
    first: date,
    last: date,
    *,
    settling: bool = False,
    unsettled_from: date | None = None,
    ready: date | None = None,
) -> set[date]:
    """The window days with a stored ``dataset`` row of ``segment`` written by a post that was not
    partial (fix2 V5: the row's ``raw_payload_id`` names its winning post; a row with none, or
    from a complete post, counts). ``settling`` (batch 8, A4): a row captured before its day
    settled (:func:`settled_through`) does not count; ``unsettled_from`` .. ``ready`` (R0.B6)
    limit that to those days (``ready``: the newest day settled by now)."""
    rows = await session.execute(
        select(
            PlatformDailyMetric.day,
            IngestRawPayload.payload["complete"],
            PlatformDailyMetric.captured_at,
        )
        .outerjoin(IngestRawPayload, IngestRawPayload.id == PlatformDailyMetric.raw_payload_id)
        .where(
            PlatformDailyMetric.shop_id == shop_id,
            PlatformDailyMetric.platform == platform,
            PlatformDailyMetric.dataset == dataset,
            *rows_by_source,
            segment,
            PlatformDailyMetric.day >= first,
            PlatformDailyMetric.day <= last,
        )
    )
    return {
        day
        for day, complete, captured_at in rows
        if _read(complete)
        and not (
            settling
            and captured_at is not None
            and settled_through(captured_at) < day
            and (unsettled_from is None or day >= unsettled_from)
            and (ready is None or day <= ready)
        )
    }


#: ETL-B9 (D651): the ``ads_campaign_daily`` ``extra.ad_type`` of Shopee's automatic shop-level
#: (GMV Max) campaign, as the Connector posts it (Shopee's own list entry ``type``).
GMS_AD_TYPES = ("product_gms",)
_GMS_DATASET = "ads_campaign_period"


async def gms_only_posts(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, posts: Sequence[Any]
) -> set[uuid.UUID]:
    """D651: the 1-day ``ads_campaign_period`` Connector posts older than 0.3.52 that hold only GMV
    Max campaign rows. Such a post (the ``ads`` reader's GMV Max table) was posted complete and so
    marked the day read, hiding the group campaigns' hole; it reads no day, like a partial post.

    Fields used: the post's ``source_version`` (< 0.3.52; a 0.3.52 GMV Max post says
    ``complete: false`` itself), its own ``rows[].campaign_id``, and the shop's
    ``ads_campaign_daily`` rows (segment = ``campaign_segment(id)``) whose ``extra.ad_type`` is GMV
    Max. A post with no row, or with one campaign not known as GMV Max, reads its day as before.
    At most two queries, and none when no such post is in the window."""
    candidates = [
        p.id
        for p in posts
        if p.dataset == _GMS_DATASET
        and p.source == SOURCE_EXTENSION
        and p.period_start == p.period_end
        and p.row_count
        and not min_version.at_least(p.source_version, min_version.VERSION_0_3_52)
    ]
    if not candidates:
        return set()
    gms_segments = set(
        (
            await session.execute(
                select(PlatformDailyMetric.segment)
                .where(
                    PlatformDailyMetric.shop_id == shop_id,
                    PlatformDailyMetric.platform == platform,
                    PlatformDailyMetric.dataset == "ads_campaign_daily",
                    PlatformDailyMetric.extra["ad_type"].as_string().in_(GMS_AD_TYPES),
                )
                .distinct()
            )
        ).scalars()
    )
    if not gms_segments:
        return set()
    payloads = await session.execute(
        select(IngestRawPayload.id, IngestRawPayload.payload["rows"]).where(
            IngestRawPayload.id.in_(candidates)
        )
    )
    out: set[uuid.UUID] = set()
    for post_id, rows in payloads:
        ids = [row.get("campaign_id") if isinstance(row, dict) else None for row in rows or []]
        if ids and all(c not in (None, "") for c in ids):
            if all(campaign_segment(str(c)) in gms_segments for c in ids):
                out.add(post_id)
    return out


async def covered_days(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: str,
    today: date,
    *,
    extension_only: bool = True,
    unresolved_is_hole: bool = False,
    now: datetime | None = None,
    window: int = WINDOW_DAYS,
    settle: bool = False,
    one_day_reread: bool = False,
) -> dict[str, set[date]]:
    """Per daily dataset the window days read (``window`` days back: 60 for a Connector >= 0.3.38;
    the caller cuts a dataset outside :data:`LONG_WINDOW_DATASETS` to 30).
    ``extension_only=False`` (C2, "held"): a day any
    source brought counts (a file import included) and a multi-day post covers its whole period.
    ``order_income``: the window days whose order list was read (``order_lines``, same rule; on
    the held side a payment file import's period too) with no order due for its payment and still
    unsettled (``now`` sets "due").
    ``settle`` (batch 8, A4; the hole list only): a :data:`SETTLING_DATASETS` day read before it
    settled is not read. The freshness record and Ops progress keep counting it (it is held).
    ``one_day_reread`` (CONN-0354 (8); the asker is a Connector >= 0.3.54): a shop totals day
    written by an older Connector's one-day post is not read (:func:`one_day_totals_days`)."""
    first, last = today - timedelta(days=window), today - timedelta(days=1)
    covered: dict[str, set[date]] = {}
    by_source = (IngestRawPayload.source == SOURCE_EXTENSION,) if extension_only else ()
    rows_by_source = (PlatformDailyMetric.source == SOURCE_EXTENSION,) if extension_only else ()
    posts = await session.execute(
        select(
            IngestRawPayload.dataset,
            IngestRawPayload.period_start,
            IngestRawPayload.period_end,
            IngestRawPayload.source,
            IngestRawPayload.payload["complete"],
            IngestRawPayload.captured_at,
            IngestRawPayload.row_count,
            IngestRawPayload.id,
            IngestRawPayload.source_version,
        ).where(
            IngestRawPayload.shop_id == shop_id,
            IngestRawPayload.platform == platform,
            *by_source,
            IngestRawPayload.dataset.in_(DAILY_DATASETS),
            IngestRawPayload.period_end >= first,
            IngestRawPayload.period_start <= last,
        )
    )
    paid: set[date] = set()
    #: D379: affiliate period days whose only posts so far are 0-row answers read early (see below)
    early_empty: dict[str, set[date]] = {}
    #: D416: the Connector reads of each settling day (the hole list only)
    reads: dict[str, DayReads] = {}
    #: R0.B6: the newest day that has settled by now (a day after it can't be read settled yet)
    ready = min(settled_through(now or datetime.now(UTC)), today - timedelta(days=2))
    post_rows = posts.all()
    partial_gms = await gms_only_posts(session, shop_id, platform, post_rows)
    for (
        dataset,
        start,
        posted_end,
        source,
        complete,
        captured_at,
        row_count,
        post_id,
        _version,
    ) in post_rows:
        early: set[date] = set()
        if (
            settle
            and extension_only
            and dataset in SETTLING_DATASETS
            and source == SOURCE_EXTENSION
            and captured_at is not None
        ):
            _add_reads(reads, dataset, _span(start, posted_end, first, last), captured_at, complete)
        if not _read(complete) or post_id in partial_gms:
            continue  # C14a: a partial read marks no day (D651: nor an old GMV-Max-only post)
        end = posted_end
        if source == SOURCE_EXTENSION and captured_at is not None:
            # D379: a Connector read of a day before that day ended (GMT+7) does not read the day
            # (an order list read at 18:00 misses the evening's orders): the day stays a hole.
            # Not version-gated on purpose (coordinator, 2026-12-08): the early reads were made by
            # older Connectors, and re-planning those days is the wanted behaviour.
            end = min(end, read_vn_day(captured_at) - timedelta(days=1))
            if settle and extension_only and dataset in SETTLING_DATASETS:
                # batch 8 (A4): a closed day read before it settled is read again
                end = min(end, settled_through(captured_at))
            elif settle and extension_only and (cut_from := settle_from(dataset, today, first)):
                # R0.B6: the other daily datasets, the last REREAD_SETTLE_DAYS finished days only:
                # a day read before it settled is read again once it has settled (until then the
                # early read stands, so a same-day run does not read it twice)
                early = _span(
                    max(cut_from, settled_through(captured_at) + timedelta(days=1)),
                    ready,
                    first,
                    last,
                )
            if end < start:
                continue
            if (
                dataset in AFFILIATE_EMPTY_CHECKED
                and not row_count
                and read_vn_day(captured_at) - end < AFFILIATE_EMPTY_SETTLED
            ):
                early_empty.setdefault(dataset, set()).update(
                    _span(start, end, first, last) - early
                )
                continue
        if dataset == _BY_SETTLEMENTS:
            # a payment file import covers its own period (a Connector payment post is dated the
            # day it was read, C11, so it covers nothing); held side only
            if not extension_only and source != SOURCE_EXTENSION:
                paid |= _span(start, end, first, last)
            continue
        if (
            extension_only
            and start != posted_end
            and dataset in PER_DAY_DATASETS | _BY_POSTS_AND_ROWS
        ):
            # R6: a multi-day post reads no single day (shop totals: by its rows below). The span
            # as posted counts: a D-1..D post cut to D-1 above is still a multi-day post.
            continue
        covered.setdefault(dataset, set()).update(_span(start, end, first, last) - early)
    if early_empty:
        # D379: an affiliate KOL / product / commission day answered empty soon after the day while
        # the shop's affiliate dashboard shows orders or sales that day is not read: it stays a
        # hole (the Connector reads it again); with no dashboard data the empty day is real
        with_data = await affiliate_data_days(session, shop_id, platform, first, last)
        for dataset, days in early_empty.items():
            covered.setdefault(dataset, set()).update(days - with_data)
    unpaid = await _unpaid_days(session, shop_id, platform, now or datetime.now(UTC), first, last)
    covered[_BY_SETTLEMENTS] = (set(covered.get("order_lines", set())) | paid) - unpaid
    for dataset in _BY_ROWS:
        covered[dataset] = set()
    covered["traffic_overview"] = await _row_days(
        session,
        shop_id,
        platform,
        "traffic_overview",
        PlatformDailyMetric.segment != SEGMENT_ALL,
        rows_by_source,
        first,
        last,
        settling=settle and extension_only,
        unsettled_from=settle_from("traffic_overview", today, first),
        ready=ready,
    )
    covered["flash_sale"] = await _row_days(
        session,
        shop_id,
        platform,
        "promotion_daily",
        PlatformDailyMetric.segment == _FLASH_SEGMENT,
        rows_by_source,
        first,
        last,
        settling=settle and extension_only,
        unsettled_from=settle_from("flash_sale", today, first),
        ready=ready,
    )
    if extension_only:
        for dataset in sorted(_BY_POSTS_AND_ROWS):
            covered.setdefault(dataset, set()).update(
                await _row_days(
                    session,
                    shop_id,
                    platform,
                    dataset,
                    true(),  # any segment (shop traffic rows are per device)
                    rows_by_source,
                    first,
                    last,
                    settling=settle,
                    unsettled_from=settle_from(dataset, today, first),
                    # the settling datasets keep their own rule (every early row is a hole)
                    ready=None if dataset in SETTLING_DATASETS else ready,
                )
            )
        # C1: a day the Connector read only from the order list, with lines that name no item
        # (``sku:unknown``), is read again (the order reader then opens each order's detail).
        unknown = await session.execute(
            select(ShopeeOrderLine.day)
            .where(
                ShopeeOrderLine.shop_id == shop_id,
                ShopeeOrderLine.platform == platform,
                ShopeeOrderLine.source == SOURCE_EXTENSION,
                ShopeeOrderLine.item_id.in_(
                    (UNKNOWN_ITEM, UNRESOLVED_ITEM) if unresolved_is_hole else (UNKNOWN_ITEM,)
                ),
                ShopeeOrderLine.day >= first,
                ShopeeOrderLine.day <= last,
            )
            .distinct()
        )
        covered.setdefault("order_lines", set()).difference_update(d for (d,) in unknown)
    for dataset, by_day in reads.items():
        # D416 + R2-1: a day last read partial is read again until 2 settled partial reads
        again, done = reread_incomplete(by_day)
        covered[dataset] = (covered.get(dataset, set()) - again) | done
    if one_day_reread and extension_only and covered.get(_ZERO_TOTALS_DATASET):
        covered[_ZERO_TOTALS_DATASET] -= await one_day_totals_days(
            session, shop_id, platform, today
        )
    if settle and extension_only and covered.get(_ZERO_TOTALS_DATASET):
        zero = await _zero_totals_with_orders(session, shop_id, platform, first, last)
        settled_reads = reads.get(_ZERO_TOTALS_DATASET, {})
        covered[_ZERO_TOTALS_DATASET] -= {
            day
            for day in zero
            if sum(1 for at, _ in settled_reads.get(day, ()) if settled_through(at) >= day)
            < REREAD_SETTLED_PARTIALS
        }
    return covered


#: R0-shopE-profit-gap-0344 (A10): the shop totals dataset whose 0/0 day is checked against the
#: order lines.
_ZERO_TOTALS_DATASET = "shop_overview"


async def one_day_totals_days(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, today: date
) -> set[date]:
    """CONN-0354 (8), D684: the shop totals days a Connector >= 0.3.54 reads again: the
    :func:`untrusted_overview_days` of the shop_overview window (:func:`window_of`, 30 days: the
    days Shopee's key-metrics answers for). A one-day key-metrics answer's points are hourly and
    the older Connectors posted the last hour; a 0.3.54 one-day read posts the headline value.
    Once any 0.3.54+ post wrote or confirmed the day it is never selected again (idempotent); an
    older day cannot be repaired by a re-read and stays unknown."""
    first = today - timedelta(days=window_of(_ZERO_TOTALS_DATASET, long=True))
    return await untrusted_overview_days(
        session, shop_id=shop_id, platform=platform, start=first, end=today - timedelta(days=1)
    )


#: D713 (verify-r2 M2): the shop totals order types the gold shop day is built from
#: (``shopee_analytics.materialize``: placed and confirmed). A stale ``paid`` row alone does not
#: make a day unknown: 0.3.54 skips an order type whose one-day headline is missing, so such a
#: row could never be replaced and the day would be re-read for ever.
_GOLD_TOTALS_ORDER_TYPES = ("placed", "confirmed")


async def untrusted_overview_days(
    session: AsyncSession, *, shop_id: uuid.UUID, platform: str, start: date, end: date
) -> set[date]:
    """D712/D713: the shop totals (``shop_overview``) days in ``start``..``end`` whose stored
    figures are untrusted: a Connector row whose raw payload is a ONE-DAY post
    (``period_start == period_end``) and whose own ``source_version`` is older than 0.3.54 (those
    Connectors posted the last hour of a one-day answer's hourly points), with no 0.3.54+ row of
    the same order type that day. Each order type is its own post, so a 0.3.54 run that re-posted
    one order type and stopped leaves the day untrusted (verify M1). Only the order types gold
    reads count (:data:`_GOLD_TOTALS_ORDER_TYPES`, verify-r2 M2). A 0.3.54+ row comes from a
    0.3.54 post, or from an identical 0.3.54 re-read that stamped its version on the rows
    (``gateway._advance_settled_read``). A multi-day
    post's days (daily points), a row with no raw payload and a file or API row are never marked.
    No window: the gold writer (an unknown day) and :func:`one_day_totals_days` (the re-read)
    share this one rule. One query."""
    rows = await session.execute(
        select(
            PlatformDailyMetric.day,
            PlatformDailyMetric.order_type,
            PlatformDailyMetric.source_version,
            IngestRawPayload.period_start,
            IngestRawPayload.period_end,
        )
        .outerjoin(IngestRawPayload, IngestRawPayload.id == PlatformDailyMetric.raw_payload_id)
        .where(
            PlatformDailyMetric.shop_id == shop_id,
            PlatformDailyMetric.platform == platform,
            PlatformDailyMetric.dataset == _ZERO_TOTALS_DATASET,
            PlatformDailyMetric.source == SOURCE_EXTENSION,
            PlatformDailyMetric.order_type.in_(_GOLD_TOTALS_ORDER_TYPES),
            PlatformDailyMetric.day >= start,
            PlatformDailyMetric.day <= end,
        )
    )
    stale: set[tuple[date, str | None]] = set()
    fixed: set[tuple[date, str | None]] = set()
    for day, order_type, version, period_start, period_end in rows:
        if min_version.at_least(version, min_version.VERSION_0_3_54):
            fixed.add((day, order_type))
        elif period_start is not None and period_start == period_end:
            stale.add((day, order_type))
    return {day for day, _ in stale - fixed}


async def _zero_totals_with_orders(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, first: date, last: date
) -> set[date]:
    """R0-shopE-profit-gap-0344 (A10): the window days whose stored Connector shop totals carry no
    order and no GMV while the day holds a not-cancelled order line: the totals were posted as 0,
    not read. :func:`covered_days` reads such a day again until :data:`REREAD_SETTLED_PARTIALS`
    settled reads (then a 0 is what Shopee answers). Two queries per hole-list answer."""
    zero = await session.execute(
        select(PlatformDailyMetric.day)
        .where(
            PlatformDailyMetric.shop_id == shop_id,
            PlatformDailyMetric.platform == platform,
            PlatformDailyMetric.dataset == _ZERO_TOTALS_DATASET,
            PlatformDailyMetric.source == SOURCE_EXTENSION,
            PlatformDailyMetric.day >= first,
            PlatformDailyMetric.day <= last,
        )
        .group_by(PlatformDailyMetric.day)
        .having(
            func.coalesce(func.max(PlatformDailyMetric.orders), 0) == 0,
            func.coalesce(func.max(PlatformDailyMetric.gmv), 0) == 0,
        )
    )
    days = {d for (d,) in zero}
    if not days:
        return set()
    lined = await session.execute(
        select(ShopeeOrderLine.day)
        .where(
            ShopeeOrderLine.shop_id == shop_id,
            ShopeeOrderLine.platform == platform,
            ShopeeOrderLine.day.in_(days),
            ShopeeOrderLine.status.is_distinct_from(OrderStatus.CANCELLED.value),
        )
        .distinct()
    )
    return {d for (d,) in lined}


#: Owner decision #48 (batch-1124-a S1): Connector 0.3.35 reads each order's combo amount, Mua Kèm
#: flag and the order page's buyer vouchers. Once a shop's Connector is at least this version, the
#: window's order days read only by an older Connector are handed out ONCE more, as their own hole
#: set (not an ``order_lines`` hole, so the "Đang đọc đến" status is unchanged).
#: batch-1124-b CONN (owner Q4): 0.3.36 -- combo lines with their SKUs and the combo discount
#: from the order page's list prices (the 0.3.35 order-level gap is gone): every day once more.
#: batch-1220-w3 ETL-G2 gap 4 (owner Q206 = R1, Q207 = i): 0.3.46 -- a cancelled order Shopee never
#: confirmed posts no paid_at and clears a stored one: the window's order days once more.
ORDER_LINES_BACKFILL = "order_lines_backfill"
ORDER_DISCOUNTS_VERSION = (0, 3, 46)


async def order_lines_backfill_days(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, today: date
) -> list[date]:
    """The window days holding Connector order lines but no ``order_lines`` post from a Connector
    at least :data:`ORDER_DISCOUNTS_VERSION`, oldest first; ``[]`` until the shop's Connector
    reports that version. A day with no order is never handed out (nothing to re-read).
    Idempotent by its record: the re-read's own accepted post (``ingest_raw_payloads``) spans the
    day, so each day is handed out until it is read once, never again."""
    state = await session.get(ShopeeConnectorState, shop_id)
    live = min_version.parse(state.connector_version if state else None)
    if live is None or live < ORDER_DISCOUNTS_VERSION:
        return []
    first, last = today - timedelta(days=WINDOW_DAYS), today - timedelta(days=1)
    lined = await session.execute(
        select(ShopeeOrderLine.day)
        .where(
            ShopeeOrderLine.shop_id == shop_id,
            ShopeeOrderLine.platform == platform,
            ShopeeOrderLine.source == SOURCE_EXTENSION,
            ShopeeOrderLine.day >= first,
            ShopeeOrderLine.day <= last,
        )
        .distinct()
    )
    old = {d for (d,) in lined}
    if not old:
        return []
    posts = await session.execute(
        select(
            IngestRawPayload.period_start,
            IngestRawPayload.period_end,
            IngestRawPayload.source_version,
            IngestRawPayload.payload["complete"],
        ).where(
            IngestRawPayload.shop_id == shop_id,
            IngestRawPayload.platform == platform,
            IngestRawPayload.source == SOURCE_EXTENSION,
            IngestRawPayload.dataset == "order_lines",
            IngestRawPayload.period_end >= first,
            IngestRawPayload.period_start <= last,
        )
    )
    new: set[date] = set()
    for start, end, version, complete in posts:
        if not _read(complete):
            continue  # fix2 V5: a partial re-read does not close the day
        parsed = min_version.parse(version)
        if parsed is not None and parsed >= ORDER_DISCOUNTS_VERSION:
            new.update(_span(start, end, first, last))
    return sorted(old - new)


#: 7b (owner #101; its "the server lists orders" now means "lists when due": pauses of 1, 2, 4,
#: 7, then every 7 days, ``unpaid_retry``; owner D6 / #299, #278): Shopee pays on completion day
#: (median 0 days, max 2 on a real shop), yet the
#: Connector reads an order's payment only when it opens that order's page, so an order completed
#: on a day nobody opened stays unsettled for good. The hole set below names the order days that
#: hold such orders; ``unsettled_orders`` in the answer carries their keyed refs (never a raw id).
ORDER_INCOME_UNSETTLED = "order_income_unsettled"
#: A completed order is read for its payment once its completion is older than this.
SETTLE_AFTER = timedelta(days=1)
#: A delivered order with no completion time is read once it was placed this many days ago (N).
DELIVERED_NO_COMPLETION_DAYS = 7
#: The freshness signal counts an order unpaid this long after its completion (Tổng quan flag).
UNSETTLED_FLAG_AFTER = timedelta(days=2)
#: At most this many refs are handed out in one answer (after the pause filter, fix1 F2).
UNSETTLED_REFS_MAX = 300


def _unsettled_condition(shop_id: uuid.UUID, platform: str, now: datetime):
    """SQL condition on ``order_lines``: completed over ``SETTLE_AFTER`` ago (or delivered with no
    completion time, placed over ``DELIVERED_NO_COMPLETION_DAYS`` ago), not cancelled, and no
    ``order_settlements`` row for the order."""
    moment = now.astimezone(UTC)
    settled = exists().where(
        ShopeeOrderIncome.shop_id == ShopeeOrderLine.shop_id,
        ShopeeOrderIncome.platform == ShopeeOrderLine.platform,
        ShopeeOrderIncome.order_ref == ShopeeOrderLine.order_ref,
    )
    return (
        ShopeeOrderLine.shop_id == shop_id,
        ShopeeOrderLine.platform == platform,
        ShopeeOrderLine.status.is_distinct_from(OrderStatus.CANCELLED.value),
        or_(
            ShopeeOrderLine.completed_at < moment - SETTLE_AFTER,
            (ShopeeOrderLine.completed_at.is_(None))
            & (ShopeeOrderLine.status == "delivered")
            & (ShopeeOrderLine.ordered_at < moment - timedelta(days=DELIVERED_NO_COMPLETION_DAYS)),
        ),
        ~settled,
    )


async def _unpaid_days(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: str,
    now: datetime,
    first: date,
    last: date,
) -> set[date]:
    """C11: the order days in ``first..last`` holding an order due for its payment with no
    settlement (:func:`_unsettled_condition`); every other day is covered for ``order_income``."""
    rows = await session.execute(
        select(ShopeeOrderLine.day)
        .where(
            *_unsettled_condition(shop_id, platform, now),
            ShopeeOrderLine.day >= first,
            ShopeeOrderLine.day <= last,
        )
        .distinct()
    )
    return {d for (d,) in rows}


async def unsettled_orders(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, *, now: datetime | None = None
) -> list[tuple[str, date]]:
    """``(order_ref, order day)`` of the window's orders that completed without a settlement,
    oldest order day first, each order once (an order has many lines)."""
    moment = now or datetime.now(UTC)
    today = vietnam_today(moment)
    rows = await session.execute(
        select(ShopeeOrderLine.order_ref, func.min(ShopeeOrderLine.day))
        .where(
            *_unsettled_condition(shop_id, platform, moment),
            ShopeeOrderLine.day >= today - timedelta(days=WINDOW_DAYS),
            ShopeeOrderLine.day <= today - timedelta(days=1),
        )
        .group_by(ShopeeOrderLine.order_ref)
        .order_by(func.min(ShopeeOrderLine.day), ShopeeOrderLine.order_ref)
    )
    return [(ref, day) for ref, day in rows]


#: Q172 (B10-empty-completed-at-x): the order days to read the order list back to, so a delivered
#: order stored with no completion time gets one (Shopee's list answer carries ``complete_time``
#: once the order completes). Handed out to a Connector at least ``VERSION_0_3_45`` (it reads the
#: list back to the oldest such day its budget affords) until the completion time arrives.
ORDER_LINES_COMPLETION = "order_lines_completion"


async def completion_pending_days(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, *, now: datetime | None = None
) -> list[date]:
    """Q172: the window's order days holding an order stored ``delivered`` with no completion
    time, placed over :data:`DELIVERED_NO_COMPLETION_DAYS` ago, oldest first. N is the existing
    "delivered with no completion" age (the payment read uses it too): inside it the orders job's
    usual read-back (its covered day minus 3 days overlap) lists the order again anyway, and the
    re-read then has a fair chance of finding the completion. A settlement does not matter here."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    today = vietnam_today(moment)
    rows = await session.execute(
        select(ShopeeOrderLine.day)
        .where(
            ShopeeOrderLine.shop_id == shop_id,
            ShopeeOrderLine.platform == platform,
            ShopeeOrderLine.status == OrderStatus.DELIVERED.value,
            ShopeeOrderLine.completed_at.is_(None),
            ShopeeOrderLine.ordered_at < moment - timedelta(days=DELIVERED_NO_COMPLETION_DAYS),
            ShopeeOrderLine.day >= today - timedelta(days=WINDOW_DAYS),
            ShopeeOrderLine.day <= today - timedelta(days=1),
        )
        .distinct()
    )
    return sorted(d for (d,) in rows)


async def unsettled_status(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, *, now: datetime | None = None
) -> dict[str, object]:
    """The freshness signal (``freshness.unsettled_orders`` on the Shopee analytics screens): the
    window's orders completed more than ``UNSETTLED_FLAG_AFTER`` ago with no settlement, and the
    oldest completion day among them. An order with no completion time is not counted."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    today = vietnam_today(moment)
    settled = exists().where(
        ShopeeOrderIncome.shop_id == ShopeeOrderLine.shop_id,
        ShopeeOrderIncome.platform == ShopeeOrderLine.platform,
        ShopeeOrderIncome.order_ref == ShopeeOrderLine.order_ref,
    )
    row = (
        await session.execute(
            select(
                func.count(func.distinct(ShopeeOrderLine.order_ref)),
                func.min(ShopeeOrderLine.completed_at),
            ).where(
                ShopeeOrderLine.shop_id == shop_id,
                ShopeeOrderLine.platform == platform,
                ShopeeOrderLine.status.is_distinct_from(OrderStatus.CANCELLED.value),
                ShopeeOrderLine.completed_at < moment - UNSETTLED_FLAG_AFTER,
                ShopeeOrderLine.day >= today - timedelta(days=WINDOW_DAYS),
                ~settled,
            )
        )
    ).one()
    count, oldest = int(row[0] or 0), row[1]
    return {
        "count": count,
        "oldest_completed_on": oldest.date().isoformat() if oldest is not None else None,
    }


#: batch-1201-c R1: a Connector below this version treats the ``order_income_unsettled`` day list
#: as "re-read these order days" and queues every completed order since then for its payment
#: page again, settled or not (its scheduler's ``orderBackfill``). Older versions get only the
#: ``unsettled_orders`` refs: the orders it lists in its read window are still picked up by ref.
UNSETTLED_DAY_LIST_VERSION = min_version.VERSION_0_3_38


def lists_unsettled_days(connector_version: str | None) -> bool:
    """True when the asking Connector may get the ``order_income_unsettled`` day list."""
    return min_version.at_least(connector_version, UNSETTLED_DAY_LIST_VERSION)


async def snapshot_fresh(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, today: date
) -> set[str]:
    """The :data:`SNAPSHOT_DATASETS` with a complete extension post received today (VN)."""
    start = datetime.combine(today, datetime.min.time()) - PLATFORM_UTC_OFFSET  # naive UTC
    rows = await session.execute(
        select(IngestRawPayload.dataset, IngestRawPayload.payload["complete"]).where(
            IngestRawPayload.shop_id == shop_id,
            IngestRawPayload.platform == platform,
            IngestRawPayload.source == SOURCE_EXTENSION,
            IngestRawPayload.dataset.in_(SNAPSHOT_DATASETS),
            IngestRawPayload.received_at >= start,
        )
    )
    return {dataset for dataset, complete in rows if _read(complete)}


def already_fresh(covered: dict[str, set[date]], today: date, snapshots: set[str]) -> list[str]:
    """``already_fresh`` of the v2 answer: the datasets Juli holds for yesterday (per-day) or
    captured today (snapshots), sorted."""
    yesterday = today - timedelta(days=1)
    per_day = {
        d for d in DAILY_DATASETS if d not in SNAPSHOT_DATASETS and yesterday in covered.get(d, ())
    }
    return sorted(per_day | snapshots)


async def reread_only_days(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, today: date
) -> dict[str, list[date]]:
    """batch 9 (G2): the days of each :data:`REREAD_ONLY_DATASETS` dataset to read again: a
    complete Connector post read the day before it settled, and no post since read it settled;
    and (D416, R2-1) a day last read partial, until 2 settled partial reads
    (:func:`reread_incomplete`). A day never posted is no hole (no voucher that day posts
    nothing)."""
    first = today - timedelta(days=WINDOW_DAYS)
    posts = await session.execute(
        select(
            IngestRawPayload.dataset,
            IngestRawPayload.period_start,
            IngestRawPayload.period_end,
            IngestRawPayload.payload["complete"],
            IngestRawPayload.captured_at,
        ).where(
            IngestRawPayload.shop_id == shop_id,
            IngestRawPayload.platform == platform,
            IngestRawPayload.source == SOURCE_EXTENSION,
            IngestRawPayload.dataset.in_(REREAD_ONLY_DATASETS),
            IngestRawPayload.period_end >= first,
            IngestRawPayload.period_start < today,
        )
    )
    early: dict[str, set[date]] = {}
    settled: dict[str, set[date]] = {}
    reads: dict[str, DayReads] = {}
    for dataset, start, end, complete, captured_at in posts:
        if captured_at is None:
            continue
        last = min(end, today - timedelta(days=1))
        days = _span(start, last, first, last)
        _add_reads(reads, dataset, days, captured_at, complete)
        if not _read(complete):
            continue
        settled_to = settled_through(captured_at)
        early.setdefault(dataset, set()).update(d for d in days if d > settled_to)
        settled.setdefault(dataset, set()).update(d for d in days if d <= settled_to)
    out: dict[str, list[date]] = {}
    for dataset in sorted(set(early) | set(reads)):
        # D416 + R2-1: a day last read partial is read again until 2 settled partial reads
        again, done = reread_incomplete(reads.get(dataset, {}))
        holes = (early.get(dataset, set()) - settled.get(dataset, set()) | again) - done
        if holes:
            out[dataset] = sorted(holes)
    return out


def freshness_fields(
    covered: dict[str, set[date]],
    datasets: dict[str, dict[str, list[str]]],
    not_available: dict[str, dict[str, str]],
    early: dict[str, set[date]],
) -> dict[str, dict[str, object]]:
    """R0 (D468, C4): ``freshness`` of the v2 answer, per daily dataset: ``last_day`` (newest read
    day, ISO or None), ``complete`` (no gap left in its window), ``gaps`` (the hole days, as in
    ``datasets``), ``unavailable`` (day -> reason Shopee does not answer) and ``reread_days`` (days
    read before Shopee settled them, to read again). Additive: an older Connector ignores it."""
    out: dict[str, dict[str, object]] = {}
    for dataset in (
        *(d for d in DAILY_DATASETS if d not in SNAPSHOT_DATASETS),
        *sorted(REREAD_ONLY_DATASETS),
    ):
        gaps = list(datasets.get(dataset, {}).get("missing", []))
        read = covered.get(dataset, set())
        last = max(read) if read else None
        # built through the wire model (schemas.DatasetFreshnessAnswer): one definition, no drift
        out[dataset] = DatasetFreshnessAnswer(
            last_day=last.isoformat() if last else None,
            complete=not gaps,
            gaps=gaps,
            unavailable=dict(not_available.get(dataset, {})),
            reread_days=sorted(d.isoformat() for d in early.get(dataset, set())),
        ).model_dump()
    return out


def wants_v2(connector_version: str | None) -> bool:
    """True when the asking Connector (>= 0.3.38) gets the v2 answer."""
    return min_version.at_least(connector_version, min_version.VERSION_0_3_38)


async def read_days(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: str,
    *,
    now: datetime | None = None,
    connector_version: str | None = None,
    pick_refs: Callable[[list[tuple[str, date]]], Awaitable[Sequence[tuple[str, date]]]]
    | None = None,
) -> dict[str, object]:
    """The answer of ``GET /v1/connector/shopee/read-days``. ``pick_refs`` (the route: the unpaid
    orders not paused, least-tried first) filters the unsettled refs BEFORE the
    :data:`UNSETTLED_REFS_MAX` cap (fix1 F2); the day list follows the refs kept.

    A Connector >= 0.3.38 gets the v2 answer (``contract``, ``windows``, ``already_fresh``,
    ``not_available``; 60-day datasets); an older one the v1 answer exactly, never a day older
    than 30 (K0 contract sections 1 and 2.2). ``role`` / ``takeover_at`` are added by the route."""
    from juli_backend.services.ingest import freshness

    today = vietnam_today(now)
    v2 = wants_v2(connector_version)
    covered = await covered_days(
        session,
        shop_id,
        platform,
        today,
        now=now,
        window=LONG_WINDOW_DAYS if v2 else WINDOW_DAYS,
        settle=True,
        one_day_reread=min_version.at_least(connector_version, min_version.VERSION_0_3_54),
    )
    skip: dict[str, set[date]] = {}
    not_available: dict[str, dict[str, str]] = {}
    if v2:
        unavailable = await freshness.unavailable_days(session, shop_id, today=today, now=now)
        for dataset, days in unavailable.items():
            gone = {d: r for d, r in days.items() if d not in covered.get(dataset, set())}
            if gone:
                skip[dataset] = set(gone)
                not_available[dataset] = {d.isoformat(): r for d, r in sorted(gone.items())}
    datasets = missing_by_dataset(covered, today, long=v2, skip=skip)
    if v2:
        datasets.pop("product_period", None)  # snapshot-like (scope 2.3)
    reread: dict[str, list[date]] = {}
    if min_version.at_least(connector_version, REREAD_ONLY_VERSION):
        reread = await reread_only_days(session, shop_id, platform, today)
        for dataset, early in reread.items():
            datasets[dataset] = {"missing": [d.isoformat() for d in early]}
    backfill = await order_lines_backfill_days(session, shop_id, platform, today)
    if backfill:
        datasets[ORDER_LINES_BACKFILL] = {"missing": [d.isoformat() for d in backfill]}
    if min_version.at_least(connector_version, min_version.VERSION_0_3_45):
        pending = await completion_pending_days(session, shop_id, platform, now=now)
        if pending:
            datasets[ORDER_LINES_COMPLETION] = {"missing": [d.isoformat() for d in pending]}
    oneshot = await oneshot_days.days_for(session, shop_id, platform, connector_version)
    if oneshot:
        datasets[oneshot_days.DATASET] = {"missing": [d.isoformat() for d in oneshot]}
    answer: dict[str, object] = {
        "as_of": today.isoformat(),
        "window_days": LONG_WINDOW_DAYS if v2 else WINDOW_DAYS,
        "datasets": datasets,
    }
    if v2:
        answer["contract"] = CONTRACT
        answer["windows"] = windows_map(long=True)
        answer["already_fresh"] = already_fresh(
            covered, today, await snapshot_fresh(session, shop_id, platform, today)
        )
        if not_available:
            answer["not_available"] = not_available
        # R0 (C4): days read before they settled = read at all, but not read settled
        read_any = await covered_days(
            session, shop_id, platform, today, now=now, window=LONG_WINDOW_DAYS, settle=False
        )
        early_reads = {d: read_any.get(d, set()) - covered.get(d, set()) for d in SETTLING_DATASETS}
        if min_version.at_least(connector_version, REREAD_ONLY_VERSION):
            early_reads.update({d: set(days) for d, days in reread.items()})
        answer["freshness"] = freshness_fields(covered, datasets, not_available, early_reads)
    unsettled: Sequence[tuple[str, date]] = await unsettled_orders(
        session, shop_id, platform, now=now
    )
    if pick_refs is not None:
        unsettled = await pick_refs(list(unsettled))
    unsettled = unsettled[:UNSETTLED_REFS_MAX]
    if unsettled:
        refs: dict[str, list[str]] = {}
        for ref, day in unsettled:
            refs.setdefault(day.isoformat(), []).append(ref)
        if lists_unsettled_days(connector_version):
            datasets[ORDER_INCOME_UNSETTLED] = {"missing": sorted(refs)}
        answer["unsettled_orders"] = refs
    return answer


def progress_of(
    held: dict[str, set[date]],
    read: dict[str, set[date]],
    today: date,
    skip: dict[str, set[date]] | None = None,
) -> dict[str, dict[str, str | None]]:
    """C2, per daily dataset: ``held_through`` -- the newest window day Juli holds (any source);
    ``reading_through`` -- while the Connector still has a hole in the window, the day before
    its oldest hole (it reads holes oldest first, so its catch-up has reached that day), else
    ``None``; always ``None`` for a dataset in :data:`NO_REREAD_PATH` (fix1 F5: nothing reads
    those holes). Ops shows "Đang đọc đến dd/mm" from it."""
    days = window_days(today)
    out: dict[str, dict[str, str | None]] = {}
    for dataset in DAILY_DATASETS:
        have = held.get(dataset, set())
        newest = max(have) if have else None
        holes = (
            []
            if dataset in NO_REREAD_PATH
            else [
                d
                for d in days
                if d not in read.get(dataset, set()) and d not in (skip or {}).get(dataset, set())
            ]
        )
        out[dataset] = {
            "held_through": newest.isoformat() if newest else None,
            "reading_through": (holes[0] - timedelta(days=1)).isoformat() if holes else None,
        }
    return out


async def progress(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, *, now: datetime | None = None
) -> dict[str, dict[str, str | None]]:
    today = vietnam_today(now)
    held = await covered_days(session, shop_id, platform, today, extension_only=False, now=now)
    read = await covered_days(session, shop_id, platform, today, unresolved_is_hole=True, now=now)
    from juli_backend.services.ingest import freshness

    skip = {
        dataset: set(days)
        for dataset, days in (
            await freshness.unavailable_days(session, shop_id, today=today, now=now)
        ).items()
    }
    return progress_of(held, read, today, skip)


def blocked_by_dataset(
    reader_blocks: list[dict[str, object]] | None, reader_datasets: dict[str, tuple[str, ...]]
) -> dict[str, str]:
    """C2 / 1(a): the shop's current reader blocks (``shopee_connector_state.reader_blocks``,
    ``[{reason, readers, section}]``) per dataset: the reason a page of that dataset is stopped
    (``login``, ``password_recheck`` ...). The first block naming a reader wins."""
    out: dict[str, str] = {}
    for block in reader_blocks or []:
        reason = block.get("reason")
        readers = block.get("readers")
        if not isinstance(reason, str) or not isinstance(readers, list):
            continue
        for reader in readers:
            for dataset in reader_datasets.get(str(reader), ()):
                out.setdefault(dataset, reason)
    return out


async def advisor_candidates(
    session: AsyncSession, shop_id: uuid.UUID, seen_since: datetime
) -> list[tuple[str, str | None, list[str] | None]]:
    """SCA-B1's Seller Centre advisor due list (Shopee only): one ``(item_id, status,
    category_path)`` per item whose item-level snapshot was seen (captured or confirmed) since
    ``seen_since``. ``status`` is the newest snapshot's; ``category_path`` is the newest one with
    3+ levels at any age (None if no snapshot has one): most snapshots carry ``[]``.

    It lives here, beside the other reads of the Shopee tables the Connector's answers need, so
    ``services/ingest`` reaches ``platform_item_snapshots`` through the one import it already has
    (no new upward import, Q254). The caller sets the tenant scope; the query filters on
    ``shop_id`` too.

    One query that returns at most two rows per item: the newest snapshot and the newest snapshot
    with a 3+ level path (category ids are digit strings, so a 3+ element JSON list is one whose
    text holds two commas, on SQLite and Postgres alike)."""
    snap = PlatformItemSnapshot
    seen = func.coalesce(snap.last_confirmed_at, snap.captured_at)
    mine = (
        snap.shop_id == shop_id,
        snap.platform == PLATFORM_SHOPEE,
        snap.variation_id == ITEM_LEVEL_VARIATION,
    )
    active = select(snap.item_id).where(*mine, seen >= seen_since).distinct()
    deep = cast(snap.category_path, String).like("%,%,%")
    ranked = (
        select(
            snap.item_id,
            snap.status,
            snap.category_path,
            deep.label("deep"),
            func.row_number()
            .over(partition_by=snap.item_id, order_by=snap.captured_at.desc())
            .label("newest"),
            func.row_number()
            .over(partition_by=(snap.item_id, deep), order_by=snap.captured_at.desc())
            .label("newest_of_kind"),
        )
        .where(*mine, snap.item_id.in_(active.scalar_subquery()))
        .subquery()
    )
    stmt = select(
        ranked.c.item_id,
        ranked.c.status,
        ranked.c.category_path,
        ranked.c.deep,
        ranked.c.newest,
    ).where((ranked.c.newest == 1) | (ranked.c.deep.is_(True) & (ranked.c.newest_of_kind == 1)))
    status: dict[str, str | None] = {}
    path: dict[str, list[str]] = {}
    for item_id, row_status, row_path, row_deep, row_newest in (await session.execute(stmt)).all():
        if row_newest == 1:
            status[item_id] = row_status
        if row_deep and len(row_path or []) >= 3:
            path.setdefault(item_id, list(row_path))
    return [(i, status[i], path.get(i)) for i in sorted(status)]
