"""``/v1/ingest/status``: last ingest per dataset, and the extension's drift reports.

Drift (D31.4): when Seller Centre's JSON gains or loses a field the extension
maps, the extension stops that dataset and reports ``drift`` with the field
names. The gateway then refuses that dataset from the SAME extension version
(409 ``dataset_in_drift``) -- a new version, or an ``ok`` report, resumes it.
Ops reads the same rows to see which shops' connectors need an update.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Collection
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.ingest import DRIFT_DRIFT, DRIFT_OK, IngestDatasetStatus
from juli_backend.services.ingest import sc_advisor
from juli_backend.services.ingest.mapping import API_DATASETS, DATASETS
from juli_backend.services.ingest.schemas import ConnectorEvent, DriftReport
from juli_backend.services.ops import audit

logger = logging.getLogger(__name__)


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def version_key(version: str | None) -> tuple[tuple[int, ...], str]:
    """Order of Connector versions ("0.3.14" > "0.3.9"): the numeric parts, then the text."""
    text = version or ""
    nums = tuple(int(n) for n in re.findall(r"\d+", text.split("+")[0].split("-")[0]))
    return nums, text


def is_newer(version: str | None, than: str | None) -> bool:
    return version is not None and than is not None and version_key(version) > version_key(than)


def clear_superseded_drift(row: IngestDatasetStatus, posted_version: str, now: datetime) -> bool:
    """A NEWER Connector version posted the dataset successfully: the older version's drift flag
    (``unexpected`` / ``missing``) no longer describes the Connector. Clear it; the old detail is
    kept in the log (no history table). An older or equal version never clears anything."""
    if row.drift_state != DRIFT_DRIFT or not is_newer(posted_version, row.drift_source_version):
        return False
    logger.info(
        "ingest_drift_superseded",
        extra={
            "shop_id": str(row.shop_id),
            "dataset": row.dataset,
            "flagged_version": row.drift_source_version,
            "cleared_by_version": posted_version,
            "detail": row.drift_detail,
        },
    )
    row.drift_state = DRIFT_OK
    row.drift_detail = None
    row.drift_source_version = None
    row.drift_at = now
    row.updated_at = now
    return True


def _drift_of(row: IngestDatasetStatus | None) -> str:
    """ "drift" only while the flagged version is still the last one posting: a newer version's
    accepted post (the gateway refuses only the flagged version) has superseded the flag."""
    if row is None or row.drift_state != DRIFT_DRIFT:
        return DRIFT_OK
    if is_newer(row.last_source_version, row.drift_source_version):
        return DRIFT_OK
    return DRIFT_DRIFT


async def dataset_status(
    session: AsyncSession, *, shop_id: uuid.UUID, platform: str
) -> list[dict[str, Any]]:
    """One entry per dataset the platform has (never-ingested ones included)."""
    rows = {
        row.dataset: row
        for row in (
            await session.execute(
                select(IngestDatasetStatus).where(
                    IngestDatasetStatus.shop_id == shop_id,
                    IngestDatasetStatus.platform == platform,
                )
            )
        ).scalars()
    }
    out: list[dict[str, Any]] = []
    for (spec_platform, name), _spec in sorted(DATASETS.items()):
        if spec_platform != platform:
            continue
        row = rows.get(name)
        flagged = _drift_of(row) == DRIFT_DRIFT
        out.append(
            {
                "dataset": name,
                "last_ingest_at": _iso(row.last_ingest_at) if row else None,
                "last_captured_at": _iso(row.last_captured_at) if row else None,
                "last_period_start": _iso(row.last_period_start) if row else None,
                "last_period_end": _iso(row.last_period_end) if row else None,
                "last_row_count": row.last_row_count if row else None,
                "last_source": row.last_source if row else None,
                "last_source_version": row.last_source_version if row else None,
                "drift": _drift_of(row),
                "drift_detail": row.drift_detail if row and flagged else None,
                "drift_source_version": row.drift_source_version if row and flagged else None,
                "drift_at": _iso(row.drift_at) if row and flagged else None,
            }
        )
    return out


#: Who reports a dataset's drift: the Connector (``POST /v1/ingest/status``, the gateway datasets
#: in ``DATASETS``) or a platform API sync (TikTok, ``API_DATASETS``, batch 6). Same row, same
#: version rules; each source can only name its own datasets.
DRIFT_SOURCE_CONNECTOR = "connector"
DRIFT_SOURCE_API = "api"
_SOURCE_DATASETS: dict[str, Collection[tuple[str, str]]] = {
    DRIFT_SOURCE_CONNECTOR: DATASETS.keys(),
    DRIFT_SOURCE_API: API_DATASETS,
}


async def report_drift(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    report: DriftReport,
    now: datetime,
    source: str = DRIFT_SOURCE_CONNECTOR,
) -> None:
    if (report.platform, report.dataset) not in _SOURCE_DATASETS[source]:
        raise LookupError(report.dataset)
    row = (
        await session.execute(
            select(IngestDatasetStatus).where(
                IngestDatasetStatus.shop_id == shop_id,
                IngestDatasetStatus.platform == report.platform,
                IngestDatasetStatus.dataset == report.dataset,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = IngestDatasetStatus(
            id=uuid.uuid4(),
            shop_id=shop_id,
            platform=report.platform,
            dataset=report.dataset,
            drift_state=DRIFT_OK,
            updated_at=now,
        )
        session.add(row)
    # A report of an older Connector never touches a newer version's flag, and an older version's
    # drift is stale once a newer one has posted.
    if is_newer(row.drift_source_version, report.source_version) or is_newer(
        row.last_source_version, report.source_version
    ):
        return
    if source == DRIFT_SOURCE_API:
        row.api_read_count = (row.api_read_count or 0) + 1
    clean_api_read = (
        source == DRIFT_SOURCE_API and report.state == DRIFT_OK and row.drift_state != DRIFT_DRIFT
    )
    if report.state == DRIFT_DRIFT:
        row.drift_state = DRIFT_DRIFT
        row.drift_detail = {
            "endpoint": report.endpoint,
            "unexpected": report.unexpected,
            "missing": report.missing,
        }
        row.drift_source_version = report.source_version
        row.drift_at = now
        if source == DRIFT_SOURCE_CONNECTOR and sc_advisor.is_sc_dataset(report.dataset):
            # SCA-B1 (C6, G-NOBLOCK): a drifted advisor read is one ``drift`` log row, no error
            await sc_advisor.log_drift(
                session,
                shop_id,
                report.dataset,
                now=now,
                source_version=report.source_version,
            )
    elif not clean_api_read:
        # An API sync reads every cycle: a clean read only clears a flag, it is not news.
        row.drift_state = DRIFT_OK
        row.drift_detail = None
        row.drift_source_version = None
        row.drift_at = now
    if report.soft_drift is not None:
        row.soft_drift_count = (row.soft_drift_count or 0) + report.soft_drift
        if report.soft_drift:
            row.soft_drift_at = now
    row.updated_at = now
    await session.flush()
    if clean_api_read and not report.soft_drift:
        return
    logger.info(
        "ingest_drift_reported",
        extra={
            "shop_id": str(shop_id),
            "platform": report.platform,
            "dataset": report.dataset,
            "state": report.state,
            "source_version": report.source_version,
            "endpoint": report.endpoint,
            "unexpected": report.unexpected[:20],
            "missing": report.missing[:20],
            "soft_drift": report.soft_drift,
            "source": source,
        },
    )


#: The denominator of the soft-drift rate Ops shows: finished TikTok API reads per dataset.
SOFT_DRIFT_DENOMINATOR = "api_read_count"


async def soft_drift_rates(session: AsyncSession, shop_id: uuid.UUID) -> dict[str, Any]:
    """Per dataset: soft drifts / finished API reads (b6-gap-softdrift-climb). The raw count climbs
    by one per poll while a platform keeps an unexpected field, so Ops reads the rate. ``rate`` is
    None when either count is unknown (NULL) or no read was counted: never a made-up 0."""
    rows = (
        await session.execute(
            select(IngestDatasetStatus)
            .where(
                IngestDatasetStatus.shop_id == shop_id,
                IngestDatasetStatus.soft_drift_count.is_not(None),
            )
            .order_by(IngestDatasetStatus.platform, IngestDatasetStatus.dataset)
        )
    ).scalars()
    datasets = []
    for row in rows:
        reads = row.api_read_count
        rate = (
            round((row.soft_drift_count or 0) / reads, 4) if reads else None
        )  # NULL / 0 reads: unknown
        datasets.append(
            {
                "platform": row.platform,
                "dataset": row.dataset,
                "soft_drift_count": row.soft_drift_count,
                SOFT_DRIFT_DENOMINATOR: reads,
                "soft_drift_rate": rate,
            }
        )
    return {"denominator": SOFT_DRIFT_DENOMINATOR, "datasets": datasets}


#: The audit action of a Connector stop (``system_`` prefix: kind ``system``, 90-day retention).
ACTION_CONNECTOR_STOP = "system_connector_stop"


async def record_connector_event(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    event: ConnectorEvent,
    now: datetime,
    token_id: uuid.UUID | None = None,
) -> None:
    """Keep a Connector stop where Ops looks: the audit log (P97 T1). 0.3.55: a per-page wall event
    (password re-check, login, CAPTCHA, no permission on ONE page) also joins the computer's
    ``reader_blocks`` the way a non-daily run report does, so a block is visible while the run
    that met it is still going, not only when that run ends.

    Metadata only; the caller commits."""
    await audit.record(
        session,
        audit.SYSTEM_ACTOR,
        ACTION_CONNECTOR_STOP,
        shop_id=shop_id,
        after={
            "platform": event.platform,
            "reader": event.reader,
            "page": event.page,
            "status": event.status,
            "code": event.code,
            "occurred_at": (event.occurred_at or now).isoformat(),
            "source_version": event.source_version,
        },
        at=now,
    )
    if event.platform == "shopee":
        # lazy: connector_state imports this package (connector_readers)
        from juli_backend.services.shopee_recommendations import connector_state

        outcomes = connector_state.block_outcomes_of_event(event.reader, event.status, event.code)
        if outcomes:
            await connector_state.record_reader_blocks(
                session, shop_id, outcomes, now=now, daily=False, token_id=token_id
            )
    logger.warning(
        "connector_stop",
        extra={
            "shop_id": str(shop_id),
            "reader": event.reader,
            "status": event.status,
            "code": event.code,
            "source_version": event.source_version,
        },
    )


#: batch-1201-c C14: a post the gateway refused (kind ``system``, 90-day retention, beside the
#: Connector stops): until now a refusal lived only in the sender's browser and one log line.
ACTION_INGEST_REFUSED = "system_ingest_refused"


#: How many failing rows a refusal audit row names (loc + error type each, no values).
REFUSAL_PROBLEMS_KEPT = 3


async def record_refusal(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    platform: str,
    dataset: str,
    code: str,
    source: str | None,
    source_version: str | None,
    token_id: uuid.UUID | None,
    now: datetime,
    problems: list[dict[str, Any]] | None = None,
) -> None:
    """Keep one refused post where Ops looks (the audit log). Metadata only -- the dataset, the
    refusal code and the sender, never a row; the caller commits (after rolling back the post).

    ``problems`` (the gateway's per-row errors, ``invalid_rows``): the first
    ``REFUSAL_PROBLEMS_KEPT`` are kept as ``{loc, type}`` only, so Ops can read which
    field broke. No value, message or id: ``loc`` keeps only strings and ints (field names, row
    index)."""
    after: dict[str, Any] = {
        "platform": platform,
        "dataset": dataset,
        "code": code,
        "source": source,
        "source_version": source_version,
        "token_id": str(token_id) if token_id else None,
    }
    kept = [
        {
            "loc": [part for part in (p.get("loc") or ()) if isinstance(part, (str, int))],
            "type": str(p.get("type") or "invalid")[:64],
        }
        for p in (problems or [])[:REFUSAL_PROBLEMS_KEPT]
    ]
    if kept:
        after["problems"] = kept
    await audit.record(
        session,
        audit.SYSTEM_ACTOR,
        ACTION_INGEST_REFUSED,
        shop_id=shop_id,
        after=after,
        at=now,
    )
