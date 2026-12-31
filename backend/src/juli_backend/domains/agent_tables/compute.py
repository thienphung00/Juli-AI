"""ETL-G4: one shop-day's order lines -> the rows of the five agent tables (pure, no database).

The rules, each in one place (G-ONE-CALC):

- **Basis** (:func:`in_basis`, D693 Q3): the product basis, ``facts.order_status
  .counts_in_product_sales`` (not cancelled, not refunded / returned; a NULL stored status is
  UNKNOWN and counts, as on the dashboard) on lines with qty > 0. The lines arrive as the profit
  engine keeps them (``shopee_analytics.engine.to_shop_lines``: paid lines, catalogue-resolved
  item ids, the one pack reading), built by
  ``services/shopee_analytics/agent_lines.load_agent_lines``.
  A band total therefore equals the product table's sum, not the shop GMV headline (which keeps
  paid-then-cancelled orders, M224).
- **Channel** (:func:`channel_of`, D693 Q4): the per-line affiliate flag is the only per-order
  TTLK signal stored; an ORDER has one channel (``ttlk`` when any counted line is flagged, else
  ``other``: :func:`_order_channel`), in the baskets and the hour rows alike, so channel rows
  never count one order twice. Shopee ``ttlk`` / ``other`` (organic and ads together: lines carry
  no ad attribution); TikTok ``unknown`` (its lines carry no flag). No third TTLK figure.
- **Bands** (:func:`band_floor`, Q5): 50 000 VND steps; the shop band reads the order's value, a
  product band that product's own lines' value in the order; multi-product = >= 2 distinct items.
- **Pack** (Q9, D488): the engine's reading (seller rule, else the name, else single); an unknown
  pack keeps its row with NULL pack units, so it is counted and never guessed.
- **No ratio** is stored (D500): AOV per band, price per pack unit are evaluated at read.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import combinations
from typing import Any

from juli_backend.facts.order_status import OrderStatus, counts_in_product_sales
from juli_backend.services.metrics.registry import AGENT_BAND_STEP_VND

#: rebuilt rows carry it; a change of any rule here bumps it
AGENT_TABLES_VERSION = "g4-2026-12-26.2"
SHOPEE = "shopee"
TTLK = "ttlk"
OTHER = "other"
UNKNOWN = "unknown"
#: the engine's pack sources (``shopee_profit.pack.SOURCE_*``) -> the stored ``pack_source``
_PACK_SOURCES = {"set": "seller", "name": "name", "single": "single", "unknown": "unknown"}
#: a basket key longer than this is stored as its hash (an index entry stays well under the
#: btree limit; 12 lines per order is the most the R8 probe saw)
MAX_BASKET_KEY = 1000

BASKET_MIX = "basket_mix_daily"
ORDER_VALUE_BANDS = "order_value_bands_daily"
PRODUCT_PAIRS = "product_pairs_daily"
SALES_BY_HOUR = "sales_by_hour_daily"
PACK_PRICES = "pack_prices_daily"
TABLES: tuple[str, ...] = (BASKET_MIX, ORDER_VALUE_BANDS, PRODUCT_PAIRS, SALES_BY_HOUR, PACK_PRICES)

Row = dict[str, Any]


@dataclass(frozen=True)
class AgentLine:
    """One order line as the agent tables read it (no buyer data exists)."""

    order_ref: str
    day: date
    #: the GMT+7 hour of ``ordered_at``
    hour: int
    item_id: str
    #: ``''`` = an item-level line
    variation_id: str
    qty: int
    #: ``deal_price × qty``
    value: Decimal
    status: OrderStatus
    affiliate: bool
    #: single items per sold unit; ``None`` = unknown (D488)
    pack_count: int | None
    #: ``seller`` | ``name`` | ``single`` | ``unknown``
    pack_source: str


def in_basis(line: AgentLine) -> bool:
    """The product basis (D693 Q3): the one status filter of the five tables."""
    return line.qty > 0 and counts_in_product_sales(line)


def channel_of(platform: str, *, affiliate: bool) -> str:
    """The channel of a line (D693 Q4): Shopee's per-line flag only; TikTok unknown."""
    if platform != SHOPEE:
        return UNKNOWN
    return TTLK if affiliate else OTHER


def band_floor(value: Decimal) -> int:
    """The floor of the 50 000 VND band holding ``value`` (Q5)."""
    return int(value // AGENT_BAND_STEP_VND) * AGENT_BAND_STEP_VND


def pack_source_of(engine_source: str) -> str:
    """The stored ``pack_source`` of the profit engine's pack source (``set`` = the seller)."""
    return _PACK_SOURCES.get(engine_source, UNKNOWN)


def _pack_units(lines: Iterable[AgentLine]) -> int | None:
    total = 0
    for ln in lines:
        if ln.pack_count is None:
            return None
        total += ln.qty * ln.pack_count
    return total


def _basket_key(lines: Sequence[AgentLine]) -> str:
    qty: dict[tuple[str, str], int] = defaultdict(int)
    for ln in lines:
        qty[(ln.item_id, ln.variation_id)] += ln.qty
    key = "+".join(f"{item}:{variation}×{n}" for (item, variation), n in sorted(qty.items()))
    if len(key) > MAX_BASKET_KEY:
        return "sha256:" + hashlib.sha256(key.encode("utf-8")).hexdigest()
    return key


def _order_channel(platform: str, lines: Sequence[AgentLine]) -> str:
    """An order is ``ttlk`` when any of its counted lines is flagged (Shopee)."""
    return channel_of(platform, affiliate=any(ln.affiliate for ln in lines))


def _baskets(platform: str, orders: Mapping[str, Sequence[AgentLine]]) -> list[Row]:
    acc: dict[tuple[str, str], Row] = {}
    for lines in orders.values():
        key = (_basket_key(lines), _order_channel(platform, lines))
        pack = _pack_units(lines)
        row = acc.get(key)
        if row is None:
            acc[key] = {
                "basket_key": key[0],
                "channel": key[1],
                "orders": 1,
                "units": sum(ln.qty for ln in lines),
                "pack_units": pack,
                "gmv": sum((ln.value for ln in lines), Decimal(0)),
                "products": len({ln.item_id for ln in lines}),
            }
            continue
        row["orders"] += 1
        row["units"] += sum(ln.qty for ln in lines)
        row["pack_units"] = (
            None if row["pack_units"] is None or pack is None else row["pack_units"] + pack
        )
        row["gmv"] += sum((ln.value for ln in lines), Decimal(0))
    return list(acc.values())


def _by_item(lines: Sequence[AgentLine]) -> dict[str, Decimal]:
    out: dict[str, Decimal] = defaultdict(Decimal)
    for ln in lines:
        out[ln.item_id] += ln.value
    return out


def _bands(orders: Mapping[str, Sequence[AgentLine]]) -> list[Row]:
    acc: dict[tuple[str | None, int], Row] = {}

    def add(item: str | None, value: Decimal, multi: bool) -> None:
        key = (item, band_floor(value))
        row = acc.setdefault(
            key,
            {
                "item_id": item,
                "band_floor": key[1],
                "orders": 0,
                "multi_product_orders": 0,
                "gmv": Decimal(0),
            },
        )
        row["orders"] += 1
        row["multi_product_orders"] += int(multi)
        row["gmv"] += value

    for lines in orders.values():
        items = _by_item(lines)
        multi = len(items) >= 2
        add(None, sum(items.values(), Decimal(0)), multi)
        for item, value in items.items():
            add(item, value, multi)
    return list(acc.values())


def _pairs(orders: Mapping[str, Sequence[AgentLine]]) -> list[Row]:
    acc: dict[tuple[str, str], Row] = {}
    for lines in orders.values():
        items = _by_item(lines)
        for a, b in combinations(sorted(items), 2):
            row = acc.setdefault((a, b), {"item_a": a, "item_b": b, "orders": 0, "gmv": Decimal(0)})
            row["orders"] += 1
            row["gmv"] += items[a] + items[b]
    return list(acc.values())


def _hours(
    platform: str, lines: Sequence[AgentLine], orders: Mapping[str, Sequence[AgentLine]]
) -> list[Row]:
    """Per (item or shop, hour, channel). The channel is the ORDER's (as in the baskets), so an
    order is counted in one channel only and the channel rows add up to the order total."""
    channel_of_order = {ref: _order_channel(platform, ls) for ref, ls in orders.items()}
    acc: dict[tuple[str | None, int, str], Row] = {}
    refs: dict[tuple[str | None, int, str], set[str]] = defaultdict(set)
    for ln in lines:
        channel = channel_of_order[ln.order_ref]
        for item in (None, ln.item_id):
            key = (item, ln.hour, channel)
            row = acc.setdefault(
                key,
                {
                    "item_id": item,
                    "hour": ln.hour,
                    "channel": channel,
                    "orders": 0,
                    "units": 0,
                    "gmv": Decimal(0),
                },
            )
            refs[key].add(ln.order_ref)
            row["units"] += ln.qty
            row["gmv"] += ln.value
    for key, row in acc.items():
        row["orders"] = len(refs[key])
    return list(acc.values())


def _packs(lines: Sequence[AgentLine]) -> list[Row]:
    acc: dict[tuple[str, str], Row] = {}
    refs: dict[tuple[str, str], set[str]] = defaultdict(set)
    for ln in lines:
        key = (ln.item_id, ln.variation_id)
        row = acc.setdefault(
            key,
            {
                "item_id": ln.item_id,
                "variation_id": ln.variation_id,
                "orders": 0,
                "units": 0,
                "pack_count": ln.pack_count,
                "pack_source": ln.pack_source,
                "pack_units": 0 if ln.pack_count is not None else None,
                "gmv": Decimal(0),
            },
        )
        refs[key].add(ln.order_ref)
        row["units"] += ln.qty
        row["gmv"] += ln.value
        if ln.pack_count is None or row["pack_count"] != ln.pack_count:
            # unknown, or two readings of one variation in a day: not guessed
            row["pack_count"], row["pack_units"] = None, None
            row["pack_source"] = UNKNOWN
        elif row["pack_units"] is not None:
            row["pack_units"] += ln.qty * ln.pack_count
    for key, row in acc.items():
        row["orders"] = len(refs[key])
    return list(acc.values())


def day_rows(platform: str, lines: Iterable[AgentLine]) -> dict[str, list[Row]]:
    """The rows of the five tables for one shop-day's lines (only the basis counts)."""
    kept = [ln for ln in lines if in_basis(ln)]
    orders: dict[str, list[AgentLine]] = defaultdict(list)
    for ln in kept:
        orders[ln.order_ref].append(ln)
    return {
        BASKET_MIX: _baskets(platform, orders),
        ORDER_VALUE_BANDS: _bands(orders),
        PRODUCT_PAIRS: _pairs(orders),
        SALES_BY_HOUR: _hours(platform, kept, orders),
        PACK_PRICES: _packs(kept),
    }


__all__ = [
    "AGENT_TABLES_VERSION",
    "BASKET_MIX",
    "ORDER_VALUE_BANDS",
    "PACK_PRICES",
    "PRODUCT_PAIRS",
    "SALES_BY_HOUR",
    "TABLES",
    "AgentLine",
    "band_floor",
    "channel_of",
    "day_rows",
    "in_basis",
    "pack_source_of",
]
