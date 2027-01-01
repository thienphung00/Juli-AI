"""Writers of the P90 step 2 datasets: one function per table (migration 113 / 112).

Called by ``gateway._write`` inside the shop's tenant scope; nothing here commits.

- ``order_lines`` -> ``order_lines`` (``shopee_order_lines`` until migration 134): upsert on
  (shop, platform, order_ref, line_no). A later export of the same order moves its status and
  fills fees; a NULL fee or time never erases a value already stored. The export names a product
  by SKU only, so ``item_id`` is resolved from ``platform_items.seller_sku`` when the catalogue
  knows it, else it is ``sku:<sku>``. The status is stored in the canonical vocabulary
  (:func:`canonical_status`).
- ``affiliate_order_lines`` -> ``affiliate_lines`` (migration 122, P96; renamed by 134): every
  report line is upserted there on (shop, platform, order_ref, line_no, item_id, variation_id),
  so the KOL tab fills without the order export. It also MARKS the order export's matching
  ``order_lines``
  row (``affiliate``, ``commission`` from ``Chi phí(₫)`` (``affiliate_commission``), the KOL
  columns of migration 118, ``traffic_source``) and never creates one there: the export owns that
  line. A line the export does not hold yet is counted unmatched, and is still stored.
- ``ads_change_log`` and ``shop_health_daily``: append-only, ``ON CONFLICT DO NOTHING``.
- ``item_snapshot`` -> ``platform_item_snapshots``: a row is inserted only when a tracked field
  changed since the item's latest snapshot (the 112 rule lives here; SQL cannot express it).

Times (migration 134, Q-T5-4): the canonical tables are ``timestamptz``. An order time the
Connector or a file sends naive is Vietnam local (:func:`models.shopee_profit.as_vn`), an aware
one is kept, and ``day`` is its GMT+7 day. The tables outside T5 keep naive UTC (``_naive``).
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.ingest import SOURCE_API, SOURCE_RANK, IngestRawPayload, effective_rank
from juli_backend.models.platform_data import ITEM_LEVEL_VARIATION, PlatformItem
from juli_backend.models.shopee_profit import (
    ORDER_LINE_STATUSES,
    AdsChangeLog,
    PlatformItemSnapshot,
    ProductImageAsset,
    ShopeeAffiliateLine,
    ShopeeOrderLine,
    ShopHealthDaily,
    as_vn,
    vn_day,
)
from juli_backend.services.ingest.affiliate_commission import seller_commission
from juli_backend.services.ingest.combo_discount_check import log_combo_discount_mismatches
from juli_backend.services.ingest.combo_parent import EARLY, keep_named_combos
from juli_backend.services.ingest.income import VOUCHER_SPLIT_SOURCES, resplit_order_vouchers
from juli_backend.services.ingest.item_ids import UNMAPPED_ITEM, UNRESOLVED_PREFIX
from juli_backend.services.ingest.kol_key import kol_key
from juli_backend.services.ingest.min_version import at_least
from juli_backend.services.ingest.precedence import count_gap_fills, log_gap_fills
from juli_backend.services.ingest.rank_guard import (
    excluded_payload_captured_at,
    merged_json_set,
    payload_captured_at,
    ranked_set,
    ranked_where,
    stored_rank,
    with_change_time,
    writer_wins,
)
from juli_backend.services.ingest.schemas import (
    IngestBody,
    ShopeeAdsChangeLogRow,
    ShopeeAdsKeywordDailyRow,
    ShopeeAdsKeywordSettingRow,
    ShopeeAffiliateOrderLineRow,
    ShopeeItemSnapshotRow,
    ShopeeOrderLineRow,
    ShopeeOrderReturnRow,
    ShopeeShopHealthDailyRow,
    ShopeeSkuPerformanceRow,
)
from juli_backend.services.shopee_profit.as_of_store import recompute_as_of_prices

logger = logging.getLogger(__name__)

CHUNK = 400
MAX_ITEM_ID = 64


@dataclass(frozen=True)
class AffiliateMatch:
    matched: int
    unmatched: int
    invalid: int


def _naive(value: datetime | None) -> datetime | None:
    """Naive UTC, for the tables outside T5 (ads log, snapshots); never an order time."""
    if value is None:
        return None
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


def _rank(provenance: dict[str, Any]) -> int:
    """The writer's precedence (``SOURCE_RANK``): the gateway's, else the source's own."""
    rank = provenance.get("source_rank")
    return int(rank) if rank is not None else SOURCE_RANK.get(provenance["source"], 0)


#: Columns that describe the post, not the order: they follow the row's highest-ranked writer.
_PROVENANCE = frozenset(("source", "source_rank", "source_version", "raw_payload_id", "updated_at"))
_LINE_KEY = ("shop_id", "platform", "order_ref", "line_no")
_AFFILIATE_KEY = ("shop_id", "platform", "order_ref", "line_no", "item_id", "variation_id")


def _ranked_set(stmt: Any, table: Any, columns: Iterable[str]) -> dict[str, Any]:
    """The upsert SET of a line table (``rank_guard.ranked_set``, owner 2026-11-18 + R7): a higher
    rank replaces with its non-null values, an equal rank with a newer capture too, a lower rank
    (a file under the Connector) only fills NULL columns; the provenance follows the winner. The
    line tables keep no capture time: both sides compare their raw payloads'."""
    out = ranked_set(
        table,
        stmt.excluded,
        columns,
        _PROVENANCE,
        stored_captured=payload_captured_at(table),
        incoming_captured=excluded_payload_captured_at(),
    )
    out = _keep_forward_status(stmt, table, out)
    out = _keep_split_vouchers(stmt, table, _fill_unresolved_item(stmt, table, out))
    # the change time compares the FINAL stored values (the guards above rewrite some)
    return with_change_time(table, out, _PROVENANCE)


def _keep_forward_status(stmt: Any, table: Any, out: dict[str, Any]) -> dict[str, Any]:
    """T8 round 3 (owner #328, "Đã giao cho ĐVVC" = in transit): a stored ``delivered`` line is
    never lowered by an EQUAL-rank re-import that says the order is still on its way (``EARLY``:
    pending, confirmed, on_hold, in_transit). A higher-rank post (Connector over a file) still
    decides, pinned by test_t5_null_never_overwrites. Other moves (cancelled, refund statuses)
    follow the ranked rule; a NULL status never clears (ranked rule)."""
    if "status" not in out:
        return out
    lowered = and_(
        table.c.status == "delivered",
        stmt.excluded.status.in_(sorted(EARLY)),
        stored_rank(table) == stmt.excluded.source_rank,  # a HIGHER rank still decides (see doc)
    )
    out["status"] = case((lowered, table.c.status), else_=out["status"])
    return out


#: batch-1124-a S1: the line columns the Connector's income fills (``split_order_vouchers``).
_SPLIT_VOUCHERS = ("shop_voucher_share", "platform_voucher_share")


def _keep_split_vouchers(stmt: Any, table: Any, out: dict[str, Any]) -> dict[str, Any]:
    """A Connector line post states 0 for a voucher it cannot see (get_one_order has none): over a
    Connector line whose voucher the income split filled, that 0 keeps the stored amount (owner
    2026-11-24, rule B). SAPI-R2 Q204: an API line post (Shopee's order detail has no line
    voucher either) counts as the Connector's, on either side (:data:`VOUCHER_SPLIT_SOURCES`). Any
    other post, or a non-zero value, follows the ranked rule."""
    for column in _SPLIT_VOUCHERS:
        if column not in out:
            continue
        keep = and_(
            stmt.excluded.source.in_(sorted(VOUCHER_SPLIT_SOURCES)),
            table.c.source.in_(sorted(VOUCHER_SPLIT_SOURCES)),
            stmt.excluded[column] == 0,
            table.c[column] != 0,
        )
        out[column] = case((keep, table.c[column]), else_=out[column])
    return out


def _fill_unresolved_item(stmt: Any, table: Any, out: dict[str, Any]) -> dict[str, Any]:
    """C1: a stored placeholder item (``sku:<label>``, ``sku:unknown`` when the list row had no
    item) counts as unknown, like a NULL: any post that names a real item fills it, whatever its
    rank (the variation follows the item), and a placeholder never replaces a real item; the
    generic ``sku:unmapped`` never replaces any stored item id either. The
    rest of the row keeps source precedence."""
    if "item_id" not in out:
        return out
    stored_unresolved = table.c.item_id.startswith(UNRESOLVED_PREFIX)
    incoming_unresolved = stmt.excluded.item_id.startswith(UNRESOLVED_PREFIX)
    fill = and_(stored_unresolved, ~incoming_unresolved)
    # T8 round 3: the generic "unmapped" id never replaces what the line already has (a stored
    # ``sku:<label>`` or a real id): cost lookup, learned fee rate and grouping must not move.
    # Batch 7 G5-1: a later ``sku:unknown`` read (a list row, no detail) never moves a given-up
    # line (``sku:unresolved_item``) back into the daily re-read hand-out.
    keep = or_(
        and_(~stored_unresolved, incoming_unresolved),
        and_(stmt.excluded.item_id == UNMAPPED_ITEM, table.c.item_id != UNMAPPED_ITEM),
        and_(stmt.excluded.item_id == UNKNOWN_ITEM, table.c.item_id == UNRESOLVED_ITEM),
    )
    out["item_id"] = case(
        (fill, stmt.excluded.item_id), (keep, table.c.item_id), else_=out["item_id"]
    )
    if "variation_id" in out:
        out["variation_id"] = case(
            (fill, stmt.excluded.variation_id),
            (keep, table.c.variation_id),
            else_=out["variation_id"],
        )
    return out


def _ranked_where(stmt: Any, table: Any) -> Any:
    """The upsert WHERE paired with ``_ranked_set``: an equal-rank older read is ignored."""
    return ranked_where(
        table,
        stmt.excluded,
        stored_captured=payload_captured_at(table),
        incoming_captured=excluded_payload_captured_at(),
    )


def canonical_status(raw: str, *, paid: bool) -> str | None:
    """The order-line status to store (T5 §3, Q-T5-3): a canonical value as it is; anything else
    ``None`` (batch-1204 T8-5, owner #327, migration 143): stored as NULL and read as unknown
    (counted, shown "-"), never guessed as ``in_transit`` or ``pending``. The text is logged; the
    raw post stays in ``raw_payloads``. ``paid`` is kept for the callers' signature."""
    value = raw.strip().lower()
    if value in ORDER_LINE_STATUSES:
        return value
    logger.warning("order_line_status_unknown", extra={"status": raw[:64], "stored_as": None})
    return None


def _insert(session: AsyncSession) -> Any:
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        return pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    return sqlite_insert


def _chunks(values: list[Any]) -> list[list[Any]]:
    return [values[start : start + CHUNK] for start in range(0, len(values), CHUNK)]


# -- order lines -------------------------------------------------------------------------


async def _resolve_skus(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, skus: set[str]
) -> dict[str, list[tuple[str, str, str | None]]]:
    """``seller_sku`` -> every (item_id, variation_id, variation_name) that carries it, in
    item / variation order. Combo variations reuse one SKU, so a SKU may name several."""
    found: dict[str, list[tuple[str, str, str | None]]] = defaultdict(list)
    for part in _chunks(sorted(skus)):
        rows = await session.execute(
            select(
                PlatformItem.seller_sku,
                PlatformItem.item_id,
                PlatformItem.variation_id,
                PlatformItem.variation_name,
            )
            .where(
                PlatformItem.shop_id == shop_id,
                PlatformItem.platform == platform,
                PlatformItem.seller_sku.in_(part),
            )
            .order_by(PlatformItem.item_id, PlatformItem.variation_id)
        )
        for sku, item_id, variation_id, variation_name in rows:
            found[sku].append((item_id, variation_id, variation_name))
    return found


def _same_name(left: str | None, right: str | None) -> bool:
    return bool(left and right and left.strip().casefold() == right.strip().casefold())


#: The order line the list page gave with no item and no SKU: the read-days re-read hole.
UNKNOWN_ITEM = f"{UNRESOLVED_PREFIX}unknown"
#: A line the Connector could not name after its last order-page read: out of the re-read hand-out.
UNRESOLVED_ITEM = f"{UNRESOLVED_PREFIX}unresolved_item"
#: Batch 7 G5-1: from this Connector version a given-up SKU-less line carries
#: ``extra.sku_given_up`` (posted with no SKU since batch 5 T7-1, never a made-up one).
GIVEN_UP_VERSION = (0, 3, 39)
GIVEN_UP_EXTRA = "sku_given_up"
#: batch-1220-w3 ETL-G2 gap 4 (owner Q206 = R1): the Connector marks a line of an order Shopee
#: cancelled before confirming it (get_one_order without ``shipping_confirm_time``): never a sale.
UNCONFIRMED_EXTRA = "unconfirmed"


def honours_given_up(source_version: str | None) -> bool:
    """True when the posting Connector's ``sku_given_up`` signal is read (>= 0.3.39)."""
    return at_least(source_version, GIVEN_UP_VERSION)


def _line_item(
    row: ShopeeOrderLineRow,
    known: dict[str, list[tuple[str, str, str | None]]],
    *,
    given_up_ok: bool = False,
) -> tuple[str, str]:
    for sku in (row.variation_sku, row.sku):
        candidates = known.get(sku or "")
        if not candidates:
            continue
        # Variations that share a SKU: the line's own variation name picks the right one.
        named = [c for c in candidates if _same_name(c[2], row.variation_name)]
        item_id, variation_id, _ = (named or candidates)[0]
        return item_id, variation_id
    label = row.variation_sku or row.sku
    if not label:
        if given_up_ok and row.extra.get(GIVEN_UP_EXTRA) is True:
            # G5-1: the Connector gave up naming the line: no daily re-read of its day
            return UNRESOLVED_ITEM, ITEM_LEVEL_VARIATION
        return UNKNOWN_ITEM, ITEM_LEVEL_VARIATION
    if label == "unresolved_item":  # the Connector's own marker (read_days keeps it as a hole)
        return UNRESOLVED_ITEM, ITEM_LEVEL_VARIATION
    # T8-9: ONE explicit unmapped id; the SKU label stays in the sku columns, never in item_id
    return UNMAPPED_ITEM, ITEM_LEVEL_VARIATION


async def write_order_lines(
    session: AsyncSession,
    rows: list[ShopeeOrderLineRow],
    body: IngestBody,
    provenance: dict[str, Any],
) -> None:
    if not rows:
        return
    shop_id, platform = provenance["shop_id"], provenance["platform"]
    rows = await keep_named_combos(session, rows, provenance)
    if not rows:
        return
    skus = {sku for row in rows for sku in (row.sku, row.variation_sku) if sku}
    known = await _resolve_skus(session, shop_id, platform, skus)
    given_up_ok = honours_given_up(provenance.get("source_version"))
    values = []
    for row in rows:
        item_id, variation_id = _line_item(row, known, given_up_ok=given_up_ok)
        values.append(
            {
                "id": uuid.uuid4(),
                "shop_id": shop_id,
                "platform": platform,
                "order_ref": row.order_ref,
                "line_no": row.line_no,
                "ordered_at": as_vn(row.ordered_at),
                "day": vn_day(row.ordered_at),
                "status": canonical_status(row.status, paid=row.paid_at is not None),
                "item_id": item_id,
                "variation_id": variation_id,
                "sku": row.sku,
                "variation_sku": row.variation_sku,
                "variation_name": row.variation_name,
                "qty": int(row.qty),
                "returned_qty": int(row.returned_qty),
                "original_price": row.original_price,
                "deal_price": row.deal_price,
                "seller_subsidy": row.seller_subsidy,
                "platform_subsidy": row.shopee_subsidy,
                "shop_voucher_share": row.shop_voucher_share,
                "platform_voucher_share": row.platform_voucher_share,
                "bundle_discount": row.bundle_discount,
                "promo_kind": row.promo_kind,
                "buyer_shipping_fee": row.buyer_shipping_fee,
                "bank_promo": row.bank_promo,
                "fee_fixed": row.fee_fixed,
                "fee_service": row.fee_service,
                "fee_payment": row.fee_payment,
                "completed_at": as_vn(row.completed_at),
                "paid_at": as_vn(row.paid_at),
                "source": provenance["source"],
                "source_rank": _rank(provenance),
                "source_version": provenance["source_version"],
                "raw_payload_id": provenance["raw_payload_id"],
                "updated_at": provenance["updated_at"],
            }
        )
    unresolved = sum(1 for v in values if v["item_id"] == UNRESOLVED_ITEM)
    if unresolved:
        # Connector 0.3.32: the order page could not name these lines after 3 reads
        logger.info(
            "order_line_unresolved_item",
            extra={"shop_id": str(shop_id), "lines": unresolved},
        )
    await upsert_line_values(session, values)
    await _clear_unconfirmed_paid(session, rows, provenance)
    # batch-1124-b CONN (owner Q4): a combo discount that misses its percent tier is logged only
    await log_combo_discount_mismatches(session, shop_id, platform, rows)
    # batch-1124-b CONN (verifier): an order whose line set changed keeps its voucher totals
    await resplit_order_vouchers(session, shop_id, platform, {row.order_ref for row in rows})


async def _clear_unconfirmed_paid(
    session: AsyncSession, rows: list[ShopeeOrderLineRow], provenance: dict[str, Any]
) -> int:
    """Owner Q206 = R1 (Seller Centre's confirmed basis): a cancelled line the Connector marked
    ``unconfirmed`` never counts as paid. A NULL never clears a stored column in the upsert, so the
    ``paid_at`` an earlier read stored is cleared here, only on the lines this post just wrote (its
    raw payload won the upsert) and still ``cancelled``. Returns the lines cleared."""
    keys = [
        (row.order_ref, row.line_no)
        for row in rows
        if row.extra.get(UNCONFIRMED_EXTRA) is True
        and row.status.strip().lower() == "cancelled"
        and row.paid_at is None
    ]
    cleared = 0
    for ref, line_no in keys:
        result = await session.execute(
            update(ShopeeOrderLine)
            .where(
                ShopeeOrderLine.shop_id == provenance["shop_id"],
                ShopeeOrderLine.platform == provenance["platform"],
                ShopeeOrderLine.order_ref == ref,
                ShopeeOrderLine.line_no == line_no,
                ShopeeOrderLine.status == "cancelled",
                ShopeeOrderLine.raw_payload_id == provenance["raw_payload_id"],
                ShopeeOrderLine.paid_at.is_not(None),
            )
            # only rows with a paid_at match: each one changes, so its change time moves
            .values(paid_at=None, updated_at=func.now())
        )
        cleared += getattr(result, "rowcount", 0) or 0
    if cleared:
        logger.info(
            "order_line_unconfirmed_paid_cleared",
            extra={"shop_id": str(provenance["shop_id"]), "lines": cleared},
        )
    return cleared


async def upsert_line_values(session: AsyncSession, values: list[dict[str, Any]]) -> None:
    """The one ``order_lines`` upsert (the gateway and ``DbCanonicalWriter`` share it): a post of
    the same or a higher rank replaces with its non-null values, a lower rank only fills NULL
    columns, a NULL never clears, an equal-rank older read is ignored (``_ranked_set``)."""
    insert = _insert(session)
    table = ShopeeOrderLine.__table__
    for part in _chunks(values):
        mutable = tuple(c for c in part[0] if c != "id" and c not in _LINE_KEY)
        await _log_fills(session, ShopeeOrderLine, _LINE_KEY, part, mutable)
        stmt = insert(ShopeeOrderLine).values(part)
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=list(_LINE_KEY),
                set_=_ranked_set(stmt, table, mutable),
                where=_ranked_where(stmt, table),
            )
        )


async def _log_fills(
    session: AsyncSession,
    model: Any,
    key: tuple[str, ...],
    part: list[dict[str, Any]],
    mutable: tuple[str, ...],
) -> None:
    """One ``ingest_gap_fill`` log line (counts only) when a lower-ranked post fills gaps."""
    fillable = tuple(c for c in mutable if c not in _PROVENANCE)
    found = await count_gap_fills(session, model, key, part, fillable)
    log_gap_fills(model.__tablename__, part[0]["shop_id"], part[0]["source"], found)


# -- affiliate order lines ---------------------------------------------------------------


def _kol_columns(row: ShopeeAffiliateOrderLineRow) -> dict[str, Any]:
    """The KOL columns of migration 118 for one report row: the hashed key and the public
    handle of the creator account, the channel, the campaign type and the MCN flag. The
    platform's raw affiliate id is not in the report and is never stored."""
    out: dict[str, Any] = {}
    account = (row.affiliate_account or "").strip()
    if account:
        out["kol_key"] = kol_key(account)
        out["kol_handle"] = account[:120]
    if row.channel:
        out["affiliate_channel"] = row.channel
    if row.campaign_type:
        out["affiliate_campaign_type"] = row.campaign_type
    if row.mcn is not None:
        out["affiliate_mcn"] = bool(row.mcn.strip())
    return out


async def write_affiliate_lines(
    session: AsyncSession,
    rows: list[ShopeeAffiliateOrderLineRow],
    body: IngestBody,
    provenance: dict[str, Any],
) -> AffiliateMatch:
    shop_id, platform = provenance["shop_id"], provenance["platform"]
    refs = sorted({row.order_ref for row in rows})
    lines: dict[str, list[tuple[uuid.UUID, str, str]]] = defaultdict(list)
    for part in _chunks(refs):
        found = await session.execute(
            select(
                ShopeeOrderLine.order_ref,
                ShopeeOrderLine.id,
                ShopeeOrderLine.item_id,
                ShopeeOrderLine.variation_id,
            ).where(
                ShopeeOrderLine.shop_id == shop_id,
                ShopeeOrderLine.platform == platform,
                ShopeeOrderLine.order_ref.in_(part),
            )
        )
        for ref, line_id, item_id, variation_id in found:
            lines[ref].append((line_id, item_id, variation_id))
    commission: dict[uuid.UUID, Decimal | None] = {}
    kol: dict[uuid.UUID, dict[str, Any]] = {}
    matched = unmatched = invalid = 0
    for row in rows:
        if row.valid is False:
            invalid += 1
            continue
        candidates = lines.get(row.order_ref, [])
        hits = [
            line_id
            for line_id, item_id, variation_id in candidates
            if item_id == row.item_id and (not row.model_id or variation_id in ("", row.model_id))
        ]
        if not hits and len(candidates) == 1:
            hits = [candidates[0][0]]
        if not hits:
            unmatched += 1
            continue
        matched += 1
        target = hits[0]
        reported = seller_commission(row)
        if reported is not None:
            commission[target] = (commission.get(target) or Decimal(0)) + reported
        else:
            commission.setdefault(target, None)
        for column, value in _kol_columns(row).items():  # first row of the line wins
            kol.setdefault(target, {}).setdefault(column, value)
    for line_id, total in commission.items():
        values: dict[str, Any] = {
            "affiliate": True,
            "traffic_source": "affiliate",
            "updated_at": provenance["updated_at"],
            **kol.get(line_id, {}),
        }
        if total is not None:
            values["commission"] = total
        # GAP-updated-at-blind-bumps: the daily report re-posts the same values; updated_at
        # moves only when one of them changes
        values = with_change_time(
            ShopeeOrderLine.__table__, values, (), bumped=provenance["updated_at"]
        )
        await session.execute(
            update(ShopeeOrderLine)
            .where(ShopeeOrderLine.id == line_id, ShopeeOrderLine.shop_id == shop_id)
            .values(**values)
        )
    await _store_affiliate_lines(session, rows, provenance)
    return AffiliateMatch(matched, unmatched, invalid)


#: Columns a later conversion report may move (status, refund, commission, the fraud check ...).
_AFFILIATE_MUTABLE = (
    "price",
    "qty",
    "order_value",
    "refund_amount",
    "commission",
    "valid",
    "status",
    "ordered_at",
    "day",
    "completed_at",
    "conversion_at",
    "kol_key",
    "kol_handle",
    "affiliate_channel",
    "affiliate_campaign_type",
    "affiliate_mcn",
    "source",
    "source_rank",
    "source_version",
    "raw_payload_id",
    "updated_at",
)


async def _store_affiliate_lines(
    session: AsyncSession,
    rows: list[ShopeeAffiliateOrderLineRow],
    provenance: dict[str, Any],
) -> None:
    """Every report line on its own (migration 122), the invalid ones too with ``valid`` False:
    the KOL tab reads these, so a KOL sale shows before (or without) the order export."""
    by_key: dict[tuple[str, int, str, str], dict[str, Any]] = {}
    for row in rows:
        key = (row.order_ref, row.line_no, row.item_id, row.model_id or "")
        by_key[key] = {  # a repeated key in one post: the last row wins
            "id": uuid.uuid4(),
            "shop_id": provenance["shop_id"],
            "platform": provenance["platform"],
            "order_ref": row.order_ref,
            "line_no": row.line_no,
            "item_id": row.item_id,
            "variation_id": row.model_id or "",
            "price": row.price,
            "qty": None if row.qty is None else int(row.qty),
            "order_value": row.order_value,
            "refund_amount": row.refund_amount,
            "commission": seller_commission(row),
            "valid": row.valid,
            "status": row.order_status,
            "ordered_at": as_vn(row.ordered_at),
            "day": vn_day(row.ordered_at),
            "completed_at": as_vn(row.completed_at),
            "conversion_at": as_vn(row.conversion_at),
            "kol_key": None,
            "kol_handle": None,
            "affiliate_channel": None,
            "affiliate_campaign_type": None,
            "affiliate_mcn": None,
            **_kol_columns(row),
            "source": provenance["source"],
            "source_rank": _rank(provenance),
            "source_version": provenance["source_version"],
            "raw_payload_id": provenance["raw_payload_id"],
            "updated_at": provenance["updated_at"],
        }
    insert = _insert(session)
    table = ShopeeAffiliateLine.__table__
    for part in _chunks(list(by_key.values())):
        await _log_fills(session, ShopeeAffiliateLine, _AFFILIATE_KEY, part, _AFFILIATE_MUTABLE)
        stmt = insert(ShopeeAffiliateLine).values(part)
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=list(_AFFILIATE_KEY),
                set_=_ranked_set(stmt, table, _AFFILIATE_MUTABLE),
                where=_ranked_where(stmt, table),
            )
        )


# -- ads change log ----------------------------------------------------------------------


async def write_ads_log(
    session: AsyncSession,
    rows: list[ShopeeAdsChangeLogRow],
    body: IngestBody,
    provenance: dict[str, Any],
) -> None:
    values = [
        {
            "id": uuid.uuid4(),
            "shop_id": provenance["shop_id"],
            "platform": provenance["platform"],
            "campaign_id": row.campaign_id,
            "item_id": row.item_id or "",
            "occurred_at": _naive(row.occurred_at),
            "actor_kind": row.actor_kind,
            "actor": row.actor,
            "surface": row.surface,
            "event_type": row.event_type,
            "detail": row.detail,
            "budget_from": row.budget_from,
            "budget_to": row.budget_to,
            "products_from": int(row.products_from) if row.products_from is not None else None,
            "products_to": int(row.products_to) if row.products_to is not None else None,
            "ordinal": row.ordinal,
            "source": provenance["source"],
            "source_version": provenance["source_version"],
            "raw_payload_id": provenance["raw_payload_id"],
        }
        for row in rows
    ]
    insert = _insert(session)
    for part in _chunks(values):
        await session.execute(insert(AdsChangeLog).values(part).on_conflict_do_nothing())


# -- shop health -------------------------------------------------------------------------


async def write_shop_health(
    session: AsyncSession,
    rows: list[ShopeeShopHealthDailyRow],
    body: IngestBody,
    provenance: dict[str, Any],
) -> None:
    values = [
        {
            "id": uuid.uuid4(),
            "shop_id": provenance["shop_id"],
            "platform": provenance["platform"],
            "day": row.date,
            "metric_id": row.metric_id or "",
            "captured_at": provenance["captured_at"],
            "label": row.label,
            "display_value": row.display_value,
            "value": row.value,
            "target_display": row.target_display,
            "target": row.target,
            "compare_result": None if row.compare_result is None else str(row.compare_result),
            "passed": row.passed,
            "metric_tag": None if row.metric_tag is None else str(row.metric_tag),
            "failed_metric_count": (
                int(row.failed_metric_count) if row.failed_metric_count is not None else None
            ),
            "penalty_point": int(row.penalty_point) if row.penalty_point is not None else None,
            "performance_rating": (
                None if row.performance_rating is None else str(row.performance_rating)
            ),
            "source": provenance["source"],
            "source_rank": provenance["source_rank"],
            "source_version": provenance["source_version"],
            "raw_payload_id": provenance["raw_payload_id"],
        }
        for row in rows
    ]
    insert = _insert(session)
    for part in _chunks(values):
        await session.execute(insert(ShopHealthDaily).values(part).on_conflict_do_nothing())


# -- item snapshots ----------------------------------------------------------------------

#: The fields whose change makes a new snapshot.
TRACKED = (
    "list_price",
    "current_price",
    "promo_label",
    "promo_start",
    "promo_end",
    "promo_campaign_type",
    "promo_campaign_price",
    "promo_campaign_count",
    "stock",
    "sold_total",
    "likes",
    "status",
    "created_on",
    "image_urls",
    # D666 (SAPI-R1-unhoused): Shopee's own image ids of the gallery, in order (the image hash)
    "image_hashes",
    "category_path",
    # D665 (t2): the item's name (item row) / the model's variation name (model row), from the
    # same read's own ``item_catalog`` post (``_read_names``)
    "title",
)

#: Tracked fields a post may not carry: ``None`` = not sent, no change, the stored value stays.
_KEEP_WHEN_ABSENT = ("category_path", "title")

#: D666 partial-source rule: the sources whose row fills only the columns it states (the Shopee
#: API reads price, stock and gallery, not the Connector's counts, tags or campaign fields).
PARTIAL_SOURCES = frozenset({SOURCE_API})
#: The columns an API row states (``ingest/adapters/shopee_api/products.map_item_snapshots``: price,
#: stock and the gallery). Source precedence holds only these (verifier H2, brief §2 "on a column
#: the API carries"); every other column (likes, sold, promo, status, category, ...) stays the
#: Connector's to move. A same-day duplicate API post confirms on these (H1).
API_COLUMNS = ("list_price", "current_price", "stock", "image_urls", "image_hashes")
#: The gallery columns. Only a row with image ids states them over a stored gallery (M1).
GALLERY_COLUMNS = frozenset({"image_urls", "image_hashes"})
#: GAP-api-source-freezes-price-stock: API > Connector holds only while the latest API snapshot is
#: fresh (captured or confirmed within this window), so a stopped API pull never freezes price and
#: stock. The cadence is the beat's ``shopee-products-pull`` (``jobs/celery_app.py``,
#: ``crontab(minute=26)``: hourly); the margin covers a late or slow run (a test binds both).
API_PRODUCTS_PULL_CADENCE = timedelta(hours=1)
API_PRECEDENCE_MARGIN = timedelta(hours=1)
API_PRECEDENCE_WINDOW = API_PRODUCTS_PULL_CADENCE + API_PRECEDENCE_MARGIN
#: tracked column -> the row fields it is made from (a partial row states the column when it sent
#: one of them). ``title`` comes from the read's catalog post and keeps its own absent rule.
_STATED_BY: dict[str, frozenset[str]] = {
    "list_price": frozenset({"origin_price", "price_max", "price_min"}),
    "current_price": frozenset(
        {"promotion_price", "origin_price", "selling_price_min", "price_min"}
    ),
    "promo_label": frozenset({"has_discount", "discount_percent"}),
    "promo_start": frozenset({"promo_start"}),
    "promo_end": frozenset({"promo_end"}),
    "promo_campaign_type": frozenset({"promo_campaign_type"}),
    "promo_campaign_price": frozenset({"promo_campaign_price"}),
    "promo_campaign_count": frozenset({"promo_campaign_count"}),
    "stock": frozenset({"total_available_stock"}),
    "sold_total": frozenset({"sold_count"}),
    "likes": frozenset({"liked_count"}),
    "status": frozenset({"unlisted"}),
    "created_on": frozenset({"create_time"}),
    "image_urls": frozenset({"image", "image_urls"}),
    "image_hashes": frozenset({"image_ids"}),
    "category_path": frozenset({"category_path"}),
}


def snapshot_fields(row: ShopeeItemSnapshotRow) -> dict[str, Any]:
    """``ShopeeItemSnapshotRow`` -> the tracked ``platform_item_snapshots`` columns.

    Item row: list price = the top of the price range, current = the lowest selling price.
    Model row: list = ``origin_price``, current = ``promotion_price`` else ``origin_price``."""
    if row.model_id:
        list_price = row.origin_price if row.origin_price is not None else row.price_max
        current = row.promotion_price if row.promotion_price is not None else row.origin_price
    else:
        list_price = row.price_max if row.price_max is not None else row.price_min
        current = row.selling_price_min if row.selling_price_min is not None else row.price_min
    label = None
    if row.has_discount and row.discount_percent is not None:
        label = f"-{row.discount_percent.normalize():f}%"
    created = _naive(row.create_time)
    return {
        "list_price": list_price,
        "current_price": current,
        "promo_label": label,
        "promo_start": _naive(row.promo_start),
        "promo_end": _naive(row.promo_end),
        "promo_campaign_type": (
            None if row.promo_campaign_type is None else int(row.promo_campaign_type)
        ),
        "promo_campaign_price": row.promo_campaign_price,
        "promo_campaign_count": (
            None if row.promo_campaign_count is None else int(row.promo_campaign_count)
        ),
        "stock": None if row.total_available_stock is None else int(row.total_available_stock),
        "sold_total": None if row.sold_count is None else int(row.sold_count),
        "likes": None if row.liked_count is None else int(row.liked_count),
        "status": "unlisted" if row.unlisted else None,
        "created_on": created.date() if created is not None else None,
        # D666: the API's gallery; else the Connector's cover only (its image hash is unknown)
        "image_urls": (
            list(row.image_urls)
            if row.image_urls is not None
            else ([row.image] if row.image else [])
        ),
        "image_hashes": list(row.image_ids) if row.image_ids is not None else [],
        # None = this Connector did not send it: no change, the stored path stays (T3-4)
        "category_path": None if row.category_path is None else list(row.category_path),
        # the product list's names come in its item_catalog post: ``write_item_snapshots`` reads
        # them from that post (``_read_names``)
        "title": None,
    }


def _same(old: Any, new: Any) -> bool:
    if isinstance(old, Decimal) or isinstance(new, Decimal):
        return old is not None and new is not None and Decimal(old) == Decimal(new)
    return old == new


def _unchanged(previous: PlatformItemSnapshot, fields: dict[str, Any], name: str) -> bool:
    if name in _KEEP_WHEN_ABSENT and fields[name] is None:
        return True  # not sent by this post: not a change
    return _same(getattr(previous, name), fields[name])


def _has_value(value: Any) -> bool:
    """A stored or posted value that says something (an empty list is no gallery, no path)."""
    return value is not None and value != []


@dataclass(frozen=True)
class _Held:
    #: the columns a new snapshot takes from the latest one instead of the post
    columns: frozenset[str]
    #: the post states a different value on a column it may not move (so it confirms nothing)
    disagrees: bool


def _held(
    row: ShopeeItemSnapshotRow,
    fields: dict[str, Any],
    previous: PlatformItemSnapshot | None,
    provenance: dict[str, Any],
    api_seen: datetime | None,
) -> _Held:
    """D666. Partial-source rule: a column a partial source (the API) does not state is kept from
    the latest snapshot and never compared. Source precedence (GLOSSARY, API > Connector): a
    lower-ranked post only fills the columns the latest, higher-ranked snapshot holds empty; over
    a fresh API snapshot that is only the API's columns (:data:`API_COLUMNS`, verifier H2).
    M1: a row without image ids (the Connector's cover-only row) never states the gallery over a
    stored one that holds image hashes, fresh or stale; with no hashes stored (a Connector-only
    shop) its cover rule is unchanged."""
    if previous is None:
        return _Held(frozenset(), False)
    held: set[str] = set()
    stated = row.model_fields_set
    if provenance["source"] in PARTIAL_SOURCES:
        held |= {column for column, by in _STATED_BY.items() if not by & stated}
    elif not _STATED_BY["image_hashes"] & stated and _has_value(previous.image_hashes):
        held |= GALLERY_COLUMNS
    disagrees = False
    if _outranked(previous, provenance, api_seen):
        ranked = API_COLUMNS if previous.source in PARTIAL_SOURCES else TRACKED
        for column in ranked:
            if column in held or not _has_value(getattr(previous, column)):
                continue
            held.add(column)
            if _has_value(fields[column]) and not _same(getattr(previous, column), fields[column]):
                disagrees = True
    return _Held(frozenset(held), disagrees)


def _lower_ranked(previous: PlatformItemSnapshot, provenance: dict[str, Any]) -> bool:
    return _rank(provenance) < effective_rank(previous.source, previous.source_rank)


def _outranked(
    previous: PlatformItemSnapshot, provenance: dict[str, Any], api_seen: datetime | None
) -> bool:
    """The latest snapshot outranks this post (GLOSSARY Source precedence), and, when it is the
    API's, it is still fresh: the API read or confirmed it (``api_seen``, :func:`_api_seen`)
    within :data:`API_PRECEDENCE_WINDOW` of this post. A stale API snapshot ranks no higher than
    the Connector (the API pull stopped). L1: a Connector fill keeps the API's provenance but its
    own capture never counts as the API's."""
    if not _lower_ranked(previous, provenance):
        return False
    if previous.source not in PARTIAL_SOURCES:
        return True
    seen = api_seen or max(previous.captured_at, previous.last_confirmed_at or previous.captured_at)
    return provenance["captured_at"] - seen <= API_PRECEDENCE_WINDOW


def _merged(
    fields: dict[str, Any], previous: PlatformItemSnapshot | None, held: _Held
) -> dict[str, Any]:
    """The post's fields with the held columns taken from the latest snapshot."""
    out = dict(fields)
    for column in held.columns:
        value = getattr(previous, column)
        out[column] = list(value) if isinstance(value, list) else value
    return out


def _category_path(fields: dict[str, Any], previous: PlatformItemSnapshot | None) -> list[str]:
    """The path a new snapshot stores: the one sent, else the stored one (an old Connector sends
    none), else empty."""
    if fields["category_path"] is not None:
        return list(fields["category_path"])
    return list(previous.category_path) if previous is not None else []


async def _api_seen(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: str,
    latest: Iterable[PlatformItemSnapshot],
) -> dict[uuid.UUID, datetime]:
    """L1 (verifier): ``{latest API snapshot id: the API's own last read of its state}``. A
    snapshot the API wrote and the Connector fills after it share the API post's raw id, so the
    API's read is that raw payload's capture time, or a later API confirm on any of those
    snapshots (only an API read confirms an API snapshot). Two queries per chunk."""
    api = {
        s.id: (s, s.raw_payload_id)
        for s in latest
        if s.source in PARTIAL_SOURCES and s.raw_payload_id is not None
    }
    raw_ids = sorted({raw_id for _, raw_id in api.values() if raw_id is not None}, key=str)
    read: dict[uuid.UUID, datetime] = {}
    confirmed: dict[tuple[uuid.UUID, str, str], datetime] = {}
    for part in _chunks(raw_ids):
        found = await session.execute(
            select(IngestRawPayload.id, IngestRawPayload.captured_at).where(
                IngestRawPayload.id.in_(part)
            )
        )
        read.update({raw_id: captured for raw_id, captured in found.all()})
        chained = await session.execute(
            select(
                PlatformItemSnapshot.raw_payload_id,
                PlatformItemSnapshot.item_id,
                PlatformItemSnapshot.variation_id,
                func.max(PlatformItemSnapshot.last_confirmed_at),
            )
            .where(
                PlatformItemSnapshot.shop_id == shop_id,
                PlatformItemSnapshot.platform == platform,
                PlatformItemSnapshot.raw_payload_id.in_(part),
                PlatformItemSnapshot.source.in_(PARTIAL_SOURCES),
            )
            .group_by(
                PlatformItemSnapshot.raw_payload_id,
                PlatformItemSnapshot.item_id,
                PlatformItemSnapshot.variation_id,
            )
        )
        for raw_id, item_id, variation_id, last in chained.all():
            if last is not None:
                confirmed[(raw_id, item_id, variation_id)] = last
    seen: dict[uuid.UUID, datetime] = {}
    for snapshot, raw_id in api.values():
        times = [
            t
            for t in (
                read.get(raw_id),
                confirmed.get((raw_id, snapshot.item_id, snapshot.variation_id)),
                snapshot.last_confirmed_at,
            )
            if t is not None
        ]
        if times:
            seen[snapshot.id] = max(times)
    return seen


async def _latest_snapshots(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, items: list[str]
) -> dict[tuple[str, str], PlatformItemSnapshot]:
    """``{(item, variation): newest snapshot}`` of these items, one query per chunk."""
    latest: dict[tuple[str, str], PlatformItemSnapshot] = {}
    for part in _chunks(items):
        found = await session.execute(
            select(PlatformItemSnapshot)
            .where(
                PlatformItemSnapshot.shop_id == shop_id,
                PlatformItemSnapshot.platform == platform,
                PlatformItemSnapshot.item_id.in_(part),
            )
            .order_by(PlatformItemSnapshot.captured_at.desc())
        )
        for snapshot in found.scalars():
            latest.setdefault((snapshot.item_id, snapshot.variation_id), snapshot)
    return latest


#: P100 B.1: the name Shopee exports for a deleted product; never stored as a name.
DELETED_PRODUCT_NAME = "Không thể lấy thông tin sản phẩm do bị xóa"
#: the product list's own post: the names a list read saw
ITEM_CATALOG = "item_catalog"


def real_name(name: str | None) -> str | None:
    """``name`` unless it is empty or the deleted-product placeholder (then ``None``: no name)."""
    if name is None or not name.strip() or name.strip() == DELETED_PRODUCT_NAME:
        return None
    return name


async def _read_names(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, captured: datetime
) -> dict[tuple[str, str], str]:
    """D665 (t2, verifier F2): the names THIS product-list read saw: the rows of its own
    ``item_catalog`` post (the Connector posts it just before the ``item_snapshot`` post, with the
    same capture time), from that post's stored raw copy; the item's name on the item row, the
    variation name on a model row. Never ``platform_items``, which product-period posts rewrite.
    No catalog post of this capture (its body was a duplicate of an earlier one, so the names did
    not change, or it was not sent) -> no names: the stored titles stay. One query."""
    found = await session.execute(
        select(IngestRawPayload.payload).where(
            IngestRawPayload.shop_id == shop_id,
            IngestRawPayload.platform == platform,
            IngestRawPayload.dataset == ITEM_CATALOG,
            IngestRawPayload.captured_at == captured,
        )
    )
    names: dict[tuple[str, str], str] = {}
    for (payload,) in found.all():
        for row in (payload or {}).get("rows") or ():
            if not isinstance(row, dict) or not row.get("item_id"):
                continue
            variation = str(row.get("variation_id") or ITEM_LEVEL_VARIATION)
            title = real_name(row.get("variation_name") if variation else row.get("item_name"))
            if title is not None:
                names[(str(row["item_id"]), variation)] = title
    return names


async def write_item_snapshots(
    session: AsyncSession,
    rows: list[ShopeeItemSnapshotRow],
    body: IngestBody,
    provenance: dict[str, Any],
) -> int:
    """Insert a snapshot per item / model that changed since its latest one; returns the
    number inserted."""
    shop_id, platform = provenance["shop_id"], provenance["platform"]
    captured = provenance["captured_at"]
    items = sorted({row.item_id for row in rows})
    latest = await _latest_snapshots(session, shop_id, platform, items)
    api_seen = await _api_seen(session, shop_id, platform, latest.values())
    names = await _read_names(session, shop_id, platform, captured)
    values = []
    confirm: dict[uuid.UUID, str] = {}  # snapshot id -> its item id
    for row in rows:
        previous = latest.get((row.item_id, row.model_id))
        posted = snapshot_fields(row)
        posted["title"] = names.get((row.item_id, row.model_id))
        seen = api_seen.get(previous.id) if previous is not None else None
        held = _held(row, posted, previous, provenance, seen)
        fields = _merged(posted, previous, held)
        if previous is not None:
            if captured <= previous.captured_at:
                continue
            if all(_unchanged(previous, fields, name) for name in TRACKED):
                # migration 142: an unchanged read confirms the state instead of inserting, so
                # the as-of rule knows how long it held (the stale limit counts from the confirm).
                # A lower-ranked read that disagrees on a held column confirms nothing (D666),
                # and never confirms an API snapshot (L1: the API's window counts from the
                # API's own reads; the API pull confirms its own state). Past the window it takes
                # the state over instead (GAP-api-stale-handover): one copy under its own source,
                # which its later reads confirm.
                fresher = (
                    previous.last_confirmed_at is None or previous.last_confirmed_at < captured
                )
                api_state = previous.source in PARTIAL_SOURCES and _lower_ranked(
                    previous, provenance
                )
                if not api_state:
                    if fresher and not held.disagrees:
                        confirm[previous.id] = row.item_id
                    continue
                if _outranked(previous, provenance, seen):
                    continue
        # a lower-ranked fill keeps the higher writer's provenance (GLOSSARY Source precedence)
        source = (provenance["source"], provenance["source_rank"], provenance["raw_payload_id"])
        if previous is not None and _outranked(previous, provenance, seen):
            source = (previous.source, previous.source_rank, previous.raw_payload_id)
        values.append(
            {
                "id": uuid.uuid4(),
                "shop_id": shop_id,
                "platform": platform,
                "item_id": row.item_id,
                "variation_id": row.model_id or ITEM_LEVEL_VARIATION,
                "captured_at": captured,
                **fields,
                "category_path": _category_path(fields, previous),
                # a name the store does not hold keeps the stored title (never cleared)
                "title": fields["title"]
                if fields["title"] is not None or previous is None
                else previous.title,
                "source": source[0],
                "source_rank": source[1],
                "raw_payload_id": source[2],
                # L4: a row a duplicate API read writes carries the original post's raw id, whose
                # capture is older; the read's own time is its confirm (``_api_seen``)
                "last_confirmed_at": captured if provenance.get(DUPLICATE_READ) else None,
            }
        )
    insert = _insert(session)
    for part in _chunks(values):
        await session.execute(insert(PlatformItemSnapshot).values(part).on_conflict_do_nothing())
    # D666: the gallery's images (Shopee image id -> URL), one row per shop and id
    await record_image_assets(session, shop_id, values)
    for part in _chunks(sorted(confirm, key=str)):
        await session.execute(
            update(PlatformItemSnapshot)
            .where(PlatformItemSnapshot.id.in_(part))
            .values(last_confirmed_at=captured)
        )
    touched = {str(v["item_id"]) for v in values} | set(confirm.values())
    if touched:
        # batch-1204 T1-6: a new snapshot, or a confirm that makes an old one fresh again, may
        # answer the earlier unknown Connector lines of these items (same transaction;
        # idempotent; a file row is never touched).
        await recompute_as_of_prices(session, shop_id, item_ids=touched, platform=platform)
    return len(values)


#: provenance flag: the rows come from a post the gateway dropped as a same-day duplicate
DUPLICATE_READ = "duplicate_read"


async def apply_duplicate_api_read(
    session: AsyncSession,
    rows: list[ShopeeItemSnapshotRow],
    body: IngestBody,
    provenance: dict[str, Any],
) -> int:
    """A same-day identical API ``item_snapshot`` post the gateway dropped as a duplicate still
    read the state its rows state (``provenance`` = the duplicate's: its capture time, the
    original post's raw id). For each item / model in its rows, the latest snapshot:

    - Q269 (b), verifier H1: the API's, captured before this read and holding the row's value on
      every API column the row states (:data:`API_COLUMNS`) -> ``last_confirmed_at`` moves forward
      to this read's capture time, as an unchanged non-duplicate read does, so a live API pull
      keeps its precedence window (:data:`API_PRECEDENCE_WINDOW`). Never backwards.
    - GAP-api-stale-handover, verifier L4: a lower-ranked one (the Connector moved the values
      while the API was stale), captured before this read, differing on a column the row
      states -> the row goes through :func:`write_item_snapshots`, so the API takes the values
      back; the new snapshot is confirmed at this read's time (``DUPLICATE_READ``).

    Anything else (an API snapshot with other values, an agreeing Connector snapshot, no
    snapshot) is left alone. Returns the snapshots written (a confirm changes no value: D416)."""
    shop_id, platform = provenance["shop_id"], provenance["platform"]
    captured = provenance["captured_at"]
    items = sorted({row.item_id for row in rows})
    latest = await _latest_snapshots(session, shop_id, platform, items)
    confirm: set[uuid.UUID] = set()
    retake: list[ShopeeItemSnapshotRow] = []
    for row in rows:
        previous = latest.get((row.item_id, row.model_id))
        if previous is None or previous.captured_at >= captured:
            continue
        stated = row.model_fields_set
        columns = [c for c in API_COLUMNS if _STATED_BY[c] & stated]
        fields = snapshot_fields(row)
        agrees = all(_same(getattr(previous, c), fields[c]) for c in columns)
        if previous.source in PARTIAL_SOURCES:
            later = previous.last_confirmed_at is None or previous.last_confirmed_at < captured
            if columns and agrees and later:
                confirm.add(previous.id)
        elif (
            columns
            and not agrees
            and effective_rank(previous.source, previous.source_rank) < _rank(provenance)
        ):
            retake.append(row)
    for part in _chunks(sorted(confirm, key=str)):
        await session.execute(
            update(PlatformItemSnapshot)
            .where(PlatformItemSnapshot.id.in_(part))
            .values(last_confirmed_at=captured)
            .execution_options(synchronize_session=False)
        )
    if not retake:
        return 0
    return await write_item_snapshots(session, retake, body, {**provenance, DUPLICATE_READ: True})


# -- product image assets (GAP-shopee-image-history, D666) ------------------------------------
# The one ``product_image_assets`` writer. D666 Q1: the image hash is the platform's own image id
# (Shopee ``image_id_list``) and ``storage_path`` is the image's URL as read; no image is fetched
# and no bytes are stored, so ``width`` / ``height`` / ``mime`` stay NULL. A snapshot whose ids and
# URLs do not pair one to one (the Connector's cover-only rows carry no id) adds nothing. The
# first sighting wins (unique on shop and hash).

MAX_IMAGE_HASH = 128
MAX_IMAGE_PATH = 500


def image_asset_values(
    shop_id: uuid.UUID, snapshots: Iterable[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The asset rows of these snapshot values (pure): each image id once, its URL and the
    capture time of the earliest snapshot holding it."""
    out: dict[str, dict[str, Any]] = {}
    for snap in snapshots:
        urls, ids = snap.get("image_urls") or [], snap.get("image_hashes") or []
        if len(urls) != len(ids):
            continue
        for url, image_id in zip(urls, ids, strict=True):
            if not image_id or len(image_id) > MAX_IMAGE_HASH or len(url) > MAX_IMAGE_PATH:
                continue
            seen = out.get(image_id)
            if seen is not None and seen["first_seen_at"] <= snap["captured_at"]:
                continue
            out[image_id] = {
                "id": uuid.uuid4(),
                "shop_id": shop_id,
                "image_hash": image_id,
                "storage_path": url,
                "first_seen_at": snap["captured_at"],
            }
    return list(out.values())


async def record_image_assets(
    session: AsyncSession, shop_id: uuid.UUID, snapshots: Iterable[dict[str, Any]]
) -> int:
    """Store each new image of these snapshots; returns the rows offered."""
    values = image_asset_values(shop_id, snapshots)
    insert = _insert(session)
    for part in _chunks(values):
        await session.execute(insert(ProductImageAsset).values(part).on_conflict_do_nothing())
    return len(values)


# -- order returns (batch-1204 T2) ------------------------------------------------------------

#: How final a stored status is for this dataset: a post moves a line up, never down or sideways.
#: ``cancelled`` and ``returned`` are final; ``refunded_accepted`` (refund granted) can become
#: ``refunded_not_received`` or ``returned``; ``refunded_not_received`` (the parcel is on its way
#: back) can become ``returned``; every other status is below all of them.
_RETURN_STRENGTH = {
    "refunded_accepted": 1,
    "refunded_not_received": 2,
    "returned": 3,
    "cancelled": 3,
}


async def write_order_returns(
    session: AsyncSession,
    rows: list[ShopeeOrderReturnRow],
    body: IngestBody,
    provenance: dict[str, Any],
) -> None:
    """Move the STATUS of the lines of each returned / cancelled order. Never creates a line (an
    order the shop has no line for stays unknown: counted in one log line), never touches a line a
    higher-ranked source wrote, never lowers a status, and repeating a post changes nothing. The
    refund amount is not stored here (the refund cost is the settlement's)."""
    shop_id, platform = provenance["shop_id"], provenance["platform"]
    #: ``keeps_own`` / ``unresolved`` move nothing; they are counted so none is dropped silently
    not_applied = {"keeps_own": 0, "unresolved": 0}
    by_combo: dict[str, int] = defaultdict(int)
    wanted: dict[str, str] = {}
    for row in rows:
        if row.status in not_applied:
            not_applied[row.status] += 1
            by_combo[f"{row.status}:{row.combo or 'unknown'}"] += 1
        else:
            wanted[row.order_ref] = row.status
    rank = _rank(provenance)
    found: set[str] = set()
    moved = 0
    for part in _chunks(sorted(wanted)):
        stored = await session.execute(
            select(
                ShopeeOrderLine.id,
                ShopeeOrderLine.order_ref,
                ShopeeOrderLine.status,
                ShopeeOrderLine.source_rank,
            ).where(
                ShopeeOrderLine.shop_id == shop_id,
                ShopeeOrderLine.platform == platform,
                ShopeeOrderLine.order_ref.in_(part),
            )
        )
        for line_id, ref, status, line_rank in stored:
            found.add(ref)
            new = wanted[ref]
            if line_rank > rank or _RETURN_STRENGTH.get(new, 0) <= _RETURN_STRENGTH.get(status, 0):
                continue
            await session.execute(
                update(ShopeeOrderLine)
                .where(ShopeeOrderLine.id == line_id, ShopeeOrderLine.shop_id == shop_id)
                .values(status=new, updated_at=provenance["updated_at"])
            )
            moved += 1
    logger.info(
        "order_returns_applied",
        extra={
            "shop_id": str(shop_id),
            "orders": len(wanted),
            "lines_moved": moved,
            "orders_without_lines": len(wanted) - len(found),
            "keeps_own": not_applied["keeps_own"],
            "unresolved": not_applied["unresolved"],
            "not_applied_by_combo": dict(sorted(by_combo.items())),
        },
    )


# -- R0 silver: SKU-day, daily keywords, keyword settings (migration 154) -----------------------

#: Columns that describe the post: they follow the winning writer (``rank_guard.ranked_set``).
_SILVER_PROVENANCE = (
    "source",
    "source_rank",
    "source_version",
    "raw_payload_id",
    "captured_at",
    "updated_at",
)
_SKU_KEY = ("shop_id", "platform", "day", "item_id", "model_id")
_KEYWORD_DAY_KEY = ("shop_id", "platform", "day", "campaign_id", "keyword", "match_type")
_KEYWORD_SETTING_KEY = ("shop_id", "platform", "campaign_id", "keyword", "match_type")
#: The figures of a SKU-day row (the G1 guard: an all-zero capture never replaces a settled
#: non-zero row). Rates and the status are not figures.
SKU_FIGURES = (
    "add_to_cart_units",
    "add_to_cart_buyers",
    "placed_sales",
    "placed_units",
    "placed_buyers",
    "paid_sales",
    "paid_units",
    "paid_buyers",
    "confirmed_sales",
    "confirmed_units",
    "confirmed_buyers",
)
KEYWORD_FIGURES = (
    "impressions",
    "clicks",
    "cost",
    "broad_gmv",
    "broad_orders",
    "direct_gmv",
    "direct_orders",
)


async def shop_business_id(session: AsyncSession, shop_id: uuid.UUID) -> uuid.UUID | None:
    """The shop's business (D467: every silver row carries it); None before the business
    backfill reaches the shop."""
    from juli_backend.models.platform_kernel import Shop

    return (
        await session.execute(select(Shop.business_id).where(Shop.id == shop_id))
    ).scalar_one_or_none()


def _silver_base(provenance: dict[str, Any], business_id: uuid.UUID | None) -> dict[str, Any]:
    return {
        "shop_id": provenance["shop_id"],
        "business_id": business_id,
        "platform": provenance["platform"],
        "source": provenance["source"],
        "source_rank": _rank(provenance),
        "source_version": provenance["source_version"],
        "raw_payload_id": provenance["raw_payload_id"],
        "captured_at": provenance["captured_at"],
        "updated_at": provenance["updated_at"],
    }


def _has_figure(value: dict[str, Any], figures: tuple[str, ...]) -> bool:
    return any(value.get(name) not in (None, 0) for name in figures)


async def _drop_zero_over_settled(
    session: AsyncSession,
    model: Any,
    key: tuple[str, ...],
    values: list[dict[str, Any]],
    figures: tuple[str, ...],
) -> list[dict[str, Any]]:
    """batch 9 G1 kept for the R0 silver days (coordinator ruling 2): a capture with no non-zero
    figure never replaces a stored row that was read settled (``read_days.settled_through``) and
    holds a non-zero figure. A post with figures costs no query; a fuller later capture lands."""
    from juli_backend.services.ingest.read_days import settled_through

    zero = [v for v in values if not _has_figure(v, figures)]
    if not zero:
        return values
    table = model.__table__
    first = values[0]
    stored = await session.execute(
        select(model).where(
            table.c.shop_id == first["shop_id"],
            table.c.platform == first["platform"],
            table.c.day.in_({v["day"] for v in zero}),
        )
    )
    held = {tuple(getattr(row, k) for k in key): row for row in stored.scalars()}
    refused: set[int] = set()
    for value in zero:
        row = held.get(tuple(value[k] for k in key))
        if (
            row is not None
            and settled_through(row.captured_at) >= value["day"]
            and _has_figure({f: getattr(row, f) for f in figures}, figures)
        ):
            refused.add(id(value))
    if refused:
        logger.info(
            "ingest_capture_refused",
            extra={"table": table.name, "rows": len(refused), "reason": "all_zero"},
        )
    return [v for v in values if id(v) not in refused]


async def _upsert_silver(
    session: AsyncSession,
    model: Any,
    key: tuple[str, ...],
    values: list[dict[str, Any]],
    *,
    merge_extra: bool = False,
) -> None:
    """Insert, or replace the row on ``key`` by the ranked rule (a newer capture of the same rank
    wins, an older one is ignored, a NULL never clears a stored value). ``merge_extra`` (t6a, S1
    ruling 2026-12-30): ``extra`` merges key by key (``rank_guard.merged_json_set``): the winner's
    keys replace, a key it does not state stays."""
    if not values:
        return
    insert = _insert(session)
    table = model.__table__
    dialect = session.get_bind().dialect.name
    for part in _chunks(values):
        stmt = insert(model).values(part)
        mutable = [c for c in part[0] if c not in key and c not in ("id", "created_at")]
        set_ = ranked_set(table, stmt.excluded, mutable, _SILVER_PROVENANCE)
        if merge_extra and "extra" in mutable:
            set_["extra"] = merged_json_set(
                table, stmt.excluded, "extra", dialect, wins=writer_wins(table, stmt.excluded)
            )
            # the change time over the FINAL values (the merge rewrote extra), as gateway._upsert
            set_ = with_change_time(
                table, set_, _SILVER_PROVENANCE, merged_json=("extra",), dialect=dialect
            )
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=list(key),
                set_=set_,
                where=ranked_where(table, stmt.excluded),
            )
        )


async def write_sku_daily(
    session: AsyncSession,
    rows: list[ShopeeSkuPerformanceRow],
    provenance: dict[str, Any],
) -> None:
    """``sku_performance`` -> ``sku_metrics_daily``: one row per SKU-day; a re-post of the day
    replaces it (idempotent); a field Shopee did not send stays NULL, never 0, and an ``extra``
    key it does not state keeps the stored one (t6a)."""
    from juli_backend.models.sku_keyword_daily import SkuMetricsDaily

    base = _silver_base(provenance, await shop_business_id(session, provenance["shop_id"]))
    values = []
    for row in rows:
        fields = row.model_dump(exclude={"date", "extra"})
        open_extra = {
            k: v for k, v in (row.extra or {}).items() if v is None or isinstance(v, int | float)
        }
        values.append({"id": uuid.uuid4(), **base, "day": row.date, **fields, "extra": open_extra})
    values = await _drop_zero_over_settled(session, SkuMetricsDaily, _SKU_KEY, values, SKU_FIGURES)
    await _upsert_silver(session, SkuMetricsDaily, _SKU_KEY, values, merge_extra=True)


async def write_keyword_daily(
    session: AsyncSession,
    rows: list[ShopeeAdsKeywordDailyRow],
    provenance: dict[str, Any],
) -> None:
    """``ads_keyword_daily`` -> ``ads_keyword_metrics_daily``: one row per keyword per finished
    day (the report of one day, never a window spread over days)."""
    from juli_backend.models.sku_keyword_daily import AdsKeywordMetricsDaily

    base = _silver_base(provenance, await shop_business_id(session, provenance["shop_id"]))
    values = [
        {
            "id": uuid.uuid4(),
            **base,
            "day": row.date,
            "campaign_id": row.campaign_id,
            "keyword": row.keyword,
            "match_type": row.match_type or "",
            "impressions": row.impression,
            "clicks": row.click,
            "cost": row.cost,
            "broad_gmv": row.broad_gmv,
            "broad_orders": row.broad_order,
            "direct_gmv": row.direct_gmv,
            "direct_orders": row.direct_order,
        }
        for row in rows
    ]
    values = await _drop_zero_over_settled(
        session, AdsKeywordMetricsDaily, _KEYWORD_DAY_KEY, values, KEYWORD_FIGURES
    )
    await _upsert_silver(session, AdsKeywordMetricsDaily, _KEYWORD_DAY_KEY, values)


async def write_keyword_settings(
    session: AsyncSession,
    rows: list[ShopeeAdsKeywordSettingRow],
    provenance: dict[str, Any],
) -> None:
    """``ads_keyword_settings`` -> the keyword's newest settings snapshot, ``captured_at`` its
    capture (an older capture posted later is ignored)."""
    from juli_backend.models.sku_keyword_daily import AdsKeywordSetting

    base = _silver_base(provenance, await shop_business_id(session, provenance["shop_id"]))
    values = [
        {
            "id": uuid.uuid4(),
            **base,
            "campaign_id": row.campaign_id,
            "keyword": row.keyword,
            "match_type": row.match_type or "",
            "bid_price": row.bid_price,
            "recommended_price": row.recommended_price,
            "keyword_state": row.keyword_state,
        }
        for row in rows
    ]
    await _upsert_silver(session, AdsKeywordSetting, _KEYWORD_SETTING_KEY, values)
