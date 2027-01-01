"""The ingest gateway (D31.3): validate, keep the raw body, upsert the normalized days.

One call = one POST of one dataset for one shop. In order:

0. the shop must hold an open ``service`` consent (ADR-116 §4, D8) -- otherwise
   ``consent_required`` (403) and nothing is stored;
1. the dataset must exist for the platform; rows are validated strictly against
   its row model; the period, the rows' dates, the order type and duplicate
   keys are checked (``IngestRejected`` → 422 with the first errors);
2. a dataset the extension reported as drifted is refused for the SAME
   ``source_version`` (409) until a new version posts or the drift is cleared;
3. the body is stored append-only in ``ingest_raw_payloads`` -- reduced to the
   dataset's field allowlist (``services/privacy/payload_allowlist.py``) --
   deduplicated on a content hash of (platform, dataset, period, order type, rows) -- a re-post of
   the same data, at any ``captured_at``, changes nothing and answers
   ``duplicate: true``;
4. normalized rows are upserted into ``platform_daily_metrics`` -- or, for the
   ADR-117 period datasets, ``platform_period_metrics`` (+ ``platform_items``),
   ``platform_product_flags`` or ``platform_promotions`` -- or, for the P90 step 2 datasets, the
   tables of ``writers.py`` (order lines, ad change log, shop health, item snapshots) -- a row
   of the metric tables is only replaced by a source of the same or higher rank
   (vendor < file < extension < api; owner 2026-11-18), and every row records the
   ``mapper_version``
   that produced it;
5. ``ingest_dataset_status`` records the last ingest; one ``ingest_accepted``
   log line is the audit record.
6. the post emits ``shop.ingested`` (``events.py``), handed on after the commit: the shop's job
   chain (``workers/shop_chain.py``) records the stock read, verifies the executions that target
   what was read back, unblocks the Connector's waiting readers and rebuilds the gold days. Ingest
   imports no level above it (ETL-R2).

The caller holds the shop's tenant scope; nothing here commits.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, TypeVar

from pydantic import ValidationError
from sqlalchemy import and_, case, false, func, or_, select, true, update
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.ingest import (
    DRIFT_DRIFT,
    ORDER_TYPE_NONE,
    SOURCE_API,
    SOURCE_CONFIDENCE,
    SOURCE_EXTENSION,
    SOURCE_RANK,
    IngestDatasetStatus,
    IngestRawPayload,
    PlatformDailyMetric,
    effective_rank,
)
from juli_backend.models.platform_data import (
    ITEM_LEVEL_VARIATION,
    PlatformItem,
    PlatformPeriodMetric,
    PlatformProductFlag,
    PlatformPromotion,
)
from juli_backend.services.capabilities.registry import Route, can
from juli_backend.services.consent import ConsentRequired, require_consent
from juli_backend.services.ingest import events, min_version, sc_advisor
from juli_backend.services.ingest import market as market_search
from juli_backend.services.ingest.income import write_order_income
from juli_backend.services.ingest.mapping import (
    KPI_COLUMNS,
    MAPPER_VERSION,
    SHOPEE_PROMO_TYPES,
    WRITE_ADS_LOG,
    WRITE_AFFILIATE_LINES,
    WRITE_DAILY,
    WRITE_FLAGS,
    WRITE_ITEM_SNAPSHOTS,
    WRITE_ITEMS,
    WRITE_KEYWORD_DAILY,
    WRITE_KEYWORD_SETTINGS,
    WRITE_MARKET_SEARCH,
    WRITE_ORDER_INCOME,
    WRITE_ORDER_LINES,
    WRITE_ORDER_RETURNS,
    WRITE_PERIOD,
    WRITE_PROMOTIONS,
    WRITE_SC_COMPETING,
    WRITE_SC_TOP_KEYWORDS,
    WRITE_SHOP_HEALTH,
    WRITE_SKU_DAILY,
    DatasetSpec,
    dataset_spec,
    effective_order_type,
    normalize_rows,
)
from juli_backend.services.ingest.precedence import count_source_conflicts, log_source_conflicts
from juli_backend.services.ingest.rank_guard import (
    equal_rank_older,
    json_adds_keys,
    merged_json_set,
    newer_wins_where,
    not_older,
    ranked_set,
    ranked_where,
    with_change_time,
    writer_wins,
)
from juli_backend.services.ingest.read_days import SETTLING_DATASETS, refused_captures
from juli_backend.services.ingest.schemas import (
    DatasetRow,
    IngestBody,
    RowBase,
    ShopeeAdsChangeLogRow,
    ShopeeAdsKeywordDailyRow,
    ShopeeAdsKeywordSettingRow,
    ShopeeAffiliateOrderLineRow,
    ShopeeComboSettingRow,
    ShopeeItemBySourcePeriodRow,
    ShopeeItemCatalogRow,
    ShopeeItemSnapshotRow,
    ShopeeMarketSearchRow,
    ShopeeOrderIncomeRow,
    ShopeeOrderLineRow,
    ShopeeOrderReturnRow,
    ShopeeProductFlagRow,
    ShopeeProductPeriodRow,
    ShopeePromotionRow,
    ShopeeShopHealthDailyRow,
    ShopeeSkuPerformanceRow,
    ShopeeVoucherSettingRow,
)
from juli_backend.services.ingest.status import clear_superseded_drift
from juli_backend.services.ingest.writers import (
    DELETED_PRODUCT_NAME as DELETED_PRODUCT_NAME,  # re-exported (P100 B.1 callers)
)
from juli_backend.services.ingest.writers import (
    apply_duplicate_api_read,
    real_name,
    write_ads_log,
    write_affiliate_lines,
    write_item_snapshots,
    write_keyword_daily,
    write_keyword_settings,
    write_order_lines,
    write_order_returns,
    write_shop_health,
    write_sku_daily,
)
from juli_backend.services.privacy.payload_allowlist import allowlist_payload, ingest_endpoint

logger = logging.getLogger(__name__)

_Row = TypeVar("_Row", bound=DatasetRow)

#: Seller Centre's calendar (Shopee VN) is GMT+7.
PLATFORM_UTC_OFFSET = timedelta(hours=7)
#: A ``captured_at`` this far in the future is a broken clock, not data.
CLOCK_SKEW = timedelta(minutes=10)
MAX_REPORTED_ERRORS = 20
UPSERT_CHUNK = 500

_KEY_COLUMNS = (
    "shop_id",
    "platform",
    "dataset",
    "day",
    "item_id",
    "stream",
    "segment",
    "order_type",
)
_PERIOD_KEY_COLUMNS = (
    "shop_id",
    "platform",
    "dataset",
    "period_start",
    "period_end",
    "item_id",
    "variation_id",
    "stream",
    "segment",
    "order_type",
)
_ITEM_KEY_COLUMNS = ("shop_id", "platform", "item_id", "variation_id")
#: P100 B.1: the product list's raw status codes -> the label the Seller Centre files use.
#: Only the codes known for sure; any other value is stored as read.
_ITEM_STATUS_LABELS = {"1": "Đang hoạt động"}


def item_status_label(status: str | None) -> str | None:
    """A raw product-list status code as its label (an unknown value is kept as read)."""
    if status is None:
        return None
    return _ITEM_STATUS_LABELS.get(status.strip(), status)


#: ``name`` unless it is empty or the deleted-product placeholder (then ``None``, so the upsert's
#: ``coalesce`` keeps the name already stored); one rule with the snapshot titles (writers).
_real_name = real_name


_FLAG_KEY_COLUMNS = ("shop_id", "platform", "item_id", "period_start", "period_end", "flag")
_PROMOTION_KEY_COLUMNS = (
    "shop_id",
    "platform",
    "promo_type",
    "program_name",
    "starts_at",
    "ordinal",
    "period_start",
    "period_end",
    "order_type",
)


#: Datasets that are the Ads section's own reports: placed (or paid) orders, never confirmed.
ADS_ONLY_DATASETS = frozenset(
    {
        "ads_campaign_daily",
        "ads_campaign_period",
        "ads_keyword_period",
        "ads_keyword_daily",
        "ads_hourly",
    }
)


#: batch 7 (7-B, D366): datasets a Connector may post only from ``min_version.VERSION_0_3_39``
#: (the DVHT Shop+ keywords). Rows the export loaders post (no ``extension`` source) are not
#: gated, and an older Connector's other posts are accepted as before.
CONNECTOR_0_3_39_DATASETS = frozenset({"ads_keyword_period"})
#: batch 8 (A7): the per-programme promotion rows and the Flash Sale slots, from 0.3.40 only.
CONNECTOR_0_3_40_DATASETS = frozenset(
    {
        "promotion_programme_daily",
        "flash_sale_slot_daily",
        "flash_sale_product_daily",
        "voucher_daily",
    }
)
ADS_TYPES_VERSION_CODE = "ads_types_version"


def refuses_for_version(dataset: str, body: IngestBody) -> bool:
    """True when ``dataset`` came from a Connector older than the release that first sends it
    (0.3.39 / 0.3.40 / ``min_version.DATASET_FLOORS``), or from one naming no version."""
    if body.source != SOURCE_EXTENSION:
        return False
    if not min_version.dataset_allowed(dataset, body.source_version):
        # R0 (D473 Q1): a dataset first sent by a later release (``DATASET_FLOORS``, 0.3.43)
        return True
    if dataset in CONNECTOR_0_3_39_DATASETS:
        return not min_version.at_least(body.source_version, min_version.VERSION_0_3_39)
    if dataset in CONNECTOR_0_3_40_DATASETS:
        return not min_version.at_least(body.source_version, min_version.VERSION_0_3_40)
    return False


#: batch-1201-c C9: the Connector (0.3.37) posts the promotion programme list as a snapshot --
#: names, types and run times, no numbers -- with no order type (``promotion-map.ts``). Such a
#: post is accepted (order type ``none``); a post that carries numbers still needs one.
PROGRAMME_SNAPSHOT_DATASETS = frozenset({"promotions"})

#: TEMPORARY exception (D485, batch-1215-restructure): Connector 0.3.43 posts
#: ``ads_keyword_settings`` with ``order_type: "placed"`` (a copy-paste slip in its mapper), but
#: the dataset is a snapshot of bid / match type / state with ``has_order_type=False``. The
#: gateway accepts and ignores that value for these datasets only (it is neither stored nor
#: part of the content hash); every other ``has_order_type=False`` dataset still gets
#: ``order_type_not_allowed``. Remove this set, and ``_posted_order_type``, once no 0.3.43
#: install is left (the fixed Connector sends null). Runbook: ingest-gateway-runbook.md.
ORDER_TYPE_IGNORED_DATASETS = frozenset({"ads_keyword_settings"})


def _posted_order_type(dataset: str, order_type: str | None) -> str | None:
    """``order_type`` as the gateway counts it: ignored for ``ORDER_TYPE_IGNORED_DATASETS``."""
    return None if dataset in ORDER_TYPE_IGNORED_DATASETS else order_type


_PROGRAMME_NUMBERS = ("sales", "orders", "units", "buyers", "sales_per_buyer")


def _no_numbers(rows: list[dict[str, Any]]) -> bool:
    return all(
        isinstance(row, dict) and all(row.get(k) is None for k in _PROGRAMME_NUMBERS)
        for row in rows
    )


def _promotion_period(
    row: ShopeePromotionRow, body: IngestBody, order_type: str
) -> tuple[date, date]:
    """The key period of a programme row. A numbers-free snapshot (order type ``none``, C9) is
    keyed by the programme's own start day, so the same programme posted every day stays ONE
    row (its status and end time follow the newest capture); a results row keeps its period."""
    if order_type == ORDER_TYPE_NONE:
        day = row.starts_at.date()
        return day, day
    return body.period.start, body.period.end


class IngestRejected(Exception):
    def __init__(self, code: str, errors: list[dict[str, Any]] | None = None, status: int = 422):
        super().__init__(code)
        self.code = code
        self.errors = errors or []
        self.status = status


@dataclass(frozen=True)
class IngestResult:
    raw_payload_id: uuid.UUID
    duplicate: bool
    rows: int
    content_hash: str
    #: Codes the sender (the Ops loader) must show to a person; empty for almost every post.
    warnings: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "raw_payload_id": str(self.raw_payload_id),
            "duplicate": self.duplicate,
            "rows": self.rows,
            "content_hash": self.content_hash,
        }
        if self.warnings:
            out["warnings"] = list(self.warnings)
        return out


def platform_today(now: datetime) -> date:
    """``now`` (naive UTC) as the platform's calendar day."""
    return (now + PLATFORM_UTC_OFFSET).date()


def content_hash(platform: str, dataset: str, body: IngestBody) -> str:
    canonical = json.dumps(
        {
            "platform": platform,
            "dataset": dataset,
            "period": body.period.model_dump(mode="json"),
            "order_type": _posted_order_type(dataset, body.order_type),
            "rows": body.rows,
            # fix1 (F8): a partial read is not the same post as the complete re-read of the same
            # rows (that re-read must land and mark its day read); absent for a complete post, so
            # the hash of every complete post is unchanged. D416: nor the same post as a later
            # partial re-read (its capture time counts: ``read_days.reread_incomplete`` sees it
            # was made); a retry of the same post still has the same capture time
            **(
                {"complete": False, "captured_at": body.captured_at.isoformat()}
                if not body.is_complete
                else {}
            ),
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _errors(exc: ValidationError) -> list[dict[str, Any]]:
    return [
        {"loc": list(err.get("loc", ())), "msg": err.get("msg", ""), "type": err.get("type", "")}
        for err in exc.errors(include_url=False, include_input=False)[:MAX_REPORTED_ERRORS]
    ]


def validate_rows(spec: DatasetSpec, body: IngestBody, now: datetime) -> list[DatasetRow]:
    """The validated rows, or ``IngestRejected`` naming what is wrong."""
    if body.period.granularity != spec.granularity:
        raise IngestRejected("granularity_mismatch")
    if (
        spec.has_order_type
        and body.order_type is None
        and not (spec.name in PROGRAMME_SNAPSHOT_DATASETS and _no_numbers(body.rows))
    ):
        raise IngestRejected("order_type_required")
    posted_order_type = _posted_order_type(spec.name, body.order_type)
    if not spec.has_order_type and posted_order_type is not None:
        raise IngestRejected("order_type_not_allowed")
    if spec.name in ADS_ONLY_DATASETS and posted_order_type == "confirmed":
        # D-2: the ads reports count placed (or paid) orders; a "confirmed" label would let
        # their figures into confirmed totals.
        raise IngestRejected("ads_order_type_confirmed")
    captured = body.captured_at.astimezone(UTC).replace(tzinfo=None)
    if captured > now + CLOCK_SKEW:
        raise IngestRejected("captured_at_in_future")
    if body.period.end > platform_today(now):
        raise IngestRejected("period_in_future")
    if (body.period.end - body.period.start).days + 1 > spec.max_period_days:
        raise IngestRejected("period_too_long")
    rows: list[DatasetRow] = []
    problems: list[dict[str, Any]] = []
    for index, raw in enumerate(body.rows):
        try:
            rows.append(spec.row_model.model_validate(raw))
        except ValidationError as exc:
            problems.extend({**err, "loc": ["rows", index, *err["loc"]]} for err in _errors(exc))
        if len(problems) >= MAX_REPORTED_ERRORS:
            raise IngestRejected("invalid_rows", problems[:MAX_REPORTED_ERRORS])
    if problems:
        raise IngestRejected("invalid_rows", problems)
    seen: set[tuple[Any, ...]] = set()
    for index, row in enumerate(rows):
        if isinstance(row, RowBase) and not body.period.start <= row.date <= body.period.end:
            problems.append(
                {
                    "loc": ["rows", index, "date"],
                    "msg": "date outside period",
                    "type": "date_outside_period",
                }
            )
        key = row.key()
        if key in seen:
            problems.append(
                {"loc": ["rows", index], "msg": "duplicate row key", "type": "duplicate_row_key"}
            )
        seen.add(key)
        if len(problems) >= MAX_REPORTED_ERRORS:
            break
    if problems:
        raise IngestRejected("invalid_rows", problems)
    return rows


def _insert(session: AsyncSession) -> Any:
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        return pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    return sqlite_insert


async def insert_raw_captures(
    session: AsyncSession, rows: Sequence[Mapping[str, Any]], *, chunk: int
) -> None:
    """Insert API captures (``tiktok_canonical.record_captures``) in chunks of ``chunk``; a row
    whose ``(shop_id, content_hash)`` is already stored is skipped, so a concurrent identical
    capture resolves to the first row. The gateway is the one writer of ``ingest_raw_payloads``
    (w5-r5 t1, D708 ask 3); the caller builds the rows and reads their ids back."""
    insert = _insert(session)
    for start in range(0, len(rows), chunk):
        await session.execute(
            insert(IngestRawPayload)
            .values(list(rows[start : start + chunk]))
            .on_conflict_do_nothing(index_elements=["shop_id", "content_hash"])
        )


async def _store_raw(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    platform: str,
    dataset: str,
    body: IngestBody,
    order_type: str,
    hashed: str,
    token_id: uuid.UUID | None,
    now: datetime,
) -> tuple[uuid.UUID, bool]:
    """(raw id, duplicate). A concurrent identical post resolves to the first row."""
    insert = _insert(session)
    raw_id = uuid.uuid4()
    stmt = (
        insert(IngestRawPayload)
        .values(
            id=raw_id,
            shop_id=shop_id,
            platform=platform,
            dataset=dataset,
            source=body.source,
            source_version=body.source_version,
            captured_at=body.captured_at.astimezone(UTC).replace(tzinfo=None),
            received_at=now,
            period_start=body.period.start,
            period_end=body.period.end,
            granularity=body.period.granularity,
            order_type=order_type,
            content_hash=hashed,
            row_count=len(body.rows),
            token_id=token_id,
            payload=_raw_copy(platform, dataset, body),
        )
        .on_conflict_do_nothing(index_elements=["shop_id", "content_hash"])
        .returning(IngestRawPayload.id)
    )
    inserted = (await session.execute(stmt)).scalar_one_or_none()
    if inserted is not None:
        return inserted, False
    existing = (
        await session.execute(
            select(IngestRawPayload.id).where(
                IngestRawPayload.shop_id == shop_id, IngestRawPayload.content_hash == hashed
            )
        )
    ).scalar_one()
    return existing, True


async def _advance_settled_read(
    session: AsyncSession,
    raw_id: uuid.UUID,
    platform: str,
    dataset: str,
    body: IngestBody,
    now: datetime,
) -> bool:
    """batch 8 (G1): a duplicate Connector post of a settling dataset (the A4 closed-day rule,
    ``read_days.SETTLING_DATASETS``) moves ``captured_at`` forward on its raw payload and on the
    rows that still come from it. Only the stamp moves: no value is written twice, and a row a
    later different post owns is left alone.

    CONN-0354 (verify-r2 M1): a duplicate from a NEWER Connector also moves those rows'
    ``source_version`` forward: the newer Connector re-read and confirmed the same values
    (``read_days.one_day_totals_days`` then counts the day as re-read). Never backwards; the raw
    payload keeps its own version. Precedence (``rank_guard``) reads ``source_rank`` and
    ``captured_at``, not ``source_version``.

    D713 (GAP-unknown-overview-reread): returns whether a version moved forward. The stamp can
    turn an untrusted shop totals day (``read_days.untrusted_overview_days``) trusted, so the
    caller marks the post as changed and its days are rebuilt in gold.

    GAP-inputs-change-time: the version move is a stored change, so it stamps ``updated_at`` with
    the post's write time ``now`` (D416's stamp); the captured_at move alone changes no value."""
    if body.source != SOURCE_EXTENSION or dataset not in SETTLING_DATASETS:
        return False
    captured = body.captured_at.astimezone(UTC).replace(tzinfo=None)
    await session.execute(
        update(IngestRawPayload)
        .where(IngestRawPayload.id == raw_id, IngestRawPayload.captured_at < captured)
        .values(captured_at=captured)
    )
    await session.execute(
        update(PlatformDailyMetric)
        .where(
            PlatformDailyMetric.raw_payload_id == raw_id,
            PlatformDailyMetric.platform == platform,
            PlatformDailyMetric.dataset == dataset,
            PlatformDailyMetric.captured_at < captured,
        )
        .values(captured_at=captured)
    )
    newer = min_version.parse(body.source_version)
    owned = await session.execute(
        select(PlatformDailyMetric.source_version)
        .where(
            PlatformDailyMetric.raw_payload_id == raw_id,
            PlatformDailyMetric.platform == platform,
            PlatformDailyMetric.dataset == dataset,
        )
        .distinct()
    )
    older = [
        version
        for (version,) in owned
        if newer is not None and (got := min_version.parse(version)) is not None and got < newer
    ]
    if not older:
        return False
    await session.execute(
        update(PlatformDailyMetric)
        .where(
            PlatformDailyMetric.raw_payload_id == raw_id,
            PlatformDailyMetric.platform == platform,
            PlatformDailyMetric.dataset == dataset,
            PlatformDailyMetric.source_version.in_(older),
        )
        .values(source_version=body.source_version, updated_at=now)
    )
    return True


def _raw_copy(platform: str, dataset: str, body: IngestBody) -> dict[str, Any]:
    """The allowlisted raw copy; a partial read (``complete=false``) says so (fix1 F8:
    ``read_days`` marks no day read from it). A complete post's copy is unchanged."""
    copy = allowlist_payload(platform, ingest_endpoint(dataset), body.model_dump(mode="json"))
    if not body.is_complete:
        copy["complete"] = False
    return copy


#: Columns that describe the post itself, not the shop: they follow the row's winning writer.
_PROVENANCE_COLUMNS = frozenset(
    (
        "source",
        "source_rank",
        "source_version",
        "mapper_version",
        "raw_payload_id",
        "captured_at",
        "updated_at",
        "confidence",
    )
)
#: platform_items: provenance plus the seen range (first/last seen widen on every read; card
#: verification reads them, no day rebuild does), so neither moves the row's change time
_ITEM_NOT_A_CHANGE = _PROVENANCE_COLUMNS | {"first_seen_on", "last_seen_on"}


async def _upsert(
    session: AsyncSession,
    model: Any,
    key_columns: tuple[str, ...],
    values: list[dict[str, Any]],
    *,
    merge_extra: bool | Callable[[Any], Any] = False,
    report_changes: bool = False,
) -> int:
    """Insert, or update the row on the same key by the composed precedence rule
    (``rank_guard.ranked_set``, owner 2026-11-18 + R7): a higher rank (API > Connector > file)
    replaces with its non-null values; at an equal rank the newer capture wins and an older one is
    ignored; a lower rank only fills NULL columns. A NULL never clears a stored value, and the
    provenance follows the winning writer.

    ``merge_extra`` (``platform_promotions``, batch-1201-c fix3 A): ``extra`` merges key by key
    (``rank_guard.merged_json_set``), and an equal-rank older post that carries keys the stored
    ``extra`` lacks adds just those keys (every other column stays). Two writers share a key --
    the programme snapshot and the combo list on the combo's start day -- and neither may erase
    the other's keys, whichever is posted first. A callable instead of ``True`` takes the
    statement's ``excluded`` and returns a per-row SQL condition: the merge rule applies only to
    the rows it holds for, the rest of the same statement keeps the plain rule (D560: the ads
    rows of a mixed-stream metrics post, one statement whatever the streams).

    ``report_changes`` (D416, ``platform_daily_metrics``): ``updated_at`` moves only when a value
    column (not provenance) changes, and the count of rows inserted or changed is returned (one
    ``RETURNING``, no extra query). Without it the return is 0."""
    if not values:
        return 0
    changed = 0
    insert = _insert(session)
    dialect = session.get_bind().dialect.name
    table = model.__table__
    for start in range(0, len(values), UPSERT_CHUNK):
        stmt = insert(model).values(values[start : start + UPSERT_CHUNK])
        mutable = [
            column
            for column in values[0]
            if column not in key_columns and column not in ("id", "created_at")
        ]
        set_ = with_change_time(
            table,
            ranked_set(table, stmt.excluded, mutable, _PROVENANCE_COLUMNS),
            _PROVENANCE_COLUMNS,
            bumped=stmt.excluded.updated_at,
        )
        where = ranked_where(table, stmt.excluded)
        if merge_extra is not False and "extra" in mutable:
            merging = true() if merge_extra is True else merge_extra(stmt.excluded)
            older = and_(merging, equal_rank_older(table, stmt.excluded))
            set_ = {column: case((older, table.c[column]), else_=v) for column, v in set_.items()}
            merged = merged_json_set(
                table, stmt.excluded, "extra", dialect, wins=writer_wins(table, stmt.excluded)
            )
            set_["extra"] = case((merging, merged), else_=set_["extra"])
            where = or_(
                where, and_(merging, json_adds_keys(table, stmt.excluded, "extra", dialect))
            )
            # the change time over the FINAL values (the merge rewrote them); the post's own
            # stamp, so the change count below reads it back
            set_ = with_change_time(
                table,
                set_,
                _PROVENANCE_COLUMNS,
                bumped=stmt.excluded.updated_at,
                merged_json=("extra",),
                dialect=dialect,
            )
        reporting = report_changes and "updated_at" in set_
        if reporting:
            figures = [column for column in mutable if column not in _PROVENANCE_COLUMNS]
            differs = or_(
                false(), *(table.c[column].is_distinct_from(set_[column]) for column in figures)
            )
            set_["updated_at"] = case((differs, set_["updated_at"]), else_=table.c.updated_at)
        upsert = stmt.on_conflict_do_update(
            index_elements=list(key_columns), set_=set_, where=where
        )
        if not reporting:
            await session.execute(upsert)
            continue
        stamp = values[start]["updated_at"]
        result = await session.execute(upsert.returning(table.c.updated_at))
        changed += sum(1 for (updated,) in result if updated == stamp)
    return changed


async def _upsert_metrics(session: AsyncSession, values: list[dict[str, Any]]) -> int:
    """The rows inserted or changed (D416: an identical re-read changes none).

    ``extra`` merges key by key on EVERY stream (``merge_extra``; t6a, S1 ruling 2026-12-30,
    owner rule 2026-12-28): a key the post does not state is "not stated", so the stored figure
    stays -- never a wipe, never 0. D560 (SAPI-R2) introduced it for the ads stream (the Shopee
    API posts counts and money only and must not erase the Connector's cpc / budget); the 0.3.46
    shop_overview post that lacked ``cancelled_*`` showed every stream needs it. One conflict
    count and one upsert per post (G-SPEED)."""
    return await _upsert_ranked(
        session,
        PlatformDailyMetric,
        _KEY_COLUMNS,
        values,
        merge_extra=True,
        report_changes=True,
    )


async def _upsert_ranked(
    session: AsyncSession,
    model: Any,
    key_columns: tuple[str, ...],
    values: list[dict[str, Any]],
    *,
    merge_extra: bool | Callable[[Any], Any] = False,
    report_changes: bool = False,
) -> int:
    """``_upsert`` for the metric tables, after counting the keys another source already holds
    (the Connector outranks a file, ``SOURCE_RANK``; the counts go to one log line)."""
    if values:
        found = await count_source_conflicts(session, model, key_columns, values)
        log_source_conflicts(values[0]["shop_id"], values[0]["dataset"], values[0]["source"], found)
    return await _upsert(
        session,
        model,
        key_columns,
        values,
        merge_extra=merge_extra,
        report_changes=report_changes,
    )


async def _upsert_items(
    session: AsyncSession, values: list[dict[str, Any]], *, names_win: bool = False
) -> None:
    """``platform_items``: names / SKU / status from the newest post; the seen range widens.
    ``names_win`` (the product list, ``item_catalog``): its names replace stored ones whatever
    the stored row's rank."""
    if not values:
        return
    insert = _insert(session)
    table = PlatformItem.__table__
    postgres = session.get_bind().dialect.name == "postgresql"
    least, greatest = (func.least, func.greatest) if postgres else (func.min, func.max)
    for start in range(0, len(values), UPSERT_CHUNK):
        stmt = insert(PlatformItem).values(values[start : start + UPSERT_CHUNK])
        updated: dict[str, Any] = {
            column: func.coalesce(stmt.excluded[column], table.c[column])
            for column in ("name", "variation_name", "seller_sku", "status")
        }
        updated.update(
            {
                column: stmt.excluded[column]
                for column in (
                    "source",
                    "source_rank",
                    "source_version",
                    "mapper_version",
                    "raw_payload_id",
                    "captured_at",
                    "updated_at",
                )
            }
        )
        updated["first_seen_on"] = least(table.c.first_seen_on, stmt.excluded.first_seen_on)
        updated["last_seen_on"] = greatest(table.c.last_seen_on, stmt.excluded.last_seen_on)
        # GAP-inputs-change-time: updated_at moves only when a stored value changes; the seen
        # range widens on every read and no day rebuild reads it, so it is not a change
        updated = with_change_time(
            table, updated, _ITEM_NOT_A_CHANGE, bumped=stmt.excluded.updated_at
        )
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=list(_ITEM_KEY_COLUMNS),
                set_=updated,
                where=newer_wins_where(table, stmt.excluded),
            )
        )
        if names_win:
            # P100 B.1: the product list names the product -- its newest name replaces one a
            # higher-ranked file wrote (the rest of the row keeps its ranking)
            named = insert(PlatformItem).values(values[start : start + UPSERT_CHUNK])
            await session.execute(
                named.on_conflict_do_update(
                    index_elements=list(_ITEM_KEY_COLUMNS),
                    set_=with_change_time(
                        table,
                        {
                            **{
                                column: func.coalesce(named.excluded[column], table.c[column])
                                for column in ("name", "variation_name")
                            },
                            "updated_at": named.excluded.updated_at,
                        },
                        _ITEM_NOT_A_CHANGE,
                        bumped=named.excluded.updated_at,
                    ),
                )
            )


async def _record_status(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    platform: str,
    dataset: str,
    body: IngestBody,
    raw_id: uuid.UUID,
    now: datetime,
) -> None:
    insert = _insert(session)
    values = {
        "last_ingest_at": now,
        "last_captured_at": body.captured_at.astimezone(UTC).replace(tzinfo=None),
        "last_period_start": body.period.start,
        "last_period_end": body.period.end,
        "last_row_count": len(body.rows),
        "last_source": body.source,
        "last_source_version": body.source_version,
        "last_raw_payload_id": raw_id,
        "updated_at": now,
    }
    stmt = insert(IngestDatasetStatus).values(
        id=uuid.uuid4(), shop_id=shop_id, platform=platform, dataset=dataset, **values
    )
    status_table = IngestDatasetStatus.__table__
    # the other last_* fields only move forward: an older capture uploaded late changes none of
    # them (a NULL stored capture counts as older); the ingest time is always the latest ingest
    forward = not_older(status_table.c.last_captured_at, stmt.excluded.last_captured_at)
    # batch-1201-c C14 + fix1 F8: the period is the NEWEST one held: a history day read today (an
    # older period, a newer capture) never moves it backwards, and for the same newest day an
    # older capture never replaces it (a NULL stored period counts as older)
    newest = or_(
        status_table.c.last_period_end.is_(None),
        status_table.c.last_period_end < stmt.excluded.last_period_end,
        (status_table.c.last_period_end == stmt.excluded.last_period_end) & forward,
    )
    set_: dict[str, Any] = {}
    for k in values:
        if k in ("last_ingest_at", "updated_at"):
            set_[k] = stmt.excluded[k]
        elif k in ("last_period_start", "last_period_end"):
            set_[k] = case((newest, stmt.excluded[k]), else_=status_table.c[k])
        else:
            set_[k] = case((forward, stmt.excluded[k]), else_=status_table.c[k])
    await session.execute(
        stmt.on_conflict_do_update(index_elements=["shop_id", "platform", "dataset"], set_=set_)
    )


def _metric_values(
    spec: DatasetSpec,
    rows: list[DatasetRow],
    body: IngestBody,
    order_type: str,
    provenance: dict[str, Any],
) -> list[dict[str, Any]]:
    values = []
    period = spec.writes == WRITE_PERIOD
    for row in normalize_rows(spec, rows):
        value: dict[str, Any] = {
            "id": uuid.uuid4(),
            **provenance,
            "dataset": spec.name,
            "item_id": row.item_id,
            "stream": row.stream,
            "segment": row.segment,
            "order_type": order_type,
            "platform_source": row.platform_source,
            "extra": row.extra,
            "confidence": SOURCE_CONFIDENCE[body.source],
        }
        if period:
            value.update(
                period_start=body.period.start,
                period_end=body.period.end,
                variation_id=row.variation_id,
            )
        else:
            value["day"] = row.day
        # Every KPI column on every row; a None keeps the stored value (``_upsert``).
        value.update({column: row.kpis.get(column) for column in KPI_COLUMNS})
        values.append(value)
    return values


def _item_values(
    rows: list[DatasetRow], body: IngestBody, provenance: dict[str, Any]
) -> list[dict[str, Any]]:
    """One ``platform_items`` row per item / variation the period rows describe."""
    items: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        if isinstance(row, ShopeeProductPeriodRow):
            variation, name, sku, status = (
                row.variation_id,
                row.variation_name,
                row.seller_sku,
                row.variation_status if row.variation_id else row.item_status,
            )
            item_name = row.item_name
        elif isinstance(row, ShopeeItemBySourcePeriodRow):
            variation, name, sku, status = ITEM_LEVEL_VARIATION, None, None, row.item_status
            item_name = row.item_name
        elif isinstance(row, ShopeeItemCatalogRow):
            variation, name, sku, status = (
                row.variation_id,
                row.variation_name,
                row.seller_sku,
                row.status,
            )
            item_name = row.item_name
        else:
            continue
        items[(row.item_id, variation)] = {
            "id": uuid.uuid4(),
            **provenance,
            "item_id": row.item_id,
            "variation_id": variation,
            "name": _real_name(item_name),
            "variation_name": _real_name(name),
            "seller_sku": sku,
            "status": item_status_label(status),
            "first_seen_on": body.period.start,
            "last_seen_on": body.period.end,
            "extra": {},
        }
    return list(items.values())


async def _merge_current_values(
    session: AsyncSession, rows: list[DatasetRow], body: IngestBody, provenance: dict[str, Any]
) -> None:
    """Contract D (batch-1118g): the product edit page's description first line and the
    open-campaign page's commission % land in ``platform_items.extra`` with their capture time
    (``description_first_line`` / ``affiliate_commission_pct`` + ``_at``). A row that carries
    neither changes nothing; a value another post did not send is never blanked."""
    found: dict[str, dict[str, Any]] = {}
    at = body.captured_at.astimezone(UTC).replace(tzinfo=None).isoformat()
    for row in rows:
        if not isinstance(row, ShopeeItemCatalogRow) or row.variation_id:
            continue
        update = found.setdefault(row.item_id, {})
        if row.description_first_line:
            update["description_first_line"] = row.description_first_line
            update["description_first_line_at"] = at
        if row.commission_pct is not None:
            update["affiliate_commission_pct"] = float(row.commission_pct)
            update["affiliate_commission_pct_at"] = at
    found = {k: v for k, v in found.items() if v}
    if not found:
        return
    stored = await session.scalars(
        select(PlatformItem).where(
            PlatformItem.shop_id == provenance["shop_id"],
            PlatformItem.platform == provenance["platform"],
            PlatformItem.variation_id == "",
            PlatformItem.item_id.in_(list(found)),
        )
    )
    for item in stored:
        item.extra = {**(item.extra or {}), **found[item.item_id]}
    await session.flush()


def _promotion_extra(row: ShopeePromotionRow) -> dict[str, Any]:
    extra: dict[str, Any] = dict(row.extra)
    if row.sales_per_buyer is not None:
        extra["sales_per_buyer"] = float(row.sales_per_buyer)
    return extra


def _voucher_extra(row: ShopeeVoucherSettingRow) -> dict[str, Any]:
    """The voucher's numbers and flags (D16: no string reaches ``extra``; the code stays in
    the raw copy)."""
    extra: dict[str, Any] = {"voucher_id": int(row.voucher_id)}
    for name in (
        "discount_amount",
        "discount_percent",
        "max_value",
        "min_spend",
        "usage_limit",
        "current_usage",
        "distributed_count",
        "usage_limit_per_user",
        "item_count",
    ):
        value = getattr(row, name)
        if value is not None:
            extra[name] = float(value) if value != value.to_integral_value() else int(value)
    for name in ("use_type", "reward_type", "purpose", "is_seller_absorbed"):
        value = getattr(row, name)
        if value is not None:
            extra[name] = value
    return extra


def _voucher_values(
    rows: list[ShopeeVoucherSettingRow], body: IngestBody, provenance: dict[str, Any]
) -> list[dict[str, Any]]:
    """``platform_promotions`` rows for voucher settings. Twins (same name and start) get an
    ``ordinal`` by voucher id, so the key is stable between snapshots."""
    ordinals: dict[tuple[str, datetime], int] = {}
    values = []
    for row in sorted(rows, key=lambda r: int(r.voucher_id)):
        starts_at = row.starts_at.replace(tzinfo=None)
        twin = (row.program_name, starts_at)
        ordinal = ordinals.get(twin, 0)
        ordinals[twin] = ordinal + 1
        values.append(
            {
                "id": uuid.uuid4(),
                **provenance,
                "promo_type": SHOPEE_PROMO_TYPES["Voucher"],
                "program_name": row.program_name,
                "starts_at": starts_at,
                "ends_at": row.ends_at.replace(tzinfo=None) if row.ends_at else None,
                "ordinal": ordinal,
                "period_start": body.period.start,
                "period_end": body.period.end,
                "status": row.status,
                "order_type": ORDER_TYPE_NONE,
                "gmv": None,
                "orders": None,
                "units": None,
                "buyers": None,
                "extra": _voucher_extra(row),
            }
        )
    return values


def _combo_extra(row: ShopeeComboSettingRow) -> dict[str, Any]:
    """What the combo read-back compares (``readback_compare.observed_of``): the id, the tiers
    ``[{qty, value}]`` with their one ``discount_type`` (a fixed code, never seller text), the
    product count and the per-buyer limit."""

    def number(value: Decimal) -> int | float:
        return float(value) if value != value.to_integral_value() else int(value)

    extra: dict[str, Any] = {"combo_id": int(row.combo_id)}
    if row.tiers is not None and row.discount_type is not None:
        extra["discount_type"] = row.discount_type
        extra["tiers"] = [{"qty": t.qty, "value": number(t.value)} for t in row.tiers]
    if row.product_count is not None:
        extra["product_count"] = number(row.product_count)
    if row.usage_limit is not None:
        extra["usage_limit"] = number(row.usage_limit)
    return extra


def _combo_values(
    rows: list[ShopeeComboSettingRow], body: IngestBody, provenance: dict[str, Any]
) -> list[dict[str, Any]]:
    """``platform_promotions`` rows (``bundle``) for the combo list. Twins (same name and start)
    get an ``ordinal`` by combo id, so the key is stable between snapshots."""
    ordinals: dict[tuple[str, datetime], int] = {}
    values = []
    for row in sorted(rows, key=lambda r: int(r.combo_id)):
        starts_at = row.starts_at.replace(tzinfo=None)
        twin = (row.program_name, starts_at)
        ordinal = ordinals.get(twin, 0)
        ordinals[twin] = ordinal + 1
        values.append(
            {
                "id": uuid.uuid4(),
                **provenance,
                "promo_type": SHOPEE_PROMO_TYPES["Combo Khuyến Mãi"],
                "program_name": row.program_name,
                "starts_at": starts_at,
                "ends_at": row.ends_at.replace(tzinfo=None) if row.ends_at else None,
                "ordinal": ordinal,
                "period_start": body.period.start,
                "period_end": body.period.end,
                "status": row.status,
                "order_type": ORDER_TYPE_NONE,
                "gmv": None,
                "orders": None,
                "units": None,
                "buyers": None,
                "extra": _combo_extra(row),
            }
        )
    return values


def _typed(rows: list[DatasetRow], model: type[_Row]) -> list[_Row]:
    """The rows of a dataset whose writer needs its own row type (the spec made them)."""
    return [row for row in rows if isinstance(row, model)]


async def _write(
    session: AsyncSession,
    spec: DatasetSpec,
    rows: list[DatasetRow],
    body: IngestBody,
    order_type: str,
    provenance: dict[str, Any],
) -> tuple[list[str], bool]:
    """Write the rows of one post; returns the warning codes for the sender (usually none) and
    whether a stored value may have changed (D416: False only for a daily-metrics post that
    inserted or changed no row; every other writer says True)."""
    if spec.writes == WRITE_DAILY:
        values = _metric_values(spec, rows, body, order_type, provenance)
        if body.source == SOURCE_EXTENSION:
            # batch 9 (G1, D416): an all-zero capture never replaces a settled good day
            values, refused = await refused_captures(session, values)
            if refused:
                logger.info(
                    "ingest_capture_refused",
                    extra={
                        "shop_id": str(provenance["shop_id"]),
                        "dataset": spec.name,
                        "rows": refused,
                        "reason": "all_zero",
                        "raw_payload_id": str(provenance["raw_payload_id"]),
                    },
                )
        return [], await _upsert_metrics(session, values) > 0
    elif spec.writes == WRITE_PERIOD:
        # t6a: ``extra`` merges key by key on the period path too (S1 ruling 2026-12-30)
        await _upsert_ranked(
            session,
            PlatformPeriodMetric,
            _PERIOD_KEY_COLUMNS,
            _metric_values(spec, rows, body, order_type, provenance),
            merge_extra=True,
        )
        await _upsert_items(session, _item_values(rows, body, provenance))
    elif spec.writes == WRITE_ITEMS:
        await _upsert_items(
            session, _item_values(rows, body, provenance), names_win=spec.name == "item_catalog"
        )
        if spec.name == "item_catalog":
            await _merge_current_values(session, rows, body, provenance)
    elif spec.writes == WRITE_FLAGS:
        flags = [
            {
                "id": uuid.uuid4(),
                **provenance,
                "item_id": row.item_id,
                "period_start": body.period.start,
                "period_end": body.period.end,
                "flag": row.flag,
                "extra": dict(row.extra),
            }
            for row in rows
            if isinstance(row, ShopeeProductFlagRow)
        ]
        # t6a: a later flag post never erases an ``extra`` key it does not state
        await _upsert(session, PlatformProductFlag, _FLAG_KEY_COLUMNS, flags, merge_extra=True)
    elif spec.writes == WRITE_PROMOTIONS:
        promotions = [
            {
                "id": uuid.uuid4(),
                **provenance,
                "promo_type": SHOPEE_PROMO_TYPES[row.promo_type],
                "program_name": row.program_name,
                "starts_at": row.starts_at.replace(tzinfo=None),
                "ends_at": row.ends_at.replace(tzinfo=None) if row.ends_at else None,
                "ordinal": row.ordinal,
                "period_start": _promotion_period(row, body, order_type)[0],
                "period_end": _promotion_period(row, body, order_type)[1],
                "status": row.status,
                "order_type": order_type,
                "gmv": row.sales,
                "orders": row.orders,
                "units": row.units,
                "buyers": row.buyers,
                "extra": _promotion_extra(row),
            }
            for row in rows
            if isinstance(row, ShopeePromotionRow)
        ]
        promotions += _voucher_values(
            [row for row in rows if isinstance(row, ShopeeVoucherSettingRow)], body, provenance
        )
        promotions += _combo_values(_typed(rows, ShopeeComboSettingRow), body, provenance)
        await _upsert(
            session, PlatformPromotion, _PROMOTION_KEY_COLUMNS, promotions, merge_extra=True
        )
    elif spec.writes == WRITE_ORDER_LINES:
        await write_order_lines(session, _typed(rows, ShopeeOrderLineRow), body, provenance)
    elif spec.writes == WRITE_ORDER_RETURNS:
        await write_order_returns(session, _typed(rows, ShopeeOrderReturnRow), body, provenance)
    elif spec.writes == WRITE_ORDER_INCOME:
        income = await write_order_income(
            session, _typed(rows, ShopeeOrderIncomeRow), body, provenance
        )
        return income, True
    elif spec.writes == WRITE_AFFILIATE_LINES:
        match = await write_affiliate_lines(
            session, _typed(rows, ShopeeAffiliateOrderLineRow), body, provenance
        )
        logger.info(
            "affiliate_lines_matched",
            extra={
                "shop_id": str(provenance["shop_id"]),
                "matched": match.matched,
                "unmatched": match.unmatched,
                "invalid": match.invalid,
            },
        )
    elif spec.writes == WRITE_ADS_LOG:
        await write_ads_log(session, _typed(rows, ShopeeAdsChangeLogRow), body, provenance)
    elif spec.writes == WRITE_ITEM_SNAPSHOTS:
        await write_item_snapshots(session, _typed(rows, ShopeeItemSnapshotRow), body, provenance)
    elif spec.writes == WRITE_SHOP_HEALTH:
        await write_shop_health(session, _typed(rows, ShopeeShopHealthDailyRow), body, provenance)
    elif spec.writes == WRITE_MARKET_SEARCH:
        await market_search.write_market_search(
            session, _typed(rows, ShopeeMarketSearchRow), body, provenance
        )
    elif spec.writes in (WRITE_SC_TOP_KEYWORDS, WRITE_SC_COMPETING):
        # SCA-B1: the Seller Centre advisor tables and their read log (one writer file)
        await sc_advisor.write_post(session, spec.name, rows, body, provenance)
    elif spec.writes == WRITE_SKU_DAILY:
        await write_sku_daily(session, _typed(rows, ShopeeSkuPerformanceRow), provenance)
    elif spec.writes == WRITE_KEYWORD_DAILY:
        await write_keyword_daily(session, _typed(rows, ShopeeAdsKeywordDailyRow), provenance)
    elif spec.writes == WRITE_KEYWORD_SETTINGS:
        await write_keyword_settings(session, _typed(rows, ShopeeAdsKeywordSettingRow), provenance)
    else:
        raise ValueError(f"unknown write target {spec.writes}")
    return [], True


def _order_refs(rows: list[DatasetRow]) -> list[str]:
    """The orders a post wrote (every row model that names an ``order_ref``: settlements, order
    lines, affiliate order lines); none for a dataset of days or periods."""
    found = (getattr(row, "order_ref", None) for row in rows)
    return sorted({ref for ref in found if isinstance(ref, str)})


def _ingested_event(
    spec: DatasetSpec,
    rows: list[DatasetRow],
    body: IngestBody,
    *,
    shop_id: uuid.UUID,
    platform: str,
    raw_id: uuid.UUID,
    changed: bool,
    duplicate: bool,
) -> events.ShopIngested:
    """The ``shop.ingested`` event of one stored post (pure). The ids to verify and the stock
    read are those of a post that was written (not a duplicate), as before ETL-R2."""
    written = not duplicate
    item_ids: list[str] = []
    voucher_ids: list[str] = []
    if written and spec.name == "item_catalog":
        item_ids = [r.item_id for r in rows if isinstance(r, ShopeeItemCatalogRow)]
    if written and spec.writes == WRITE_PROMOTIONS:
        voucher_ids = [str(r.voucher_id) for r in rows if isinstance(r, ShopeeVoucherSettingRow)]
    return events.ShopIngested(
        shop_id=shop_id,
        platform=platform,
        dataset=spec.name,
        start=body.period.start,
        end=body.period.end,
        changed=changed,
        # tag 4: the days of the orders written, not only the payload period
        order_refs=tuple(_order_refs(rows)) if changed else (),
        raw_payload_id=raw_id,
        captured_at=body.captured_at.astimezone(UTC),
        connector_read=(
            body.source == SOURCE_EXTENSION
            and can(platform, "read_orders").route is Route.connector
        ),
        item_ids=tuple(item_ids),
        voucher_ids=tuple(voucher_ids),
        stock_snapshot=written and spec.writes == WRITE_ITEM_SNAPSHOTS,
    )


async def ingest(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    platform: str,
    dataset: str,
    body: IngestBody,
    token_id: uuid.UUID | None,
    now: datetime,
) -> IngestResult:
    try:
        await require_consent(session, shop_id, "service")
    except ConsentRequired:
        raise IngestRejected("consent_required", status=403) from None
    spec = dataset_spec(platform, dataset)
    if spec is None:
        raise IngestRejected("unknown_dataset", status=404)
    rows = validate_rows(spec, body, now)
    if refuses_for_version(dataset, body):
        # A plain 403, like the market gate: the Connector drops this post and goes on.
        raise IngestRejected(ADS_TYPES_VERSION_CODE, status=403)
    order_type = effective_order_type(spec, body.order_type)
    if spec.writes in (WRITE_SC_TOP_KEYWORDS, WRITE_SC_COMPETING):
        # SCA-B1: the whole-post rules (read day, marker rows, 3 x 30 / 5 per product). No
        # ``market.enabled`` gate: every connected Shopee shop (D567).
        problem = sc_advisor.check_post(spec.name, rows, body)
        if problem is not None:
            raise IngestRejected(problem.code, problem.errors)
    if spec.writes == WRITE_MARKET_SEARCH:
        if not market_search.enabled(shop_id):
            raise IngestRejected("market_search_disabled", status=403)
        # batch-1201-c M1: judged by the version that read the page (a queued post keeps it).
        # A plain 403: the Connector drops this post and goes on with its run.
        if body.source == SOURCE_EXTENSION and not market_search.reads_market(body.source_version):
            raise IngestRejected("market_search_version", status=403)
        # fix1 (F7): the seeds' automatic roles are stored here, on a path that commits; the read
        # paths only compute them. D582: this upward import stays (one baseline entry in
        # .importlinter.layers.ini); ETL-R5 moves it.
        from juli_backend.services.shop_keywords import roles

        await roles.assign_missing(session, shop_id, platform, now=now)
        typed = _typed(rows, ShopeeMarketSearchRow) if rows else []
        # ETL-I2 category half: a category page (no keyword) is judged on its category instead
        pages = [r for r in typed if r.capture_kind == "category"]
        allowed = await market_search.allowed_keywords(session, shop_id)
        unknown = sorted({r.keyword for r in typed if r.keyword is not None})
        bad = [k for k in unknown if market_search.fold(k) not in allowed]
        if bad:
            raise IngestRejected(
                "market_keyword_unknown",
                [{"loc": ["rows", "keyword"], "msg": "keyword is not one of the shop's seeds"}],
            )
        if pages:
            if body.source == SOURCE_EXTENSION and not market_search.reads_categories(
                body.source_version
            ):
                raise IngestRejected("market_search_version", status=403)
            own = await market_search.own_leaf_categories(session, shop_id)
            if any(r.category_id not in own for r in pages):
                raise IngestRejected(
                    "market_category_unknown",
                    [
                        {
                            "loc": ["rows", "category_id"],
                            "msg": "category is not one of the shop's own leaf categories",
                        }
                    ],
                )

    status = (
        await session.execute(
            select(IngestDatasetStatus).where(
                IngestDatasetStatus.shop_id == shop_id,
                IngestDatasetStatus.platform == platform,
                IngestDatasetStatus.dataset == dataset,
            )
        )
    ).scalar_one_or_none()
    if (
        status is not None
        and status.drift_state == DRIFT_DRIFT
        and status.drift_source_version == body.source_version
    ):
        raise IngestRejected("dataset_in_drift", status=409)

    hashed = content_hash(platform, dataset, body)
    raw_id, duplicate = await _store_raw(
        session,
        shop_id=shop_id,
        platform=platform,
        dataset=dataset,
        body=body,
        order_type=order_type,
        hashed=hashed,
        token_id=token_id,
        now=now,
    )
    warnings: list[str] = []
    #: D416 (read speed): the cache counter moves only when a stored value changed
    changed = False
    provenance: dict[str, Any] = {
        "shop_id": shop_id,
        "platform": platform,
        "source": body.source,
        "source_rank": SOURCE_RANK[body.source],
        "source_version": body.source_version,
        "mapper_version": MAPPER_VERSION,
        "raw_payload_id": raw_id,
        "captured_at": body.captured_at.astimezone(UTC).replace(tzinfo=None),
        "updated_at": now,
    }
    if duplicate:
        # batch 8 (G1): a later identical read still counts as read at its own time, so a settled
        # re-read of an unchanged closed day closes its A4 hole (nothing else is written).
        # D713: a newer Connector's stamp counts as a change, so the stamped days are rebuilt
        changed = await _advance_settled_read(session, raw_id, platform, dataset, body, now)
        if spec.writes == WRITE_ITEM_SNAPSHOTS and body.source == SOURCE_API:
            # Q269 (b) / H1 / L4: the dropped API read confirms the API snapshots its rows state,
            # and writes the rows whose latest snapshot a lower-ranked read moved
            changed = (
                await apply_duplicate_api_read(
                    session, _typed(rows, ShopeeItemSnapshotRow), body, provenance
                )
                > 0
            )
    if not duplicate:
        warnings, changed = await _write(session, spec, rows, body, order_type, provenance)
    if status is not None:
        clear_superseded_drift(status, body.source_version, now)
    await _record_status(
        session,
        shop_id=shop_id,
        platform=platform,
        dataset=dataset,
        body=body,
        raw_id=raw_id,
        now=now,
    )
    # ETL-R2: ingest calls no level above it. The committed post emits ``shop.ingested``; the
    # shop's job chain then records the stock read, verifies the executions that target what was
    # read back, unblocks the Connector's waiting readers (a duplicate too: the read succeeded)
    # and rebuilds the gold days of a post that changed a stored value (D416).
    events.emit(
        session,
        _ingested_event(
            spec,
            rows,
            body,
            shop_id=shop_id,
            platform=platform,
            raw_id=raw_id,
            changed=changed,
            duplicate=duplicate,
        ),
    )
    logger.info(
        "ingest_accepted",
        extra={
            "shop_id": str(shop_id),
            "platform": platform,
            "dataset": dataset,
            "source": body.source,
            "source_version": body.source_version,
            "order_type": order_type,
            "period_start": body.period.start.isoformat(),
            "period_end": body.period.end.isoformat(),
            "rows": len(rows),
            "complete": body.is_complete,
            "duplicate": duplicate,
            "content_hash": hashed[:16],
            "token_id": str(token_id) if token_id else None,
            "raw_payload_id": str(raw_id),
        },
    )
    return IngestResult(
        raw_payload_id=raw_id,
        duplicate=duplicate,
        rows=len(rows),
        content_hash=hashed,
        warnings=tuple(warnings),
    )


# --- t6a: re-apply the ``extra`` keys a later post wiped (the re-derive job's write step) ---


@dataclass
class ExtraReapplied:
    """What :func:`reapply_missing_extra` restored (or, ``apply=False``, would) from a batch of
    raw payloads: the posted values (key columns, provenance, KPIs None, only the missing keys in
    ``extra``; a daily value has ``day``), and the raws an older schema wrote (nothing to read)."""

    values: list[dict[str, Any]] = field(default_factory=list)
    skipped_raw: int = 0


async def metric_raw_ids(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    platform: str,
    datasets: frozenset[str],
    since: datetime,
) -> list[uuid.UUID]:
    """t6a: the shop's raw payloads of ``datasets`` received since ``since``, in the order the
    re-derive reads them: the highest rank first, then the newest capture (verifier LOW-1), so a
    missing key takes the figure of the best-ranked, latest raw that states it."""
    rank = case(
        *[(IngestRawPayload.source == source, value) for source, value in SOURCE_RANK.items()],
        else_=0,
    )
    stmt = (
        select(IngestRawPayload.id)
        .where(
            IngestRawPayload.shop_id == shop_id,
            IngestRawPayload.platform == platform,
            IngestRawPayload.dataset.in_(sorted(datasets)),
            IngestRawPayload.received_at >= since,
        )
        .order_by(rank.desc(), IngestRawPayload.captured_at.desc(), IngestRawPayload.id)
    )
    return list((await session.execute(stmt)).scalars())


def _never_wins(stored: Any, value: dict[str, Any]) -> bool:
    """The raw row would not be the row's winning writer: a lower rank, or the same rank with a
    strictly older capture (coordinator 2026-12-30). The stored rank is read as the SQL reads it
    (``effective_rank`` / ``rank_guard.stored_rank``, verifier LOW-2)."""
    held = effective_rank(stored.source, stored.source_rank or 0)
    if value["source_rank"] < held:
        return True
    return value["source_rank"] == held and value["captured_at"] < stored.captured_at


async def _stored_extra(
    session: AsyncSession, model: Any, columns: tuple[str, ...], values: list[dict[str, Any]]
) -> dict[tuple[Any, ...], Any]:
    """The stored rows on the values' keys (one read per raw payload)."""
    first = values[0]
    table = model.__table__
    stmt = select(
        *(table.c[c] for c in columns),
        table.c.extra,
        table.c.source,
        table.c.source_rank,
        table.c.captured_at,
    ).where(
        table.c.shop_id == first["shop_id"],
        table.c.platform == first["platform"],
        table.c.dataset == first["dataset"],
    )
    if model is PlatformDailyMetric:
        stmt = stmt.where(table.c.day.in_({v["day"] for v in values}))
    else:
        stmt = stmt.where(
            table.c.period_start == first["period_start"],
            table.c.period_end == first["period_end"],
        )
    rows = (await session.execute(stmt)).all()
    return {tuple(getattr(r, c) for c in columns): r for r in rows}


def _missing_extra(
    stored: dict[tuple[Any, ...], Any],
    columns: tuple[str, ...],
    values: list[dict[str, Any]],
    keep_key: Callable[[str], bool],
    claimed: dict[tuple[Any, ...], set[str]],
) -> list[dict[str, Any]]:
    """Each raw value cut to the ``keep_key`` keys its stored row lacks (KPIs None), when the raw
    never wins. A key the stored ``extra`` holds, an explicit null included, is stated: never
    touched. ``claimed``: the keys an earlier raw of this run already restores (a dry run writes
    nothing, so it must not count a key twice)."""
    out = []
    for value in values:
        key = tuple(value[c] for c in columns)
        row = stored.get(key)
        if row is None or not _never_wins(row, value):
            continue
        held = set(row.extra or {}) | claimed.get(key, set())
        missing = {k: v for k, v in (value["extra"] or {}).items() if k not in held and keep_key(k)}
        if missing:
            claimed.setdefault(key, set()).update(missing)
            out.append({**value, **dict.fromkeys(KPI_COLUMNS), "extra": missing})
    return out


def _raw_provenance(raw: IngestRawPayload, body: IngestBody) -> dict[str, Any]:
    return {
        "shop_id": raw.shop_id,
        "platform": raw.platform,
        "source": body.source,
        "source_rank": SOURCE_RANK[body.source],
        "source_version": body.source_version,
        "mapper_version": MAPPER_VERSION,
        "raw_payload_id": raw.id,
        "captured_at": body.captured_at.astimezone(UTC).replace(tzinfo=None),
        "updated_at": datetime.now(UTC).replace(tzinfo=None),
    }


async def reapply_missing_extra(
    session: AsyncSession,
    raw_ids: Sequence[uuid.UUID],
    *,
    keep_key: Callable[[str], bool],
    claimed: dict[tuple[Any, ...], set[str]],
    apply: bool,
) -> ExtraReapplied:
    """t6a (S1 ruling 2026-12-30): re-read the metric raw payloads ``raw_ids`` (in that order) and
    put back, on their stored rows, the ``extra`` keys (``keep_key``) the rows lack, through this
    module's own upsert (``merge_extra``), so the rank rules hold: only a raw that never wins is
    re-applied, its post carries no KPI value and only the missing keys, and every provenance and
    KPI column stays the stored row's. The raw is never edited.

    The gateway's write guards run as on a post: a Connector capture the all-zero rule refuses
    (``read_days.refused_captures``) is never re-applied (verifier MED-1). ``apply=False`` reads
    only (the dry run)."""
    out = ExtraReapplied()
    loaded = await session.execute(
        select(IngestRawPayload).where(IngestRawPayload.id.in_(list(raw_ids)))
    )
    raws = {raw.id: raw for raw in loaded.scalars()}
    for raw_id in raw_ids:
        raw = raws.get(raw_id)
        spec = None if raw is None else dataset_spec(raw.platform, raw.dataset)
        if raw is None or spec is None or spec.writes not in (WRITE_DAILY, WRITE_PERIOD):
            continue
        try:
            body = IngestBody.model_validate(raw.payload)
            rows = validate_rows(spec, body, raw.received_at)
        except (ValidationError, IngestRejected):
            out.skipped_raw += 1  # a raw an older schema wrote: nothing to re-apply from it
            continue
        order_type = effective_order_type(spec, body.order_type)
        values = _metric_values(spec, rows, body, order_type, _raw_provenance(raw, body))
        daily = spec.writes == WRITE_DAILY
        if daily and body.source == SOURCE_EXTENSION:
            values, _refused = await refused_captures(session, values)
        if not values:
            continue
        model = PlatformDailyMetric if daily else PlatformPeriodMetric
        columns = _KEY_COLUMNS if daily else _PERIOD_KEY_COLUMNS
        stored = await _stored_extra(session, model, columns, values)
        restore = _missing_extra(stored, columns, values, keep_key, claimed)
        if not restore:
            continue
        out.values.extend(restore)
        if apply:
            await _upsert(session, model, columns, restore, merge_extra=True)
    return out
