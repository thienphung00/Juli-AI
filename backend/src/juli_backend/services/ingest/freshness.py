"""batch-1203 K3 (contract section 10): the freshness record of the Connector's per-day datasets.

One function, used by the read-days planner, "Đang đọc đến" and Ops::

    freshness(session, shop_id, platform, today=...) -> {dataset: {day: DayStatus}}

for every per-day dataset and every day of ``[today - 60, today - 1]``. ``DayStatus`` is
``{"status": "read" | "empty" | "missing" | "not_available" | "expired", "reason": str | None,
"expires_on": date}``:

- ``read`` / ``empty``: the existing read rules (``read_days.covered_days``); ``empty`` is a day a
  complete 1-day post with no row marked read (a real zero);
- ``not_available``: the Connector's own ``unavailable`` list of its run reports (``empty_past_30``,
  ``refused:<code>``), kept in the tick audit row (90-day retention, no migration); a later complete
  post for the day wins over the mark. Batch 7 A2: also the server-decided ``no_replay_path``
  (contract section 7) -- for a KNOWN version below 0.3.38, a day of a
  :data:`read_days.NO_REREAD_PATH` dataset older than the newest day read for it (nothing reads it
  again, so it never alerts as expiring); an unknown version keeps ``missing``;
- ``expired``: not read and older than the dataset's window (``reason`` ``retention``);
- ``missing``: not read, inside its window; ``expires_on`` = day + window + 1.

The Ops alert (:func:`run_all`, Celery ``juli_backend.connector_freshness_alert``, 10:30 VN daily,
after the main pass) flags a shop with a ``missing`` day expiring within :data:`ALERT_DAYS`, or
a reader with no ok / empty outcome for 2 days, or a Connector older than
:data:`min_version.MIN_SUPPORTED` (D378, "Connector outdated": the last reporter, or any post of the
last :data:`VERSION_LOOKBACK_DAYS` days). The windows it judges on are those of the NEWEST version
that posted in those days (owner 2026-12-08): a 0.3.38+ computer can re-read the 60-day band, so
those days keep alerting while one posts, and two computers on different versions cannot flip the
windows from run to run. One audit row
(``system_connector_freshness_alert``) per shop per
VN day; the e-mail to the Admins is the same path as the OpenAI limit alert. Ops only: no seller
screen text.

Batch 1216 A4 (D480): the same alert also lists every shop, Shopee and TikTok, whose stored day
(``shop_metrics_daily``) is still marked outdated (``detail.rows_v`` =
``materialize.OUTDATED_MARK``, the mark every failed rebuild leaves) after
:data:`OUTDATED_ALERT_AFTER` (48 h): a day a rebuild could not fix, so the stored numbers lag the
source (:func:`stale_outdated_days`). Age = now - ``detail.outdated_at`` (UTC ISO-8601 of the
FIRST mark, cleared by a good rebuild); a day marked before that key existed falls back to
``built_at`` (the last successful build). The result goes into the shop's same one audit row (key
``outdated_days``) and the e-mail's own section.

GAP-freshness-alert-blind-to-unplanned-readers: the alert also lists every dataset the Connector
posts that has gone quiet whether or not a reader is planned for it (:func:`stale_datasets`): a
status row (``ingest_dataset_status``) not ingested for :data:`STALE_DATASET_AFTER` while the
Connector ran in the last 24 h, or a dataset the shop's version posts
(:data:`CONNECTOR_DATASETS_SINCE`) with no row at all once its first run report is that old.
Key ``stale_datasets``, its own section of the e-mail. API-sourced datasets (TikTok API, Shopee
Open Platform) are not judged here.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any, TypedDict

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.integrations.tiktok.merchant import READ_CAPABILITIES
from juli_backend.models.ingest import (
    PLATFORM_SHOPEE,
    SOURCE_EXTENSION,
    IngestDatasetStatus,
    IngestRawPayload,
)
from juli_backend.models.ops import OpsAuditLog
from juli_backend.models.platform_kernel import Shop, User
from juli_backend.models.shopee_connector import ShopeeConnectorState
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.models.tiktok import TikTokCredential, TikTokSyncState
from juli_backend.repositories import (
    PlatformDailyMetricsRepo,
    PlatformItemSnapshotsRepo,
    PlatformPeriodMetricsRepo,
    ShopeeOrderLinesRepo,
)
from juli_backend.services.ingest import min_version, read_days
from juli_backend.services.ingest.connector_readers import READER_DATASETS
from juli_backend.services.ingest.read_days import (
    DAILY_DATASETS,
    LONG_WINDOW_DAYS,
    SNAPSHOT_DATASETS,
)
from juli_backend.services.ingest.reader_status import NOTHING_TO_READ

logger = logging.getLogger(__name__)

#: R3 (D468b): the Connector's READ windows (days it re-reads so late settlements land), named
#: apart from the 7 / 30 / 90-day METRIC windows of ``metrics.window_sum.METRIC_WINDOW_DAYS``.
CONNECTOR_READ_WINDOW_DAYS = read_days.WINDOW_DAYS
CONNECTOR_LONG_READ_WINDOW_DAYS = LONG_WINDOW_DAYS
#: G2: datasets the Connector MAY post (``ads_hourly``, many posts a day beside the daily ads
#: datasets): never a dataset with missing days; the ads days are judged by the daily datasets
OPTIONAL_DATASETS = frozenset({"ads_hourly"})

#: GAP-freshness-alert-blind-to-unplanned-readers: a dataset no reader is planned for is judged on
#: its own ``ingest_dataset_status`` row. Retired datasets (the Connector stopped posting them on
#: purpose) are named here so they never alert; empty until one is retired.
RETIRED_DATASETS: frozenset[str] = frozenset()
#: Datasets a shop may legitimately never post (read on request, or only when the shop runs the
#: feature): never listed as "never posted". A stale row of one of them still is listed.
NEVER_POSTED_EXEMPT = frozenset(
    {
        "combo_settings",  # read only for a read-back, not daily
        "market_search",  # only when Juli asks for a keyword
        "order_returns",  # only a shop with returns
        "ads_keyword_period",  # DVHT Shop+ keywords: only a shop that runs that ad type
        "ads_keyword_daily",
        "ads_keyword_settings",
        "flash_sale_slot_daily",  # only a shop that ran a Flash Sale
        "flash_sale_product_daily",
    }
)
#: Read only when Juli asks (a keyword search, a read-back): never judged by age.
ON_REQUEST_DATASETS = frozenset({"market_search", "combo_settings"})
#: The Connector posts these even when Shopee answers with no rows (its ``POST_EMPTY_DATASETS``;
#: emitted as ``contracts/parity/connector_post_empty.json``, which the Connector's tests compare):
#: no post = quiet.
CONNECTOR_POST_EMPTY = frozenset(
    {
        "item_performance",
        "item_by_source",
        "item_traffic_sources",
        "ads_campaign_period",
        "affiliate_shop_period",
        "affiliate_content_period",
        "affiliate_partner_period",
        "affiliate_product_period",
        "affiliate_commission_period",
    }
)
#: The reader (run report ``readers`` key) that posts each dataset: the Connector's reader map the
#: backend keeps in step (``connector_readers.READER_DATASETS``, parity-pinned to the Connector).
#: A dataset outside POST_EMPTY is quiet only when its reader did not answer either; a dataset
#: with no reader here is never judged by age.
CONNECTOR_DATASET_READER: dict[str, str] = {
    dataset: reader for reader, datasets in READER_DATASETS.items() for dataset in datasets
}
#: A dataset row older than this, while its source is alive for the shop, raises the alert.
STALE_DATASET_AFTER = timedelta(hours=48)
#: A Connector is alive for the shop when it sent a run report within this long.
CONNECTOR_ALIVE_WITHIN = timedelta(hours=24)
#: Every dataset the Connector posts -> the first Connector version that posts it. Emitted as
#: ``contracts/parity/connector_datasets.json``; the Connector's tests compare it with its own
#: dataset lists both ways. Versions: the backend's own floors
#: (``min_version.DATASET_FLOORS``, the gateway's 0.3.39 / 0.3.40 sets) where they exist, else the
#: package.json version of the commit that first names the dataset in the Connector source.
CONNECTOR_DATASETS_SINCE: dict[str, str] = {
    "traffic_overview": "0.1.0",
    "item_by_source": "0.1.0",
    "item_performance": "0.1.0",
    "shop_traffic": "0.1.0",
    "item_catalog": "0.2.0",
    "item_snapshot": "0.2.0",
    "ads_campaign_daily": "0.2.0",
    "voucher_settings": "0.2.0",
    "shop_health_daily": "0.2.0",
    "item_traffic_sources": "0.3.1",
    "market_search": "0.3.5",
    "affiliate_order_lines": "0.3.6",
    "affiliate_partner_period": "0.3.6",
    "affiliate_shop_period": "0.3.6",
    "affiliate_product_period": "0.3.6",
    "affiliate_shop_campaigns": "0.3.6",
    "affiliate_commission_period": "0.3.6",
    "affiliate_content_period": "0.3.6",
    "affiliate_bill_period": "0.3.6",
    "ads_campaign_settings": "0.3.11",
    "ads_campaign_detail": "0.3.11",
    "shop_overview": "0.3.11",
    "product_period": "0.3.11",
    "ads_campaign_period": "0.3.11",
    "order_lines": "0.3.11",
    "order_income": "0.3.11",
    "product_overview": "0.3.28",
    "promotion_daily": "0.3.29",
    "promotions": "0.3.29",
    "combo_settings": "0.3.35",
    "order_returns": "0.3.37",
    "ads_keyword_period": "0.3.39",
    "promotion_programme_daily": "0.3.40",
    "flash_sale_slot_daily": "0.3.40",
    "flash_sale_product_daily": "0.3.40",
    "voucher_daily": "0.3.40",
    "ads_keyword_daily": "0.3.43",
    "ads_keyword_settings": "0.3.43",
    "sku_performance": "0.3.43",
    "ads_hourly": "0.3.46",
}

TICK_ACTION = "system_connector_tick"
ALERT_ACTION = "system_connector_freshness_alert"
#: A missing day that expires within this many days raises the Ops alert.
ALERT_DAYS = 7
#: A reader with no ok / empty outcome in the run reports of this many days raises it.
SILENT_READER_DAYS = 2
#: The posts of this many days decide the alert's windows (lowest version) and "Connector outdated".
VERSION_LOOKBACK_DAYS = 7
#: A4: a day marked outdated whose last successful build is at least this old raises the alert.
OUTDATED_ALERT_AFTER = timedelta(hours=48)
#: A4: at most this many day names go into the audit row (the count is always whole).
OUTDATED_DAYS_LISTED = 10
#: Reasons the Connector may name for a day it cannot read (K0 contract section 7).
_REASONS = ("empty_past_30", "retention")
#: K0 contract section 7, server-decided: below 0.3.38 the dataset has no old-day read
#: (``read_days.NO_REREAD_PATH``) and the day is older than the newest day Juli holds for it.
NO_REPLAY_PATH = "no_replay_path"
_REFUSED = "refused:"

READ = "read"
EMPTY = "empty"
MISSING = "missing"
NOT_AVAILABLE = "not_available"
EXPIRED = "expired"


class DayStatus(TypedDict):
    status: str
    reason: str | None
    expires_on: date


def _valid_reason(value: object) -> bool:
    text = str(value)
    return text in _REASONS or (text.startswith(_REFUSED) and 0 < len(text) <= 48)


async def unavailable_days(
    session: AsyncSession, shop_id: uuid.UUID, *, today: date, now: datetime | None = None
) -> dict[str, dict[date, str]]:
    """``{dataset: {day: reason}}`` from the ``unavailable`` lists of the shop's run reports of the
    last 60 days (the newest report naming a day wins). Days outside ``[today - 60, today - 1]``,
    unknown datasets and malformed entries are ignored.

    R0 (D483): a mark EXPIRES once its day settles. A report written before the day had settled
    (``day > settled_through(report time)``, the one settled-day rule of ``read_days``) says
    nothing about the settled figures, so once the day has settled at ``now`` it is dropped and the
    day is a hole / re-read again. A report written after the day settled stays: a settled day
    re-confirmed as not available is not read again (no endless loop)."""
    from juli_backend.services.ops.access import ops_role

    first = today - timedelta(days=LONG_WINDOW_DAYS)
    since = datetime.combine(first, datetime.min.time()) - read_days.PLATFORM_UTC_OFFSET
    async with ops_role(session):
        rows = (
            await session.execute(
                select(OpsAuditLog.after, OpsAuditLog.at)
                .where(
                    OpsAuditLog.shop_id == shop_id,
                    OpsAuditLog.action == TICK_ACTION,
                    OpsAuditLog.at >= since,
                )
                .order_by(OpsAuditLog.at)
            )
        ).all()
        afters = [(after, at) for after, at in rows]
    settled_now = read_days.settled_through(now or datetime.now(UTC))
    out: dict[str, dict[date, str]] = {}
    for after, at in afters:
        entries = after.get("unavailable") if isinstance(after, dict) else None
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            dataset, reason = entry.get("dataset"), entry.get("reason")
            try:
                day = date.fromisoformat(str(entry.get("day")))
            except ValueError:
                continue
            if (
                dataset in DAILY_DATASETS
                and isinstance(dataset, str)
                and first <= day <= today - timedelta(days=1)
                and _valid_reason(reason)
                and not (day > read_days.settled_through(at) and day <= settled_now)
            ):
                out.setdefault(dataset, {})[day] = str(reason)
    return out


async def _empty_days(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, first: date, last: date
) -> dict[str, set[date]]:
    """Per dataset the days a complete 1-day extension post with no row marked (0-row posts)."""
    rows = await session.execute(
        select(
            IngestRawPayload.dataset,
            IngestRawPayload.period_start,
            IngestRawPayload.payload["complete"],
        ).where(
            IngestRawPayload.shop_id == shop_id,
            IngestRawPayload.platform == platform,
            IngestRawPayload.source == SOURCE_EXTENSION,
            IngestRawPayload.dataset.in_(DAILY_DATASETS),
            IngestRawPayload.period_start == IngestRawPayload.period_end,
            IngestRawPayload.row_count == 0,
            IngestRawPayload.period_start >= first,
            IngestRawPayload.period_start <= last,
        )
    )
    out: dict[str, set[date]] = {}
    for dataset, day, complete in rows:
        if read_days._read(complete):
            out.setdefault(dataset, set()).add(day)
    return out


async def freshness(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: str,
    *,
    today: date,
    now: datetime | None = None,
    version: str | None = None,
) -> dict[str, dict[date, DayStatus]]:
    """The per-dataset, per-day record (module doc). ``version`` is the asking Connector's: a
    Connector below 0.3.38 reads 30 days of every dataset, so its windows are all 30."""
    long = read_days.wants_v2(version) if version is not None else True
    # contract section 7: only a version KNOWN to be old has no replay path; unknown stays missing
    known_old = not long and min_version.parse(version) is not None
    first, last = today - timedelta(days=LONG_WINDOW_DAYS), today - timedelta(days=1)
    covered = await read_days.covered_days(
        session, shop_id, platform, today, now=now, window=LONG_WINDOW_DAYS
    )
    empty = await _empty_days(session, shop_id, platform, first, last)
    unavailable = await unavailable_days(session, shop_id, today=today, now=now)
    out: dict[str, dict[date, DayStatus]] = {}
    for dataset in DAILY_DATASETS:
        if dataset in OPTIONAL_DATASETS:
            continue  # G2: optional, never missing
        if dataset in SNAPSHOT_DATASETS and long:
            continue  # snapshot-like: no per-day record (scope 2.3)
        window = read_days.window_of(dataset, long=long)
        held = covered.get(dataset, set())
        # batch 7 A2: an old Connector never re-reads these days, so they are not "missing"
        no_replay_before = (
            max(held) if known_old and dataset in read_days.NO_REREAD_PATH and held else None
        )
        days: dict[date, DayStatus] = {}
        for n in range(LONG_WINDOW_DAYS, 0, -1):
            day = today - timedelta(days=n)
            expires = day + timedelta(days=window + 1)
            status: str
            reason: str | None = None
            if day in covered.get(dataset, set()):
                status = EMPTY if day in empty.get(dataset, set()) else READ
            elif day in unavailable.get(dataset, {}):
                status, reason = NOT_AVAILABLE, unavailable[dataset][day]
            elif n > window:
                status, reason = EXPIRED, "retention"
            elif no_replay_before is not None and day < no_replay_before:
                status, reason = NOT_AVAILABLE, NO_REPLAY_PATH
            else:
                status = MISSING
            days[day] = {"status": status, "reason": reason, "expires_on": expires}
        out[dataset] = days
    return out


def last_read(record: dict[date, DayStatus]) -> date | None:
    """The newest day of one dataset's record that is read or empty."""
    got = [d for d, s in record.items() if s["status"] in (READ, EMPTY)]
    return max(got) if got else None


class DatasetFreshness(TypedDict):
    """R0.B8 (D468): one daily dataset's freshness for the shop: the newest day read or empty,
    whether no day of its window is left to read, the days left to read, and the days Shopee
    does not answer with their reason. Gold ``s_freshness`` (R3) is built from this record."""

    last_day: date | None
    complete: bool
    gaps: list[date]
    not_available: dict[date, str]


def dataset_freshness(record: dict[str, dict[date, DayStatus]]) -> dict[str, DatasetFreshness]:
    """Per dataset of a :func:`freshness` record: ``last_day``, ``complete``, ``gaps`` (the
    ``missing`` days, oldest first) and ``not_available`` (day -> reason). An expired day is
    neither a gap nor complete-breaking: nothing can read it any more. A day with no row is a
    gap, never a zero (R0.B9)."""
    out: dict[str, DatasetFreshness] = {}
    for dataset, days in record.items():
        gaps = sorted(d for d, s in days.items() if s["status"] == MISSING)
        out[dataset] = {
            "last_day": last_read(days),
            "complete": not gaps,
            "gaps": gaps,
            "not_available": {
                d: s["reason"] or NOT_AVAILABLE
                for d, s in sorted(days.items())
                if s["status"] == NOT_AVAILABLE
            },
        }
    return out


async def s_freshness(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    platform: str = PLATFORM_SHOPEE,
    now: datetime | None = None,
    read_record: bool = True,
) -> dict[str, dict[str, Any]]:
    """Gold ``s_freshness`` (R3, D468b): the screens' one freshness record, built in memory.

    Per dataset the newest STORED day, exactly what the screens have shown (D453 pt 2): a day
    row's ``day``, a period row's ``period_end``, the last order day of the order lines, the last
    snapshot capture; a dataset with no rows is absent. A daily Connector dataset also carries the
    :func:`freshness` record of it (:func:`dataset_freshness`): ``last_read`` (the newest day read
    or empty, ``None`` when none), ``complete`` and ``gaps`` (how many days are left to read).
    Period, order-line and snapshot datasets have no per-day record and keep the stored day only,
    and so does every dataset of a shop on another platform (the read record is the Shopee
    Connector's): the caller passes the shop's real platform. ``read_record`` False skips the
    read record (9 more queries, G-SPEED) for a caller that shows only the stored day
    ("Số liệu đến", ``data_through``).
    """
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    daily = await PlatformDailyMetricsRepo(session).latest_days(shop_id)
    periods = await PlatformPeriodMetricsRepo(session).latest_ends(shop_id)
    bounds = await ShopeeOrderLinesRepo(session).day_bounds(shop_id)
    snap = await PlatformItemSnapshotsRepo(session).latest_capture(shop_id)
    out: dict[str, dict[str, Any]] = {
        **{d: {"kind": "daily", "latest_day": day} for d, day in daily.items()},
        **{d: {"kind": "period", "latest_day": end} for d, end in periods.items()},
    }
    if bounds is not None:
        out["order_lines"] = {"kind": "orders", "latest_day": bounds[1]}
    if snap is not None:
        out["item_snapshots"] = {"kind": "snapshot", "latest_day": snap.date()}
    if not read_record or not daily or platform != PLATFORM_SHOPEE:
        return out  # the Connector read record is Shopee's (no TikTok read days): no read fields
    record = await freshness(
        session, shop_id, platform, today=read_days.vietnam_today(moment), now=moment
    )
    for dataset, got in dataset_freshness(record).items():
        row = out.get(dataset)
        if row is not None and row["kind"] == "daily":
            row.update(last_read=got["last_day"], complete=got["complete"], gaps=len(got["gaps"]))
    return out


def below_release(known: list[str]) -> str | None:
    """R0.B11 (D473 Q1): the shop's newest known Connector version when it is below the R0
    release (:data:`min_version.VERSION_0_3_43`, the first build that reads SKU days, keyword days
    and settled re-reads), else ``None``. Ops lists the shop; nothing is refused and the hard
    minimum (:data:`min_version.MIN_SUPPORTED`) does not move (G-NOBLOCK)."""
    if not known:
        return None
    newest = known[-1]
    return None if min_version.at_least(newest, min_version.VERSION_0_3_43) else newest


def expiring(
    record: dict[str, dict[date, DayStatus]], today: date, within: int = ALERT_DAYS
) -> dict[str, list[date]]:
    """Per dataset the ``missing`` days whose last chance is within ``within`` days (the last
    chance to read day D is ``expires_on - 1``)."""
    limit = today + timedelta(days=within)
    out: dict[str, list[date]] = {}
    for dataset, days in record.items():
        soon = sorted(
            d for d, s in days.items() if s["status"] == MISSING and s["expires_on"] <= limit
        )
        if soon:
            out[dataset] = soon
    return out


async def silent_readers(session: AsyncSession, shop_id: uuid.UUID, *, today: date) -> list[str]:
    """Readers named in a run report of the last :data:`SILENT_READER_DAYS` VN days with no ok /
    empty status in any of them (the audit row's ``readers``)."""
    from juli_backend.services.ops.access import ops_role

    since = (
        datetime.combine(today - timedelta(days=SILENT_READER_DAYS - 1), datetime.min.time())
        - read_days.PLATFORM_UTC_OFFSET
    )
    async with ops_role(session):
        afters = list(
            (
                await session.execute(
                    select(OpsAuditLog.after).where(
                        OpsAuditLog.shop_id == shop_id,
                        OpsAuditLog.action == TICK_ACTION,
                        OpsAuditLog.at >= since,
                    )
                )
            ).scalars()
        )
    seen: set[str] = set()
    healthy: set[str] = set()
    for after in afters:
        if not isinstance(after, dict) or after.get("kind") != "run":
            continue
        readers = after.get("readers")
        if not isinstance(readers, dict):
            continue
        for reader, status in readers.items():
            seen.add(str(reader))
            if isinstance(status, dict) and status.get("status") in ("ok", "empty"):
                healthy.add(str(reader))
    return sorted(seen - healthy)


#: D379: orders / order_income not read (ok or empty) by any computer of the shop for longer than
#: this (from the first run report of the VN day) raise the alert.
ORDERS_UNREAD_AFTER = timedelta(hours=6)
ORDER_READERS = ("orders", "order_income")


async def unread_orders(
    session: AsyncSession, shop_id: uuid.UUID, *, now: datetime
) -> dict[str, int]:
    """D379: per order reader (:data:`ORDER_READERS`) that no computer of the shop read in today's
    (VN) runs although the first run report of today is older than :data:`ORDERS_UNREAD_AFTER`:
    the whole hours since that first report. Read = an ``ok`` / ``empty`` status
    (``reader_status``). Empty when the shop sent no run report today (a silent Connector is
    another alert)."""
    from juli_backend.services.ingest.reader_status import status_of
    from juli_backend.services.ops.access import ops_role

    moment = now.astimezone(UTC).replace(tzinfo=None)
    today = (moment + read_days.PLATFORM_UTC_OFFSET).date()
    day_start = datetime.combine(today, datetime.min.time()) - read_days.PLATFORM_UTC_OFFSET
    async with ops_role(session):
        rows = (
            await session.execute(
                select(OpsAuditLog.at, OpsAuditLog.after).where(
                    OpsAuditLog.shop_id == shop_id,
                    OpsAuditLog.action == TICK_ACTION,
                    OpsAuditLog.at >= day_start,
                )
            )
        ).all()
    runs = [
        (at, after)
        for at, after in rows
        if isinstance(after, dict) and after.get("kind") == "run" and at <= moment
    ]
    if not runs:
        return {}
    waited = moment - min(at for at, _after in runs)
    if waited <= ORDERS_UNREAD_AFTER:
        return {}
    out: dict[str, int] = {}
    for reader in ORDER_READERS:
        read = any(
            isinstance(after.get("outcomes"), dict)
            and isinstance(after["outcomes"].get(reader), str)
            and status_of(after["outcomes"][reader])["status"] in ("ok", "empty")
            for _at, after in runs
        )
        if not read:
            out[reader] = int(waited.total_seconds() // 3600)
    return out


class _Presence(TypedDict):
    alive: bool
    settled: bool
    answered: set[str]
    nothing: set[str]


async def _connector_presence(
    session: AsyncSession, shop_id: uuid.UUID, moment: datetime
) -> _Presence:
    """The shop's Connector as its run reports (``kind`` "run") show it: ``alive`` = one within
    :data:`CONNECTOR_ALIVE_WITHIN`; ``answered`` = the readers with an ``ok`` / ``empty`` status in
    any of the last :data:`STALE_DATASET_AFTER` (read the same way as :func:`silent_readers`);
    ``settled`` = any tick row older than that (the never-posted grace is over). Two bounded
    reads: the last two days' tick rows, then one existence check."""
    from juli_backend.core.ops_access import ops_role

    tick = (OpsAuditLog.shop_id == shop_id, OpsAuditLog.action == TICK_ACTION)
    async with ops_role(session):
        recent = (
            await session.execute(
                select(OpsAuditLog.at, OpsAuditLog.after).where(
                    *tick,
                    OpsAuditLog.at >= moment - STALE_DATASET_AFTER,
                    OpsAuditLog.at <= moment,
                )
            )
        ).all()
        runs = [(at, a) for at, a in recent if isinstance(a, dict) and a.get("kind") == "run"]
        alive = any(at >= moment - CONNECTOR_ALIVE_WITHIN for at, _ in runs)
        if not alive:
            return {"alive": False, "settled": False, "answered": set(), "nothing": set()}
        older = await session.scalar(
            select(OpsAuditLog.id)
            .where(*tick, OpsAuditLog.at < moment - STALE_DATASET_AFTER)
            .limit(1)
        )
    answered: set[str] = set()
    nothing: set[str] = set()
    for _at, after in runs:
        readers = after.get("readers")
        if not isinstance(readers, dict):
            continue
        for reader, status in readers.items():
            if isinstance(status, dict) and status.get("status") in ("ok", "empty"):
                answered.add(str(reader))
                if status.get("reason") in NOTHING_TO_READ:
                    nothing.add(str(reader))
    return {"alive": True, "settled": older is not None, "answered": answered, "nothing": nothing}


def _quiet(dataset: str, answered: set[str], nothing: set[str]) -> bool:
    """Whether no post for :data:`STALE_DATASET_AFTER` means the dataset went quiet. A dataset
    the Connector posts even when Shopee answers empty (:data:`CONNECTOR_POST_EMPTY`): yes. Any
    other dataset is not posted on an empty answer, so no post is only quiet when its reader
    (:data:`CONNECTOR_DATASET_READER`) did not answer ``ok`` / ``empty`` in that time either
    (a reader never planned never answers). A dataset read on request or with no reader of its
    own: never judged (an empty day cannot be told from a missed one). A reader that skipped its
    page because the shop has nothing of that kind (:data:`NOTHING_TO_READ`, e.g. no group ads
    campaign) posts nothing even for a POST_EMPTY dataset: not quiet (verify MED-2)."""
    if dataset in ON_REQUEST_DATASETS:
        return False
    reader = CONNECTOR_DATASET_READER.get(dataset)
    if reader is not None and reader in nothing:
        return False
    if dataset in CONNECTOR_POST_EMPTY:
        return True
    return reader is not None and reader not in answered


async def stale_datasets(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    now: datetime,
    known: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Datasets the shop's Connector should be posting that it is not, whether or not a reader is
    planned for them (:func:`silent_readers` sees only readers named in a run report). Only while
    the Connector is alive (a run report within :data:`CONNECTOR_ALIVE_WITHIN`), and only a
    dataset that went quiet (:func:`_quiet`).

    - ``stale``: an ``ingest_dataset_status`` row of the Connector (``last_source`` extension;
      sample-shop and file rows never) whose ``last_ingest_at`` is older than
      :data:`STALE_DATASET_AFTER`. A drifted row is listed with ``drift: true``. Entry:
      ``{last_ingest, last_version, period_end, drift, source}``.
    - ``never_posted``: a dataset :data:`CONNECTOR_DATASETS_SINCE` says the shop's newest known
      version posts, with no status row, once the Connector's first report is older than
      :data:`STALE_DATASET_AFTER`; not the datasets a shop may never have
      (:data:`NEVER_POSTED_EXEMPT`). Entry: ``{never_posted: True, since, source}``.

    :data:`OPTIONAL_DATASETS` and :data:`RETIRED_DATASETS` never alert. ``known``: the shop's
    known versions, oldest first (looked up when omitted). Read-only."""
    moment = now.astimezone(UTC).replace(tzinfo=None)
    presence = await _connector_presence(session, shop_id, moment)
    if not presence["alive"]:
        return {}
    answered, nothing = presence["answered"], presence["nothing"]
    skip = OPTIONAL_DATASETS | RETIRED_DATASETS
    rows = (
        await session.scalars(
            select(IngestDatasetStatus).where(IngestDatasetStatus.shop_id == shop_id)
        )
    ).all()
    cutoff = moment - STALE_DATASET_AFTER
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        if row.dataset in skip or row.last_source != SOURCE_EXTENSION:
            continue
        if row.last_ingest_at is None or row.last_ingest_at >= cutoff:
            continue
        if not _quiet(row.dataset, answered, nothing):
            continue
        out[row.dataset] = {
            "last_ingest": row.last_ingest_at.isoformat(),
            "last_version": row.last_source_version,
            "period_end": row.last_period_end.isoformat() if row.last_period_end else None,
            "drift": row.drift_state == "drift",
            "source": row.last_source,
        }
    if not presence["settled"]:  # the first Connector report is inside the grace
        return out
    if known is None:
        last = await shop_connector_version(session, shop_id)
        known = _by_version({last, *await posted_versions(session, shop_id, now=now)})
    newest = min_version.parse(known[-1]) if known else None
    if newest is None:
        return out
    held = {row.dataset for row in rows}
    for dataset, since in sorted(CONNECTOR_DATASETS_SINCE.items()):
        first = min_version.parse(since)
        if (
            dataset in held
            or dataset in skip
            or dataset in NEVER_POSTED_EXEMPT
            or first is None
            or newest < first
            or not _quiet(dataset, answered, nothing)
        ):
            continue
        out[dataset] = {"never_posted": True, "since": since, "source": SOURCE_EXTENSION}
    return out


# -- Ops alert ------------------------------------------------------------------------


#: t6a: a TikTok API endpoint with no successful poll for this long, while the shop's TikTok
#: connection is active, is named in the alert (the poll runs at most hourly per shop)
API_STALE_AFTER = timedelta(hours=48)
TIKTOK_ACTIVE = "active"


class ApiStale(TypedDict):
    tiktok: list[dict[str, Any]]
    connections: list[dict[str, Any]]


async def _polled(session: AsyncSession, shop_id: uuid.UUID, reads: list[str]) -> bool:
    """The TikTok poller lists the shop (``enumerate_pollable_shops``, migrations 074/094): an
    active shop with a usable read credential whose owner is not pending deletion. On Postgres
    through that SECURITY DEFINER function (it reads ``users``, which the shop scope cannot);
    SQLite (unit tests, no RLS) runs the same predicate, as the poller's own fallback does."""
    if session.get_bind().dialect.name == "postgresql":
        return bool(
            await session.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM public.enumerate_pollable_shops("
                    ":capabilities, :excluded) WHERE out_shop_id = :shop_id)"
                ).bindparams(capabilities=reads, excluded="", shop_id=shop_id)
            )
        )
    credential = (
        select(TikTokCredential.id)
        .where(
            TikTokCredential.shop_id == Shop.id,
            TikTokCredential.capability.in_(reads),
            TikTokCredential.status != "needs_reauth",
            TikTokCredential.merchant_authorization_id.is_not(None),
            TikTokCredential.merchant_authorization_id != "",
        )
        .exists()
    )
    deleting = (
        select(User.id)
        .where(User.id == Shop.user_id, User.deletion_scheduled_for.is_not(None))
        .exists()
    )
    found = await session.scalar(
        select(Shop.id).where(
            Shop.id == shop_id, Shop.is_active.is_not(False), credential, ~deleting
        )
    )
    return found is not None


async def stale_api(session: AsyncSession, shop_id: uuid.UUID, *, now: datetime) -> ApiStale | None:
    """What stopped the shop's API sources (t6a), or ``None``. Read-only, in the shop's scope.

    ``tiktok``: each ``tiktok_sync_state`` endpoint whose last successful poll
    (``last_success_at``, advanced by an empty but successful poll too) is older than
    :data:`API_STALE_AFTER` or never happened, judged only while the shop has an active TikTok
    read connection (production_read / seller_connect, as the poller) made more than that long
    ago; nothing for a shop the poller skips on purpose (paused, disconnected, owner pending
    deletion); an active connection with no poll row at all is one
    ``endpoint: None`` entry. ``connections``: a TikTok connection that is not active (no other
    alert names it). A stopped Shopee API grant is judged with the Shopee pull state (t6b), which
    records each job's outcome, so this L0 module never reads the grant model (L4)."""
    moment = now.astimezone(UTC).replace(tzinfo=None)
    # the poller's own shop rule (enumerate_pollable_shops, migration 094): a shop paused or
    # disconnected (is_active false) or whose owner is pending deletion is not polled on
    # purpose, so nothing is stale and its connection state is not news
    # (users is keyed to app.current_user_id, so it is NOT read here: under the shop scope it
    # shows no row; shops is readable through shops_shop_scope_select)
    if await session.scalar(select(Shop.is_active).where(Shop.id == shop_id)) is False:
        return None
    connections: list[dict[str, Any]] = []
    tiktok: list[dict[str, Any]] = []
    reads = [c.value for c in READ_CAPABILITIES]
    creds = (
        await session.execute(
            select(
                TikTokCredential.status,
                TikTokCredential.created_at,
                TikTokCredential.merchant_authorization_id,
            ).where(TikTokCredential.shop_id == shop_id, TikTokCredential.capability.in_(reads))
        )
    ).all()
    for status in sorted({c.status for c in creds if c.status != TIKTOK_ACTIVE}):
        connections.append({"platform": "tiktok", "app": None, "status": status})
    # polled only through a read credential that is active and names its merchant (094)
    active_since = [
        c.created_at
        for c in creds
        if c.status == TIKTOK_ACTIVE and c.created_at and c.merchant_authorization_id
    ]
    if (
        active_since
        and moment - min(active_since) > API_STALE_AFTER
        and await _polled(session, shop_id, reads)
    ):
        rows = (
            await session.execute(
                select(
                    TikTokSyncState.endpoint,
                    TikTokSyncState.last_success_at,
                    TikTokSyncState.last_outcome,
                )
                .where(TikTokSyncState.shop_id == shop_id)
                .order_by(TikTokSyncState.endpoint)
            )
        ).all()
        if not rows:
            tiktok.append({"endpoint": None, "last_success": None, "last_outcome": None})
        for row in rows:
            last = row.last_success_at
            if last is None or moment - last > API_STALE_AFTER:
                tiktok.append(
                    {
                        "endpoint": row.endpoint,
                        "last_success": last.isoformat() if last else None,
                        "last_outcome": row.last_outcome,
                    }
                )
    if not tiktok and not connections:
        return None
    return {"tiktok": tiktok, "connections": connections}


async def _alerted_today(session: AsyncSession, shop_id: uuid.UUID, today: date) -> bool:
    from juli_backend.services.ops.access import ops_role

    since = datetime.combine(today, datetime.min.time()) - read_days.PLATFORM_UTC_OFFSET
    async with ops_role(session):
        found = await session.scalar(
            select(func.count())
            .select_from(OpsAuditLog)
            .where(
                OpsAuditLog.shop_id == shop_id,
                OpsAuditLog.action == ALERT_ACTION,
                OpsAuditLog.at >= since,
            )
        )
    return bool(found)


async def shop_connector_version(session: AsyncSession, shop_id: uuid.UUID) -> str | None:
    """The version the shop's Connector last reported (``ShopeeConnectorState``, the row every
    run report and heartbeat updates; the row the read-days planner reads). ``None``: unknown."""
    state = await session.get(ShopeeConnectorState, shop_id)
    return state.connector_version if state is not None else None


async def posted_versions(session: AsyncSession, shop_id: uuid.UUID, *, now: datetime) -> list[str]:
    """The distinct parseable Connector versions of the shop's extension posts received in the
    last :data:`VERSION_LOOKBACK_DAYS` days, oldest version first."""
    since = now.astimezone(UTC).replace(tzinfo=None) - timedelta(days=VERSION_LOOKBACK_DAYS)
    rows = await session.scalars(
        select(IngestRawPayload.source_version)
        .where(
            IngestRawPayload.shop_id == shop_id,
            IngestRawPayload.source == SOURCE_EXTENSION,
            IngestRawPayload.received_at >= since,
        )
        .distinct()
    )
    return _by_version(rows)


def _by_version(versions: Any) -> list[str]:
    parsed = {str(v): min_version.parse(str(v)) for v in versions if v}
    return sorted((v for v, p in parsed.items() if p is not None), key=lambda v: parsed[v] or ())


async def alert_content(
    session: AsyncSession, shop_id: uuid.UUID, *, now: datetime | None = None
) -> dict[str, Any] | None:
    """The alert row's ``after`` for the shop now, or ``None`` when nothing is to report. Read-only.

    The record is judged on the windows of the NEWEST version among the last reporter and the
    posts of the last :data:`VERSION_LOOKBACK_DAYS` days (owner 2026-12-08): while any computer
    of the shop runs 0.3.38+ (:func:`read_days.wants_v2`), the 60-day band can still be read, so
    it keeps alerting and no day is ``no_replay_path``; only when every known version is older
    are the 30-day windows and ``no_replay_path`` used. No known version at all: 30-day windows,
    days stay ``missing``. ``outdated_versions``: every known version below
    :data:`min_version.MIN_SUPPORTED` (D378), so the old computers are named."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    today = read_days.vietnam_today(moment)
    last = await shop_connector_version(session, shop_id)
    known = _by_version({last, *await posted_versions(session, shop_id, now=moment)})
    # "" is "no version": v1 windows, never the v2 default (and no no_replay_path)
    record = await freshness(
        session, shop_id, "shopee", today=today, now=moment, version=known[-1] if known else ""
    )
    soon = expiring(record, today)
    silent = await silent_readers(session, shop_id, today=today)
    floor = min_version.MIN_SUPPORTED
    outdated = [v for v in known if (min_version.parse(v) or floor) < floor]
    orders = await unread_orders(session, shop_id, now=moment)
    # R0.B11 (D473 Q1, owner 2026-12-15): a Connector below the R0 release alerts by itself
    old_release = below_release(known)
    stale = await stale_datasets(session, shop_id, now=moment, known=known)
    if not soon and not silent and not outdated and not orders and not old_release and not stale:
        return None
    return {
        "day": today.isoformat(),
        "expiring": {d: [x.isoformat() for x in days[:10]] for d, days in soon.items()},
        "expiring_days": sum(len(v) for v in soon.values()),
        "silent_readers": silent,
        "outdated_versions": outdated,
        "min_supported": ".".join(str(n) for n in floor),
        "orders_unread_hours": orders,
        # a dataset no reader is planned for: stale row or never posted (stale_datasets)
        "stale_datasets": stale,
        # R0.B11: the newest version when below the R0 release (None: up to date or unknown)
        "below_release": old_release,
        "release": ".".join(str(n) for n in min_version.VERSION_0_3_43),
        # R0.B8: per dataset the newest day read, whether the window is complete and how many
        # days are left to read; a dataset never read has no last day (no data, never 0)
        "datasets": {
            dataset: {
                "last_day": got["last_day"].isoformat() if got["last_day"] else None,
                "complete": got["complete"],
                "gaps": len(got["gaps"]),
            }
            for dataset, got in dataset_freshness(record).items()
        },
    }


async def connector_release(
    session: AsyncSession, shop_id: uuid.UUID, *, now: datetime | None = None
) -> dict[str, Any]:
    """R0.B11, read-only: the shop's newest known Connector version (last reporter and the posts
    of the last :data:`VERSION_LOOKBACK_DAYS` days) against the R0 release and the hard minimum.
    ``below_release`` is the Ops flag; ``below_minimum`` is the existing "Connector outdated"."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    last = await shop_connector_version(session, shop_id)
    known = _by_version({last, *await posted_versions(session, shop_id, now=moment)})
    newest = known[-1] if known else None
    floor = min_version.MIN_SUPPORTED
    return {
        "newest_version": newest,
        "release": ".".join(str(n) for n in min_version.VERSION_0_3_43),
        "below_release": below_release(known) is not None,
        "below_minimum": newest is not None and not min_version.at_least(newest, floor),
    }


async def stale_outdated_days(
    session: AsyncSession, shop_id: uuid.UUID, *, now: datetime | None = None
) -> list[date]:
    """A4: the shop's stored days marked outdated (the mark :func:`materialize.mark_outdated` and
    the failure path leave: ``rows_v`` = ``OUTDATED_MARK``, the same value ``outdated_days`` reads)
    marked :data:`OUTDATED_ALERT_AFTER` ago or more (``detail.outdated_at``, the first mark; a day
    marked before that key existed: its ``built_at``); oldest first. Both
    platforms: the table is keyed by shop. Read-only."""
    from juli_backend.services.shopee_analytics import materialize, stored

    moment = (now or datetime.now(UTC)).astimezone(UTC).replace(tzinfo=None)
    cutoff = moment - OUTDATED_ALERT_AFTER
    rows = await session.execute(
        select(
            ShopeeShopMetricsDaily.day,
            ShopeeShopMetricsDaily.detail,
            ShopeeShopMetricsDaily.built_at,
        ).where(
            ShopeeShopMetricsDaily.shop_id == shop_id,
            ShopeeShopMetricsDaily.order_type == stored.ORDER_TYPE,
        )
    )
    out: list[date] = []
    for day, detail, built_at in rows.all():
        found = detail or {}
        if found.get(materialize.ROWS_VERSION_KEY) != materialize.OUTDATED_MARK:
            continue
        since = _marked_at(found.get(materialize.OUTDATED_AT_KEY)) or built_at
        if since is not None and since.replace(tzinfo=None) <= cutoff:
            out.append(day)
    return sorted(out)


def _marked_at(value: object) -> datetime | None:
    """The first-mark time a rebuild failure stored (UTC ISO-8601); ``None``: absent or unreadable
    (a day marked before the key existed falls back to ``built_at``)."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment.astimezone(UTC) if moment.tzinfo else moment


async def alert_shop(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    now: datetime | None = None,
    connector: bool = True,
    history: str | None = None,
) -> dict[str, Any] | None:
    """Write the shop's ONE alert row of the VN day when :func:`alert_content` has something to
    report (a missing day expiring within :data:`ALERT_DAYS`, a silent reader, an outdated
    Connector, a Connector below the R0 release, a quiet dataset); returns the row's ``after``
    (or ``None``: no alert, or already raised today). Read-only except that audit row (no commit).

    A4: ``outdated_days`` (:func:`stale_outdated_days`) joins the same row; ``connector=False``
    skips the Connector judgment (a shop with no Connector token: TikTok, or Shopee without one).
    ``history`` (b0102): why the shop's TikTok product-history run looks dead
    (``product_history.runs.silent_shops``); it joins the same row as ``product_history``."""
    from juli_backend.services.ops import audit

    moment = (now or datetime.now(UTC)).astimezone(UTC)
    today = read_days.vietnam_today(moment)
    after = await alert_content(session, shop_id, now=moment) if connector else None
    stale = await stale_outdated_days(session, shop_id, now=moment)
    if stale:
        after = {
            **(after if after is not None else {"day": today.isoformat()}),
            "outdated_days": {
                "count": len(stale),
                "oldest": stale[0].isoformat(),
                "days": [d.isoformat() for d in stale[:OUTDATED_DAYS_LISTED]],
            },
        }
    api = await stale_api(session, shop_id, now=moment)
    if api:
        after = {**(after if after is not None else {"day": today.isoformat()}), "api_stale": api}
    if history:
        after = {
            **(after if after is not None else {"day": today.isoformat()}),
            "product_history": {"reason": history},
        }
    if after is None:
        return None
    if await _alerted_today(session, shop_id, today):
        return None
    await audit.record(
        session,
        audit.SYSTEM_ACTOR,
        ALERT_ACTION,
        shop_id=shop_id,
        after=after,
        at=moment.replace(tzinfo=None),
    )
    return after


def _vn_date(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%d/%m/%Y")


def _stale_dataset_line(dataset: str, entry: dict[str, Any]) -> str:
    if entry.get("never_posted"):
        return f"{dataset}: chưa từng nhận dữ liệu (Connector gửi bộ này từ bản {entry['since']})"
    day = datetime.fromisoformat(entry["last_ingest"]).strftime("%d/%m")
    drift = ", đang lệch cấu trúc" if entry.get("drift") else ""
    return f"{dataset}: không nhận dữ liệu từ {day} ({entry.get('last_version') or '?'}{drift})"


_CONNECTION_STATUS = {
    "needs_reauth": "cần đăng nhập lại",
    "revoked": "đã bị thu hồi",
}


def _api_lines(api: dict[str, Any]) -> list[str]:
    lines = []
    for entry in api.get("tiktok") or []:
        if entry.get("endpoint") is None:
            lines.append("TikTok API: chưa ghi nhận lần đọc nào dù kết nối đang hoạt động")
            continue
        outcome = (
            f" (kết quả gần nhất: {entry['last_outcome']})" if entry.get("last_outcome") else ""
        )
        if entry.get("last_success"):
            day = datetime.fromisoformat(entry["last_success"]).strftime("%d/%m")
            lines.append(f"TikTok {entry['endpoint']}: đọc thành công lần cuối {day}{outcome}")
        else:
            lines.append(f"TikTok {entry['endpoint']}: chưa từng đọc thành công{outcome}")
    for c in api.get("connections") or []:
        what = _CONNECTION_STATUS.get(c["status"], c["status"])
        lines.append(f"kết nối TikTok {what}, API ngừng đọc")
    return lines


def alert_body(alerts: list[tuple[uuid.UUID, dict[str, Any]]]) -> tuple[str, str]:
    lines = []
    outdated_lines = []
    stale_dataset_lines = []
    api_lines: list[str] = []
    for shop_id, after in alerts:
        parts = []
        if after.get("expiring_days"):
            names = ", ".join(sorted(after["expiring"]))
            parts.append(f"{after['expiring_days']} ngày sắp hết hạn đọc ({names})")
        if after.get("silent_readers"):
            names = ", ".join(after["silent_readers"])
            parts.append(f"trình đọc không chạy được 2 ngày ({names})")
        if after.get("outdated_versions"):
            names = ", ".join(after["outdated_versions"])
            parts.append(
                f"Connector cũ ({names}; cần tối thiểu {after['min_supported']}), cần cập nhật"
            )
        if after.get("below_release"):
            parts.append(
                f"Connector {after['below_release']} chưa có bản {after['release']}, cần cập nhật"
            )
        if after.get("orders_unread_hours"):
            names = ", ".join(
                f"{r} {h} giờ" for r, h in sorted(after["orders_unread_hours"].items())
            )
            parts.append(f"đơn hàng chưa đọc quá 6 giờ ({names})")
        if parts:
            lines.append(f"- shop {shop_id}: " + "; ".join(parts))
        for dataset, entry in sorted((after.get("stale_datasets") or {}).items()):
            stale_dataset_lines.append(f"- shop {shop_id}: {_stale_dataset_line(dataset, entry)}")
        api_lines.extend(f"- shop {shop_id}: {x}" for x in _api_lines(after.get("api_stale") or {}))
        if after.get("product_history"):
            lines.append(
                f"- shop {shop_id}: lịch sử sản phẩm TikTok không chạy"
                f" ({after['product_history']['reason']})"
            )
        stale = after.get("outdated_days")
        if stale:
            names = ", ".join(_vn_date(d) for d in stale["days"])
            more = stale["count"] - len(stale["days"])
            tail = f" và {more} ngày nữa" if more > 0 else ""
            outdated_lines.append(
                f"- shop {shop_id}: {stale['count']} ngày ({names}{tail}), cũ nhất"
                f" {_vn_date(stale['oldest'])}"
            )
    sections = ["Chào bạn,\n"]
    if lines:
        sections.append(
            "Juli Connector cần xem (số liệu sắp hết hạn đọc, đơn hàng chưa đọc hoặc bản"
            " Connector cũ):\n" + "\n".join(lines) + "\n"
        )
    if stale_dataset_lines:
        sections.append(
            "Bộ dữ liệu không nhận dữ liệu mới quá 48 giờ dù Connector vẫn chạy:\n"
            + "\n".join(stale_dataset_lines)
            + "\n"
        )
    if api_lines:
        sections.append(
            "Nguồn API (TikTok, Shopee Open Platform) dừng hoặc không đọc được quá 48 giờ:\n"
            + "\n".join(api_lines)
            + "\n"
        )
    if outdated_lines:
        sections.append(
            "Ngày dữ liệu bị đánh dấu cũ quá 48 giờ (dựng lại chưa thành công, số liệu đã lưu"
            " có thể lệch):\n" + "\n".join(outdated_lines) + "\n"
        )
    body = "\n".join(sections) + "\nXem: Juli Ops → Connector.\n\n— Juli"
    return f"Juli Ops: Connector cần xem ({len(alerts)} shop)", body


async def _mail(session: AsyncSession, alerts: list[tuple[uuid.UUID, dict[str, Any]]]) -> int:
    from juli_backend.services.ops.mailer import get_mailer
    from juli_backend.services.ops.system_cap import admin_emails

    mailer = get_mailer()
    recipients = await admin_emails(session)
    if not getattr(mailer, "configured", True) or not recipients:
        logger.warning("connector_freshness_alert_unsent", extra={"shops": len(alerts)})
        return 0
    subject, body = alert_body(alerts)
    return sum(
        [1 for to in recipients if await mailer.send_notice(to=to, subject=subject, body=body)]
    )


_HistoryCheck = Callable[[Callable[[], Any]], Awaitable[dict[uuid.UUID, str]]]
_history_check: _HistoryCheck | None = None


def set_history_check(check: _HistoryCheck | None) -> None:
    """b0102: the TikTok product-history judgment (``{shop: reason}``), registered by
    ``workers/tasks/product_history.py`` (a higher layer than this module). Deterministic in a
    worker: importing any task module runs ``workers/tasks/__init__``, which imports it."""
    global _history_check
    _history_check = check


async def run_all(
    factory: Callable[[], Any],
    *,
    now: datetime | None = None,
    send: bool = True,
    silent_history: _HistoryCheck | None = None,
) -> dict[str, int]:
    """Every shop (Shopee and TikTok: ``ops_list_shops``); the Connector judgment only for a shop
    with a Connector token, the outdated-day judgment (A4) for all. One session each, a failure is
    counted and never stops the rest. One e-mail to the Admins per run listing the shops alerted
    today."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.models.shopee_connector import ShopeeConnectorTokenState
    from juli_backend.services.ops.overview import list_shops

    # Enumerate through the SECURITY DEFINER ops function: a plain select on the tenant-scoped
    # token table outside a shop scope sees 0 rows as the runtime role (#2367). No platform
    # filter here: only a Shopee shop has a token-state row, and a shop without one gets only the
    # outdated-day judgment (A4) below inside its own scope.
    async with factory() as session:
        shop_ids = [s.shop_id for s in await list_shops(session)]
    silent: dict[uuid.UUID, str] = {}
    check = silent_history or _history_check
    if check is not None:
        try:
            silent = await check(factory)
        except Exception as exc:  # never stops the Connector alert
            logger.error(
                "product_history_silent_check_failed", extra={"error_type": type(exc).__name__}
            )
    alerts: list[tuple[uuid.UUID, dict[str, Any]]] = []
    failed = 0
    for shop_id in shop_ids:
        try:
            async with factory() as session:
                async with with_shop_scope(session, shop_id):
                    has_token = await session.scalar(
                        select(func.count())
                        .select_from(ShopeeConnectorTokenState)
                        .where(ShopeeConnectorTokenState.shop_id == shop_id)
                    )
                    after = await alert_shop(
                        session,
                        shop_id,
                        now=now,
                        connector=bool(has_token),
                        history=silent.get(shop_id),
                    )
                    await session.commit()
            if after is not None:
                alerts.append((shop_id, after))
        except Exception as exc:  # type only: a message can carry client values
            failed += 1
            logger.error(
                "connector_freshness_alert_shop_failed",
                extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
            )
    mailed = 0
    if alerts and send:
        async with factory() as session:
            mailed = await _mail(session, alerts)
    return {"shops": len(shop_ids), "alerts": len(alerts), "failed": failed, "mailed": mailed}


__all__ = [
    "ALERT_ACTION",
    "CONNECTOR_LONG_READ_WINDOW_DAYS",
    "CONNECTOR_READ_WINDOW_DAYS",
    "CONNECTOR_DATASETS_SINCE",
    "DatasetFreshness",
    "below_release",
    "connector_release",
    "dataset_freshness",
    "DayStatus",
    "OPTIONAL_DATASETS",
    "RETIRED_DATASETS",
    "STALE_DATASET_AFTER",
    "alert_body",
    "alert_content",
    "alert_shop",
    "API_STALE_AFTER",
    "stale_api",
    "expiring",
    "freshness",
    "last_read",
    "posted_versions",
    "run_all",
    "set_history_check",
    "s_freshness",
    "shop_connector_version",
    "silent_readers",
    "stale_datasets",
    "stale_outdated_days",
    "unavailable_days",
    "unread_orders",
]
