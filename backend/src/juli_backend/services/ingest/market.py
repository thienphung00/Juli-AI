"""``market_search`` (P92 B-10): page 1 of a PUBLIC Shopee search, read weekly by the Connector.

The rows land in the shared public market lane -- ``market_listing_snapshots`` (one row per card)
and ``market_keyword_snapshots`` (one row per keyword x sort x day) -- which have no ``shop_id``
and are Ops-only (``juli_ops``; the token's ``juli_app`` role has no grant). The write therefore
runs in a short ``ops_role`` block around those two statements only; the tenant scope around it
is untouched.

Safeguards, because a shop token writes a shared table:

- only Connector 0.3.38 or newer is given keywords or may post them (batch-1201-c M1,
  :func:`reads_market`): an older computer, or a request naming no parseable version, gets the
  switched-off answer, and its post is refused (``market_search_version``). Nothing to flip by
  hand; the switch and the allowlist below only turn the search off;
- the keyword of every row must be one of THAT shop's own keyword seeds (``shop_keyword_seeds``,
  enabled, with a role other than ``loai_tru``): a token cannot plant arbitrary keywords;
- server switch ``CONNECTOR_MARKET_SEARCH`` (owner 21/11, batch-1201-c: on unless set to
  ``0`` / ``false`` / ``no`` / ``off``) and an optional shop allowlist ``CONNECTOR_MARKET_SHOP_IDS``
  (comma-separated Juli shop ids; empty = every shop);
- a seed with no role is served with the role the fixed rules give it
  (``services.shop_keywords.roles``, owner D8): no manual role step. The read paths (the
  Connector's keyword list, the builder's market price) only compute it and write nothing; an
  accepted ``market_search`` post stores it (fix1 F7);
- no buyer field exists in the row model; the raw copy is cut to the row model's fields.

Source ranking is the other datasets': ``collector`` holds the post's ``source`` and a row of the
same card key is only replaced by the same or a higher rank (vendor < extension < file < api).
"""

from __future__ import annotations

import logging
import os
import uuid
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, case, func, or_, select, text, true
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.ingest.market_raw_model import (
    RAW_SOURCE_KEYWORD_PAGE,
    RAW_SOURCE_MARKET_TOOL,
    MarketUploadRaw,
)
from juli_backend.models.ingest import SOURCE_RANK
from juli_backend.models.market import (
    CAPTURE_CATEGORY,
    CAPTURE_KEYWORD,
    CAPTURE_WHERE_CATEGORY,
    MarketKeywordSnapshot,
    MarketListingSnapshot,
)
from juli_backend.models.shop_keywords import ShopKeywordSeed
from juli_backend.services.ingest import min_version, read_days
from juli_backend.services.ingest.rank_guard import merged_json_set
from juli_backend.services.ingest.top_categories import MAX_CATEGORIES
from juli_backend.services.market_stats import median, percentile
from juli_backend.services.ops.access import ops_role

logger = logging.getLogger(__name__)

ENV_FLAG = "CONNECTOR_MARKET_SEARCH"
ENV_SHOPS = "CONNECTOR_MARKET_SHOP_IDS"
PLATFORM = "shopee"
MAX_KEYWORDS_PER_PRODUCT = 3
#: A keyword with a capture newer than this is not due again (weekly cadence).
DUE_AFTER_DAYS = 6
#: ``extra.reason`` of a keyword snapshot written for a captured (keyword, sort) whose cards were
#: all ads: n_cards 0, no price. It counts as collected (so the keyword is not due again the next
#: day) and is never a price.
REASON_NO_ORGANIC_CARDS = "no_organic_cards"
#: Role of a seed that is dropped (``loai_tru``): never searched.
EXCLUDED_ROLE = "loai_tru"
#: ETL-I4 (Q236, Q240): at most this many ShopeeAnalytics market pages per Connector run; the
#: Connector's ``SA_MAX_KEYWORDS_PER_RUN`` (its Shopee platform config).
SA_MAX_KEYWORDS_PER_RUN = 12
#: ETL-I4 keyword half (Q236): at most this many ShopeeAnalytics keyword pages a day, one below the
#: site's 5 anonymous lookups; the Connector's ``SA_KEYWORD_MAX_PER_DAY``.
SA_KEYWORD_MAX_PER_DAY = 4
#: The raw source the keyword-page reads land under: their own (Q252), not the Ops keyword
#: collection upload's ``shopeeanalytics_keywords``.
SA_KEYWORD_RAW_SOURCE = RAW_SOURCE_KEYWORD_PAGE


_OFF = frozenset({"0", "false", "no", "off"})


def enabled(shop_id: uuid.UUID | str | None = None) -> bool:
    if os.environ.get(ENV_FLAG, "").strip().lower() in _OFF:
        return False
    allowed = {s.strip() for s in os.environ.get(ENV_SHOPS, "").split(",") if s.strip()}
    return not allowed or (shop_id is not None and str(shop_id) in allowed)


#: ETL-I2 category half: the first Connector that reads category pages (S5's 0.3.57). Moves to
#: ``min_version.py`` after 0356 (that file is 0356's until it deploys).
CATEGORY_MIN_VERSION = (0, 3, 57)
#: "Any age" for :func:`own_item_leaves` (a product's category does not expire).
_EVER = datetime(2000, 1, 1)
#: D754: the Connector's Market Search day is at most this many pages (``MARKET_DAILY_CAP``);
#: category pages take the last ones, so keywords drop to ``MARKET_DAILY_PAGES - n_categories``.
MARKET_DAILY_PAGES = 12


def reads_categories(connector_version: str | None) -> bool:
    """True for a Connector that reads category pages (0.3.57 or newer); a missing or malformed
    version counts as older."""
    return min_version.at_least(connector_version, CATEGORY_MIN_VERSION)


def reads_market(connector_version: str | None) -> bool:
    """True for a Connector that may search: 0.3.38 or newer. Older ones cannot read Shopee's
    current search answer; a missing or malformed version counts as older."""
    return min_version.at_least(connector_version, min_version.VERSION_0_3_38)


def is_fixed_capture(version: object) -> bool:
    """True for a capture posted by Connector 0.3.56 or newer (numeric compare, never a string
    one): older ones flagged organic cards as ads, so their snapshots count as not collected. A
    missing or malformed version counts as older."""
    return min_version.at_least(version, min_version.VERSION_0_3_56)


def fold(text: str) -> str:
    return " ".join(text.casefold().split())


async def shop_keywords(session: AsyncSession, shop_id: uuid.UUID) -> dict[str, list[str]]:
    """``{item_id: [keyword, ...]}``: each product's 1-3 main keywords (core role first, then the
    other kept roles), from the shop's enabled seeds. Tenant scope must be set by the caller.
    A seed with no role counts with the role the fixed rules give it (C10: without a role nothing
    was ever served); read only (fix1 F7)."""
    per_item: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for seed, role in await _kept_seeds(session, shop_id):
        items = [seed.item_scope] if seed.item_scope else list(seed.item_ids or [])
        rank = 0 if role == "chinh" else 1
        for item in items:
            per_item[str(item)].append((rank, seed.keyword))
    out: dict[str, list[str]] = {}
    for item, entries in sorted(per_item.items()):
        seen: set[str] = set()
        picked: list[str] = []
        for _, keyword in sorted(entries):
            if fold(keyword) in seen:
                continue
            seen.add(fold(keyword))
            picked.append(keyword)
            if len(picked) == MAX_KEYWORDS_PER_PRODUCT:
                break
        out[item] = picked
    return out


async def allowed_keywords(session: AsyncSession, shop_id: uuid.UUID) -> set[str]:
    """Every keyword the shop's seeds allow (folded), kept roles only (read only)."""
    return {fold(seed.keyword) for seed, _role in await _kept_seeds(session, shop_id)}


async def _kept_seeds(
    session: AsyncSession, shop_id: uuid.UUID
) -> list[tuple[ShopKeywordSeed, str]]:
    """The shop's enabled seeds with their role (stored, or the automatic one), ``loai_tru``
    left out. Writes nothing."""
    from juli_backend.services.shop_keywords import roles

    seeds = await roles.shop_seeds(session, shop_id, PLATFORM)
    effective = roles.effective(seeds)
    out: list[tuple[ShopKeywordSeed, str]] = []
    for seed in seeds:
        role = effective.get(seed.id)
        if seed.enabled and role is not None and role != EXCLUDED_ROLE:
            out.append((seed, role))
    return out


async def own_item_leaves(session: AsyncSession, shop_id: uuid.UUID) -> dict[str, str]:
    """``{item_id: leaf catid}`` of the shop's own products: ``category_path[-1]`` of the newest
    item-level snapshot with a 3+ level path, read by ``read_days.advisor_candidates`` (the one
    L0 read of ``platform_item_snapshots``; any age). Tenant scope set by the caller; read only."""
    rows = await read_days.advisor_candidates(session, shop_id, _EVER)
    return {item: str(path[-1]) for item, _status, path in rows if path}


async def own_item_leaf(session: AsyncSession, shop_id: uuid.UUID, item_id: str) -> str | None:
    """The leaf ``catid`` of one of the shop's own products (:func:`own_item_leaves`), ``None``
    when no snapshot states a 3+ level path."""
    return (await own_item_leaves(session, shop_id)).get(item_id)


async def own_leaf_categories(session: AsyncSession, shop_id: uuid.UUID) -> set[str]:
    """Every leaf ``catid`` of the shop's own products (:func:`own_item_leaves`). The gateway
    accepts a category page only for one of these; the plan's main categories are always among
    them."""
    return set((await own_item_leaves(session, shop_id)).values())


def capped_due(due_keywords: list[str], n_categories: int) -> list[str]:
    """D754: the due keywords that fit the 12-page day beside ``n_categories`` category pages
    (read last). With no category the list is unchanged."""
    if n_categories <= 0:
        return due_keywords
    return due_keywords[: max(MARKET_DAILY_PAGES - n_categories, 0)]


def main_categories(
    sales: Mapping[str, tuple[int, Decimal]], leaves: Mapping[str, str]
) -> list[str]:
    """D753: the (at most :data:`MAX_CATEGORIES`) leaf categories holding the shop's
    highest-selling products: per leaf the sum of its products' (units, GMV) over the window
    the caller read, most units first, then GMV, then the lowest catid. A product without a
    known leaf is not counted; a leaf that sold nothing is not a main category."""
    per_leaf: dict[str, tuple[int, Decimal]] = {}
    for item, (units, gmv) in sales.items():
        leaf = leaves.get(item)
        if leaf is None:
            continue
        have_units, have_gmv = per_leaf.get(leaf, (0, Decimal(0)))
        per_leaf[leaf] = (have_units + units, have_gmv + gmv)
    ranked = sorted(
        (leaf for leaf, (units, _gmv) in per_leaf.items() if units > 0),
        key=lambda leaf: (-per_leaf[leaf][0], -per_leaf[leaf][1], len(leaf), leaf),
    )
    return ranked[:MAX_CATEGORIES]


@dataclass(frozen=True)
class LastCollected:
    """What ``market_keyword_snapshots`` says about each keyword. ``days``: the newest day of a
    snapshot posted by Connector 0.3.56 or newer (collected). ``prefix_days``: the newest day of a
    keyword whose snapshots all come from an older or unnamed version (NOT collected: due again,
    ordered by this day). ``error``: the exception class if the read failed (then both are empty
    and the caller must not read that as "everything is due")."""

    days: dict[str, date] = field(default_factory=dict)
    prefix_days: dict[str, date] = field(default_factory=dict)
    error: str | None = None


async def last_collected(session: AsyncSession, keywords: list[str]) -> LastCollected:
    """The newest collection day of each keyword in the public lane, split by Connector version.
    A failed read is logged and returned in ``error`` (a snapshot that is the explicit
    no-usable-cards record counts like any other)."""
    if not keywords:
        return LastCollected()
    try:
        async with session.begin_nested(), ops_role(session):
            rows = (
                await session.execute(
                    select(
                        MarketKeywordSnapshot.keyword,
                        MarketKeywordSnapshot.collected_on,
                        MarketKeywordSnapshot.extra,
                    ).where(
                        MarketKeywordSnapshot.platform == PLATFORM,
                        MarketKeywordSnapshot.capture_kind == CAPTURE_KEYWORD,
                        MarketKeywordSnapshot.keyword.in_(keywords),
                    )
                )
            ).all()
    except Exception as exc:
        logger.warning("market.last_collected read failed: %s", type(exc).__name__, exc_info=True)
        return LastCollected(error=type(exc).__name__)
    days: dict[str, date] = {}
    prefix: dict[str, date] = {}
    for keyword, day, extra in rows:
        # the version compare is numeric, in Python, after the read (never a string compare)
        target = days if is_fixed_capture((extra or {}).get("source_version")) else prefix
        if keyword not in target or day > target[keyword]:
            target[keyword] = day
    return LastCollected(days=days, prefix_days={k: d for k, d in prefix.items() if k not in days})


def due(
    keywords: list[str],
    last: dict[str, date],
    today: date,
    prefix_days: dict[str, date] | None = None,
) -> list[str]:
    """The keywords with no fixed-version snapshot in the last :data:`DUE_AFTER_DAYS` days
    (``prefix_days`` only orders them, see :func:`due_ordered`). Input order."""
    cutoff = today - timedelta(days=DUE_AFTER_DAYS)
    return [k for k in keywords if k not in last or last[k] <= cutoff]


def due_ordered(
    keywords: list[str],
    last: dict[str, date],
    today: date,
    prefix_days: dict[str, date] | None = None,
) -> list[str]:
    """:func:`due`, never-collected first, then the oldest snapshot (a pre-0.3.56 one counts by
    its own day), so the run's cap takes the keywords that need it most."""
    seen = {**(prefix_days or {}), **last}
    pending = due(keywords, last, today)
    pending.sort(key=lambda k: (k in seen, seen.get(k, date.min), k))
    return pending


def run_batch(pending: list[str]) -> list[str]:
    """The keywords one run reads: at most :data:`SA_MAX_KEYWORDS_PER_RUN` of the due list."""
    return pending[:SA_MAX_KEYWORDS_PER_RUN]


async def _sa_reads(
    session: AsyncSession, keywords: list[str], source: str = RAW_SOURCE_MARKET_TOOL
) -> list[tuple[str, date]]:
    """(keyword, newest day) of every ShopeeAnalytics raw row of ``source`` with these keywords,
    any origin (the Connector's read or an Ops upload). The raw table is Ops-only: the same
    savepoint + ``ops_role`` path as :func:`last_collected`, so ``juli_app`` needs no grant on
    it."""
    async with session.begin_nested(), ops_role(session):
        rows = (
            await session.execute(
                select(MarketUploadRaw.keyword, func.max(MarketUploadRaw.collected_on))
                .where(
                    MarketUploadRaw.platform == PLATFORM,
                    MarketUploadRaw.source == source,
                    func.lower(MarketUploadRaw.keyword).in_(sorted({k.lower() for k in keywords})),
                )
                .group_by(MarketUploadRaw.keyword)
            )
        ).all()
    return [(keyword, day) for keyword, day in rows if keyword is not None]


async def sa_last_collected(
    session: AsyncSession, keywords: list[str], source: str = RAW_SOURCE_MARKET_TOOL
) -> dict[str, date]:
    """The newest ShopeeAnalytics read of ``source`` (the market tool by default) of each of
    ``keywords`` (folded match; ``{}`` if unreadable, so every keyword is due rather than the
    answer failing)."""
    if not keywords:
        return {}
    try:
        rows = await _sa_reads(session, keywords, source)
    except Exception:
        return {}
    own = {fold(k): k for k in keywords}
    out: dict[str, date] = {}
    for stored, day in rows:
        keyword = own.get(fold(stored))
        if keyword is not None and (keyword not in out or day > out[keyword]):
            out[keyword] = day
    return out


def sa_due(keywords: list[str], last: dict[str, date], today: date) -> list[str]:
    """SA's own due list (Q240): the same weekly rule as :func:`due`, never-read keywords first,
    then the oldest read, at most :data:`SA_MAX_KEYWORDS_PER_RUN`."""
    pending = due(keywords, last, today)
    pending.sort(key=lambda k: (k in last, last.get(k, date.min), k))
    return pending[:SA_MAX_KEYWORDS_PER_RUN]


async def sa_keyword_last_collected(session: AsyncSession, keywords: list[str]) -> dict[str, date]:
    """The newest keyword-page read of each of ``keywords`` (ETL-I4 keyword half): rows of the
    keyword page's own source only (Q252), walled reads included. The Ops keyword collection
    upload does not count: it is another source, one file of many seeds (``keyword`` NULL)."""
    return await sa_last_collected(session, keywords, SA_KEYWORD_RAW_SOURCE)


def sa_keyword_due(keywords: list[str], last: dict[str, date], today: date) -> list[str]:
    """The keyword half's own due list: the same weekly rule as :func:`due`, never-read keywords
    first, then the oldest read, at most :data:`SA_KEYWORD_MAX_PER_DAY`."""
    return sa_due(keywords, last, today)[:SA_KEYWORD_MAX_PER_DAY]


def _naive(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


def _num(value: Any) -> float | None:
    return None if value is None else float(value)


def _discounted(row: Any) -> bool:
    if row.discount_pct is not None and row.discount_pct > 0:
        return True
    return (
        row.price is not None
        and row.price_before_discount is not None
        and row.price_before_discount > row.price
    )


def capture_kind(row: Any) -> str:
    """``category`` for a card of a category page (Connector 0.3.57+), else ``keyword``: a row
    that states no kind is a keyword page (older Connectors unchanged)."""
    if getattr(row, "capture_kind", None) == CAPTURE_CATEGORY:
        return CAPTURE_CATEGORY
    return CAPTURE_KEYWORD


#: The ``ON CONFLICT`` target of each kind. A keyword page keeps today's target (the original
#: unique constraints, which migration 173 leaves in place); a category page names 173's partial
#: unique index by its columns AND its ``WHERE`` (Postgres infers a partial index only with its
#: predicate).
_LISTING_KEY: dict[str, tuple[list[str], str | None]] = {
    CAPTURE_KEYWORD: (["platform", "keyword", "sort", "page", "pos", "collected_at"], None),
    CAPTURE_CATEGORY: (
        ["platform", "category_id", "sort", "page", "pos", "collected_at"],
        CAPTURE_WHERE_CATEGORY,
    ),
}
_SUMMARY_KEY: dict[str, tuple[list[str], str | None]] = {
    CAPTURE_KEYWORD: (["platform", "keyword", "sort", "collected_on"], None),
    CAPTURE_CATEGORY: (
        ["platform", "category_id", "sort", "collected_on"],
        CAPTURE_WHERE_CATEGORY,
    ),
}


def card_values(row: Any, *, collected_at: datetime, source: str, source_version: str) -> dict:
    extra: dict[str, Any] = {
        "is_ad": bool(row.is_ad),
        "source_version": source_version,
        "source_rank": SOURCE_RANK[source],
    }
    for key in ("price_min", "price_max", "price_before_discount"):
        if getattr(row, key) is not None:
            extra[key] = float(getattr(row, key))
    if row.shop_title:
        extra["shop_title"] = row.shop_title
    if row.image_id:
        extra["image_id"] = row.image_id
    # ETL-I2: the raw seller label beside ``shop_type``, and the card's category path (Q243)
    if row.seller_flag:
        extra["seller_flag"] = row.seller_flag
    if row.category_path:
        extra["category_path"] = list(row.category_path)
    kind = capture_kind(row)
    return {
        "id": uuid.uuid4(),
        "platform": PLATFORM,
        "keyword": row.keyword if kind == CAPTURE_KEYWORD else None,
        "capture_kind": kind,
        "category_id": row.category_id if kind == CAPTURE_CATEGORY else None,
        "category": row.category,
        "sort": row.sort,
        "page": row.page,
        "pos": row.pos,
        "collected_at": collected_at,
        "platform_item_id": row.item_id,
        "platform_shop_id": row.shop_id,
        "title": row.title,
        "price": row.price,
        "discount_pct": row.discount_pct,
        "rating": row.rating,
        "sold_text": row.sold_text,
        "sold_monthly": row.sold_monthly,
        "sold_lifetime": row.sold_lifetime,
        "shop_type": row.shop_type,
        "brand": row.brand,
        "collector": source,
        "extra": extra,
    }


def _keyword_category(cards: list[Any]) -> str | None:
    """The most common ``category`` among a keyword group's (non-ad) cards. A tie goes to the
    category of the card at the lowest position; cards without one cast no vote; none gives
    ``None`` (batch-1204 T3-2)."""
    votes: dict[str, int] = {}
    first: dict[str, tuple[int, int]] = {}
    for card in cards:
        if not card.category:
            continue
        votes[card.category] = votes.get(card.category, 0) + 1
        at = (card.page, card.pos)
        first[card.category] = min(first.get(card.category, at), at)
    if not votes:
        return None
    return min(votes, key=lambda c: (-votes[c], first[c]))


def keyword_summaries(
    rows: list[Any], collected_on: date, source_version: str | None = None
) -> list[dict[str, Any]]:
    """One ``market_keyword_snapshots`` value set per page (keyword, or category id for a
    category capture) x sort; ads cards are left out of every statistic (they are placements,
    not the market's price). A keyword page's value set is the same as before migration 173; a
    category page's carries ``capture_kind`` / ``category_id`` and no keyword. A page whose
    cards were all ads gets the explicit no-usable-cards record (n_cards 0, no price,
    ``extra.reason``) so it counts as collected. ``source_version`` (the post's) is kept in
    ``extra``: :func:`last_collected` reads it."""
    groups: dict[tuple[str, str, str], list[Any]] = defaultdict(list)
    ads: dict[tuple[str, str, str], list[Any]] = defaultdict(list)
    for row in rows:
        kind = capture_kind(row)
        subject = row.keyword if kind == CAPTURE_KEYWORD else row.category_id
        (ads if row.is_ad else groups)[(kind, subject, row.sort)].append(row)
    version = {} if source_version is None else {"source_version": source_version}
    out: list[dict[str, Any]] = []

    def _who(kind: str, subject: str) -> dict[str, Any]:
        if kind == CAPTURE_KEYWORD:
            return {"keyword": subject}
        return {"keyword": None, "capture_kind": kind, "category_id": subject}

    for (kind, subject, sort), cards in sorted(ads.items()):
        if (kind, subject, sort) not in groups:
            out.append(
                {
                    "id": uuid.uuid4(),
                    "platform": PLATFORM,
                    **_who(kind, subject),
                    "category": None,
                    "sort": sort,
                    "collected_on": collected_on,
                    "pages": max(c.page for c in cards),
                    "n_cards": 0,
                    "n_shops": 0,
                    "median_price_page1": None,
                    "share_discounted": None,
                    "sold_monthly_median": None,
                    "sold_monthly_p75": None,
                    "extra": {
                        "unit": "vnd",
                        "reason": REASON_NO_ORGANIC_CARDS,
                        "n_ad_cards": len(cards),
                        **version,
                    },
                }
            )
    for (kind, subject, sort), cards in sorted(groups.items()):
        prices = [float(c.price) for c in cards if c.price is not None]
        sold = [float(c.sold_monthly) for c in cards if c.sold_monthly is not None]
        shops = {c.shop_id for c in cards if c.shop_id}
        med, p75 = median(sold), percentile(sold, 0.75)
        # Q224: no price on the page is NULL, never a 0 median
        med_price = median(prices)
        out.append(
            {
                "id": uuid.uuid4(),
                "platform": PLATFORM,
                **_who(kind, subject),
                "category": _keyword_category(cards),
                "sort": sort,
                "collected_on": collected_on,
                "pages": max(c.page for c in cards),
                "n_cards": len(cards),
                "n_shops": len(shops),
                "median_price_page1": (
                    None if med_price is None else Decimal(str(round(med_price, 4)))
                ),
                "share_discounted": Decimal(
                    str(round(sum(1 for c in cards if _discounted(c)) / len(cards), 4))
                ),
                "sold_monthly_median": None if med is None else Decimal(str(round(med, 4))),
                "sold_monthly_p75": None if p75 is None else Decimal(str(round(p75, 4))),
                "extra": {"unit": "vnd", **version},
            }
        )
    return out


def _insert(session: AsyncSession) -> Any:
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        return pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    return sqlite_insert


async def write_market_search(
    session: AsyncSession, rows: list[Any], body: Any, provenance: dict[str, Any]
) -> None:
    """Upsert the cards and the keyword summaries (inside ``ops_role``; nothing commits)."""
    if not rows:
        return
    source = str(provenance["source"])
    collected_at = _naive(provenance["captured_at"])
    values = [
        card_values(
            r,
            collected_at=collected_at,
            source=source,
            source_version=str(provenance["source_version"]),
        )
        for r in rows
    ]
    summaries = keyword_summaries(
        rows, body.period.end, source_version=str(provenance["source_version"])
    )
    insert = _insert(session)
    dialect = session.get_bind().dialect.name
    by_kind: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for value in values:
        by_kind[value["capture_kind"]].append(value)
    rank = case(
        *[(MarketListingSnapshot.collector == s, r) for s, r in SOURCE_RANK.items()], else_=0
    )
    batches = [
        (kind, kept[start : start + 200])
        for kind, kept in sorted(by_kind.items())
        for start in range(0, len(kept), 200)
    ]
    async with ops_role(session):
        for kind, batch in batches:
            key, where = _LISTING_KEY[kind]
            stmt = insert(MarketListingSnapshot).values(batch)
            stmt = stmt.on_conflict_do_update(
                index_elements=key,
                index_where=None if where is None else text(where),
                set_={
                    # a post that states no category (an older Connector) never clears a stored one
                    "category": func.coalesce(
                        stmt.excluded.category, MarketListingSnapshot.category
                    ),
                    # ETL-I2: nor a shop type or brand (a Connector below 0.3.48 sends neither)
                    "shop_type": func.coalesce(
                        stmt.excluded.shop_type, MarketListingSnapshot.shop_type
                    ),
                    "brand": func.coalesce(stmt.excluded.brand, MarketListingSnapshot.brand),
                    # t6a (S1 ruling 2026-12-30): the key holds ``collected_at``, so a conflict is a
                    # re-post of the SAME capture; a card field it does not state (the Connector
                    # leaves out what a card lacks, never 0) keeps the stored one. A later capture
                    # is a new row: nothing is carried over between captures.
                    **{
                        c: func.coalesce(stmt.excluded[c], MarketListingSnapshot.__table__.c[c])
                        for c in (
                            "platform_item_id",
                            "platform_shop_id",
                            "title",
                            "price",
                            "discount_pct",
                            "rating",
                            "sold_text",
                            "sold_monthly",
                            "sold_lifetime",
                        )
                    },
                    "collector": stmt.excluded.collector,
                    # t2 verify F1 (D560 pattern): ``extra`` merges key by key, the post's keys
                    # win and a key it does not carry stays, so a repost without ``seller_flag`` /
                    # ``category_path`` keeps the stored ones; a repost with new values updates them
                    "extra": merged_json_set(
                        MarketListingSnapshot.__table__,
                        stmt.excluded,
                        "extra",
                        dialect,
                        wins=true(),
                    ),
                },
                where=rank <= SOURCE_RANK[source],
            )
            await session.execute(stmt)
        for summary in summaries:
            # C5d: the day's summary keeps the newest read; an older one uploaded later by
            # another computer is ignored (the capture time lives in ``extra``, no migration).
            summary["extra"] = {**summary["extra"], "collected_at": collected_at.isoformat()}
            key, where = _SUMMARY_KEY[summary.get("capture_kind", CAPTURE_KEYWORD)]
            stmt = insert(MarketKeywordSnapshot).values(summary)
            stmt = stmt.on_conflict_do_update(
                index_elements=key,
                index_where=None if where is None else text(where),
                set_={
                    "category": func.coalesce(
                        stmt.excluded.category, MarketKeywordSnapshot.category
                    ),
                    **{
                        c: stmt.excluded[c]
                        for c in (
                            "pages",
                            "n_cards",
                            "n_shops",
                            "median_price_page1",
                            "share_discounted",
                            "sold_monthly_median",
                            "sold_monthly_p75",
                            "extra",
                        )
                    },
                },
                where=and_(
                    or_(
                        MarketKeywordSnapshot.extra["collected_at"].as_string().is_(None),
                        MarketKeywordSnapshot.extra["collected_at"].as_string()
                        <= stmt.excluded.extra["collected_at"].as_string(),
                    ),
                    # c0356 t4: a no-usable-cards record never replaces a day's real read
                    or_(stmt.excluded.n_cards > 0, MarketKeywordSnapshot.n_cards == 0),
                ),
            )
            await session.execute(stmt)


__all__ = [
    "CATEGORY_MIN_VERSION",
    "ENV_FLAG",
    "MARKET_DAILY_PAGES",
    "MAX_CATEGORIES",
    "REASON_NO_ORGANIC_CARDS",
    "SA_KEYWORD_MAX_PER_DAY",
    "SA_KEYWORD_RAW_SOURCE",
    "SA_MAX_KEYWORDS_PER_RUN",
    "allowed_keywords",
    "capture_kind",
    "capped_due",
    "category_of_item",
    "LastCollected",
    "due",
    "due_ordered",
    "enabled",
    "is_fixed_capture",
    "keyword_summaries",
    "last_collected",
    "main_categories",
    "own_item_leaf",
    "own_item_leaves",
    "own_leaf_categories",
    "reads_categories",
    "reads_market",
    "run_batch",
    "sa_due",
    "sa_keyword_due",
    "sa_keyword_last_collected",
    "sa_last_collected",
    "shop_keywords",
    "write_market_search",
]


async def category_of_item(session: AsyncSession, *, item_id: str, shop_id: str) -> str | None:
    """The category (``catid``) of one of the shop's own products, when that product appears in
    the stored market results: the newest stored card with this item id AND shop id that states
    one. ``None`` when it does not appear or states none: never a guess (batch-1204 T3-3).
    A product's own ``category_path[-1]`` is the other source; this one is the fallback."""
    return (
        await session.execute(
            select(MarketListingSnapshot.category)
            .where(
                MarketListingSnapshot.platform == PLATFORM,
                MarketListingSnapshot.capture_kind == CAPTURE_KEYWORD,
                MarketListingSnapshot.platform_item_id == item_id,
                MarketListingSnapshot.platform_shop_id == shop_id,
                MarketListingSnapshot.category.is_not(None),
            )
            .order_by(MarketListingSnapshot.collected_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
