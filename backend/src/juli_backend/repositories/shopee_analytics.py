"""Read-only access to the Shopee tables the analytics read APIs (P90 step 7) aggregate.

Every class here is a :class:`ShopScopedRepo` (or, for the public fee table, a
:class:`SessionRepo`) used for reading only: the writers of these tables are the ingest
gateway (``services/ingest``, one-writer rule) and the settings import. Queries take the
window as plain dates. Order lines are windowed by their stored GMT+7 ``day`` (migration 134),
never by the date of ``ordered_at`` (a ``timestamptz``).

The order-line repo returns the PII-free ``order_lines`` columns only (the table has no buyer
column); ``order_ref`` is a keyed hash and never leaves the service layer.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, case, func, select
from sqlalchemy.orm import defer

from juli_backend.database import Shop
from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.market import (
    CAPTURE_CATEGORY,
    CAPTURE_KEYWORD,
    MarketKeywordMetric,
    MarketListingSnapshot,
)
from juli_backend.models.models import InventoryItem, Product
from juli_backend.models.platform_data import (
    ITEM_LEVEL_VARIATION,
    PlatformItem,
    PlatformPeriodMetric,
    PlatformPromotion,
)
from juli_backend.models.run_changes import ShopRule
from juli_backend.models.shop_keywords import ShopKeywordSeed
from juli_backend.models.shopee_profit import (
    AdCampaignPurpose,
    PlatformFeeFormula,
    PlatformItemSnapshot,
    ShopeeOrderIncome,
    ShopeeOrderLine,
)
from juli_backend.repositories._base import SessionRepo, ShopScopedRepo
from juli_backend.repositories.combo_lines import counted_lines
from juli_backend.repositories.commerce import is_placeholder_product_name

PLATFORM_SHOPEE = "shopee"
PLATFORM_TIKTOK = "tiktok"


#: EG-2: the columns of the three canonical metric tables that no analytics reader uses (audit and
#: provenance only). A reader that opts in (``lean=True``) never loads them: the values every
#: metric reads are unchanged, the bytes per row are not.
AUDIT_COLUMNS = (
    "source",
    "source_rank",
    "source_version",
    "mapper_version",
    "raw_payload_id",
    "captured_at",
    "created_at",
    "updated_at",
    "confidence",
    "platform",
)
#: ``platform_promotions`` also has these columns that the voucher / promotion readers never read.
PROMOTION_UNUSED = ("status", "ordinal", "ends_at", "units", "buyers")


def _lean(
    stmt: Select[Any], model: Any, *, lean: bool, with_extra: bool, more: Collection[str] = ()
) -> Select[Any]:
    """``stmt`` without the columns the caller does not read (``lean``: the audit columns, and
    ``extra`` too when ``with_extra`` is False). The default read is the whole row."""
    if not lean:
        return stmt
    names = [*AUDIT_COLUMNS, *more, *([] if with_extra else ["extra"])]
    return stmt.options(*(defer(getattr(model, n)) for n in names if hasattr(model, n)))


def own_platform(shop_id: uuid.UUID, table: Any) -> ColumnElement[str]:
    """The platform whose rows ``shop_id`` reads from the canonical (platform-neutral) ``table``.

    A TikTok shop reads its TikTok rows; every other read is the Shopee read exactly as before.
    A shop whose ``shops.platform`` is not ``shopee`` but that holds no own-platform row in
    ``table`` (Shopee data fed through the ingest gateway to a shop row still on the column
    default) keeps reading its Shopee rows, and a shop the session cannot see (RLS) keeps the
    Shopee default -- so no Shopee read changes."""
    found = select(Shop.platform).where(Shop.id == shop_id).scalar_subquery()
    has_own = (
        select(table.shop_id)
        .where(table.shop_id == shop_id, table.platform == found)
        .limit(1)
        .exists()
    )
    return case((and_(found != PLATFORM_SHOPEE, has_own), found), else_=PLATFORM_SHOPEE)


class ShopeeOrderLinesRepo(ShopScopedRepo[ShopeeOrderLine]):
    _model = ShopeeOrderLine

    async def in_window(self, shop_id: uuid.UUID, start: date, end: date) -> list[ShopeeOrderLine]:
        """Lines whose order was placed on a day in ``[start, end]`` (platform calendar day)."""
        rows = await self._all(
            self._scoped(
                shop_id,
                ShopeeOrderLine.platform == own_platform(shop_id, ShopeeOrderLine),
                ShopeeOrderLine.day >= start,
                ShopeeOrderLine.day <= end,
            ).order_by(
                ShopeeOrderLine.ordered_at, ShopeeOrderLine.order_ref, ShopeeOrderLine.line_no
            )
        )
        # C9 (E150): a combo's collapsed parent beside its own lines counts once
        return await counted_lines(self._session, shop_id, rows)

    async def day_bounds(self, shop_id: uuid.UUID) -> tuple[date, date] | None:
        stmt = self._scoped(
            shop_id, ShopeeOrderLine.platform == own_platform(shop_id, ShopeeOrderLine)
        ).with_only_columns(func.min(ShopeeOrderLine.day), func.max(ShopeeOrderLine.day))
        first, last = (await self._session.execute(stmt)).one()
        if first is None:
            return None
        return first, last

    async def kol_pair_lines(
        self, shop_id: uuid.UUID, kol_key: str, item_id: str, start: date, end: date
    ) -> list[ShopeeOrderLine]:
        """P91 D-9: the affiliate-marked lines of one KOL x product on days in ``[start, end]``."""
        return await self._all(
            self._scoped(
                shop_id,
                ShopeeOrderLine.platform == own_platform(shop_id, ShopeeOrderLine),
                ShopeeOrderLine.kol_key == kol_key,
                ShopeeOrderLine.item_id == item_id,
                ShopeeOrderLine.day >= start,
                ShopeeOrderLine.day <= end,
            ).order_by(ShopeeOrderLine.ordered_at, ShopeeOrderLine.order_ref)
        )

    async def days_with_lines(self, shop_id: uuid.UUID, start: date, end: date) -> set[date]:
        """Calendar (GMT+7) days in the window that have at least one order line."""
        stmt = self._scoped(
            shop_id,
            ShopeeOrderLine.platform == own_platform(shop_id, ShopeeOrderLine),
            ShopeeOrderLine.day >= start,
            ShopeeOrderLine.day <= end,
        ).with_only_columns(ShopeeOrderLine.day.distinct())
        return {r[0] for r in (await self._session.execute(stmt)).all()}


class ShopeeOrderIncomeRepo(ShopScopedRepo[ShopeeOrderIncome]):
    """The income export's per-order actuals (migration 119), read by ``order_ref``."""

    _model = ShopeeOrderIncome
    CHUNK = 1000

    async def for_refs(self, shop_id: uuid.UUID, refs: Collection[str]) -> list[ShopeeOrderIncome]:
        """The income rows of the given orders (a ref with none is simply absent)."""
        ordered = sorted(set(refs))
        out: list[ShopeeOrderIncome] = []
        for start in range(0, len(ordered), self.CHUNK):
            part = ordered[start : start + self.CHUNK]
            out.extend(
                await self._all(
                    self._scoped(
                        shop_id,
                        ShopeeOrderIncome.platform == own_platform(shop_id, ShopeeOrderIncome),
                        ShopeeOrderIncome.order_ref.in_(part),
                    )
                )
            )
        return out

    async def count_in_window(self, shop_id: uuid.UUID, start: date, end: date) -> int:
        """Income rows whose order was placed on a day in ``[start, end]``."""
        stmt = self._scoped(
            shop_id,
            ShopeeOrderIncome.platform == own_platform(shop_id, ShopeeOrderIncome),
            ShopeeOrderIncome.ordered_on >= start,
            ShopeeOrderIncome.ordered_on <= end,
        ).with_only_columns(func.count())
        return int((await self._session.execute(stmt)).scalar_one())


class PlatformDailyMetricsRepo(ShopScopedRepo[PlatformDailyMetric]):
    _model = PlatformDailyMetric

    async def window(
        self,
        shop_id: uuid.UUID,
        *,
        datasets: Collection[str],
        start: date,
        end: date,
        streams: Collection[str] | None = None,
        order_types: Collection[str] | None = None,
        item_id: str | None = None,
        any_item: bool = False,
        lean: bool = False,
        with_extra: bool = True,
    ) -> list[PlatformDailyMetric]:
        """Day rows in ``[start, end]``. ``item_id`` None = shop level (``''``) unless
        ``any_item`` asks for shop and item rows alike."""
        stmt = self._scoped(
            shop_id,
            PlatformDailyMetric.platform == own_platform(shop_id, PlatformDailyMetric),
            PlatformDailyMetric.dataset.in_(list(datasets)),
            PlatformDailyMetric.day >= start,
            PlatformDailyMetric.day <= end,
        )
        if streams is not None:
            stmt = stmt.where(PlatformDailyMetric.stream.in_(list(streams)))
        if order_types is not None:
            stmt = stmt.where(PlatformDailyMetric.order_type.in_(list(order_types)))
        if not any_item:
            stmt = stmt.where(PlatformDailyMetric.item_id == (item_id or ""))
        return await self._all(_lean(stmt, PlatformDailyMetric, lean=lean, with_extra=with_extra))

    async def latest_day(self, shop_id: uuid.UUID, dataset: str) -> date | None:
        stmt = self._scoped(
            shop_id,
            PlatformDailyMetric.platform == own_platform(shop_id, PlatformDailyMetric),
            PlatformDailyMetric.dataset == dataset,
        ).with_only_columns(func.max(PlatformDailyMetric.day))
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def latest_days(self, shop_id: uuid.UUID) -> dict[str, date]:
        """The newest ``day`` of every dataset the shop has day rows for."""
        stmt = (
            self._scoped(
                shop_id, PlatformDailyMetric.platform == own_platform(shop_id, PlatformDailyMetric)
            )
            .with_only_columns(PlatformDailyMetric.dataset, func.max(PlatformDailyMetric.day))
            .group_by(PlatformDailyMetric.dataset)
        )
        return {d: day for d, day in (await self._session.execute(stmt)).all() if day is not None}


#: EG-7: wanted days closer than this share one span read; a wider gap starts a new span, so a
#: sparse day list never reads the period rows of the months between its days
SPAN_GAP_DAYS = 7


def span_segments(days: Collection[date]) -> list[tuple[date, date]]:
    """The days cut into runs whose neighbours are at most ``SPAN_GAP_DAYS`` apart."""
    out: list[list[date]] = []
    for day in sorted(set(days)):
        if out and (day - out[-1][1]).days <= SPAN_GAP_DAYS:
            out[-1][1] = day
        else:
            out.append([day, day])
    return [(a, b) for a, b in out]


@dataclass
class _SpanReads:
    """EG-7: the overlapping period and promotion rows of one shop, read once per span."""

    shop_id: uuid.UUID
    spans: list[tuple[date, date]]
    #: read key -> [(fetched from, fetched to, the rows overlapping that range)]
    rows: dict[tuple[Any, ...], list[tuple[date, date, list[Any]]]] = field(default_factory=dict)


_SPAN_READS: ContextVar[_SpanReads | None] = ContextVar("period_span_reads", default=None)


@contextmanager
def period_span_reads(shop_id: uuid.UUID, days: Collection[date]) -> Iterator[None]:
    """EG-7: inside this block, ``overlapping`` reads of ``shop_id`` are served from memory once
    a read has covered their window: the same rows (the period and promotion tables are not
    written inside the block). A window inside one run of ``days`` (:func:`span_segments`) is
    read for the whole run; a window around a day (``day - 45 .. day + 45``) for that window
    widened by the run's length on both sides, so the next days' windows are covered too."""
    token = _SPAN_READS.set(_SpanReads(shop_id, span_segments(days)))
    try:
        yield
    finally:
        _SPAN_READS.reset(token)


def _fetch_range(reads: _SpanReads, start: date, end: date) -> tuple[date, date]:
    """What one read fetches for the window ``[start, end]`` (see :func:`period_span_reads`)."""
    for lo, hi in reads.spans:
        if lo <= start and end <= hi:
            return lo, hi
    mid = start + (end - start) / 2

    def distance(span: tuple[date, date]) -> int:
        return 0 if span[0] <= mid <= span[1] else min(abs((mid - d).days) for d in span)

    lo, hi = min(reads.spans, key=distance)
    return start - (hi - lo), end + (hi - lo)


async def _span_read(
    shop_id: uuid.UUID, start: date, end: date, key: tuple[Any, ...], read: Any
) -> list[Any] | None:
    """The window's rows from the active span reads (one database read per key and range), or
    None when no span reads are active for this shop."""
    reads = _SPAN_READS.get()
    if reads is None or reads.shop_id != shop_id or not reads.spans:
        return None
    held = reads.rows.setdefault(key, [])
    for lo, hi, rows in held:
        if lo <= start and end <= hi:
            return _overlap(rows, start, end)
    lo, hi = _fetch_range(reads, start, end)
    rows = await read(lo, hi)
    held.append((lo, hi, rows))
    return _overlap(rows, start, end)


def _overlap(rows: list[Any], start: date, end: date) -> list[Any]:
    return [r for r in rows if r.period_start <= end and r.period_end >= start]


def _keys(values: Collection[str] | None) -> tuple[str, ...] | None:
    return None if values is None else tuple(sorted(values))


class PlatformPeriodMetricsRepo(ShopScopedRepo[PlatformPeriodMetric]):
    _model = PlatformPeriodMetric

    async def overlapping(
        self,
        shop_id: uuid.UUID,
        *,
        datasets: Collection[str],
        start: date,
        end: date,
        order_types: Collection[str] | None = None,
        item_id: str | None = None,
        any_item: bool = True,
        lean: bool = False,
        with_extra: bool = True,
    ) -> list[PlatformPeriodMetric]:
        """Period rows that overlap ``[start, end]`` at all (the caller picks which to use:
        periods overlap each other and are never added blindly). Inside
        :func:`period_span_reads` a read already covering the window serves it (EG-7)."""
        key = ("period", _keys(datasets), _keys(order_types), item_id, any_item, lean, with_extra)

        async def read(lo: date, hi: date) -> list[PlatformPeriodMetric]:
            return await self._overlapping(
                shop_id, datasets=datasets, start=lo, end=hi, order_types=order_types,
                item_id=item_id, any_item=any_item, lean=lean, with_extra=with_extra,
            )  # fmt: skip

        spanned = await _span_read(shop_id, start, end, key, read)
        if spanned is not None:
            return spanned
        return await self._overlapping(
            shop_id, datasets=datasets, start=start, end=end, order_types=order_types,
            item_id=item_id, any_item=any_item, lean=lean, with_extra=with_extra,
        )  # fmt: skip

    async def _overlapping(
        self,
        shop_id: uuid.UUID,
        *,
        datasets: Collection[str],
        start: date,
        end: date,
        order_types: Collection[str] | None,
        item_id: str | None,
        any_item: bool,
        lean: bool,
        with_extra: bool,
    ) -> list[PlatformPeriodMetric]:
        stmt = self._scoped(
            shop_id,
            PlatformPeriodMetric.platform == own_platform(shop_id, PlatformPeriodMetric),
            PlatformPeriodMetric.dataset.in_(list(datasets)),
            PlatformPeriodMetric.period_start <= end,
            PlatformPeriodMetric.period_end >= start,
        )
        if order_types is not None:
            stmt = stmt.where(PlatformPeriodMetric.order_type.in_(list(order_types)))
        if not any_item:
            stmt = stmt.where(PlatformPeriodMetric.item_id == (item_id or ""))
        return await self._all(_lean(stmt, PlatformPeriodMetric, lean=lean, with_extra=with_extra))

    async def latest_ends(self, shop_id: uuid.UUID) -> dict[str, date]:
        """The newest ``period_end`` of every dataset the shop has period rows for."""
        stmt = (
            self._scoped(
                shop_id,
                PlatformPeriodMetric.platform == own_platform(shop_id, PlatformPeriodMetric),
            )
            .with_only_columns(
                PlatformPeriodMetric.dataset, func.max(PlatformPeriodMetric.period_end)
            )
            .group_by(PlatformPeriodMetric.dataset)
        )
        return {d: end for d, end in (await self._session.execute(stmt)).all() if end is not None}


def _real_name(*candidates: str | None) -> str | None:
    """The first candidate that names the product (not blank, not the poll's "Unknown")."""
    return next(
        (c.strip() for c in candidates if c and not is_placeholder_product_name(c)),
        None,
    )


@dataclass(frozen=True)
class ListedProduct:
    """What the commerce sync stores of one TikTok product."""

    title: str | None
    #: ``products.price``: the FIRST variation's price (``mapping.normalize_product``)
    price: Decimal | None
    #: one stored quantity per SKU row (``inventory_items``)
    sku_quantities: tuple[int, ...]


def _tiktok_only(shop_id: uuid.UUID) -> ColumnElement[bool]:
    """True only when the shop is a TikTok shop: these reads answer nothing for another."""
    platform = select(Shop.platform).where(Shop.id == shop_id).scalar_subquery()
    return platform == PLATFORM_TIKTOK


class _TikTokProducts(ShopScopedRepo[Product]):
    _model = Product

    async def rows(self, shop_id: uuid.UUID, *criteria: Any) -> list[Product]:
        return await self._all(self._scoped(shop_id, _tiktok_only(shop_id), *criteria))

    async def has(self, shop_id: uuid.UUID, item_id: str) -> bool:
        return await self._exists(
            self._scoped(
                shop_id, _tiktok_only(shop_id), Product.tiktok_product_id == item_id
            ).with_only_columns(Product.id)
        )


class _TikTokSkus(ShopScopedRepo[InventoryItem]):
    _model = InventoryItem

    async def of_product(self, shop_id: uuid.UUID, item_id: str) -> list[InventoryItem]:
        return await self._all(self._scoped(shop_id, InventoryItem.tiktok_product_id == item_id))


class PlatformItemsRepo(ShopScopedRepo[PlatformItem]):
    """``platform_items``, and for a TikTok shop (whose jobs write none) its ``products`` /
    ``inventory_items``. The latter reads answer nothing for any other platform."""

    _model = PlatformItem

    async def all_items(self, shop_id: uuid.UUID) -> list[PlatformItem]:
        return await self._all(
            self._scoped(shop_id, PlatformItem.platform == own_platform(shop_id, PlatformItem))
        )

    async def has_item(self, shop_id: uuid.UUID, item_id: str) -> bool:
        """Whether the shop's own listing names this item: a ``platform_items`` item-level row,
        or for a TikTok shop (whose jobs write no ``platform_items``) a ``products`` row
        (b6-gap-tiktok-items-422)."""
        if await self._session.scalar(select(_tiktok_only(shop_id))):
            return await _TikTokProducts(self._session).has(shop_id, item_id)
        return await self._exists(
            self._scoped(
                shop_id,
                PlatformItem.platform == own_platform(shop_id, PlatformItem),
                PlatformItem.item_id == item_id,
                PlatformItem.variation_id == ITEM_LEVEL_VARIATION,
            ).with_only_columns(PlatformItem.id)
        )

    async def listed_names(self, shop_id: uuid.UUID) -> dict[str, str]:
        """TikTok product id -> its ``products`` title (else name); unnamed ones are absent."""
        products = await _TikTokProducts(self._session).rows(shop_id)
        named = ((p.tiktok_product_id, _real_name(p.title, p.name)) for p in products)
        return {item_id: name for item_id, name in named if name is not None}

    async def listed_statuses(self, shop_id: uuid.UUID) -> dict[str, str]:
        """TikTok product id -> its stored ``products`` status; products with none are absent."""
        products = await _TikTokProducts(self._session).rows(shop_id)
        return {p.tiktok_product_id: p.status for p in products if p.status}

    async def listed_product(self, shop_id: uuid.UUID, item_id: str) -> ListedProduct | None:
        """One TikTok product's stored title, price and SKU quantities; None when not listed."""
        found = await _TikTokProducts(self._session).rows(
            shop_id, Product.tiktok_product_id == item_id
        )
        if not found:
            return None
        skus = await _TikTokSkus(self._session).of_product(shop_id, item_id)
        product = found[0]
        return ListedProduct(
            _real_name(product.title, product.name),
            product.price,
            tuple(s.quantity for s in skus),
        )


class PlatformItemSnapshotsRepo(ShopScopedRepo[PlatformItemSnapshot]):
    _model = PlatformItemSnapshot

    async def latest_per_item(
        self, shop_id: uuid.UUID, item_ids: Collection[str] | None = None
    ) -> list[PlatformItemSnapshot]:
        """The newest snapshot of every (item, variation). ``item_ids`` narrows the grouping
        subquery too, so asking for a few items reads only their rows, not the shop's whole
        history (batch-1125-idx)."""
        grouped = self._scoped(
            shop_id,
            PlatformItemSnapshot.platform == own_platform(shop_id, PlatformItemSnapshot),
        )
        if item_ids is not None:
            grouped = grouped.where(PlatformItemSnapshot.item_id.in_(list(item_ids)))
        newest = (
            grouped.with_only_columns(
                PlatformItemSnapshot.item_id.label("item_id"),
                PlatformItemSnapshot.variation_id.label("variation_id"),
                func.max(PlatformItemSnapshot.captured_at).label("captured_at"),
            )
            .group_by(PlatformItemSnapshot.item_id, PlatformItemSnapshot.variation_id)
            .subquery()
        )
        stmt = self._scoped(
            shop_id, PlatformItemSnapshot.platform == own_platform(shop_id, PlatformItemSnapshot)
        ).join(
            newest,
            (PlatformItemSnapshot.item_id == newest.c.item_id)
            & (PlatformItemSnapshot.variation_id == newest.c.variation_id)
            & (PlatformItemSnapshot.captured_at == newest.c.captured_at),
        )
        if item_ids is not None:
            stmt = stmt.where(PlatformItemSnapshot.item_id.in_(list(item_ids)))
        return await self._all(stmt)

    async def history(
        self, shop_id: uuid.UUID, item_id: str, limit: int = 50
    ) -> list[PlatformItemSnapshot]:
        """The item's own snapshots (variation ``''``), newest first -- one per change."""
        stmt = (
            self._scoped(
                shop_id,
                PlatformItemSnapshot.platform == own_platform(shop_id, PlatformItemSnapshot),
                PlatformItemSnapshot.item_id == item_id,
                PlatformItemSnapshot.variation_id == "",
            )
            .order_by(PlatformItemSnapshot.captured_at.desc())
            .limit(limit)
        )
        return await self._all(stmt)

    async def latest_capture(self, shop_id: uuid.UUID) -> datetime | None:
        stmt = self._scoped(
            shop_id, PlatformItemSnapshot.platform == own_platform(shop_id, PlatformItemSnapshot)
        ).with_only_columns(func.max(PlatformItemSnapshot.captured_at))
        return (await self._session.execute(stmt)).scalar_one_or_none()


class PlatformPromotionsRepo(ShopScopedRepo[PlatformPromotion]):
    _model = PlatformPromotion

    async def overlapping(
        self,
        shop_id: uuid.UUID,
        *,
        promo_types: Collection[str],
        start: date,
        end: date,
        order_types: Collection[str] | None = None,
        lean: bool = False,
        with_extra: bool = True,
    ) -> list[PlatformPromotion]:
        """Promotion rows that overlap ``[start, end]``; inside :func:`period_span_reads` a
        read already covering the window serves it (EG-7)."""
        key = ("promotion", _keys(promo_types), _keys(order_types), lean, with_extra)

        async def read(lo: date, hi: date) -> list[PlatformPromotion]:
            return await self._overlapping(
                shop_id, promo_types=promo_types, start=lo, end=hi, order_types=order_types,
                lean=lean, with_extra=with_extra,
            )  # fmt: skip

        spanned = await _span_read(shop_id, start, end, key, read)
        if spanned is not None:
            return spanned
        return await self._overlapping(
            shop_id, promo_types=promo_types, start=start, end=end, order_types=order_types,
            lean=lean, with_extra=with_extra,
        )  # fmt: skip

    async def _overlapping(
        self,
        shop_id: uuid.UUID,
        *,
        promo_types: Collection[str],
        start: date,
        end: date,
        order_types: Collection[str] | None,
        lean: bool,
        with_extra: bool,
    ) -> list[PlatformPromotion]:
        stmt = self._scoped(
            shop_id,
            PlatformPromotion.platform == own_platform(shop_id, PlatformPromotion),
            PlatformPromotion.promo_type.in_(list(promo_types)),
            PlatformPromotion.period_start <= end,
            PlatformPromotion.period_end >= start,
        )
        if order_types is not None:
            stmt = stmt.where(PlatformPromotion.order_type.in_(list(order_types)))
        return await self._all(
            _lean(
                stmt,
                PlatformPromotion,
                lean=lean,
                with_extra=with_extra,
                more=PROMOTION_UNUSED,
            )
        )


class ShopRulesReadRepo(ShopScopedRepo[ShopRule]):
    """The CURRENT rule projection (``shop_rules``); history is ``shop_rule_versions``."""

    _model = ShopRule

    async def current(
        self, shop_id: uuid.UUID, rule_keys: Collection[str] | None = None
    ) -> list[ShopRule]:
        stmt = self._scoped(shop_id)
        if rule_keys is not None:
            stmt = stmt.where(ShopRule.rule_key.in_(list(rule_keys)))
        return await self._all(stmt)


class ShopKeywordSeedsReadRepo(ShopScopedRepo[ShopKeywordSeed]):
    _model = ShopKeywordSeed

    async def roled(self, shop_id: uuid.UUID) -> list[ShopKeywordSeed]:
        return await self._all(
            self._scoped(
                shop_id,
                ShopKeywordSeed.platform == own_platform(shop_id, ShopKeywordSeed),
                ShopKeywordSeed.enabled.is_(True),
                ShopKeywordSeed.role.is_not(None),
            )
        )


class AdCampaignPurposesReadRepo(ShopScopedRepo[AdCampaignPurpose]):
    _model = AdCampaignPurpose

    async def latest(self, shop_id: uuid.UUID) -> list[AdCampaignPurpose]:
        """The newest purpose row of each campaign key."""
        rows = await self._all(
            self._scoped(
                shop_id, AdCampaignPurpose.platform == own_platform(shop_id, AdCampaignPurpose)
            ).order_by(AdCampaignPurpose.campaign_key, AdCampaignPurpose.set_at.desc())
        )
        seen: set[str] = set()
        out: list[AdCampaignPurpose] = []
        for row in rows:
            if row.campaign_key not in seen:
                seen.add(row.campaign_key)
                out.append(row)
        return out


class PlatformFeeFormulasReadRepo(SessionRepo):
    """Public reference table (no ``shop_id``): the platform's versioned fee policy."""

    async def for_platform(self, platform: str = PLATFORM_SHOPEE) -> Sequence[PlatformFeeFormula]:
        return await self._all(
            select(PlatformFeeFormula).where(PlatformFeeFormula.platform == platform)
        )


class MarketKeywordMetricsReadRepo(SessionRepo):
    """Public lane: the newest collected numbers for a set of keywords."""

    async def latest(self, keywords: Collection[str]) -> list[MarketKeywordMetric]:
        if not keywords:
            return []
        rows = await self._all(
            select(MarketKeywordMetric)
            .where(
                MarketKeywordMetric.keyword.in_(list(keywords)),
                MarketKeywordMetric.status == "ok",
            )
            .order_by(MarketKeywordMetric.keyword, MarketKeywordMetric.collected_on.desc())
        )
        seen: set[str] = set()
        out: list[MarketKeywordMetric] = []
        for row in rows:
            if row.keyword not in seen:
                seen.add(row.keyword)
                out.append(row)
        return out

    async def related(
        self, seeds: Collection[str], *, limit: int = 300
    ) -> list[MarketKeywordMetric]:
        """P92: the other keywords the lookups of these seeds listed (``keyword != seed``), the
        newest numbers of each, highest volume first."""
        if not seeds:
            return []
        rows = await self._all(
            select(MarketKeywordMetric)
            .where(
                MarketKeywordMetric.seed.in_(list(seeds)),
                MarketKeywordMetric.keyword != MarketKeywordMetric.seed,
                MarketKeywordMetric.status == "ok",
            )
            .order_by(MarketKeywordMetric.keyword, MarketKeywordMetric.collected_on.desc())
        )
        newest: dict[str, MarketKeywordMetric] = {}
        for row in rows:
            newest.setdefault(row.keyword, row)
        ordered = sorted(newest.values(), key=lambda r: (-(r.volume or 0), r.keyword))
        return ordered[:limit]


class MarketListingsReadRepo(SessionRepo):
    """Public lane: the search cards the owner collected (competitor titles)."""

    async def top_titles(
        self, keywords: Collection[str], *, per_keyword: int = 10
    ) -> dict[str, list[str]]:
        """Per keyword the titles of its newest collection, best position first."""
        if not keywords:
            return {}
        rows = await self._all(
            select(MarketListingSnapshot)
            .where(
                MarketListingSnapshot.capture_kind == CAPTURE_KEYWORD,
                MarketListingSnapshot.keyword.in_(list(keywords)),
                MarketListingSnapshot.title.is_not(None),
            )
            .order_by(
                MarketListingSnapshot.keyword,
                MarketListingSnapshot.collected_at.desc(),
                MarketListingSnapshot.page,
                MarketListingSnapshot.pos,
            )
        )
        newest: dict[str, datetime] = {}
        out: dict[str, list[str]] = {}
        for row in rows:
            at = newest.setdefault(row.keyword, row.collected_at)
            if row.collected_at != at or len(out.setdefault(row.keyword, [])) >= per_keyword:
                continue
            if row.title:
                out[row.keyword].append(row.title)
        return out

    async def latest_page1(
        self, keywords: Collection[str]
    ) -> dict[str, tuple[datetime, list[MarketListingSnapshot]]]:
        """P92 B-10: per keyword the cards of its newest page-1 collection (relevancy sort), best
        position first. A keyword never collected is absent. c0356 t4: a collection whose cards
        were all posted by Connector 0.3.56 or newer is preferred over a newer older-version one
        (its ``isAd`` flagged organic cards); with none, the newest of any version is returned."""
        # imported here: the ingest package imports this module's package (a cycle at load time)
        from juli_backend.services.ingest import min_version

        out: dict[str, tuple[datetime, list[MarketListingSnapshot]]] = {}
        for keyword in dict.fromkeys(keywords):
            captures = (
                await self._session.execute(
                    select(MarketListingSnapshot.collected_at, MarketListingSnapshot.extra).where(
                        MarketListingSnapshot.platform == "shopee",
                        MarketListingSnapshot.capture_kind == CAPTURE_KEYWORD,
                        MarketListingSnapshot.keyword == keyword,
                        MarketListingSnapshot.sort == "relevancy",
                        MarketListingSnapshot.page == 1,
                    )
                )
            ).all()
            if not captures:
                continue
            fixed: dict[datetime, bool] = {}
            for at, extra in captures:
                # numeric compare in Python (never a string one); one older card spoils its capture
                ok = min_version.at_least(
                    (extra or {}).get("source_version"), min_version.VERSION_0_3_56
                )
                fixed[at] = fixed.get(at, True) and ok
            newest = max((at for at, ok in fixed.items() if ok), default=max(fixed))
            cards = await self._all(
                select(MarketListingSnapshot)
                .where(
                    MarketListingSnapshot.platform == "shopee",
                    MarketListingSnapshot.capture_kind == CAPTURE_KEYWORD,
                    MarketListingSnapshot.keyword == keyword,
                    MarketListingSnapshot.sort == "relevancy",
                    MarketListingSnapshot.page == 1,
                    MarketListingSnapshot.collected_at == newest,
                )
                .order_by(MarketListingSnapshot.pos)
            )
            out[keyword] = (newest, list(cards))
        return out

    async def latest_page1_category(
        self, category_ids: Collection[str], *, platform: str
    ) -> dict[str, tuple[datetime, list[MarketListingSnapshot]]]:
        """ETL-I2 category half (migration 173): per Shopee leaf ``catid`` the cards of its newest
        category page 1 (relevancy sort), best position first; the category twin of
        :meth:`latest_page1`, one statement per category (the newest capture is a subquery). A
        category never collected is absent."""
        out: dict[str, tuple[datetime, list[MarketListingSnapshot]]] = {}
        for category_id in dict.fromkeys(category_ids):
            page = (
                MarketListingSnapshot.platform == platform,
                MarketListingSnapshot.capture_kind == CAPTURE_CATEGORY,
                MarketListingSnapshot.category_id == category_id,
                MarketListingSnapshot.sort == "relevancy",
                MarketListingSnapshot.page == 1,
            )
            newest = select(func.max(MarketListingSnapshot.collected_at)).where(*page)
            cards = list(
                await self._all(
                    select(MarketListingSnapshot)
                    .where(*page, MarketListingSnapshot.collected_at == newest.scalar_subquery())
                    .order_by(MarketListingSnapshot.pos)
                )
            )
            if cards:
                out[category_id] = (cards[0].collected_at, cards)
        return out


__all__ = [
    "AdCampaignPurposesReadRepo",
    "MarketKeywordMetricsReadRepo",
    "MarketListingsReadRepo",
    "PlatformDailyMetricsRepo",
    "PlatformFeeFormulasReadRepo",
    "PlatformItemSnapshotsRepo",
    "ListedProduct",
    "PlatformItemsRepo",
    "PlatformPeriodMetricsRepo",
    "PlatformPromotionsRepo",
    "ShopKeywordSeedsReadRepo",
    "ShopRulesReadRepo",
    "ShopeeOrderIncomeRepo",
    "ShopeeOrderLinesRepo",
]
