"""Stored data -> the plain inputs the builders compute on, per shop and window.

Every function reads through a repository (``repositories/shopee_analytics.py``) inside the
caller's shop scope and returns detached dataclasses; nothing here computes a metric. The
rules about WHICH stored rows stand in for a window live here, in one place:

- Shopee's own totals (GMV, orders, flows) come from day rows when they cover every day of the
  window, else from the period rows (:func:`windows.choose_periods`), else from the partial day
  rows -- and every result states its ``basis`` and how many days it covers.
- File exports outrank the connector for the same key (D-5); the connector's
  ``item_traffic_sources`` day rows fill product x source where no file period covers.
- Ads are the ads section's own "đơn đã đặt" figures; they are never added to confirmed totals.
- Order lines are read by order date; ``order_ref`` (a keyed hash) never leaves this package.
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.money import dec_or_zero, opt_decimal
from juli_backend.models.ingest import PLATFORM_SHOPEE, PlatformDailyMetric
from juli_backend.models.models import Shop
from juli_backend.models.shopee_profit import ShopeeOrderIncome, ShopeeOrderLine
from juli_backend.repositories import (
    AdCampaignPurposesReadRepo,
    MarketKeywordMetricsReadRepo,
    PlatformDailyMetricsRepo,
    PlatformFeeFormulasReadRepo,
    PlatformItemSnapshotsRepo,
    PlatformItemsRepo,
    PlatformPeriodMetricsRepo,
    PlatformPromotionsRepo,
    ShopeeOrderLinesRepo,
    ShopKeywordSeedsReadRepo,
    ShopRulesReadRepo,
)
from juli_backend.repositories.shopee_analytics import ShopeeOrderIncomeRepo
from juli_backend.services.ops.access import ops_role
from juli_backend.services.shopee_analytics import campaign_ad_days, fee_table
from juli_backend.services.shopee_analytics.catalog import (
    Catalog,
    RawItem,
    RawSnapshot,
    build_catalog,
)
from juli_backend.services.shopee_analytics.engine import RawLine
from juli_backend.services.shopee_analytics.product_ads import (
    CampaignDayRow,
    ProductAdsInput,
    ReportRow,
)
from juli_backend.services.shopee_analytics.rules_view import (
    RULE_KEYS_READ,
    ProfitRules,
    RuleRow,
    read_rules,
    with_sku_aliases,
)
from juli_backend.services.shopee_analytics.stored import (
    OutcomeCover,
    last_complete_day,
    outcome_cover,
)
from juli_backend.services.shopee_analytics.windows import (
    Anchor,
    PeriodChoice,
    Window,
    choose_anchor,
    choose_periods,
)
from juli_backend.services.shopee_profit import as_of_store, settled_fee_rates
from juli_backend.services.shopee_profit.ads_days import (
    SOURCE_CONNECTOR,
    SOURCE_DAILY_REPORT,
    DayAds,
    TypeFigure,
    add_income_topup,
    resolve_ad_days,
)
from juli_backend.services.shopee_profit.ads_sources import (
    AdDay,
    AdSpendResult,
    AdWindow,
    resolve_ad_spend,
)
from juli_backend.services.shopee_profit.fees import FeeSchedule
from juli_backend.services.shopee_profit.flows import FlowRow, FlowSource
from juli_backend.services.shopee_profit.income import IncomeOrder
from juli_backend.services.shopee_profit.money import ZERO

CONFIRMED = "confirmed"
PLACED = "placed"
TRAFFIC_DAILY = "traffic_overview"
TRAFFIC_PERIOD = "traffic_overview_period"
ITEM_SOURCE_PERIOD = "item_by_source_period"
ITEM_SOURCE_DAILY = ("item_traffic_sources", "item_by_source")
PRODUCT_PERIOD = "product_period"
SHOP_OVERVIEW_DAILY = "shop_overview"
SHOP_OVERVIEW_PERIOD = "shop_overview_period"

STREAM_TO_SOURCE: dict[str, FlowSource] = {
    "product_card": FlowSource.THE_SAN_PHAM_TOTAL,
    "seller_live": FlowSource.LIVE,
    "seller_video": FlowSource.VIDEO,
    "affiliate": FlowSource.LIEN_KET,
}
#: Children of Thẻ sản phẩm (contract 2); ``shop_page`` is Trang shop, a flow of its own.
CARD_CHILDREN: tuple[str, ...] = ("search", "recommend", "cart", "my_orders", "promo", "other")
TRANG_SHOP_SEGMENT = "shop_page"


#: Kernel coercions (R1): ``_d`` keeps None, ``_z`` reads None as 0. Local names kept for F1.
_d = opt_decimal
_z = dec_or_zero


def campaign_day_spend(extra: Any) -> Decimal:
    """One Connector campaign-day's spend (``ads_campaign_daily``): the row's ``cost``, never the
    CSV-only ``ads_expense``. The ONE read of that figure: the Tổng quan / Quảng cáo ad days
    (:func:`_connector_ad_days`) and Đo lường (``measure.campaign_days_of``) both call it."""
    return _z((extra or {}).get("cost"))


def campaign_day_spend_known(extra: Any) -> Decimal | None:
    """:func:`campaign_day_spend` that keeps an ABSENT ``cost`` as ``None`` (unknown); a stated 0
    stays 0. The CSV-only ``ads_expense`` is never read here."""
    return _d((extra or {}).get("cost"))


@dataclass
class Agg:
    """Summed counts of one source (None = the source reports none, never 0)."""

    views: Decimal | None = None
    clicks: Decimal | None = None
    orders: Decimal = ZERO
    gmv: Decimal = ZERO

    def add(self, views: Any, clicks: Any, orders: Any, gmv: Any) -> None:
        if views is not None:
            self.views = (self.views or ZERO) + Decimal(str(views))
        if clicks is not None:
            self.clicks = (self.clicks or ZERO) + Decimal(str(clicks))
        self.orders += _z(orders)
        self.gmv += _z(gmv)


def _int(value: Decimal | None) -> int | None:
    return None if value is None else int(value.to_integral_value())


# ---------------------------------------------------------------------------------------
# Shop context: catalogue, rules, fee schedules
# ---------------------------------------------------------------------------------------


@dataclass
class ShopContext:
    catalog: Catalog
    rules: ProfitRules
    formula_rows: list[fee_table.FormulaRow]
    purposes: dict[str, str] = field(default_factory=dict)  # campaign key -> purpose
    snapshot_times: dict[str, Any] = field(default_factory=dict)
    #: F4: phí dịch vụ rate learned from the shop's income rows (None = not enrolled)
    service_rate: Decimal | None = None
    #: the shop's learned flat PiShip line (None = no fee_piship rows: no component)
    piship: fee_table.PiShipLine | None = None
    #: per-item phí cố định rates learned from settled orders, and the items too young to learn
    item_rates: Mapping[str, Decimal] = field(default_factory=dict)
    not_learned_items: Mapping[str, int] = field(default_factory=dict)
    #: a settlement-only shop (TikTok): the stamp of the rates learned on its own settled orders
    #: (``"none"`` = nothing learned, so an unsettled order's fee is unknown); None for Shopee
    settled_stamp: str | None = None

    @property
    def fee_stamp(self) -> str:
        """What a stored day records as the fee estimate it used (see ``fee_table.fee_stamp``)."""
        if self.settled_stamp is not None:
            return self.settled_stamp
        return fee_table.fee_stamp(self.service_rate, self.piship, self.item_rates)

    def db_schedules(self, item_ids: list[str]) -> dict[str, FeeSchedule]:
        out: dict[str, FeeSchedule] = {}
        if not self.formula_rows:
            return out
        for item_id in item_ids:
            info = self.catalog.items.get(item_id)
            schedule = fee_table.schedule_from_rows(
                self.formula_rows, info.category_path if info else None
            )
            if schedule is not None:
                out[item_id] = schedule
        return out


SERVICE_RATE_ROWS = 3000


async def _service_rate(session: AsyncSession, shop_id: uuid.UUID) -> Decimal | None:
    """F4: the shop's phí dịch vụ rate from its newest income rows (never hard-coded per shop)."""
    stmt = (
        select(
            ShopeeOrderIncome.paid_on,
            ShopeeOrderIncome.product_price,
            ShopeeOrderIncome.fee_service,
            ShopeeOrderIncome.fee_infra,
            ShopeeOrderIncome.fee_voucher_xtra,
        )
        .where(ShopeeOrderIncome.shop_id == shop_id, ShopeeOrderIncome.platform == PLATFORM_SHOPEE)
        .order_by(ShopeeOrderIncome.paid_on.desc().nulls_last())
        .limit(SERVICE_RATE_ROWS)
    )
    return fee_table.learn_service_rate_recent(
        tuple(r) for r in (await session.execute(stmt)).all()
    )


async def _piship_line(session: AsyncSession, shop_id: uuid.UUID) -> fee_table.PiShipLine | None:
    """The shop's flat PiShip line from its newest settled orders (None = it has none)."""
    stmt = (
        select(ShopeeOrderIncome.ordered_on, ShopeeOrderIncome.fee_piship)
        .where(ShopeeOrderIncome.shop_id == shop_id, ShopeeOrderIncome.platform == PLATFORM_SHOPEE)
        .order_by(ShopeeOrderIncome.ordered_on.desc().nulls_last())
        .limit(SERVICE_RATE_ROWS)
    )
    return fee_table.learn_piship_line_recent((r[0], r[1]) for r in (await session.execute(stmt)))


def item_fee_base(line: Any) -> Any:
    """SQL fee base of one order line (= ``OrderLine.buyer_paid``): deal price x qty less the
    shop's voucher share and the combo discount, except a Connector combo line (promo_kind
    "bundle", source "extension", see ``combo_in_price``) whose deal price already holds the
    combo: its bundle_discount is information only."""
    combo_in_price = (line.promo_kind == "bundle") & (line.source == "extension")
    return (
        line.deal_price * line.qty
        - func.coalesce(line.shop_voucher_share, 0)
        - case((combo_in_price, 0), else_=func.coalesce(line.bundle_discount, 0))
    )


async def _item_rates(session: AsyncSession, shop_id: uuid.UUID) -> fee_table.ItemRateLearning:
    """Per-item phí cố định rates from the shop's settled single-item orders of the learning
    window (fee base = buyer_paid, see ``item_fee_base``)."""
    newest = (
        await session.execute(
            select(func.max(ShopeeOrderIncome.ordered_on)).where(
                ShopeeOrderIncome.shop_id == shop_id, ShopeeOrderIncome.platform == PLATFORM_SHOPEE
            )
        )
    ).scalar()
    if newest is None:
        return fee_table.ItemRateLearning({}, {})
    line, inc = ShopeeOrderLine, ShopeeOrderIncome
    base = item_fee_base(line)
    stmt = (
        select(inc.order_ref, inc.ordered_on, line.item_id, inc.fee_fixed, base)
        .join(
            line,
            (line.shop_id == inc.shop_id)
            & (line.platform == inc.platform)
            & (line.order_ref == inc.order_ref),
        )
        .where(
            inc.shop_id == shop_id,
            inc.platform == PLATFORM_SHOPEE,
            inc.fee_fixed.is_not(None),
            inc.ordered_on >= newest - timedelta(days=fee_table.SERVICE_LEARN_DAYS),
        )
    )
    per_order: dict[str, list[Any]] = defaultdict(list)
    for r in await session.execute(stmt):
        per_order[r[0]].append(r)
    return fee_table.learn_item_rates(
        (rs[0][1], rs[0][2], rs[0][3], rs[0][4]) for rs in per_order.values() if len(rs) == 1
    )


async def fee_learning(session: AsyncSession, shop_id: uuid.UUID) -> fee_table.FeeLearning:
    """Everything the shop's settlements teach the fee estimate (never hard-coded per shop)."""
    items = await _item_rates(session, shop_id)
    return fee_table.FeeLearning(
        await _service_rate(session, shop_id),
        await _piship_line(session, shop_id),
        items.rates,
        items.not_learned,
    )


async def fee_stamp(session: AsyncSession, shop_id: uuid.UUID) -> str:
    """The stamp a stored day built from the shop's CURRENT learning would carry."""
    return (await fee_learning(session, shop_id)).stamp


#: public name kept: the service rate alone
service_rate = _service_rate


async def load_context(session: AsyncSession, shop_id: uuid.UUID) -> ShopContext:
    items = await PlatformItemsRepo(session).all_items(shop_id)
    snaps = await PlatformItemSnapshotsRepo(session).latest_per_item(shop_id)
    catalog = build_catalog(
        (
            RawItem(i.item_id, i.variation_id, i.name, i.variation_name, i.seller_sku, i.status)
            for i in items
        ),
        (
            RawSnapshot(
                s.item_id,
                s.variation_id,
                s.title,
                s.list_price,
                s.current_price,
                s.stock,
                tuple(s.category_path or ()),
                s.status,
            )
            for s in snaps
        ),
    )
    catalog.product_names = await PlatformItemsRepo(session).listed_names(shop_id)
    catalog.product_statuses = await PlatformItemsRepo(session).listed_statuses(shop_id)
    rule_rows = await ShopRulesReadRepo(session).current(shop_id, RULE_KEYS_READ)
    rules = read_rules(RuleRow(r.rule_key, r.scope_ref, r.value) for r in rule_rows)
    scope_to_sku = {
        (f"{i.item_id}:{i.variation_id}" if i.variation_id else i.item_id): i.seller_sku
        for i in items
        if i.seller_sku
    }
    rules = with_sku_aliases(rules, scope_to_sku)
    rules = replace(
        rules,
        catalog_variations={
            item_id: tuple(v.variation_id for v in info.variations)
            for item_id, info in catalog.items.items()
        },
    )
    formulas = await PlatformFeeFormulasReadRepo(session).for_platform()
    formula_rows = [
        fee_table.FormulaRow(
            tuple(f.category_path or ()), f.effective_from, tuple(f.components or ())
        )
        for f in formulas
    ]
    purposes = {
        p.campaign_key: p.purpose for p in await AdCampaignPurposesReadRepo(session).latest(shop_id)
    }
    learning = await fee_learning(session, shop_id)
    settled_stamp = None
    shop = await session.get(Shop, shop_id)
    platform = shop.platform if shop is not None else PLATFORM_SHOPEE
    if platform in settled_fee_rates.SETTLEMENT_ONLY_PLATFORMS:
        # B6-2: a TikTok order's fees are its settlement's; an order with no settlement yet is
        # estimated from the rates learned on this shop's own settled orders, the same rows the
        # stored rebuild uses (one path: stored and live read this context)
        learned = await settled_fee_rates.load(session, shop_id, platform)
        settled_stamp = learned.stamp
        formula_rows = (
            [fee_table.FormulaRow((), settled_fee_rates.EPOCH, learned.components())]
            if not learned.empty
            else []
        )
    return ShopContext(
        catalog,
        rules,
        formula_rows,
        purposes,
        settled_stamp=settled_stamp,
        service_rate=learning.service_rate,
        piship=learning.piship,
        item_rates=learning.item_rates,
        not_learned_items=learning.not_learned,
    )


# ---------------------------------------------------------------------------------------
# Order lines
# ---------------------------------------------------------------------------------------


@dataclass
class OrderLinesLoad:
    lines: list[RawLine]
    window: Window
    days_with_orders: int = 0
    export_bounds: tuple[date, date] | None = None
    #: order_ref -> the income export's actuals for that order (P91 D-12).
    income: dict[str, IncomeOrder] = field(default_factory=dict)
    #: batch-1204 T1: Connector lines in the Ưu đãi basis (not cancelled, not a refund status) with
    #: no list price the catalogue snapshots could give (unknown, never a 0 discount).
    unknown_list_price_lines: int = 0
    #: Connector lines whose list price was accepted on price equality alone (no campaign fields)
    low_confidence_list_price_lines: int = 0

    @property
    def covers_window(self) -> bool:
        """The order export spans the whole window (its first to last day brackets it)."""
        b = self.export_bounds
        return b is not None and b[0] <= self.window.start and self.window.end <= b[1]

    @property
    def covered_days(self) -> int:
        """Days of the window the order export speaks for: its span clipped to the window
        (a day with no orders inside the span still counts), else the days that have lines."""
        b = self.export_bounds
        if b is None:
            return self.days_with_orders
        lo, hi = max(b[0], self.window.start), min(b[1], self.window.end)
        return max((hi - lo).days + 1, 0) if lo <= hi else 0

    @property
    def dense_enough(self) -> bool:
        """At least half of the window's days have order lines. ``covers_window`` only says the
        export's first and last day bracket the window, so a few stray old lines make an almost
        empty window look covered (production 2026-11-05: 90 days against a thin previous 90)."""
        return self.days_with_orders * 2 >= self.window.days

    @property
    def usable_as_previous(self) -> bool:
        """The window can stand as the "before" side of a comparison."""
        return self.covers_window and self.dense_enough


async def load_order_lines(
    session: AsyncSession, shop_id: uuid.UUID, window: Window
) -> OrderLinesLoad:
    repo = ShopeeOrderLinesRepo(session)
    rows = await repo.in_window(shop_id, window.start, window.end)
    # batch-1204 T1: a Connector line states no list price; the catalogue snapshot as of the order
    # gives it, by the strict rule, else the line is counted as unknown (as_of_store).
    resolved = await as_of_store.resolve_rows(session, shop_id, rows)
    raw = [
        RawLine(
            order_ref=r.order_ref,
            line_no=r.line_no,
            ordered_at=r.ordered_at,
            paid_at=r.paid_at,
            status=r.status,
            item_id=r.item_id,
            sku=r.sku,
            variation_sku=r.variation_sku,
            qty=r.qty,
            original_price=r.original_price,
            deal_price=r.deal_price,
            shop_voucher_share=r.shop_voucher_share,
            bundle_discount=r.bundle_discount,
            source=r.source,
            promo_kind=r.promo_kind,
            voucher_code=r.voucher_code,
            affiliate=bool(r.affiliate),
            commission=r.commission,
            fee_fixed=r.fee_fixed,
            fee_service=r.fee_service,
            fee_payment=r.fee_payment,
            fee_other=r.fee_other,
            buyer_shipping_fee=r.buyer_shipping_fee,
            bank_promo=r.bank_promo,
            ad_attributed=r.ad_attributed,
            kol_key=r.kol_key,
            kol_handle=r.kol_handle,
            affiliate_channel=r.affiliate_channel,
            affiliate_campaign_type=r.affiliate_campaign_type,
            affiliate_mcn=r.affiliate_mcn,
            variation_id=r.variation_id,
            variation_name=r.variation_name,
            day=r.day,
        )
        for r in rows
    ]
    raw = [_with_list_price(line, row, resolved.found) for line, row in zip(raw, rows, strict=True)]
    days = await repo.days_with_lines(shop_id, window.start, window.end)
    income = await load_income(session, shop_id, {r.order_ref for r in raw})
    return OrderLinesLoad(
        raw,
        window,
        len(days),
        await repo.day_bounds(shop_id),
        income,
        unknown_list_price_lines=sum(resolved.unknown.values()),
        low_confidence_list_price_lines=resolved.low_confidence,
    )


def _with_list_price(
    line: RawLine, row: ShopeeOrderLine, resolved: Mapping[uuid.UUID, Any]
) -> RawLine:
    """The line with the list price its catalogue snapshot proves (``as_of_store``); a line that
    is not resolved, or not known, keeps the prices it was stored with."""
    found = resolved.get(row.id)
    if found is None or found.list_price is None:
        return line
    original, kind = as_of_store.derived_fields(row, found)
    return replace(line, original_price=original, promo_kind=kind)


async def load_income(
    session: AsyncSession, shop_id: uuid.UUID, refs: set[str]
) -> dict[str, IncomeOrder]:
    """The income export's rows of these orders, detached (no buyer column exists)."""
    if not refs:
        return {}
    rows = await ShopeeOrderIncomeRepo(session).for_refs(shop_id, refs)
    return {r.order_ref: income_order(r) for r in rows}


def income_order(r: Any) -> IncomeOrder:
    """One stored income row (any object with the ``order_settlements`` columns) as the pure
    :class:`IncomeOrder`."""
    return IncomeOrder(
        order_ref=r.order_ref,
        fee_fixed=r.fee_fixed,
        fee_service=r.fee_service,
        fee_payment=r.fee_payment,
        fee_piship=r.fee_piship,
        fee_nttd=r.fee_nttd,
        affiliate_commission=r.affiliate_commission,
        net_shipping_cost=r.net_shipping_cost,
        return_ship_refund=r.return_ship_refund,
        return_ship_failed=r.return_ship_failed,
        refund_amount=r.refund_amount,
        lost_compensation=r.lost_compensation,
        # vat_withheld / pit_withheld stay stored, never passed to profit (no tax calculation,
        # owner 2026-11-15); their sum is a term of C9's settlement arithmetic only
        withheld_from_payout=(r.vat_withheld or ZERO) + (r.pit_withheld or ZERO),
        seller_coin_borne=r.seller_coin_borne,
        trade_in_bonus_seller=r.trade_in_bonus_seller,
        payout=r.payout,
        seller_voucher_borne=r.seller_voucher_borne,
        product_price=r.product_price,
        fee_other=r.fee_other,
    )


# ---------------------------------------------------------------------------------------
# Shop-level totals, flows and ads (Shopee's own numbers)
# ---------------------------------------------------------------------------------------


def order_day(row: Any) -> tuple[Decimal, Decimal] | None:
    """P100-A (B.17): a ``shop_overview`` day row's (GMV, đơn), or None when the day's order data
    never arrived -- no đơn field, or all-zero sales with no visitor and no click at all (Shopee
    answers 0 for a day it has not computed; a real day without sales still has visitors). A
    missing day is "chưa có dữ liệu", never a 0-order day."""
    if row.orders is None:
        return None
    gmv, orders = _z(row.gmv), Decimal(str(row.orders))
    traffic = any(
        v is not None and Decimal(str(v)) > 0
        for v in (getattr(row, "visitors", None), getattr(row, "clicks", None))
    )
    if orders == 0 and gmv == 0 and not traffic:
        return None
    return gmv, orders


@dataclass
class ShopTotals:
    gmv: Decimal | None
    orders: int | None
    basis: str  # daily | period | partial_daily | none
    days_covered: int
    window_days: int
    period: tuple[date, date] | None = None
    #: batch-1204 T2: Shopee's own cancelled / returned day totals (shop_overview ``extra``),
    #: summed over the days that carry the key; ``None`` = no day carries it (never 0). B5-3:
    #: ``outcome_days`` holds (days with the key, counted days) per figure; empty = full.
    cancelled_gmv: Decimal | None = None
    cancelled_orders: int | None = None
    returned_gmv: Decimal | None = None
    returned_orders: int | None = None
    outcome_days: dict[str, tuple[int, int]] = field(default_factory=dict)
    #: M185: the days ``order_day`` gave a figure, (GMV, đơn) each: ``metrics.gmv_window`` reads
    #: them for a window whose totals are not complete
    by_day: dict[date, tuple[Decimal, Decimal]] = field(default_factory=dict)

    @property
    def complete(self) -> bool:
        return self.basis in ("daily", "period")


def _extra_number(row: Any, key: str) -> Decimal | None:
    value = (getattr(row, "extra", None) or {}).get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    return Decimal(str(value))


_OUTCOME_KEYS = (
    ("cancelled_gmv", "cancelled_sales"),
    ("cancelled_orders", "cancelled_orders"),
    ("returned_gmv", "returned_sales"),
    ("returned_orders", "returned_orders"),
)


def day_outcome_cover(rows: Iterable[Any]) -> dict[str, OutcomeCover]:
    """Shopee's cancelled / returned day totals of the window's ``shop_overview`` confirmed day
    rows (JSONB ``extra`` keys ``cancelled_sales`` / ``cancelled_orders`` / ``returned_sales`` /
    ``returned_orders``), ONE rule per figure over the counted days (B5-3, owner #345): every day
    carries the key = the full total; some = the partial sum with (covered, counted); none =
    ``total`` None (unknown, never 0). A stated 0 is covered; an absent key is not."""
    counted = [r for r in rows if r.segment == "all" and order_day(r) is not None]
    return {
        name: outcome_cover([_extra_number(r, key) for r in counted]) for name, key in _OUTCOME_KEYS
    }


def day_outcome_totals(rows: Iterable[Any]) -> dict[str, Decimal | None]:
    """The figures of :func:`day_outcome_cover` without the coverage (the partial sum, or None)."""
    return {name: c.total for name, c in day_outcome_cover(rows).items()}


async def load_shop_totals(session: AsyncSession, shop_id: uuid.UUID, window: Window) -> ShopTotals:
    daily = PlatformDailyMetricsRepo(session)
    rows = await daily.window(
        shop_id,
        datasets=[SHOP_OVERVIEW_DAILY],
        start=window.start,
        end=window.end,
        streams=["total"],
        order_types=[CONFIRMED],
    )
    by_day: dict[date, tuple[Decimal, Decimal]] = {}
    for r in rows:
        got = order_day(r) if r.segment == "all" else None
        if got is not None:
            by_day[r.day] = got
    gmv = sum((v[0] for v in by_day.values()), ZERO)
    orders = sum((v[1] for v in by_day.values()), ZERO)
    cover = day_outcome_cover(rows)
    cancelled_orders = cover["cancelled_orders"].total
    returned_orders = cover["returned_orders"].total
    outcomes: dict[str, Any] = {
        "cancelled_gmv": cover["cancelled_gmv"].total,
        "cancelled_orders": None if cancelled_orders is None else _int(cancelled_orders),
        "returned_gmv": cover["returned_gmv"].total,
        "returned_orders": None if returned_orders is None else _int(returned_orders),
        "outcome_days": {name: (c.covered, c.counted) for name, c in cover.items()},
    }
    if len(by_day) == window.days:
        return ShopTotals(gmv, _int(orders), "daily", len(by_day), window.days, **outcomes)
    period_repo = PlatformPeriodMetricsRepo(session)
    prows = await period_repo.overlapping(
        shop_id,
        datasets=[SHOP_OVERVIEW_PERIOD],
        start=window.start,
        end=window.end,
        order_types=[CONFIRMED],
    )
    exact = [p for p in prows if (p.period_start, p.period_end) == (window.start, window.end)]
    if exact:
        p = exact[0]
        return ShopTotals(
            _d(p.gmv),
            _int(_d(p.orders)),
            "period",
            window.days,
            window.days,
            (window.start, window.end),
            **outcomes,
        )
    if by_day:
        return ShopTotals(
            gmv,
            _int(orders),
            "partial_daily",
            len(by_day),
            window.days,
            **outcomes,
            by_day=by_day,
        )
    return ShopTotals(None, None, "none", 0, window.days)


def cancel_rate_of(rows: Iterable[Any]) -> Decimal | None:
    """P100 B.15: the shop's share of placed orders that are never confirmed (cancelled, unpaid).
    Batch-1204 T2 (one cancelled definition): Shopee's own cancelled-order day totals first
    (confirmed rows' ``extra.cancelled_orders`` ÷ placed orders, over the days that have both);
    only when no day has them, 1 − confirmed ÷ placed (the flagged fallback). Some days only: the
    partial total over those days (never the fallback mixed in). ``None`` = no such
    day, or no placed order."""
    placed: dict[date, Decimal] = {}
    confirmed: dict[date, Decimal] = {}
    cancelled: dict[date, Decimal] = {}
    for r in rows:
        if r.segment != "all":
            continue
        got = order_day(r)
        if got is None:
            continue
        if r.order_type == PLACED:
            placed[r.day] = got[1]
        elif r.order_type == CONFIRMED:
            confirmed[r.day] = got[1]
            held = _extra_number(r, "cancelled_orders")
            if held is not None:
                cancelled[r.day] = held
    both = placed.keys() & confirmed.keys()
    p = sum((placed[d] for d in both), ZERO)
    if p <= 0:
        return None
    with_total = both & cancelled.keys()
    if with_total:
        # B5-3f8 (batch 7 C3): one definition with the partial total (``day_outcome_cover``): the
        # days that carry the key give the numerator, and the same days' placed orders the
        # denominator, whether every day carries it or only some
        c_total = sum((cancelled[d] for d in with_total), ZERO)
        p_with = sum((placed[d] for d in with_total), ZERO)
        if p_with <= 0:
            return None
        return min(max(ZERO, c_total / p_with), Decimal(1))
    c = sum((confirmed[d] for d in both), ZERO)
    return min(max(ZERO, 1 - c / p), Decimal(1))


async def load_cancel_rate(
    session: AsyncSession, shop_id: uuid.UUID, window: Window
) -> Decimal | None:
    """:func:`cancel_rate_of` over the window's stored ``shop_overview`` rows."""
    rows = await PlatformDailyMetricsRepo(session).window(
        shop_id,
        datasets=[SHOP_OVERVIEW_DAILY],
        start=window.start,
        end=window.end,
        streams=["total"],
        order_types=[PLACED, CONFIRMED],
    )
    return cancel_rate_of(rows)


@dataclass
class ShopTraffic:
    """Shop flows as five sources (+ Thẻ sản phẩm children), summed over the window."""

    sources: dict[FlowSource, Agg]
    children: dict[str, Agg]
    basis: str  # daily | period | partial_daily | none
    days_covered: int
    window_days: int

    @property
    def complete(self) -> bool:
        return self.basis in ("daily", "period")


def _accumulate_traffic(rows: list[Any]) -> tuple[dict[FlowSource, Agg], dict[str, Agg]]:
    sources: dict[FlowSource, Agg] = {s: Agg() for s in FlowSource}
    children: dict[str, Agg] = {c: Agg() for c in CARD_CHILDREN}
    for r in rows:
        if r.item_id not in ("", None):
            continue
        if r.segment == "all" and r.stream in STREAM_TO_SOURCE:
            sources[STREAM_TO_SOURCE[r.stream]].add(r.impressions, r.clicks, r.orders, r.gmv)
        elif r.stream == "product_card" and r.segment == TRANG_SHOP_SEGMENT:
            sources[FlowSource.TRANG_SHOP].add(r.impressions, r.clicks, r.orders, r.gmv)
        elif r.stream == "product_card" and r.segment in children:
            children[r.segment].add(r.impressions, r.clicks, r.orders, r.gmv)
    return sources, children


async def load_shop_traffic(
    session: AsyncSession, shop_id: uuid.UUID, window: Window
) -> ShopTraffic:
    streams = [*STREAM_TO_SOURCE]
    rows = await PlatformDailyMetricsRepo(session).window(
        shop_id,
        datasets=[TRAFFIC_DAILY],
        start=window.start,
        end=window.end,
        streams=streams,
        order_types=[CONFIRMED],
    )
    days = {r.day for r in rows if r.stream == "product_card" and r.segment == "all"}
    if len(days) == window.days:
        sources, children = _accumulate_traffic(rows)
        return ShopTraffic(sources, children, "daily", len(days), window.days)
    prows = await PlatformPeriodMetricsRepo(session).overlapping(
        shop_id,
        datasets=[TRAFFIC_PERIOD],
        start=window.start,
        end=window.end,
        order_types=[CONFIRMED],
    )
    exact = [
        p
        for p in prows
        if (p.period_start, p.period_end) == (window.start, window.end) and p.item_id == ""
    ]
    if exact:
        sources, children = _accumulate_traffic(exact)
        return ShopTraffic(sources, children, "period", window.days, window.days)
    if rows:
        sources, children = _accumulate_traffic(rows)
        return ShopTraffic(sources, children, "partial_daily", len(days), window.days)
    return ShopTraffic(
        {s: Agg() for s in FlowSource}, {c: Agg() for c in CARD_CHILDREN}, "none", 0, window.days
    )


@dataclass
class AdsDaily:
    """The ads section's daily figures, placed-orders basis (never mixed with confirmed)."""

    spend: Decimal
    gmv: Decimal
    orders: Decimal
    #: per ad type: spend / gmv / orders (placed) and, P100 B.4c, impressions / clicks (None =
    #: a covered day of the type had no count)
    by_type: dict[str, dict[str, Decimal | None]]
    days_covered: int
    window_days: int
    #: P100 B.5: the spend per day (only the days with an ads row); the one shop profit charges
    #: each day's spend by that day's known-cost orders
    spend_by_day: dict[date, Decimal] = field(default_factory=dict)
    #: P100 A.5: where each day's figure came from (``ads_days.SOURCE_*``); a day with no source
    #: is absent from both maps -- "chưa có dữ liệu", never 0
    source_by_day: dict[date, str] = field(default_factory=dict)
    #: P100 B.3: the window's days with no ad figure ("chưa có dữ liệu", never 0 or borrowed)
    missing_days: tuple[date, ...] = ()
    #: T5: covered days whose source states no cost: unknown spend, left out of ``spend`` and
    #: ``spend_by_day`` (never 0)
    spend_unknown_days: tuple[date, ...] = ()
    #: batch 8 G2: days whose typed rows state more than the day's figure (the day total stays)
    typed_over_total_days: tuple[date, ...] = ()

    @property
    def complete(self) -> bool:
        return self.days_covered == self.window_days


async def _connector_ad_days(
    session: AsyncSession, shop_id: uuid.UUID, window: Window
) -> dict[date, DayAds]:
    """The Connector's finished days (``ads_campaign_daily``): spend / GMV / orders summed over
    the campaigns, one row per campaign-day (the placed-orders row when a day has both bases)."""
    rows = await PlatformDailyMetricsRepo(session).window(
        shop_id,
        datasets=["ads_campaign_daily"],
        start=window.start,
        end=window.end,
        streams=["ads"],
    )
    chosen: dict[tuple[date, str], Any] = {}
    covered: set[date] = set()
    for r in rows:
        covered.add(r.day)  # the shop-level row (segment "all") proves the day was read
        if r.segment == "all":
            continue
        key = (r.day, r.segment)
        if key not in chosen or r.order_type == PLACED:
            chosen[key] = r
    per_day: dict[date, dict[str, list[Decimal | None]]] = {d: {} for d in covered}
    for (day, _segment), r in chosen.items():
        extra = r.extra or {}
        kind = str(extra.get("ad_type") or "connector")
        cell = per_day[day].setdefault(kind, [ZERO, ZERO, ZERO, ZERO, ZERO])
        _add_type_cell(cell, campaign_day_spend_known(extra), r)
    return {day: _type_day(cells, SOURCE_CONNECTOR) for day, cells in per_day.items()}


#: a product GMV-max code the ingest stored raw before it was listed (``o:<code>``, cut at 16
#: characters), and the listed segments the same figures are stored under
_RAW_PRODUCT_ADS = "o:productgmvmax_"
_LISTED_PRODUCT_ADS = ("ads_roas_custom", "ads_auto_bid")
#: the two stored costs of one row differ by rounding only (whole đồng vs Shopee's fraction)
_COST_ROUNDING = Decimal(1)


def _repeats_ad_figures(raw: Any, listed: Any) -> bool:
    """``listed`` states every figure ``raw`` states, each the same (the cost to the đồng): dropping
    ``raw`` loses no figure. A raw row stating a figure the listed row leaves empty, or states
    differently, is not a repeat (its figure would be lost or the two are different ads)."""
    for attr in ("impressions", "clicks", "orders", "gmv"):
        x, y = getattr(raw, attr), getattr(listed, attr)
        if x is not None and (y is None or x != y):
            return False
    x, y = ((r.extra or {}).get("ads_expense") for r in (raw, listed))
    return x is None or (y is not None and abs(Decimal(str(x)) - Decimal(str(y))) < _COST_ROUNDING)


def unique_ad_rows(rows: Iterable[Any]) -> list[Any]:
    """The ads-stream rows with a type counted once: a raw ``o:productgmvmax_`` row whose every
    stated figure a listed row of the same day and order type repeats is dropped (the listed one
    keeps its type class). A raw row with a figure of its own stays. Pure."""
    rows = list(rows)
    listed: dict[tuple[Any, str], list[Any]] = defaultdict(list)
    for r in rows:
        if r.segment in _LISTED_PRODUCT_ADS:
            listed[(r.day, r.order_type)].append(r)
    return [
        r
        for r in rows
        if r.segment != _RAW_PRODUCT_ADS
        or not any(_repeats_ad_figures(r, k) for k in listed.get((r.day, r.order_type), ()))
    ]


async def _daily_report_ad_days(
    session: AsyncSession, shop_id: uuid.UUID, window: Window
) -> dict[date, DayAds]:
    """The daily CSV report (``traffic_overview`` ads stream): one row per ad type and day."""
    rows = await PlatformDailyMetricsRepo(session).window(
        shop_id,
        datasets=[TRAFFIC_DAILY],
        start=window.start,
        end=window.end,
        streams=["ads"],
        order_types=[PLACED],
    )
    per_day: dict[date, dict[str, list[Decimal | None]]] = defaultdict(dict)
    totals: dict[date, dict[str, list[Decimal | None]]] = {}
    priced: set[date] = set()  # days with at least one ads cost figure in the report
    for r in unique_ad_rows(rows):
        raw = (r.extra or {}).get("ads_expense")
        if raw is not None:
            priced.add(r.day)
        cost = _d(raw)
        if r.segment == "all":  # Shopee's own total of the types: only when the types are missing
            totals[r.day] = {"all": [ZERO, ZERO, ZERO, ZERO, ZERO]}
            _add_type_cell(totals[r.day]["all"], cost, r)
            continue
        cell = per_day[r.day].setdefault(r.segment, [ZERO, ZERO, ZERO, ZERO, ZERO])
        _add_type_cell(cell, cost, r)
    # A day whose rows carry no cost at all (an export with only the "all" count row) has no
    # figure: it is not a 0 that outranks the Connector's day (2026-11-18, 03/11-16/11 read as 0).
    out: dict[date, DayAds] = {
        day: _type_day(cells, SOURCE_DAILY_REPORT)
        for day, cells in per_day.items()
        if day in priced
    }
    for day, t in totals.items():
        if day not in out and day in priced:
            out[day] = _type_day(t, SOURCE_DAILY_REPORT)
    return out


AD_PRODUCT = "product"
AD_SHOP_PLUS = "shop_plus"
AD_LIVESTREAM = "livestream"
AD_UNKNOWN = "unknown"
AD_CLASSES = (AD_PRODUCT, AD_SHOP_PLUS, AD_LIVESTREAM, AD_UNKNOWN)
#: the daily file report's product types and the GMV-max one, which do not say "product"
_PRODUCT_AD_TYPES = frozenset({"ads_roas_custom", "ads_auto_bid", "ads_gmvmax_shop", "gmv_max"})


def ad_type_class(ad_type: str | None) -> str:
    """C3: the one classifier of an ad type (the file report's segment or the Connector's campaign
    type). A type it does not know is ``unknown`` and stays on its own, never DVHT Sản phẩm."""
    kind = (ad_type or "").strip().lower()
    if kind in _PRODUCT_AD_TYPES or kind.startswith(("product", "ads_product")):
        return AD_PRODUCT
    if kind.startswith(("shop", "ads_shop")):
        return AD_SHOP_PLUS
    if kind.startswith(("live", "ads_live")):
        return AD_LIVESTREAM
    return AD_UNKNOWN


def is_shop_plus(ad_type: str | None) -> bool:
    """DVHT Shop+: the file report's ``ads_shop`` or a Connector campaign type ``shop_*``."""
    return ad_type_class(ad_type) == AD_SHOP_PLUS


def _add_type_cell(cell: list[Decimal | None], cost: Decimal | None, r: Any) -> None:
    """Add one ads row to a type's ``[spend, gmv, orders, impressions, clicks]`` of a day; a row
    without impressions / clicks, or without a cost figure, makes the type's day figure unknown
    (``None``); a stated cost of 0 is a figure."""
    cell[0] = None if cost is None or cell[0] is None else cell[0] + cost
    cell[1] = _z(cell[1]) + _z(r.gmv)
    cell[2] = _z(cell[2]) + _z(r.orders)
    for i, value in ((3, r.impressions), (4, r.clicks)):
        cell[i] = None if value is None or cell[i] is None else _z(cell[i]) + value


def _type_day(cells: Mapping[str, list[Decimal | None]], source: str) -> DayAds:
    spends = [c[0] for c in cells.values()]
    known = [v for v in spends if v is not None]
    return DayAds(
        sum(known, ZERO) if len(known) == len(spends) else None,
        sum((_z(c[1]) for c in cells.values()), ZERO),
        sum((_z(c[2]) for c in cells.values()), ZERO),
        source,
        {k: TypeFigure(c[0], _z(c[1]), _z(c[2]), c[3], c[4]) for k, c in cells.items()},
    )


async def _period_ad_windows(
    session: AsyncSession, shop_id: uuid.UUID, window: Window
) -> list[AdWindow]:
    """The CSV period reports over the window (a group campaign's own total row dropped from a
    report that also has its per-product rows: the total is their sum)."""
    rows = list(
        await PlatformPeriodMetricsRepo(session).overlapping(
            shop_id,
            datasets=["ads_campaign_period"],
            start=window.start,
            end=window.end,
            order_types=[PLACED],
        )
    )
    with_products = {(p.segment, _period_key(p)) for p in rows if p.item_id}
    return [
        AdWindow(
            campaign=p.platform_source or "",
            start=p.period_start,
            end=p.period_end,
            spend=_d((p.extra or {}).get("ads_expense")),
            item_id=p.item_id or None,
            gmv=p.gmv,
            orders=p.orders,
            order_basis=p.order_type,
        )
        for p in rows
        if p.item_id or (p.segment, _period_key(p)) not in with_products
    ]


async def _connector_ads_until(session: AsyncSession, shop_id: uuid.UUID) -> date | None:
    """The shop's newest Connector ads day (``ads_campaign_daily``), any window."""
    day: date | None = await session.scalar(
        select(func.max(PlatformDailyMetric.day)).where(
            PlatformDailyMetric.shop_id == shop_id,
            PlatformDailyMetric.dataset == "ads_campaign_daily",
            PlatformDailyMetric.stream == "ads",
        )
    )
    return day


async def _income_topup(
    session: AsyncSession, shop_id: uuid.UUID, window: Window
) -> dict[date, Decimal]:
    """E80: the ads top-up the income export took from order revenue (``fee_nttd``), per payout
    day of the window (the amounts are stored positive)."""
    stmt = (
        select(ShopeeOrderIncome.paid_on, func.sum(ShopeeOrderIncome.fee_nttd))
        .where(
            ShopeeOrderIncome.shop_id == shop_id,
            ShopeeOrderIncome.platform == PLATFORM_SHOPEE,
            ShopeeOrderIncome.paid_on >= window.start,
            ShopeeOrderIncome.paid_on <= window.end,
            ShopeeOrderIncome.fee_nttd > 0,
        )
        .group_by(ShopeeOrderIncome.paid_on)
    )
    return {r[0]: Decimal(r[1]) for r in (await session.execute(stmt)).all()}


async def load_ad_days(
    session: AsyncSession, shop_id: uuid.UUID, window: Window
) -> dict[date, DayAds]:
    """P100 A.5 + R12: the window's ONE ad spend per day (the daily report day, else the Connector
    day, else the period report spread over its days; no source = no entry, never 0). P100 B.3:
    a day after the newest Connector ads read is missing, not the period report's average."""
    days = resolve_ad_days(
        await _connector_ad_days(session, shop_id, window),
        await _daily_report_ad_days(session, shop_id, window),
        await _period_ad_windows(session, shop_id, window),
        window.start,
        window.end,
        connector_until=await _connector_ads_until(session, shop_id),
    )
    return add_income_topup(days, await _income_topup(session, shop_id, window))


def ads_daily_of(days: Mapping[date, DayAds], window: Window) -> AdsDaily:
    """The window's :class:`AdsDaily` from its per-day figures (pure)."""
    spend = gmv = orders = ZERO
    by_type: dict[str, dict[str, Decimal | None]] = defaultdict(
        lambda: {
            "spend": ZERO,
            "gmv": ZERO,
            "orders": ZERO,
            "impressions": ZERO,
            "clicks": ZERO,
            "rate_impressions": ZERO,
            "rate_clicks": ZERO,
            "rate_orders": ZERO,
        }  # fmt: skip
    )
    for figure in days.values():
        if figure.spend is not None:
            spend += figure.spend
        gmv += figure.gmv
        orders += figure.orders
        for kind, t in figure.by_type.items():
            cell = by_type[kind]
            cell["spend"] = (
                None if t.spend is None or cell["spend"] is None else (cell["spend"] + t.spend)
            )
            cell["gmv"] = _z(cell["gmv"]) + t.gmv
            cell["orders"] = _z(cell["orders"]) + t.orders
            # P100 B.4c: one day of the type without the count makes the window's unknown
            for key, value in (("impressions", t.impressions), ("clicks", t.clicks)):
                have = cell[key]
                cell[key] = None if value is None or have is None else have + value
            # the CTR / CTOR basis: only the days that carry both counts (a Connector day has
            # clicks, a daily-report day may not), so one such day never blanks the rates
            if t.impressions is not None and t.clicks is not None:
                cell["rate_impressions"] = _z(cell["rate_impressions"]) + t.impressions
                cell["rate_clicks"] = _z(cell["rate_clicks"]) + t.clicks
                cell["rate_orders"] = _z(cell["rate_orders"]) + t.orders
    missing = tuple(
        d for i in range(window.days) if (d := window.start + timedelta(days=i)) not in days
    )
    return AdsDaily(
        spend,
        gmv,
        orders,
        dict(by_type),
        len(days),
        window.days,
        {d: f.spend for d, f in days.items() if f.spend is not None},
        {d: f.source for d, f in days.items()},
        missing,
        tuple(sorted(d for d, f in days.items() if f.spend is None)),
        tuple(sorted(d for d, f in days.items() if f.typed_over_total)),
    )


async def load_ads_daily(session: AsyncSession, shop_id: uuid.UUID, window: Window) -> AdsDaily:
    return ads_daily_of(await load_ad_days(session, shop_id, window), window)


# ---------------------------------------------------------------------------------------
# Product x flow aggregates, product totals
# ---------------------------------------------------------------------------------------


@dataclass
class ProductFlows:
    rows: list[FlowRow]
    children: dict[str, dict[str, Agg]]  # item -> Thẻ sản phẩm child -> counts
    totals: dict[str, tuple[Decimal, int]]  # item -> (Doanh số, confirmed orders), best period
    flow_totals: dict[str, tuple[Decimal, int]]  # same, over the flows' own period (residual)
    trang_shop_split: bool
    flows_basis: PeriodChoice
    totals_basis: PeriodChoice
    source: str  # item_traffic_sources | item_by_source_period | none
    #: P100 A.6: each product's own funnel (Hiển thị, clicks, đơn) from Shopee's product table
    #: (``product_period``) over ``totals_basis`` -- the source Sản phẩm + luồng shows
    traffic: dict[str, Agg] = field(default_factory=dict)


def product_totals_for(pf: ProductFlows, lines: OrderLinesLoad) -> dict[str, tuple[Decimal, int]]:
    """Shopee's per-product (Doanh số, orders) when they can stand for the window, else {}.

    The product-period figures are used only when they cover at least as many days of the window
    as the order lines do; a 3-day connector pull must not outrank 24 days of order lines (it
    understated GMV 3.5x). Complete file periods cover the window and keep winning."""
    if not pf.totals:
        return {}
    return pf.totals if pf.totals_basis.covered_days >= lines.covered_days else {}


def _period_key(p: Any) -> tuple[date, date]:
    return (p.period_start, p.period_end)


def once_per_product_day(rows: Iterable[Any]) -> list[Any]:
    """F15: both :data:`ITEM_SOURCE_DAILY` readers carry the same per-product day traffic; a
    product-day row read by both counts once, from ``item_traffic_sources`` (it also has the
    card children), else from ``item_by_source``. "The same row" is the same day, product,
    stream and segment: a stream or child segment only ``item_by_source`` has is kept."""
    rows = list(rows)
    first = ITEM_SOURCE_DAILY[0]
    read = {(r.day, r.item_id, r.stream, r.segment) for r in rows if r.dataset == first}
    return [
        r for r in rows if r.dataset == first or (r.day, r.item_id, r.stream, r.segment) not in read
    ]


async def load_product_flows(
    session: AsyncSession, shop_id: uuid.UUID, window: Window
) -> ProductFlows:
    daily = await PlatformDailyMetricsRepo(session).window(
        shop_id,
        datasets=ITEM_SOURCE_DAILY,
        start=window.start,
        end=window.end,
        streams=[*STREAM_TO_SOURCE],
        order_types=[CONFIRMED],
        any_item=True,
    )
    daily = once_per_product_day(r for r in daily if r.item_id)
    by_item: dict[str, dict[Any, Agg]] = defaultdict(lambda: defaultdict(Agg))
    children: dict[str, dict[str, Agg]] = defaultdict(lambda: {c: Agg() for c in CARD_CHILDREN})
    daily_days = {r.day for r in daily}
    prows = await PlatformPeriodMetricsRepo(session).overlapping(
        shop_id,
        datasets=[ITEM_SOURCE_PERIOD, PRODUCT_PERIOD],
        start=window.start,
        end=window.end,
        order_types=[CONFIRMED],
    )
    src_rows = [p for p in prows if p.dataset == ITEM_SOURCE_PERIOD and p.item_id]
    total_rows = [
        p for p in prows if p.dataset == PRODUCT_PERIOD and p.item_id and p.variation_id == ""
    ]

    flows_choice = PeriodChoice((), "none", 0)
    source = "none"
    trang_split = False
    if daily and len(daily_days) >= max(1, window.days // 2):
        source = "item_traffic_sources"
        flows_choice = PeriodChoice(((min(daily_days), max(daily_days)),), "daily", len(daily_days))
        for r in daily:
            if r.segment == "all":
                by_item[r.item_id][STREAM_TO_SOURCE[r.stream]].add(
                    r.impressions, r.clicks, r.orders, r.gmv
                )
            elif r.stream == "product_card" and r.segment == TRANG_SHOP_SEGMENT:
                trang_split = True
                by_item[r.item_id][FlowSource.TRANG_SHOP].add(
                    r.impressions, r.clicks, r.orders, r.gmv
                )
            elif r.stream == "product_card" and r.segment in CARD_CHILDREN:
                children[r.item_id][r.segment].add(r.impressions, r.clicks, r.orders, r.gmv)
    else:
        flows_choice = choose_periods(window, {_period_key(p) for p in src_rows})
        if flows_choice.periods:
            source = "item_by_source_period"
            chosen = set(flows_choice.periods)
            for p in src_rows:
                if _period_key(p) not in chosen:
                    continue
                if p.segment == "all" and p.stream in STREAM_TO_SOURCE:
                    by_item[p.item_id][STREAM_TO_SOURCE[p.stream]].add(
                        p.impressions, p.clicks, p.orders, p.gmv
                    )
                elif p.stream == "product_card" and p.segment == TRANG_SHOP_SEGMENT:
                    trang_split = True
                    by_item[p.item_id][FlowSource.TRANG_SHOP].add(
                        p.impressions, p.clicks, p.orders, p.gmv
                    )
                elif p.stream == "product_card" and p.segment in CARD_CHILDREN:
                    children[p.item_id][p.segment].add(p.impressions, p.clicks, p.orders, p.gmv)

    flow_rows: list[FlowRow] = []
    for item, srcs in by_item.items():
        for flow_source, agg in srcs.items():
            flow_rows.append(
                FlowRow(
                    product_id=item,
                    source=flow_source,
                    orders=int(agg.orders),
                    gmv=agg.gmv,
                    views=_int(agg.views),
                    clicks=_int(agg.clicks),
                )
            )

    totals_choice = choose_periods(window, {_period_key(p) for p in total_rows})
    totals: dict[str, tuple[Decimal, int]] = {}
    chosen_t = set(totals_choice.periods)
    traffic: dict[str, Agg] = defaultdict(Agg)
    for p in total_rows:
        if _period_key(p) in chosen_t:
            g, o = totals.get(p.item_id, (ZERO, 0))
            totals[p.item_id] = (g + _z(p.gmv), o + int(_z(p.orders)))
            traffic[p.item_id].add(p.impressions, p.clicks, p.orders, p.gmv)
    flow_totals = totals
    if source == "item_by_source_period" and set(flows_choice.periods) != chosen_t:
        flow_totals = {}
        wanted = set(flows_choice.periods)
        for p in total_rows:
            if _period_key(p) in wanted:
                g, o = flow_totals.get(p.item_id, (ZERO, 0))
                flow_totals[p.item_id] = (g + _z(p.gmv), o + int(_z(p.orders)))
    return ProductFlows(
        flow_rows,
        {k: v for k, v in children.items()},
        totals,
        flow_totals,
        trang_split,
        flows_choice,
        totals_choice,
        source,
        dict(traffic),
    )


# ---------------------------------------------------------------------------------------
# Ads reports (campaign / per-product / keyword), vouchers, promotions, affiliate
# ---------------------------------------------------------------------------------------


@dataclass
class AdsRow:
    """One row of an ads report (placed orders): campaign x product, or a campaign's own total
    row (``item_id == ''``), or campaign x product x keyword."""

    campaign: str
    key: str  # segment hash
    item_id: str
    spend: Decimal
    gmv: Decimal
    direct_gmv: Decimal
    orders: Decimal
    clicks: Decimal
    impressions: Decimal
    running: bool | None
    period: tuple[date, date]
    #: False = the report row states no ``ads_expense`` (``spend`` 0 is then a stand-in, T5)
    spend_known: bool = True


@dataclass
class AdsReports:
    campaign_rows: list[AdsRow]
    keyword_rows: list[AdsRow]
    campaign_choice: PeriodChoice
    keyword_choice: PeriodChoice


def _ads_row(p: Any) -> AdsRow:
    extra = p.extra or {}
    return AdsRow(
        campaign=p.platform_source or "",
        key=p.segment,
        item_id=p.item_id or "",
        spend=_z(extra.get("ads_expense")),
        spend_known=extra.get("ads_expense") is not None,
        gmv=_z(p.gmv),
        direct_gmv=_z(extra.get("direct_sales")),
        orders=_z(p.orders),
        clicks=_z(p.clicks),
        impressions=_z(p.impressions),
        running=extra.get("running"),
        period=(p.period_start, p.period_end),
    )


def _best_report_window(window: Window, periods: set[tuple[date, date]]) -> PeriodChoice:
    """Ads reports are ~3-month windows that overlap each other: use the single one that
    overlaps the window most (exact first; on a tie the shorter report, then the later)."""
    if (window.start, window.end) in periods:
        return PeriodChoice(((window.start, window.end),), "exact", window.days)
    best = max(
        periods,
        key=lambda p: (window.overlap_days(*p), -((p[1] - p[0]).days), p[1]),
        default=None,
    )
    if best is None or window.overlap_days(*best) == 0:
        return PeriodChoice((), "none", 0)
    return PeriodChoice((best,), "overlap", window.overlap_days(*best))


def _pick_report_rows(window: Window, rows: list[Any]) -> tuple[list[AdsRow], PeriodChoice]:
    """Per campaign (its segment hash) the one report window that fits best -- the campaigns of
    one shop live in different exports (group vs general), each with its own window."""
    periods_by_key: dict[str, set[tuple[date, date]]] = defaultdict(set)
    for p in rows:
        periods_by_key[p.segment].add(_period_key(p))
    chosen = {k: _best_report_window(window, ps) for k, ps in periods_by_key.items()}
    picked = [
        _ads_row(p)
        for p in rows
        if chosen[p.segment].periods and _period_key(p) == chosen[p.segment].periods[0]
    ]
    used = tuple(sorted({c.periods[0] for c in chosen.values() if c.periods}))
    if not used:
        return picked, PeriodChoice((), "none", 0)
    exact = all(c.basis == "exact" for c in chosen.values() if c.periods)
    return picked, PeriodChoice(used, "exact" if exact else "overlap", window.days)


async def load_ads_reports(session: AsyncSession, shop_id: uuid.UUID, window: Window) -> AdsReports:
    rows = await PlatformPeriodMetricsRepo(session).overlapping(
        shop_id,
        datasets=["ads_campaign_period", "ads_keyword_period"],
        start=window.start,
        end=window.end,
        order_types=[PLACED],
    )
    camp_rows, camp_choice = _pick_report_rows(
        window, [p for p in rows if p.dataset == "ads_campaign_period"]
    )
    kw_rows, kw_choice = _pick_report_rows(
        window, [p for p in rows if p.dataset == "ads_keyword_period"]
    )
    return AdsReports(camp_rows, kw_rows, camp_choice, kw_choice)


async def load_resolved_ad_spend(
    session: AsyncSession, shop_id: uuid.UUID, window: Window
) -> AdSpendResult:
    """Ad spend by the Step 6 rule (``shopee_profit.ads_sources.resolve_ad_spend``: Connector days
    first, CSV windows for the rest, newer window wins an overlap).

    Same inputs as ``ingest.readers.load_ad_spend`` with one difference: a group campaign's own
    total row is dropped from a window that also has its per-product rows (the total is their
    sum, so keeping both counts the campaign twice).
    """
    daily = await PlatformDailyMetricsRepo(session).window(
        shop_id,
        datasets=["ads_campaign_daily"],
        start=window.start,
        end=window.end,
        streams=["ads"],
    )
    covered = {r.day for r in daily}
    days = [
        AdDay(
            campaign=r.platform_source or "",
            day=r.day,
            spend=campaign_day_spend_known(r.extra),
            gmv=r.gmv,
            orders=r.orders,
            order_basis=r.order_type,
        )
        for r in daily
        if r.segment != "all"
    ]
    windows = await _period_ad_windows(session, shop_id, window)
    return resolve_ad_spend(days, windows, window.start, window.end, covered_days=covered)


@dataclass
class VoucherRow:
    name: str
    starts_at: Any
    orders: Decimal
    gmv: Decimal
    cost: Decimal
    usage_rate: Decimal | None
    by_shopee: bool
    value_hint: Decimal | None
    period: tuple[date, date]


_VALUE_IN_NAME = re.compile(r"(\d+(?:[.,]\d+)?)\s*k\b", re.IGNORECASE)


def voucher_value_from_name(name: str) -> Decimal | None:
    """The seller names a voucher by its value ("shop B 5k" = 5.000đ); None when it does not."""
    hit = _VALUE_IN_NAME.search(name)
    if hit is None:
        return None
    return Decimal(hit.group(1).replace(",", ".")) * 1000


@dataclass
class VouchersLoad:
    rows: list[VoucherRow]
    choice: PeriodChoice


async def load_vouchers(session: AsyncSession, shop_id: uuid.UUID, window: Window) -> VouchersLoad:
    prom = await PlatformPromotionsRepo(session).overlapping(
        shop_id,
        promo_types=["voucher"],
        start=window.start,
        end=window.end,
        order_types=[CONFIRMED],
    )
    choice = choose_periods(window, {(p.period_start, p.period_end) for p in prom})
    chosen = set(choice.periods)
    out: list[VoucherRow] = []
    for p in prom:
        if (p.period_start, p.period_end) not in chosen:
            continue
        extra = p.extra or {}
        out.append(
            VoucherRow(
                name=p.program_name,
                starts_at=p.starts_at,
                orders=_z(p.orders),
                gmv=_z(p.gmv),
                cost=_z(extra.get("voucher_cost")),
                usage_rate=_d(extra.get("usage_rate")),
                by_shopee=bool(extra.get("created_by_shopee")),
                value_hint=voucher_value_from_name(p.program_name),
                period=(p.period_start, p.period_end),
            )
        )
    return VouchersLoad(out, choice)


@dataclass
class PromotionRow:
    promo_type: str
    name: str
    orders: Decimal
    gmv: Decimal
    period: tuple[date, date]


@dataclass
class PromotionsLoad:
    rows: list[PromotionRow]
    choice: PeriodChoice


async def load_promotions(
    session: AsyncSession, shop_id: uuid.UUID, window: Window
) -> PromotionsLoad:
    prom = await PlatformPromotionsRepo(session).overlapping(
        shop_id,
        promo_types=["discount", "bundle", "flash_sale", "add_on_deal"],
        start=window.start,
        end=window.end,
        order_types=[CONFIRMED],
    )
    choice = choose_periods(window, {(p.period_start, p.period_end) for p in prom})
    chosen = set(choice.periods)
    return PromotionsLoad(
        [
            PromotionRow(
                p.promo_type,
                p.program_name,
                _z(p.orders),
                _z(p.gmv),
                (p.period_start, p.period_end),
            )
            for p in prom
            if (p.period_start, p.period_end) in chosen
        ],
        choice,
    )


@dataclass
class AffiliatePartner:
    key: str
    handle: str
    orders: Decimal
    gmv: Decimal
    clicks: Decimal
    est_commission: Decimal
    period: tuple[date, date]
    #: Shopee's own ROI for the creator, as exported (never recomputed); None when absent.
    roi: Decimal | None = None
    #: Buyers of the creator's orders in the period (P96: the Connector's KOL analytics page).
    buyers: Decimal | None = None


@dataclass
class AffiliateLoad:
    partners: list[AffiliatePartner]
    product_commission: dict[str, Decimal]
    choice: PeriodChoice
    #: item -> (orders, clicks) of the affiliate programme's own product export (P91 D-9).
    product_stats: dict[str, tuple[Decimal, Decimal]] = field(default_factory=dict)


async def load_affiliate(
    session: AsyncSession, shop_id: uuid.UUID, window: Window
) -> AffiliateLoad:
    rows = await PlatformPeriodMetricsRepo(session).overlapping(
        shop_id,
        datasets=["affiliate_partner_period", "affiliate_product_period"],
        start=window.start,
        end=window.end,
        any_item=True,
    )
    partners = [p for p in rows if p.dataset == "affiliate_partner_period"]
    products = [p for p in rows if p.dataset == "affiliate_product_period"]
    choice = choose_periods(window, {_period_key(p) for p in partners})
    chosen = set(choice.periods)
    out = [
        AffiliatePartner(
            key=p.segment,
            handle=p.platform_source or "",
            orders=_z(p.orders),
            gmv=_z(p.gmv),
            clicks=_z(p.clicks),
            est_commission=_z((p.extra or {}).get("est_commission")),
            period=_period_key(p),
            roi=_d((p.extra or {}).get("roi")),
            buyers=p.buyers,
        )
        for p in partners
        if _period_key(p) in chosen
    ]
    pchoice = choose_periods(window, {_period_key(p) for p in products})
    pc: dict[str, Decimal] = defaultdict(lambda: ZERO)
    stats: dict[str, tuple[Decimal, Decimal]] = {}
    for p in products:
        if _period_key(p) in set(pchoice.periods) and p.item_id:
            pc[p.item_id] += _z((p.extra or {}).get("est_commission"))
            o, c = stats.get(p.item_id, (ZERO, ZERO))
            stats[p.item_id] = (o + _z(p.orders), c + _z(p.clicks))
    return AffiliateLoad(out, dict(pc), choice, stats)


#: Daily datasets that say "Shopee numbers exist for this day". P100 B.2: the last complete day
#: is the last day with ``shop_overview`` (Shopee's own daily totals; the Connector's
#: ``shop_totals`` reader posts it daily). ``traffic_overview`` is read only from an open
#: Truy cập tab, so requiring it too pinned the window days behind; a day without traffic keeps
#: its traffic figures ``None``. The traffic datasets anchor only a shop with no shop_overview.
ANCHOR_DATASETS = (SHOP_OVERVIEW_DAILY, "traffic_overview", "shop_traffic")
ANCHOR_FALLBACK_DATASETS = ("traffic_overview", "shop_traffic")


def choose_shop_anchor(latest: Mapping[str, date]) -> Anchor | None:
    """The anchor of :func:`load_anchor` from each dataset's newest day: the last
    ``shop_overview`` day (``limited_by`` = shop_overview when another dataset is newer), else
    the traffic datasets' :func:`choose_anchor`."""
    if SHOP_OVERVIEW_DAILY not in latest:
        return choose_anchor(latest, ANCHOR_FALLBACK_DATASETS)
    seen = {d: latest[d] for d in ANCHOR_DATASETS if d in latest}
    day, newest = latest[SHOP_OVERVIEW_DAILY], max(seen.values())
    return Anchor(day, newest, SHOP_OVERVIEW_DAILY if day < newest else None, seen)


async def load_anchor(session: AsyncSession, shop_id: uuid.UUID) -> Anchor | None:
    """The shared window end (D85.2, P100 B.2): the last day with ``shop_overview``, else the
    traffic datasets' last common day, else the last order-line day."""
    latest = await PlatformDailyMetricsRepo(session).latest_days(shop_id)
    found = choose_shop_anchor(latest)
    complete = await last_complete_day(session, shop_id)
    if found is not None and complete is not None:
        # the materialized rows say which day is complete (D85.2): the window ends there
        if complete != found.day:
            return replace(found, day=complete, limited_by="shopee_shop_metrics_daily")
        return found
    if found is not None:
        return found
    bounds = await ShopeeOrderLinesRepo(session).day_bounds(shop_id)
    if not bounds:
        return None
    return Anchor(bounds[1], bounds[1], None, {}, (), "order_lines")


async def default_as_of(session: AsyncSession, shop_id: uuid.UUID) -> date | None:
    """The window end every screen shares: :func:`load_anchor`'s day."""
    anchor = await load_anchor(session, shop_id)
    return None if anchor is None else anchor.day


# ---------------------------------------------------------------------------------------
# Product page extras: header snapshot, keyword key list, daily flow series
# ---------------------------------------------------------------------------------------


@dataclass
class ItemHeader:
    item_id: str
    title: str | None = None
    image_urls: list[str] = field(default_factory=list)
    list_price: Decimal | None = None
    current_price: Decimal | None = None
    promo_label: str | None = None
    promo_start: Any = None
    promo_end: Any = None
    stock: int | None = None
    sold_total: int | None = None
    rating: Decimal | None = None
    rating_count: int | None = None
    likes: int | None = None
    category_path: tuple[str, ...] = ()
    status: str | None = None
    created_on: date | None = None
    captured_at: Any = None
    snapshot_variations: list[dict[str, Any]] = field(default_factory=list)
    #: where the price comes from: "snapshot", or "products" (a TikTok shop, S3)
    source: str = "snapshot"


async def _listed_header(
    session: AsyncSession, shop_id: uuid.UUID, item_id: str
) -> ItemHeader | None:
    """S3 (owner #70): a TikTok shop has no snapshot, so the header reads ``products`` /
    ``inventory_items`` (None for any other shop). The stored price is the first variation's: it
    stands only for a product with exactly one SKU row. Stock is the sum of the SKU rows. Nothing
    stored is None, never 0."""
    found = await PlatformItemsRepo(session).listed_product(shop_id, item_id)
    if found is None:
        return None
    skus = found.sku_quantities
    single = len(skus) == 1 and found.price is not None and found.price > 0
    return ItemHeader(
        item_id=item_id,
        title=found.title,
        list_price=found.price if single else None,
        stock=sum(skus) if skus else None,
        source="products",
    )


async def load_item_header(
    session: AsyncSession, shop_id: uuid.UUID, item_id: str
) -> ItemHeader | None:
    rows = await PlatformItemSnapshotsRepo(session).latest_per_item(shop_id, [item_id])
    if not rows:
        return await _listed_header(session, shop_id, item_id)
    head = next((r for r in rows if r.variation_id == ""), rows[0])
    title = head.title
    if not title:
        # The newest capture can lack the title (a partial read): the newest one that has it
        # stands in, so a title changed since is not replaced by the catalogue's older name.
        past = await PlatformItemSnapshotsRepo(session).history(shop_id, item_id)
        title = next((r.title for r in past if r.title), None)
    return ItemHeader(
        item_id=item_id,
        title=title,
        image_urls=list(head.image_urls or []),
        list_price=head.list_price,
        current_price=head.current_price,
        promo_label=head.promo_label,
        promo_start=head.promo_start,
        promo_end=head.promo_end,
        stock=head.stock,
        sold_total=head.sold_total,
        rating=head.rating,
        rating_count=head.rating_count,
        likes=head.likes,
        category_path=tuple(head.category_path or ()),
        status=head.status,
        created_on=head.created_on,
        captured_at=head.captured_at,
        snapshot_variations=[
            {
                "variation_id": r.variation_id,
                "list_price": r.list_price,
                "current_price": r.current_price,
                "stock": r.stock,
            }
            for r in rows
            if r.variation_id != ""
        ],
    )


@dataclass
class KeywordSeed:
    keyword: str
    role: str
    pattern: str
    item_scope: str | None


async def load_keyword_seeds(
    session: AsyncSession, shop_id: uuid.UUID, item_id: str
) -> list[KeywordSeed]:
    out: list[KeywordSeed] = []
    for s in await ShopKeywordSeedsReadRepo(session).roled(shop_id):
        if s.item_scope == item_id or (s.item_scope is None and item_id in (s.item_ids or [])):
            out.append(KeywordSeed(s.keyword, s.role or "", s.pattern, s.item_scope))
    return out


async def load_keyword_market(session: AsyncSession, keywords: list[str]) -> dict[str, Any]:
    # The public lane is Ops-only for juli_app (migration 108): read it in a short ops block, as
    # services/shop_keywords/metrics.metrics_for and the P92 market price do (no-op on SQLite).
    async with ops_role(session):
        return {m.keyword: m for m in await MarketKeywordMetricsReadRepo(session).latest(keywords)}


async def load_freshness(session: AsyncSession, shop_id: uuid.UUID) -> dict[str, Any]:
    """The newest day each stored dataset reaches, for the screens' "dữ liệu cũ" state. Day rows
    give their ``day``, period rows their ``period_end``, order lines their last order day and
    snapshots their last capture. Datasets the shop has no rows for are simply absent."""
    daily = await PlatformDailyMetricsRepo(session).latest_days(shop_id)
    periods = await PlatformPeriodMetricsRepo(session).latest_ends(shop_id)
    bounds = await ShopeeOrderLinesRepo(session).day_bounds(shop_id)
    snap = await PlatformItemSnapshotsRepo(session).latest_capture(shop_id)
    out: dict[str, Any] = {
        **{d: {"kind": "daily", "latest_day": day} for d, day in daily.items()},
        **{d: {"kind": "period", "latest_day": end} for d, end in periods.items()},
    }
    if bounds is not None:
        out["order_lines"] = {"kind": "orders", "latest_day": bounds[1]}
    if snap is not None:
        out["item_snapshots"] = {"kind": "snapshot", "latest_day": snap.date()}
    return out


@dataclass
class ProductDay:
    day: date
    gmv: Decimal
    orders: Decimal
    views: Decimal | None = None
    clicks: Decimal | None = None


async def load_product_daily(
    session: AsyncSession, shop_id: uuid.UUID, item_id: str, window: Window
) -> tuple[list[ProductDay], str]:
    """One product's GMV / orders / views / clicks per day in the window (confirmed orders,
    all flows). Source: the Connector's ``item_traffic_sources`` day rows; without them the
    order lines give GMV and orders only (views / clicks None). Returns (days, source)."""
    rows = await PlatformDailyMetricsRepo(session).window(
        shop_id,
        datasets=ITEM_SOURCE_DAILY,
        start=window.start,
        end=window.end,
        streams=[*STREAM_TO_SOURCE],
        order_types=[CONFIRMED],
        item_id=item_id,
    )
    by_day: dict[date, ProductDay] = {}
    for r in once_per_product_day(rows):
        if r.segment != "all":
            continue
        d = by_day.setdefault(r.day, ProductDay(r.day, ZERO, ZERO, ZERO, ZERO))
        d.gmv += _z(r.gmv)
        d.orders += _z(r.orders)
        d.views = (d.views or ZERO) + _z(r.impressions)
        d.clicks = (d.clicks or ZERO) + _z(r.clicks)
    if by_day:
        return [by_day[k] for k in sorted(by_day)], "item_traffic_sources"
    return [], "none"


@dataclass
class ListingSource:
    """What the listing audits read about one product: its newest snapshot (title, images,
    prices), the keyword seeds that carry a role for it and their market numbers."""

    item_id: str
    header: ItemHeader | None = None
    seeds: list[KeywordSeed] = field(default_factory=list)
    market: dict[str, Any] = field(default_factory=dict)


async def load_listing_sources(
    session: AsyncSession, shop_id: uuid.UUID, item_ids: list[str]
) -> dict[str, ListingSource]:
    """One read per table for many products (the recommendation generators audit them all)."""
    out = {i: ListingSource(i) for i in item_ids}
    if not out:
        return out
    for row in await PlatformItemSnapshotsRepo(session).latest_per_item(shop_id, list(out)):
        if row.variation_id != "":
            continue
        out[row.item_id].header = ItemHeader(
            item_id=row.item_id,
            title=row.title,
            image_urls=list(row.image_urls or []),
            list_price=row.list_price,
            current_price=row.current_price,
            promo_label=row.promo_label,
            stock=row.stock,
            category_path=tuple(row.category_path or ()),
            status=row.status,
            captured_at=row.captured_at,
        )
    for seed in await ShopKeywordSeedsReadRepo(session).roled(shop_id):
        for item_id in out:
            if seed.item_scope == item_id or (
                seed.item_scope is None and item_id in (seed.item_ids or [])
            ):
                out[item_id].seeds.append(
                    KeywordSeed(seed.keyword, seed.role or "", seed.pattern, seed.item_scope)
                )
    market = await load_keyword_market(
        session, sorted({k.keyword for src in out.values() for k in src.seeds})
    )
    for src in out.values():
        src.market = {k.keyword: market[k.keyword] for k in src.seeds if k.keyword in market}
    return out


async def load_flow_series(
    session: AsyncSession, shop_id: uuid.UUID, end: date, days: int = 400
) -> dict[str, dict[date, tuple[float, float, float, float]]]:
    """Daily (impressions, clicks, orders, gmv) per shop flow up to ``end``, confirmed orders:
    ``the_san_pham_khac`` is Thẻ sản phẩm minus its Trang shop child (contract 2)."""
    from datetime import timedelta

    start = end - timedelta(days=days - 1)
    rows = await PlatformDailyMetricsRepo(session).window(
        shop_id,
        datasets=[TRAFFIC_DAILY],
        start=start,
        end=end,
        streams=[*STREAM_TO_SOURCE],
        order_types=[CONFIRMED],
    )
    Day = tuple[float, float, float, float]
    card: dict[date, Day] = {}
    shop_page: dict[date, Day] = {}
    out: dict[str, dict[date, Day]] = {"live": {}, "video": {}, "lien_ket": {}}

    def tup(r: Any) -> Day:
        return (
            float(_z(r.impressions)),
            float(_z(r.clicks)),
            float(_z(r.orders)),
            float(_z(r.gmv)),
        )

    for r in rows:
        if r.segment == "all" and r.stream == "product_card":
            card[r.day] = tup(r)
        elif r.segment == TRANG_SHOP_SEGMENT and r.stream == "product_card":
            shop_page[r.day] = tup(r)
        elif r.segment == "all" and r.stream == "seller_live":
            out["live"][r.day] = tup(r)
        elif r.segment == "all" and r.stream == "seller_video":
            out["video"][r.day] = tup(r)
        elif r.segment == "all" and r.stream == "affiliate":
            out["lien_ket"][r.day] = tup(r)
    out["trang_shop"] = dict(shop_page)
    zero: Day = (0.0, 0.0, 0.0, 0.0)
    for d, v in card.items():
        sp = shop_page.get(d, zero)
        out.setdefault("the_san_pham_khac", {})[d] = (
            v[0] - sp[0],
            v[1] - sp[1],
            v[2] - sp[2],
            v[3] - sp[3],
        )
    return {k: v for k, v in out.items() if v}


#: how far outside the window the nearest report of a campaign is looked for (product_ads rule)
PRODUCT_ADS_REACH_DAYS = 45


async def load_product_ads_input(
    session: AsyncSession, shop_id: uuid.UUID, window: Window
) -> ProductAdsInput:
    """The inputs of the one product ad cost (:mod:`product_ads`): the Connector's campaign days
    of the window and the ads report by product around it (the nearest report of a campaign may
    sit outside the window)."""
    daily = await PlatformDailyMetricsRepo(session).window(
        shop_id,
        datasets=["ads_campaign_daily"],
        start=window.start,
        end=window.end,
        streams=["ads"],
    )
    chosen: dict[tuple[str, date], Any] = {}
    covered: set[date] = set()
    for r in daily:
        covered.add(r.day)
        if r.segment == "all":
            continue
        key = (r.segment, r.day)
        if key not in chosen or r.order_type == PLACED:
            chosen[key] = r
    reach = timedelta(days=PRODUCT_ADS_REACH_DAYS)
    rows = await PlatformPeriodMetricsRepo(session).overlapping(
        shop_id,
        datasets=["ads_campaign_period"],
        start=window.start - reach,
        end=window.end + reach,
        order_types=[PLACED],
    )
    # registry ads_spend_product: each campaign-day's spend is scaled to the part of the day's ONE
    # total that belongs to its ad class, so the products' ad costs add up to the dashboard's ad
    # spend. A day whose campaigns sum to 0 has its total left out (no product gets it: it is the
    # remainder, in Đo lường's ``UNATTRIBUTED``); a day without a per-type split is as read.
    spent = {k: _z((r.extra or {}).get("cost")) for k, r in chosen.items()}
    # (internal: the campaign-day cost is scaled to the day's one total; a day whose cost is
    # absent is unknown through ``ads_daily.spend_unknown_days``, which the allocation reads)
    classes = {k: ad_type_class((r.extra or {}).get("ad_type")) for k, r in chosen.items()}
    resolved = await load_ad_days(session, shop_id, window)
    factor, _rest = campaign_ad_days.day_factors(
        {k: (classes[k], v) for k, v in spent.items()},
        campaign_ad_days.class_totals_of(resolved, ad_type_class),
    )
    spent = {
        (k, d): v * factor.get((d, classes[(k, d)]), Decimal(1)) for (k, d), v in spent.items()
    }
    day_rows = {k: _campaign_day(r) for k, r in chosen.items()}
    day_rows = {(k, d): replace(row, spend=spent[(k, d)]) for (k, d), row in day_rows.items()}
    inp = ProductAdsInput(
        campaign_days=spent,
        covered_days=frozenset(covered),
        day_rows=day_rows,
        title_keys={r.platform_source: r.segment for r in chosen.values() if r.platform_source},
    )
    join = inp.joiner()
    inp.report_rows = [
        ReportRow(
            join(str(p.segment), p.platform_source),
            p.item_id,
            p.period_start,
            p.period_end,
            _z((p.extra or {}).get("ads_expense")),
            (p.extra or {}).get("ads_expense") is not None,
        )
        for p in rows
        if p.item_id
    ]
    return inp


def _campaign_day(r: Any) -> CampaignDayRow:
    extra = r.extra or {}
    return CampaignDayRow(
        spend=_z(extra.get("cost")),
        gmv=r.gmv,
        direct_gmv=_d(extra.get("direct_gmv")),
        orders=r.orders,
        clicks=r.clicks,
        impressions=r.impressions,
        direct_orders=_d(extra.get("direct_order")),
        name=r.platform_source or "",
        ad_type=None if extra.get("ad_type") is None else str(extra["ad_type"]),
        state=None if extra.get("state") is None else str(extra["state"]),
    )
