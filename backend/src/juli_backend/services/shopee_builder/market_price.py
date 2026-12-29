"""P92 B-10 "Giá thị trường": the product's price per unit against page 1 of Shopee's public
search for its main keywords (collected weekly by the Connector, ``market_search``).

For a product: take the newest page-1 capture of each of its 1-3 main keywords, drop ads and the
product's own listing, read the pack of every card from its title (``unit_price``), keep the cards
of the SAME unit that share words with the product's title, and compute the per-unit median, P25
and P75 plus the 5 closest cards. Nothing is invented: no keyword / no capture / fewer than
``MIN_SIMILAR`` similar cards = ``available: false`` with the reason and no numbers. A capture
older than ``STALE_AFTER_DAYS`` still shows, with its date and ``stale: true`` ("cũ").

The public tables are Ops-only, so the read is made in a short ``ops_role`` block (the seller's
Demo route reads the same public rows through this service only).

**Cạnh Tranh** (SCA-U1, spec C14; D671 Q1, Q2, Q4, Q5): the competitor items Shopee matched to
the product (its newest read week of ``sc_competitor_matches``, read in the shop's own scope)
join the SAME pool as extra cards: the same unit filter and the same median, P25, P75, average
and own position. No word-similarity filter (Shopee's match is the similarity). A match is
dropped when the pool already holds its item id or its gold product group
(read by item id through the market facade), so each product counts once. Prices are the stored
micro-units through ``core.money.micro_to_vnd``; the per-unit price uses ``price``, else the
range's low end (``price_min``), as the gold writer does. ``units_sold`` has no period: it is
shown as stored (``units_sold``), never as ``sold_monthly`` (Q4). The matches count without a
keyword or a capture: 3 cards make the block available (Q5). When the product's newest Cạnh Tranh
read (``sc_read_log``) is not ``ok`` (``empty``, ``refused``, ...), the older matches do not count
(U1-A4): the block is then what the search part alone gives, "chưa có dữ liệu" without it. A
product with no logged read keeps its stored matches (rows stored outside a logged read, such
as a backfill, are still data). The block is dated by the newest
read of either source. A product with no counted match gives exactly the search-only payload.

**Category capture** (ETL-I2 category half, migration 173): the newest relevancy page 1 of the
product's own leaf category (``category_path[-1]``) is one more capture in the pool, with the same
staleness rule. ``competitors_for`` runs on it as on a keyword page (its own top 10 distinct
groups, the pins, the removals); a chosen category card whose item or product group the keyword
part already holds counts once (the keyword card stays). Summarised under ``categories`` with no
category id; ``keyword`` names a keyword only. No category capture = exactly the keyword-only
payload (no ``categories`` key).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.money import micro_to_vnd
from juli_backend.core.ops_access import OpsRoleMissing
from juli_backend.features.market.facade import (
    CompetitorOverrides,
    CompetitorPinsRepo,
    MarketGroupsReadRepo,
    PinnedCardsReadRepo,
    market_gold,
)
from juli_backend.features.market.facade import (
    competitors as comp,
)
from juli_backend.repositories import MarketListingsReadRepo
from juli_backend.repositories.sc_advisor import (
    ScCompetitorMatchesRepo,
    ScCompetitorsRepo,
    ScReadLogRepo,
)
from juli_backend.services.ingest import market as ingest_market
from juli_backend.services.ingest.sc_advisor import COMPETING
from juli_backend.services.market_stats import median, percentile
from juli_backend.services.ops.access import ops_role
from juli_backend.services.shopee_builder import service as builder
from juli_backend.services.shopee_builder import unit_price as up
from juli_backend.services.shopee_recommendations import loader

logger = logging.getLogger(__name__)

STALE_AFTER_DAYS = 14
#: A pinned competitor missing from today's page 1 counts from its newest earlier card, if that
#: card is at most this many days old (D735 Q-C); an older one contributes nothing.
PIN_MAX_AGE_DAYS = 14
#: D737: such a card may be listed among the closest 5 (the screen adds the date chip). False =
#: it still counts in the statistics but is never listed (D735's interim).
LIST_EARLIER_PINS = True
MIN_SIMILAR = 3
MIN_SIMILARITY = 0.25
CLOSEST = 5
PLATFORM_UTC_OFFSET = timedelta(hours=7)
NOTE = (
    "Giá các gian hàng khác trên trang 1 kết quả tìm kiếm công khai của Shopee, quy về cùng đơn "
    "vị; chỉ là bối cảnh, không phải căn cứ tạo thẻ giá."
)
#: The note when at least one Cạnh Tranh card counts (owner D691); the search-only ``NOTE``
#: stays byte-equal (U1-A3).
NOTE_SC = (
    "Giá các gian hàng khác trên trang 1 kết quả tìm kiếm công khai và trong mục Sản phẩm cạnh "
    "tranh của Shopee, quy về cùng đơn vị."
)
REASONS = {
    "no_keyword": "Sản phẩm chưa có từ khoá chính (Ops tạo ở trang Từ khoá).",
    "no_capture": "Chưa thu thập trang tìm kiếm cho các từ khoá của sản phẩm.",
    "no_similar": "Trang tìm kiếm có ít hơn 3 sản phẩm giống để so giá.",
    "market_closed": "Không đọc được dữ liệu thị trường.",
}
#: Reason texts that change when Cạnh Tranh cards count.
REASONS_SC = {
    **REASONS,
    "no_similar": (
        "Có ít hơn 3 sản phẩm giống (trang 1 tìm kiếm và Sản phẩm cạnh tranh của Shopee) để so giá."
    ),
}
SOURCE_SC = "sc"
#: The one ``sc_read_log`` outcome whose matches count (U1-A4).
READ_OK = "ok"
PLATFORM = "shopee"


@dataclass(frozen=True)
class CompetitorCard:
    """One Cạnh Tranh match of the own product, prices in VND (``None`` = not given)."""

    item_id: str
    shop_id: str
    title: str | None
    price: Decimal | None
    price_min: Decimal | None
    price_max: Decimal | None
    units_sold: int | None
    rank: int
    read_on: date


def _f(value: Any) -> float | None:
    return None if value is None else float(value)


def _card(row: Any) -> dict[str, Any]:
    extra = row.extra or {}
    return {
        "item_id": row.platform_item_id,
        "title": row.title or "",
        "shop_title": extra.get("shop_title"),
        "price": _f(row.price),
        "price_min": extra.get("price_min"),
        "price_max": extra.get("price_max"),
        "sold_monthly": _f(row.sold_monthly),
        "sold_lifetime": _f(row.sold_lifetime),
        "pos": row.pos,
        "is_ad": bool(extra.get("is_ad")),
        "shop_id": None
        if getattr(row, "platform_shop_id", None) is None
        else str(row.platform_shop_id),
    }


def _day(collected_at: datetime) -> date:
    return (collected_at + PLATFORM_UTC_OFFSET).date()


def _own(
    title: str, rows: Sequence[Mapping[str, Any]], variation_id: str | None
) -> dict[str, Any] | None:
    """The variation the comparison is made for: the named one, else the cheapest per unit."""
    priced = [r for r in rows if r.get("selling_price")]
    if not priced:
        return None
    if variation_id is not None:
        chosen = next((r for r in priced if r["variation_id"] == variation_id), None)
        if chosen is None:
            return None
    else:
        chosen = min(priced, key=lambda r: r["selling_price"] / max(int(r["pack_count"]), 1))
    return dict(chosen)


def _position(per_unit: float | None, p25: float | None, p75: float | None) -> str | None:
    if per_unit is None or p25 is None or p75 is None:
        return None
    return "below_p25" if per_unit < p25 else "above_p75" if per_unit > p75 else "within"


def _pct(value: float | None, base: float | None) -> float | None:
    return None if value is None or not base else round((value / base - 1) * 100, 1)


def _unit_block(unit: str) -> dict[str, Any]:
    spec = up.UNITS[unit]
    return {"key": unit, "label": spec["label"], "per_label": spec["per_label"]}


def _own_block(
    name: str, variation_rows: Sequence[Mapping[str, Any]], variation_id: str | None
) -> tuple[up.Quantity, int, dict[str, Any] | None, float | None, bool]:
    """The own unit and quantity, pack, own price block and own price per unit."""
    own_row = _own(name, variation_rows, variation_id)
    own_q = up.parse(name, multiplier=False)
    pack = int(own_row["pack_count"]) if own_row else 1
    own_total = up.Quantity(own_q.unit, own_q.qty * pack, own_q.source)
    if not own_row:
        return own_total, pack, None, None, False
    own_unit_price = up.per_unit_price(float(own_row["selling_price"]), own_total)
    prices = [float(r["selling_price"]) for r in variation_rows if r.get("selling_price")]
    block = {
        "variation_id": own_row["variation_id"],
        "selling_price": own_row["selling_price"],
        "price_min": min(prices),
        "price_max": max(prices),
        "pack_count": pack,
        "price_per_unit": None if own_unit_price is None else round(own_unit_price),
    }
    return own_total, pack, block, own_unit_price, True


def _eligible(
    row: Any,
    *,
    item_id: str,
    name: str,
    unit: str,
    keyword: str,
    day: date,
    overrides: CompetitorOverrides | None = None,
) -> comp.Candidate | None:
    """A page-1 row as a candidate, or ``None``: an ad, the own listing, no price, another unit,
    too little in common with the title (the filters of the pool). A pinned shop or item is
    never dropped as an ad (D494, P11); the unit and similarity filters still apply to it."""
    card = _card(row)
    if card["item_id"] == item_id or not card["price"]:
        return None
    if card["is_ad"] and not (
        overrides is not None
        and comp.stance(overrides, card["shop_id"], card["item_id"]) == comp.WHY_PIN
    ):
        return None
    quantity = up.parse(card["title"])
    if quantity.unit != unit:
        return None
    sim = up.similarity(name, card["title"])
    if sim < MIN_SIMILARITY:
        return None
    per_unit = up.per_unit_price(card["price"], quantity)
    if per_unit is None:
        return None
    payload = {
        **{k: card[k] for k in ("item_id", "shop_title", "price", "price_min")},
        "name": card["title"],
        "shop_name": card["shop_title"],
        "price_max": card["price_max"],
        "pack_count": round(quantity.qty) if quantity.unit == "hop" else 1,
        "quantity": round(quantity.qty, 2),
        "price_per_unit": round(per_unit),
        "sold_monthly": card["sold_monthly"],
        "sold_lifetime": card["sold_lifetime"],
        "position": card["pos"],
        "is_ad": card["is_ad"],
        "similarity": round(sim, 2),
    }
    return comp.Candidate(
        keyword=keyword,
        item_id=card["item_id"],
        shop_id=card["shop_id"],
        pos=card["pos"],
        collected_on=day,
        payload=payload,
    )


def _search_pool(
    *,
    item_id: str,
    name: str,
    seen_kw: Sequence[str],
    captures: Mapping[str, tuple[datetime, Sequence[Any]]],
    unit: str,
    today: date,
    groups: Mapping[str, Collection[str]],
    overrides: CompetitorOverrides,
    earlier: Sequence[Any],
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], datetime | None]:
    """The page-1 cards of the captured keywords: pool by item id, per-keyword rows, newest.
    The shaping only (filters, payload); ``competitors_for`` is the one selection."""
    per_keyword: list[dict[str, Any]] = []
    newest: datetime | None = None
    today_cards: list[comp.Candidate] = []
    earlier_cards: list[comp.Candidate] = []
    page_ids: dict[str, set[str]] = {}
    for keyword in seen_kw:
        collected_at, cards = captures[keyword]
        day = _day(collected_at)
        page_ids[keyword] = {str(row.platform_item_id) for row in cards}
        found = [
            _eligible(
                row,
                item_id=item_id,
                name=name,
                unit=unit,
                keyword=keyword,
                day=day,
                overrides=overrides,
            )
            for row in cards
        ]
        here = [c for c in found if c is not None]
        today_cards += here
        age = (today - day).days
        per_keyword.append(
            {
                "keyword": keyword,
                "collected_on": day.isoformat(),
                "age_days": age,
                "stale": age > STALE_AFTER_DAYS,
                "n_cards": len(cards),
                # ads are left out first; this says how many, so a page the Connector flags as all
                # ads shows why it has no similar cards (S1 2026-12-27; the ad rule is S5's)
                "n_ads": sum(1 for row in cards if (row.extra or {}).get("is_ad")),
                "n_similar": len(here),
            }
        )
        newest = collected_at if newest is None or collected_at > newest else newest
    for row in earlier:
        if row.keyword not in captures or row.collected_at >= captures[row.keyword][0]:
            continue
        cand = _eligible(
            row,
            item_id=item_id,
            name=name,
            unit=unit,
            keyword=row.keyword,
            day=_day(row.collected_at),
            overrides=overrides,
        )
        if cand is not None:
            earlier_cards.append(cand)
    chosen = comp.competitors_for(
        today_cards,
        earlier_cards,
        groups=groups,
        overrides=overrides,
        page_ids=page_ids,
        today=today,
        pin_max_age_days=PIN_MAX_AGE_DAYS,
    )
    pool = {
        c.candidate.item_id: {
            **c.candidate.payload,
            "why": c.why,
            "collected_on": c.candidate.collected_on.isoformat(),
            "keyword": c.candidate.keyword,
        }
        for c in chosen
    }
    return pool, per_keyword, newest


def _category_pool(
    pool: dict[str, dict[str, Any]],
    *,
    item_id: str,
    name: str,
    category_captures: Mapping[str, tuple[datetime, Sequence[Any]]],
    unit: str,
    today: date,
    groups: Mapping[str, Collection[str]],
    overrides: CompetitorOverrides,
) -> tuple[list[dict[str, Any]], datetime | None]:
    """Add each category capture's chosen cards to ``pool`` (in place): ``competitors_for`` per
    capture, then a card whose item or product group the pool already holds is left out.
    Returns the per-capture summary rows (no category id) and the newest capture time."""
    held_groups = {g for item in pool for g in groups.get(item, ())}
    rows: list[dict[str, Any]] = []
    newest: datetime | None = None
    for category_id in sorted(category_captures):
        collected_at, cards = category_captures[category_id]
        day = _day(collected_at)
        capture = f"category:{category_id}"  # competitors_for's capture key, never shown
        found = [
            _eligible(
                row,
                item_id=item_id,
                name=name,
                unit=unit,
                keyword=capture,
                day=day,
                overrides=overrides,
            )
            for row in cards
        ]
        here = [c for c in found if c is not None]
        chosen = comp.competitors_for(
            here,
            (),
            groups=groups,
            overrides=overrides,
            page_ids={capture: {str(row.platform_item_id) for row in cards}},
            today=today,
            pin_max_age_days=PIN_MAX_AGE_DAYS,
        )
        for c in chosen:
            own_groups = set(groups.get(c.candidate.item_id, ()))
            if c.candidate.item_id in pool or own_groups & held_groups:
                continue
            pool[c.candidate.item_id] = {
                **c.candidate.payload,
                "why": c.why,
                "collected_on": c.candidate.collected_on.isoformat(),
                "keyword": None,
                "capture_kind": "category",
            }
            held_groups |= own_groups
        age = (today - day).days
        rows.append(
            {
                "collected_on": day.isoformat(),
                "age_days": age,
                "stale": age > STALE_AFTER_DAYS,
                "n_cards": len(cards),
                "n_ads": sum(1 for row in cards if (row.extra or {}).get("is_ad")),
                "n_similar": len(here),
            }
        )
        newest = collected_at if newest is None or collected_at > newest else newest
    return rows, newest


def _vnd(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _add_competitors(
    pool: dict[str, dict[str, Any]],
    competitors: Sequence[CompetitorCard],
    groups: Mapping[str, Collection[str]],
    *,
    item_id: str,
    unit: str,
    overrides: CompetitorOverrides | None = None,
) -> list[date]:
    """Add the Cạnh Tranh cards to ``pool`` in Shopee's rank order (D671 Q1); returns the read
    day of each card that counted. Dropped: the own item, an item or a product group the pool
    already holds, no price, another unit, a shop or item the seller removed (D494)."""
    held_groups: set[str] = set()
    for pool_item in pool:
        held_groups |= set(groups.get(pool_item, ()))
    counted: list[date] = []
    for c in sorted(competitors, key=lambda c: (c.rank, c.item_id)):
        mine = set(groups.get(c.item_id, ()))
        if c.item_id == item_id or c.item_id in pool or mine & held_groups:
            continue
        if overrides is not None and comp.is_removed(overrides, c.shop_id, c.item_id):
            continue
        shown = c.price if c.price is not None else c.price_min
        if not shown:
            continue
        quantity = up.parse(c.title or "")
        if quantity.unit != unit:
            continue
        per_unit = up.per_unit_price(float(shown), quantity)
        if per_unit is None:
            continue
        pool[c.item_id] = {
            "item_id": c.item_id,
            "shop_title": None,
            "price": _vnd(c.price),
            "price_min": _vnd(c.price_min),
            "name": c.title or "",
            "shop_name": None,
            "price_max": _vnd(c.price_max),
            "pack_count": round(quantity.qty) if quantity.unit == "hop" else 1,
            "quantity": round(quantity.qty, 2),
            "price_per_unit": round(per_unit),
            "sold_monthly": None,
            "sold_lifetime": None,
            "position": c.rank,
            "is_ad": False,
            "similarity": None,
            "units_sold": c.units_sold,
            "source": SOURCE_SC,
            "why": None,
            "collected_on": c.read_on.isoformat(),
        }
        held_groups |= mine
        counted.append(c.read_on)
    return counted


def _closest_order(x: Mapping[str, Any]) -> tuple[int, float, int, str]:
    """Cạnh Tranh rows first by Shopee's rank, then search rows by similarity (as before)."""
    if x.get("source") == SOURCE_SC:
        return (0, float(x["position"]), 0, x["item_id"])
    return (1, -x["similarity"], x["position"], x["item_id"])


def compute(
    *,
    item_id: str,
    name: str,
    keywords: Sequence[str],
    captures: Mapping[str, tuple[datetime, Sequence[Any]]],
    variation_rows: Sequence[Mapping[str, Any]],
    variation_id: str | None,
    draft_price: float | None,
    today: date,
    closest: bool = True,
    competitors: Sequence[CompetitorCard] = (),
    groups: Mapping[str, Collection[str]] | None = None,
    overrides: CompetitorOverrides | None = None,
    earlier: Sequence[Any] = (),
    category_captures: Mapping[str, tuple[datetime, Sequence[Any]]] | None = None,
) -> dict[str, Any]:
    """The payload (pure). ``captures``: keyword -> (collected_at, page-1 snapshot rows);
    ``category_captures``: the product's leaf catid -> its newest category page-1 capture;
    ``competitors``: the newest Cạnh Tranh matches; ``groups``: item id -> gold group keys;
    ``overrides``: the shop's pins and removals; ``earlier``: older page-1 rows of the pins."""
    overrides = overrides or CompetitorOverrides(pins=[], removals=[])
    base: dict[str, Any] = {
        "item_id": item_id,
        "name": name,
        "available": False,
        "reason": None,
        "keyword": None,
        "collected_on": None,
        "age_days": None,
        "stale": False,
        "stale_after_days": STALE_AFTER_DAYS,
        "keywords": [],
        "unit": None,
        "own": None,
        "market": None,
        "closest": None,
        "marker": None,
        "note": NOTE,
        "competitors_counted": False,
    }
    seen_kw = [k for k in keywords if k in captures]
    category_captures = category_captures or {}
    if not competitors and not category_captures:
        if not keywords:
            return {**base, "reason": "no_keyword"}
        if not seen_kw:
            return {**base, "reason": "no_capture"}

    own_total, pack, own_block, own_unit_price, has_own = _own_block(
        name, variation_rows, variation_id
    )
    pool, per_keyword, newest = _search_pool(
        item_id=item_id,
        name=name,
        seen_kw=seen_kw,
        captures=captures,
        unit=own_total.unit,
        today=today,
        groups=groups or {},
        overrides=overrides,
        earlier=earlier,
    )
    category_rows: list[dict[str, Any]] = []
    if category_captures:
        category_rows, category_newest = _category_pool(
            pool,
            item_id=item_id,
            name=name,
            category_captures=category_captures,
            unit=own_total.unit,
            today=today,
            groups=groups or {},
            overrides=overrides,
        )
        if category_newest is not None and (newest is None or category_newest > newest):
            newest = category_newest
    sc_days = _add_competitors(
        pool, competitors, groups or {}, item_id=item_id, unit=own_total.unit, overrides=overrides
    )
    n_sc = len(sc_days)
    if not n_sc and not category_captures:  # exactly the search-only payload
        if not keywords:
            return {**base, "reason": "no_keyword"}
        if not seen_kw:
            return {**base, "reason": "no_capture"}
    # dated by what counted only: a dropped Cạnh Tranh read never makes a stale capture fresh
    read_days = [_day(newest)] if newest is not None else []
    read_days += sc_days
    collected_on = max(read_days)
    age = (today - collected_on).days
    out = {
        **base,
        "keyword": (
            max(per_keyword, key=lambda k: k["n_similar"])["keyword"] if per_keyword else None
        ),
        "collected_on": collected_on.isoformat(),
        "age_days": age,
        "stale": age > STALE_AFTER_DAYS,
        "keywords": per_keyword,
        "unit": _unit_block(own_total.unit),
        "own": own_block,
        "note": NOTE_SC if n_sc else NOTE,
        "competitors_counted": n_sc > 0,
    }
    if category_captures:
        out["categories"] = category_rows
    listings = list(pool.values())
    if len(listings) < MIN_SIMILAR:
        return {**out, "reason": "no_similar", "n_similar": len(listings)}
    unit_prices = [float(x["price_per_unit"]) for x in listings]
    med, p25, p75 = (
        median(unit_prices),
        percentile(unit_prices, 0.25),
        percentile(unit_prices, 0.75),
    )
    avg = sum(unit_prices) / len(unit_prices)
    market = {
        "n_similar": len(listings),
        "median": None if med is None else round(med),
        "average": round(avg),
        "p25": None if p25 is None else round(p25),
        "p75": None if p75 is None else round(p75),
        "own_vs_median_pct": _pct(own_unit_price, med),
        "own_vs_average_pct": _pct(own_unit_price, avg),
        "position": _position(own_unit_price, p25, p75),
    }
    marker = None
    if draft_price is not None and draft_price > 0 and has_own:
        draft_unit = up.per_unit_price(draft_price, own_total)
        marker = {
            "price": draft_price,
            "pack_count": pack,
            "price_per_unit": None if draft_unit is None else round(draft_unit),
            "position": _position(draft_unit, p25, p75),
            "vs_median_pct": _pct(draft_unit, med),
            "vs_average_pct": _pct(draft_unit, avg),
        }
    capture_day = {k["keyword"]: k["collected_on"] for k in per_keyword}

    def listable(x: Mapping[str, Any]) -> bool:
        if x.get("capture_kind") == "category":  # always its newest capture: never an earlier pin
            return True
        earlier_pin = x.get("why") == comp.WHY_PIN and x["collected_on"] != capture_day.get(
            x.get("keyword")
        )
        return LIST_EARLIER_PINS or not earlier_pin

    near = sorted(filter(listable, listings), key=_closest_order)[:CLOSEST]
    return {
        **out,
        "available": True,
        "market": market,
        "closest": near if closest else None,
        "marker": marker,
    }


#: Owner decision 2026-11-05: the seller (Demo) sees ONLY aggregate figures of the similar products.
#: Built from a whitelist, so a field added to the Ops payload never reaches the seller by accident.
SELLER_MARKET_KEYS = ("n_similar", "median", "average", "own_vs_median_pct", "own_vs_average_pct")
SELLER_MARKER_KEYS = ("price", "pack_count", "price_per_unit", "vs_median_pct", "vs_average_pct")
SELLER_OWN_KEYS = (
    "variation_id",
    "selling_price",
    "price_min",
    "price_max",
    "pack_count",
    "price_per_unit",
)


def seller_view(full: Mapping[str, Any]) -> dict[str, Any]:
    """Median and average per unit, number of similar listings, unit, keyword, collected date, stale
    flag. No listing, no shop name, no title, no item id of another shop, no P25-P75."""
    market = full.get("market")
    marker = full.get("marker")
    own = full.get("own")
    unit = full.get("unit")
    return {
        "item_id": full["item_id"],
        "name": full["name"],
        "available": full["available"],
        "reason": full["reason"],
        "reason_text": full.get("reason_text"),
        "keyword": full["keyword"],
        "collected_on": full["collected_on"],
        "age_days": full["age_days"],
        "stale": full["stale"],
        "stale_after_days": full["stale_after_days"],
        "unit": None if unit is None else {k: unit[k] for k in ("key", "label", "per_label")},
        "own": None if own is None else {k: own[k] for k in SELLER_OWN_KEYS},
        "market": None if market is None else {k: market[k] for k in SELLER_MARKET_KEYS},
        "marker": None if marker is None else {k: marker[k] for k in SELLER_MARKER_KEYS},
        "note": full["note"],
        # D699: a yes/no only, so the seller hint names Cạnh Tranh; no row, name or id
        "competitors_counted": full["competitors_counted"],
    }


def _card_ids(captures: Mapping[str, tuple[datetime, Sequence[Any]]]) -> set[str]:
    return {str(row.platform_item_id) for _, rows in captures.values() for row in rows}


async def read_competitors(
    session: AsyncSession,
    shop_id: uuid.UUID,
    item_id: str,
    *,
    search_ids: Collection[str],
    today: date,
) -> tuple[list[CompetitorCard], dict[str, frozenset[str]]]:
    """The own product's newest Cạnh Tranh matches as cards, and the gold group keys of those
    items and of ``search_ids`` (the page-1 and pinned card ids). Stored rows only: the matches
    in the shop's scope (RLS, one query), then, only when there are matches, the newest read's
    outcome (shop scope, one query; not ``ok`` = no card, U1-A4), the shared facts and titles
    (one query, only for matches) and the gold groups (one query, for every id: the cut ranks
    by product group) under ``ops_role``. A refused shared read = no Cạnh Tranh card and every
    page-1 card its own group, never an error (G-NOBLOCK)."""
    matches = await ScCompetitorMatchesRepo(session).newest_week(shop_id, item_id)
    if matches:
        outcome = await ScReadLogRepo(session).newest_outcome(shop_id, COMPETING, item_id)
        if outcome is not None and outcome != READ_OK:
            matches = []  # U1-A4: the older matches do not count
    keys = [(m.competitor_shop_id, m.competitor_item_id) for m in matches]
    wanted = {item for _, item in keys} | set(search_ids)
    if not wanted:
        return [], {}
    try:
        async with session.begin_nested():
            facts = (
                await ScCompetitorsRepo(session).newest_facts_for(keys, until=today) if keys else {}
            )
            async with ops_role(session):
                groups = await MarketGroupsReadRepo(session).group_keys_by_item(
                    wanted,
                    platform=PLATFORM,
                    since=today - timedelta(days=market_gold.LOOKBACK_DAYS),
                )
    except (OpsRoleMissing, SQLAlchemyError) as exc:  # shared Ops-only tables refused: search only
        logger.warning("market price: Cạnh Tranh read refused (%s)", type(exc).__name__)
        return [], {}
    cards = []
    for m in matches:
        fact = facts.get((m.competitor_shop_id, m.competitor_item_id))
        cards.append(
            CompetitorCard(
                item_id=m.competitor_item_id,
                shop_id=m.competitor_shop_id,
                title=None if fact is None else fact.title,
                price=None if fact is None else micro_to_vnd(fact.price),
                price_min=None if fact is None else micro_to_vnd(fact.price_min),
                price_max=None if fact is None else micro_to_vnd(fact.price_max),
                units_sold=None if fact is None else fact.units_sold,
                rank=m.rank,
                read_on=m.collected_on,
            )
        )
    return cards, groups


async def market_price(
    session: AsyncSession,
    shop_id: uuid.UUID,
    item_id: str,
    *,
    variation_id: str | None,
    draft_price: float | None,
    as_of: date | None,
    now: datetime,
    closest: bool = True,
) -> dict[str, Any]:
    """Load the product, its main keywords, their captures and its Cạnh Tranh matches, and
    compute the payload."""
    env = await loader.load_env(session, shop_id, as_of=as_of, now=now)
    if env is None:
        raise builder.NoShopeeData(str(shop_id))
    if not (item_id in env.ctx.catalog.items or env.orders_of(item_id) > 0):
        raise LookupError(item_id)
    rows = (await builder.variation_rows_for(session, shop_id, env, [item_id]))[item_id]
    keywords = (await ingest_market.shop_keywords(session, shop_id)).get(item_id, [])
    leaf = await ingest_market.own_item_leaf(session, shop_id, item_id)
    captures: Mapping[str, tuple[datetime, Sequence[Any]]] = {}
    category_captures: Mapping[str, tuple[datetime, Sequence[Any]]] = {}
    earlier: list[Any] = []
    closed = False
    today = (now + PLATFORM_UTC_OFFSET).date()
    overrides = await CompetitorPinsRepo(session).competitor_overrides(shop_id, PLATFORM)
    if keywords or leaf is not None:
        try:
            async with session.begin_nested(), ops_role(session):
                listings = MarketListingsReadRepo(session)
                if keywords:
                    captures = await listings.latest_page1(keywords)
                if leaf is not None:
                    category_captures = await listings.latest_page1_category(
                        [leaf], platform=PLATFORM
                    )
                if captures and overrides.pins:
                    earlier = await PinnedCardsReadRepo(session).earlier_cards(
                        list(captures),
                        platform=PLATFORM,
                        shop_ids={
                            p.platform_shop_id for p in overrides.pins if not p.platform_item_id
                        },
                        item_ids={p.platform_item_id for p in overrides.pins if p.platform_item_id},
                        since=now - timedelta(days=PIN_MAX_AGE_DAYS + 1),
                    )
        except Exception:
            closed = True
    competitors, groups = await read_competitors(
        session,
        shop_id,
        item_id,
        search_ids=_card_ids(captures)
        | _card_ids(category_captures)
        | {str(r.platform_item_id) for r in earlier},
        today=today,
    )
    out = compute(
        item_id=item_id,
        name=env.name(item_id),
        keywords=keywords,
        captures=captures,
        variation_rows=rows,
        variation_id=variation_id,
        draft_price=draft_price,
        today=today,
        closest=closest,
        competitors=competitors,
        groups=groups,
        overrides=overrides,
        earlier=earlier,
        category_captures=category_captures,
    )
    if closed and not out["available"]:
        out["reason"] = "market_closed"
    texts = REASONS_SC if out["note"] == NOTE_SC else REASONS
    out["reason_text"] = texts.get(out["reason"]) if out["reason"] else None
    return out


__all__ = [
    "NOTE",
    "NOTE_SC",
    "REASONS",
    "REASONS_SC",
    "CompetitorCard",
    "compute",
    "market_price",
    "read_competitors",
    "seller_view",
]
