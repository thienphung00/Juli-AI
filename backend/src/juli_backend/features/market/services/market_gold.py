"""The ONE writer of the market gold tables (ETL-I3, D602): the chain's ``market`` step.

``market_product_groups``, ``market_keyword_demand`` and ``market_category_bands`` (migration
166) are shared public-lane tables (D568: no ``shop_id``), Ops-only like the listings they are
built from, so every read and write here runs inside ``ops_role``.

- **new input** (no table of its own): every gold row stores ``input_created_max``, the newest
  ``market_listing_snapshots.created_at`` of its day. A shop's step looks at its own kept seed
  keywords (Q1): a (keyword, GMT+7 day) whose listings are newer than its demand row's marker,
  or that has no demand row, makes the day new. No new day: the step writes nothing.
- **the unit of work is the day**: a new day is rebuilt from ALL that day's listings (every
  keyword), so the groups and the bands never depend on which shop ran first and two shops give
  identical rows (A3). Demand rows are written for every keyword of the day.
- **idempotent**: upserts on (platform, group_key, day), (platform, keyword, day) and
  (platform, category_leaf, day); a day's stale keys (a group whose key changed) are deleted in
  the same transaction. On Postgres each day takes ``pg_advisory_xact_lock`` and the marker is
  checked again under it, so two chains at once write the day once.
- ads cards (``extra.is_ad``) are placements, not the market: left out, as ``keyword_summaries``
  does; the same item under two sorts or two captures of a day is one listing (newest capture).

**Cạnh Tranh** (SCA-M1, D671; on with ``competitors=True``, which the Shopee chain step passes):

- read only the two SHARED tables (``sc_competitor_products`` / ``sc_competitor_facts``, through
  ``repositories.sc_advisor.ScCompetitorsRepo``), never the per-shop matches: gold stays the
  same whichever shop's chain builds it (D568);
- gold day D takes the newest fact per (shop id, item id) read in the 7 VN days up to D (Q2). An
  item on D's organic cards keeps the card (shop type, brand, price, rank). Any other item takes
  shop type, brand, category path and title from the newest listing of the same shop id + item
  id collected in the 35 days up to D, else NULL: never guessed. Price = ``micro_to_vnd`` of
  ``price``, else of ``price_min`` (the low end Shopee shows for a range), else NULL; no
  ``sold_monthly`` (``units_sold`` has no stated period, Q4); no keyword;
- **new SC input** (Q6): a read day whose facts are newer than the day's group marker, or that
  has no group row, is new for EVERY shop (no seed needed: C10). Only the read day is rebuilt;
  later days take the fact through the window when they are built. The marker
  ``input_created_max`` is the newer of the day's listings and the facts used.

Nothing commits here; the caller (the chain step) does.
"""

from __future__ import annotations

import logging
import time as clock
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select, text, true
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.money import micro_to_vnd
from juli_backend.core.ops_access import ops_role
from juli_backend.features.market.models.market import (
    CAPTURE_KEYWORD,
    MarketCategoryBand,
    MarketKeywordDemand,
    MarketListingSnapshot,
    MarketProductGroup,
)
from juli_backend.features.market.services import market_groups as mg
from juli_backend.repositories.sc_advisor import CompetitorFact, ScCompetitorsRepo

logger = logging.getLogger(__name__)

#: Listings collected longer ago than this are not looked at for new input.
LOOKBACK_DAYS = 35
#: Rows per INSERT statement (the ingest writer's chunk).
UPSERT_CHUNK = 200
#: A gold day's Cạnh Tranh window: facts read in the 7 VN days up to it (weekly reads, D671 Q2).
SC_WINDOW_DAYS = 7
#: Item ids per IN list of the listing lookup.
LOOKUP_CHUNK = 1000
_Q = Decimal("0.0001")
_VN = timedelta(hours=7)


@dataclass
class MarketRun:
    """What one step run did: the days it rebuilt (none = skipped)."""

    days: list[date] = field(default_factory=list)
    groups: int = 0
    no_category: int = 0
    seconds: float = 0.0

    @property
    def skipped(self) -> bool:
        return not self.days

    def as_json(self) -> dict[str, Any]:
        return {
            "skipped": self.skipped,
            "days": [d.isoformat() for d in self.days],
            "groups": self.groups,
            "no_category": self.no_category,
            "seconds": round(self.seconds, 3),
        }


def _fold(keyword: str) -> str:
    """The seed keyword match of the ingest gate (``services.ingest.market.fold``)."""
    return " ".join(keyword.casefold().split())


def vn_day(collected_at: datetime) -> date:
    return (collected_at + _VN).date()


def _day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time()) - _VN
    return start, start + timedelta(days=1)


def _postgres(session: AsyncSession) -> bool:
    return session.get_bind().dialect.name == "postgresql"


def _insert(session: AsyncSession) -> Any:
    if _postgres(session):
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        return pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    return sqlite_insert


async def new_days(
    session: AsyncSession,
    keywords: Iterable[str],
    *,
    platform: str,
    now: datetime,
    only: date | None = None,
) -> list[date]:
    """The days with listings of these (folded) keywords newer than their demand rows."""
    wanted = {_fold(k) for k in keywords}
    if not wanted:
        return []
    listing = MarketListingSnapshot
    stmt = (
        select(listing.keyword, listing.collected_at, func.max(listing.created_at))
        # migration 173: category captures (keyword NULL) are not keyword demand
        .where(listing.platform == platform, listing.capture_kind == CAPTURE_KEYWORD)
        .group_by(listing.keyword, listing.collected_at)
    )
    if only is None:
        stmt = stmt.where(listing.collected_at >= now - timedelta(days=LOOKBACK_DAYS))
    else:
        start, end = _day_bounds(only)
        stmt = stmt.where(listing.collected_at >= start, listing.collected_at < end)
    latest: dict[tuple[str, date], datetime] = {}
    for keyword, collected_at, created in (await session.execute(stmt)).all():
        key = (_fold(keyword), vn_day(collected_at))
        if key[0] in wanted and created is not None:
            latest[key] = max(latest.get(key, created), created)
    if not latest:
        return []
    days = sorted({day for _, day in latest})
    demand = MarketKeywordDemand
    stored: dict[tuple[str, date], datetime] = {}
    for keyword, day, marker in (
        await session.execute(
            select(demand.keyword, demand.day, demand.input_created_max).where(
                demand.platform == platform, demand.day.in_(days)
            )
        )
    ).all():
        stored[(_fold(keyword), day)] = marker
    return sorted({key[1] for key in latest if key not in stored or latest[key] > stored[key]})


async def new_sc_days(
    session: AsyncSession, *, platform: str, now: datetime, only: date | None = None
) -> list[date]:
    """The Cạnh Tranh read days (up to today, VN) whose facts are newer than the day's gold
    group marker, or that have no group row. Shared tables only: the same answer for every shop."""
    today = vn_day(now)
    since, until = (today - timedelta(days=LOOKBACK_DAYS), today) if only is None else (only, only)
    read = await ScCompetitorsRepo(session).fact_read_days(since, until)
    if not read:
        return []
    group = MarketProductGroup
    stmt = (
        select(group.day, func.max(group.input_created_max))
        .where(group.platform == platform, group.day.in_(sorted(read)))
        .group_by(group.day)
    )
    stored: dict[date, datetime] = {
        day: marker for day, marker in (await session.execute(stmt)).all() if marker is not None
    }
    return sorted(d for d, created in read.items() if d not in stored or created > stored[d])


def _listing(row: MarketListingSnapshot) -> mg.Listing:
    return mg.Listing(
        keyword=row.keyword,
        item_id=row.platform_item_id,
        shop_id=row.platform_shop_id,
        shop_type=row.shop_type,
        brand=row.brand,
        title=row.title,
        price=row.price,
        sold_monthly=row.sold_monthly,
        category_leaf=mg.category_leaf_of(row.extra),
        page=row.page,
        pos=row.pos,
    )


def _newest_per_card(rows: list[MarketListingSnapshot]) -> list[MarketListingSnapshot]:
    """One row per (keyword, item): the newest capture, then the best position."""
    best: dict[tuple[str, str], MarketListingSnapshot] = {}
    for row in rows:
        key = (row.keyword, row.platform_item_id)
        held = best.get(key)
        if held is None or (-row.collected_at.timestamp(), row.page, row.pos, row.sort) < (
            -held.collected_at.timestamp(),
            held.page,
            held.pos,
            held.sort,
        ):
            best[key] = row
    return [best[k] for k in sorted(best)]


def _sc_price(fact: CompetitorFact) -> Decimal | None:
    """The shown price, else the range's low end, in VND at the listing column's scale."""
    found = micro_to_vnd(fact.price if fact.price is not None else fact.price_min)
    return None if found is None else found.quantize(_Q)


async def _latest_listings(
    session: AsyncSession, keys: list[tuple[str, str]], *, platform: str, day: date
) -> dict[tuple[str, str], MarketListingSnapshot]:
    """The newest listing of each (shop id, item id) collected in the lookback up to ``day``."""
    if not keys:
        return {}
    start, end = _day_bounds(day)
    wanted = set(keys)
    items = sorted({item for _, item in keys})
    latest: dict[tuple[str, str], MarketListingSnapshot] = {}
    for at in range(0, len(items), LOOKUP_CHUNK):
        rows = (
            await session.execute(
                select(MarketListingSnapshot).where(
                    MarketListingSnapshot.platform == platform,
                    MarketListingSnapshot.capture_kind == CAPTURE_KEYWORD,
                    MarketListingSnapshot.platform_item_id.in_(items[at : at + LOOKUP_CHUNK]),
                    MarketListingSnapshot.collected_at >= start - timedelta(days=LOOKBACK_DAYS),
                    MarketListingSnapshot.collected_at < end,
                )
            )
        ).scalars()
        for row in rows:
            key = (row.platform_shop_id or "", row.platform_item_id)
            held = latest.get(key)
            if key in wanted and (held is None or row.collected_at > held.collected_at):
                latest[key] = row
    return latest


async def _competitors(
    session: AsyncSession, day: date, *, platform: str
) -> tuple[list[mg.Listing], datetime | None]:
    """Day ``day``'s Cạnh Tranh listings (module docstring) and the newest fact ``created_at``."""
    facts = await ScCompetitorsRepo(session).newest_facts(
        day - timedelta(days=SC_WINDOW_DAYS - 1), day
    )
    if not facts:
        return [], None
    known = await _latest_listings(
        session, [(f.shop_id, f.item_id) for f in facts], platform=platform, day=day
    )
    listings: list[mg.Listing] = []
    for fact in facts:
        card = known.get((fact.shop_id, fact.item_id))
        listings.append(
            mg.Listing(
                keyword=None,
                item_id=fact.item_id,
                shop_id=fact.shop_id,
                shop_type=card.shop_type if card else None,
                brand=card.brand if card else None,
                title=card.title if card and card.title else fact.title,
                price=_sc_price(fact),
                sold_monthly=None,
                category_leaf=mg.category_leaf_of(card.extra) if card else None,
                page=0,
                pos=0,
                source=mg.SOURCE_SC,
            )
        )
    return listings, max(f.created_at for f in facts)


async def _upsert(
    session: AsyncSession, model: Any, keys: tuple[str, ...], values: list[dict[str, Any]]
) -> None:
    """Upsert in chunks of :data:`UPSERT_CHUNK` rows (verify F3: one statement per chunk keeps the
    bind parameters far below asyncpg's 32767, as ``write_market_search`` does)."""
    if not values:
        return
    insert = _insert(session)
    columns = [c for c in values[0] if c not in ("id", *keys)]
    for start in range(0, len(values), UPSERT_CHUNK):
        stmt = insert(model).values(values[start : start + UPSERT_CHUNK])
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=list(keys), set_={c: stmt.excluded[c] for c in columns}
            )
        )


def _stale(column: Any, kept: list[str]) -> Any:
    """SQL: a key the rebuilt day no longer has (every key when it has none)."""
    return column.not_in(kept) if kept else true()


async def rebuild_day(
    session: AsyncSession,
    day: date,
    *,
    platform: str,
    now: datetime,
    competitors: bool = False,
) -> tuple[int, int]:
    """Rebuild one day's three gold tables from all its listings (and, with ``competitors``, the
    day's Cạnh Tranh window). Returns (groups, no-category groups). Caller holds ``ops_role``
    (and, on Postgres, the day's advisory lock)."""
    start, end = _day_bounds(day)
    rows = list(
        (
            await session.execute(
                select(MarketListingSnapshot).where(
                    MarketListingSnapshot.platform == platform,
                    # migration 173: the gold tables are built from keyword pages only
                    MarketListingSnapshot.capture_kind == CAPTURE_KEYWORD,
                    MarketListingSnapshot.collected_at >= start,
                    MarketListingSnapshot.collected_at < end,
                )
            )
        ).scalars()
    )
    rivals, rivals_marker = (
        await _competitors(session, day, platform=platform) if competitors else ([], None)
    )
    if not rows and not rivals:
        return 0, 0
    marker = max([r.created_at for r in rows] + ([rivals_marker] if rivals_marker else []))
    keywords = sorted({r.keyword for r in rows})
    organic = [r for r in _newest_per_card(rows) if not (r.extra or {}).get("is_ad")]
    listings = mg.merge_competitors([_listing(r) for r in organic], rivals)
    groups = mg.build_groups(listings, platform)
    bands, no_category = mg.category_bands(groups)
    stamp = {"platform": platform, "day": day, "input_created_max": marker, "built_at": now}

    await _upsert(
        session,
        MarketProductGroup,
        ("platform", "group_key", "day"),
        [
            {
                "id": uuid.uuid4(),
                **stamp,
                "group_key": g.group_key,
                "brand": g.brand,
                "brand_key": g.brand_key,
                "model": g.model,
                "pack_count": g.pack_count,
                "net_size": g.net_size,
                "category_leaf": g.category_leaf,
                "listing_count": g.listing_count,
                "seller_count": g.seller_count,
                "sellers": [s.as_json() for s in g.sellers],
                "price": g.price,
                "sold_monthly": g.sold_monthly,
                "keywords": list(g.keywords),
            }
            for g in groups
        ],
    )
    demands = [mg.keyword_demand(k, listings, groups) for k in keywords]
    await _upsert(
        session,
        MarketKeywordDemand,
        ("platform", "keyword", "day"),
        [
            {
                "id": uuid.uuid4(),
                **stamp,
                "keyword": d.keyword,
                "listing_count": d.listing_count,
                "group_count": d.group_count,
                "seller_count": d.seller_count,
                "sold_monthly_total": d.sold_monthly_total,
                "group_ranks": list(d.group_ranks),
            }
            for d in demands
        ],
    )
    await _upsert(
        session,
        MarketCategoryBand,
        ("platform", "category_leaf", "day"),
        [
            {
                "id": uuid.uuid4(),
                **stamp,
                "category_leaf": b.category_leaf,
                "group_count": b.group_count,
                "left_out_count": b.left_out_count,
                "price_min": b.price_min,
                "price_p25": b.price_p25,
                "price_median": b.price_median,
                "price_p75": b.price_p75,
                "price_max": b.price_max,
            }
            for b in bands
        ],
    )
    # the day's stale keys (a group whose key changed when a brand was filled in), dropped with
    # one literal statement per table so the DELETE call-site guard resolves each one
    group_keys = [g.group_key for g in groups]
    leaves = [b.category_leaf for b in bands]
    await session.execute(
        delete(MarketProductGroup).where(
            MarketProductGroup.platform == platform,
            MarketProductGroup.day == day,
            _stale(MarketProductGroup.group_key, group_keys),
        )
    )
    await session.execute(
        delete(MarketKeywordDemand).where(
            MarketKeywordDemand.platform == platform,
            MarketKeywordDemand.day == day,
            _stale(MarketKeywordDemand.keyword, keywords),
        )
    )
    await session.execute(
        delete(MarketCategoryBand).where(
            MarketCategoryBand.platform == platform,
            MarketCategoryBand.day == day,
            _stale(MarketCategoryBand.category_leaf, leaves),
        )
    )
    return len(groups), no_category


async def _is_new(
    session: AsyncSession,
    day: date,
    wanted: list[str],
    *,
    platform: str,
    now: datetime,
    competitors: bool,
) -> bool:
    if day in await new_days(session, wanted, platform=platform, now=now, only=day):
        return True
    return competitors and bool(await new_sc_days(session, platform=platform, now=now, only=day))


async def run_for_keywords(
    session: AsyncSession,
    keywords: Iterable[str],
    *,
    platform: str,
    now: datetime,
    competitors: bool = False,
) -> MarketRun:
    """The step's work for one shop: rebuild each new day of its kept keywords and, with
    ``competitors``, each new Cạnh Tranh read day (no commit)."""
    started = clock.perf_counter()
    wanted = sorted({_fold(k) for k in keywords})
    run = MarketRun()
    async with ops_role(session):
        days = set(await new_days(session, wanted, platform=platform, now=now))
        if competitors:
            days.update(await new_sc_days(session, platform=platform, now=now))
        for day in sorted(days):
            if _postgres(session):
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                    {"key": f"market_gold:{platform}:{day.isoformat()}"},
                )
                if not await _is_new(
                    session, day, wanted, platform=platform, now=now, competitors=competitors
                ):
                    continue  # another shop's chain built it while this one waited
            groups, no_category = await rebuild_day(
                session, day, platform=platform, now=now, competitors=competitors
            )
            run.days.append(day)
            run.groups += groups
            run.no_category += no_category
    run.seconds = clock.perf_counter() - started
    return run


__all__ = [
    "LOOKBACK_DAYS",
    "SC_WINDOW_DAYS",
    "MarketRun",
    "UPSERT_CHUNK",
    "new_days",
    "new_sc_days",
    "rebuild_day",
    "run_for_keywords",
    "vn_day",
]
