"""Cần nhập thêm: how many units each variation needs, counting the plan's cards (owner 2026-12-07).

Per variation (registry ``restock_units``)::

    Cần nhập thêm = max(0, ⌈u x (L + C) + card units over the next L + C days − stock⌉)

- ``u`` is the stock alert's base rate (:func:`forecast.base_rate`): sale days and spikes are left
  out, so a sale day only counts when a card runs on it ("Only with a card").
- the card units are the :class:`forecast.CardEffect` units per day of the running / filled cards
  (``data.load_card_windows``) and of the draft plan's cards (:func:`plan_windows`), on the days
  they cover inside ``today .. today + L + C - 1``;
- ``L`` = :data:`LEAD_DAYS` (time to get stock in), ``C`` = :data:`COVER_DAYS` (days it must last).

Unknown stays unknown, never 0: no usable stock read, no sale and no card, or "Ngừng theo dõi"
switched on, give ``None`` (the screen and the Excel print "—").
"""

from __future__ import annotations

import math
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.domains.stock_alert.services import data as stock_data
from juli_backend.domains.stock_alert.services import stock_basis as sb
from juli_backend.domains.stock_alert.services.forecast import CardEffect, days_left
from juli_backend.models.shop_proposals import STATUS_APPROVED, STATUS_EXECUTED
from juli_backend.services.metrics.registry import PARAMS

#: days from ordering to the stock being sellable; then the days it must last (the registry's
#: ``PARAMS`` defaults; a shop setting comes later)
LEAD_DAYS = int(PARAMS["lead_time_days"])
COVER_DAYS = int(PARAMS["cover_days"])


@dataclass(frozen=True)
class SkuNeed:
    item_id: str
    model_id: str
    product_name: str
    variation_name: str | None
    sku_code: str | None
    stock: int | None
    #: Bán/ngày: the normal rate, without sale days or spikes
    per_day: float | None
    #: the cards' extra units over the next ``LEAD_DAYS + COVER_DAYS`` days
    card_units: float
    runs_out_on: date | None
    need: int | None
    stopped: bool = False

    @property
    def key(self) -> str:
        return f"{self.item_id}:{self.model_id}" if self.model_id else self.item_id


@dataclass(frozen=True)
class ProductNeed:
    product_id: str
    name: str
    skus: tuple[SkuNeed, ...]

    @property
    def stock(self) -> int | None:
        known = [s.stock for s in self.skus if s.stock is not None]
        return sum(known) if known else None

    @property
    def per_day(self) -> float | None:
        known = [s.per_day for s in self.skus if s.per_day is not None]
        return sum(known) if known else None

    @property
    def runs_out_on(self) -> date | None:
        return min((s.runs_out_on for s in self.skus if s.runs_out_on), default=None)

    @property
    def need(self) -> int | None:
        """The sum of the variations' needs (one variation's surplus never covers another)."""
        known = [s.need for s in self.skus if s.need is not None]
        return sum(known) if known else None


def card_units(effects: Iterable[CardEffect], today: date, days: int) -> float:
    cards = list(effects)
    return sum(e.on(today + timedelta(days=i)) for i in range(days) for e in cards)


def need_units(
    stock: int | None,
    per_day: float,
    today: date,
    effects: Sequence[CardEffect] = (),
    *,
    lead_days: int = LEAD_DAYS,
    cover_days: int = COVER_DAYS,
) -> int | None:
    """Cần nhập thêm of one variation (pure); ``None`` = unknown (no stock read, or no sale and no
    card)."""
    if stock is None:
        return None
    extra = card_units(effects, today, lead_days + cover_days)
    if per_day <= 0 and extra <= 0:
        return None
    want = per_day * (lead_days + cover_days) + extra - stock
    return max(0, math.ceil(want - 1e-9))


def sku_need(state: stock_data.SkuState, today: date, *, stopped: bool = False) -> SkuNeed:
    f = state.facts
    stock = None if state.stock is None else state.stock.stock
    known = not stopped and stock is not None
    sells = f.base > 0 or bool(f.effects)
    return SkuNeed(
        item_id=f.item_id,
        model_id=f.model_id,
        product_name=f.product_name,
        variation_name=f.variation_name,
        sku_code=f.sku_code,
        stock=stock,
        per_day=f.base if not stopped and sells else None,
        card_units=card_units(f.effects, today, LEAD_DAYS + COVER_DAYS),
        runs_out_on=None
        if not known or stock is None
        else days_left(stock, f.base, today, f.effects).runs_out_on,
        need=need_units(stock, f.base, today, f.effects) if known else None,
        stopped=stopped,
    )


def plan_windows(
    plan: Mapping[str, Any], today: date, *, skip: Iterable[str] = ()
) -> list[stock_data.CardWindow]:
    """The draft plan's cards as card windows (pure): each card's predicted Δ đơn per own day over
    its own dates (undated: from ``today``), on its product, scoped to the SKUs its chosen version
    names. ``skip`` = card ids already counted as running / filled."""
    from juli_backend.services.shopee_recommendations import month_plan

    done = set(skip)
    by_id = {str(c["card_id"]): c for c in plan.get("cards") or []}
    out: list[stock_data.CardWindow] = []
    for block in month_plan.plan_cards(plan):
        cid = str(block.get("card_id") or "").split("@v", 1)[0].split("#", 1)[0]
        card = by_id.get(cid)
        result = block.get("result") or {}
        own = result.get("own") or {}
        orders = ((own.get("delta") or {}).get("p50") or {}).get("dorders")
        days = int(own.get("days") or 0)
        product = block.get("product_id") or (card or {}).get("product_id")
        if card is None or cid in done or result.get("replaced_by"):
            continue
        if not product or orders is None or days <= 0:
            continue
        dates = own.get("dates") or {}
        start = date.fromisoformat(dates["from"]) if dates.get("from") else today
        end = date.fromisoformat(dates["to"]) if dates.get("to") else start + timedelta(days - 1)
        if end < today:
            continue
        skus = month_plan.card_sku_scope(card) or frozenset()
        out.append(
            stock_data.CardWindow(
                str(product), start, end, float(orders) / days, tuple(sorted(skus))
            )
        )
    return out


def group_products(rows: Iterable[SkuNeed], names: Mapping[str, str]) -> list[ProductNeed]:
    by: dict[str, list[SkuNeed]] = defaultdict(list)
    for r in rows:
        by[r.item_id].append(r)
    return [
        ProductNeed(
            pid,
            names.get(pid) or skus[0].product_name,
            tuple(sorted(skus, key=lambda s: (s.variation_name or "", s.model_id))),
        )
        for pid, skus in by.items()
    ]


async def load_needs(
    session: AsyncSession,
    shop_id: uuid.UUID,
    now: datetime,
    *,
    plan: Mapping[str, Any] | None = None,
) -> list[SkuNeed]:
    """Every variation the stock alert knows, its need counting the running / filled cards and the
    cards of ``plan`` (the draft plan payload of ``plans.get_plan``; ``None`` = none)."""
    from juli_backend.domains.stock_alert.services import cards as stock_cards
    from juli_backend.services.shopee_analytics.loaders import load_context

    moment = now.astimezone(UTC).replace(tzinfo=None) if now.tzinfo else now
    today = sb.local_day(moment)
    ctx = await load_context(session, shop_id)
    skus = await stock_data.load_skus(session, shop_id, ctx.catalog, today)
    if not skus:
        return []
    windows = await stock_data.load_card_windows(session, shop_id, today, moment)
    if plan is not None:
        running = {
            str(c["card_id"])
            for c in plan.get("cards") or []
            if c.get("status") in (STATUS_APPROVED, STATUS_EXECUTED)
        }
        windows = [*windows, *plan_windows(plan, today, skip=running)]
    through = await stock_data.load_orders_through(session, shop_id)
    states = stock_data.facts_of(skus, ctx.catalog, windows, today, moment, through)
    _items, stopped = await stock_cards.load_stopped(session, shop_id, ctx.catalog)
    return [sku_need(st, today, stopped=st.facts.key in stopped) for st in states]


def to_json(products: Sequence[ProductNeed]) -> dict[str, Any]:
    def day(d: date | None) -> str | None:
        return None if d is None else d.isoformat()

    def sku(s: SkuNeed) -> dict[str, Any]:
        return {
            "key": s.key,
            "model_id": s.model_id,
            "sku_code": s.sku_code,
            "variation_name": s.variation_name,
            "stock": s.stock,
            "per_day": s.per_day,
            "card_units": round(s.card_units, 1),
            "runs_out_on": day(s.runs_out_on),
            "need": s.need,
            "stopped": s.stopped,
        }

    return {
        "lead_days": LEAD_DAYS,
        "cover_days": COVER_DAYS,
        "products": [
            {
                "product_id": p.product_id,
                "name": p.name,
                "stock": p.stock,
                "per_day": p.per_day,
                "runs_out_on": day(p.runs_out_on),
                "need": p.need,
                "skus": [sku(s) for s in p.skus],
            }
            for p in products
        ],
    }


async def shop_needs(
    session: AsyncSession, shop_id: uuid.UUID, now: datetime
) -> tuple[list[SkuNeed], list[str]]:
    """Every variation's need counting the running / filled cards and the draft plan's, and the
    draft plan's products in plan order (empty without a draft)."""
    from juli_backend.services.shopee_recommendations import plans

    plan = await plans.get_plan(session, shop_id, now=now, audience="seller")
    products = [str(c["product_id"]) for c in plan.get("cards") or [] if c.get("product_id")]
    needs = await load_needs(session, shop_id, now, plan=plan if plan.get("plan") else None)
    return needs, list(dict.fromkeys(products))


async def plan_stock(session: AsyncSession, shop_id: uuid.UUID, now: datetime) -> dict[str, Any]:
    """The Kế hoạch screen's "Tồn kho" block: one entry per product of the draft plan."""
    needs, products = await shop_needs(session, shop_id, now)
    order = {pid: i for i, pid in enumerate(products)}
    grouped = group_products([n for n in needs if n.item_id in order], {})
    grouped.sort(key=lambda p: order[p.product_id])
    return to_json(grouped)


__all__ = [
    "COVER_DAYS",
    "LEAD_DAYS",
    "ProductNeed",
    "SkuNeed",
    "card_units",
    "group_products",
    "load_needs",
    "need_units",
    "plan_stock",
    "plan_windows",
    "shop_needs",
    "sku_need",
    "to_json",
]
