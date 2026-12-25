"""Seller Centre advisor ingest (SCA-B1, spec G-1221-sc-advisor v1 §6.1 "Advisor ingest").

The Connector (0.3.50+, D640; ``min_version.DATASET_FLOORS``: an older one gets the gateway's
plain 403) posts two datasets read from the seller's own Seller Centre session:

- ``sc_top_keywords`` (Top Từ Khóa): one row per keyword, at most 3 L1 categories x 30;
- ``sc_competing_products`` (Sản Phẩm Cạnh Tranh): one row per match, at most 5 per own product,
  the own product named by the request (``own_itemid``, ``l2catid``, ``l3catid``).

A read with a non-zero Shopee ``code`` (refused) or no data (empty) is posted as ONE marker row
(per own product for Cạnh Tranh). Refused stores no data row and one ``refused`` log row with the
code (C20); empty stores no data row and one ``empty`` log row (C2); a drift report
(``POST /v1/ingest/status``, ``status.report_drift``) logs one ``drift`` row (C6). No refusal
reaches the seller (G-NOBLOCK). ``read_on`` = the post's one-day period = the VN day of
``captured_at``: the only date Juli claims (G-REAL). Missing values stay NULL, never 0 (C9).

Week key (restate (c)): the ISO week of ``read_on``, stored as its Monday (``read_week``). A
same-week keyword re-read updates its row; a same-week Cạnh Tranh re-read replaces that
product's matches. Competitor listings are written once and rewritten only on a
``detail_hash`` change (D565); facts are one row per listing and read day.

Every write goes through ``repositories/sc_advisor.py`` (one writer per table, C12).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.sc_advisor import SC_DATASETS
from juli_backend.repositories.sc_advisor import (
    ScCompetitorMatchesRepo,
    ScCompetitorsRepo,
    ScKeywordSnapshotsRepo,
    ScReadLogRepo,
)
from juli_backend.services.ingest.schemas import (
    IngestBody,
    ShopeeScCompetingProductRow,
    ShopeeScTopKeywordRow,
)

TOP_KEYWORDS = "sc_top_keywords"
COMPETING = "sc_competing_products"
#: Top Từ Khóa's shape (spec §6, captured): the shop's top 3 L1 categories, 30 keywords each.
MAX_CATEGORIES = 3
MAX_KEYWORDS_PER_CATEGORY = 30
#: Sản Phẩm Cạnh Tranh answers at most 5 matches per own product (D571).
MAX_MATCHES = 5
_VN = timedelta(hours=7)


def is_sc_dataset(dataset: str) -> bool:
    return dataset in SC_DATASETS


def read_day(captured_at: datetime) -> date:
    """The VN (GMT+7) calendar day of a read time (aware, or naive UTC)."""
    naive = captured_at.astimezone(UTC).replace(tzinfo=None) if captured_at.tzinfo else captured_at
    return (naive + _VN).date()


def week_of(day: date) -> date:
    """The Monday of ``day``'s ISO week: the weekly key (restate (c))."""
    return day - timedelta(days=day.weekday())


@dataclass(frozen=True)
class PostProblem:
    code: str
    errors: list[dict[str, Any]]


def _problem(code: str, msg: str, loc: list[Any] | None = None) -> PostProblem:
    return PostProblem(code, [{"loc": loc or ["rows"], "msg": msg, "type": code}])


def check_post(dataset: str, rows: list[Any], body: IngestBody) -> PostProblem | None:
    """The whole-post rules the row model cannot see (before anything is stored); None = ok."""
    if body.period.start != body.period.end or body.period.end != read_day(body.captured_at):
        return _problem(
            "sc_period_not_read_day",
            "the period must be the one VN day of captured_at (the read day)",
            ["period"],
        )
    if not rows:
        return _problem("sc_read_missing", "post one marker row for an empty or refused read")
    if dataset == TOP_KEYWORDS:
        kws = [r for r in rows if isinstance(r, ShopeeScTopKeywordRow)]
        if any(r.is_marker for r in kws):
            if len(kws) != 1:
                return _problem("sc_marker_not_alone", "a marker row is the post's only row")
            return None
        per_cat: dict[str | None, int] = defaultdict(int)
        for r in kws:
            per_cat[r.l1_cat_id] += 1
        if len(per_cat) > MAX_CATEGORIES or max(per_cat.values()) > MAX_KEYWORDS_PER_CATEGORY:
            return _problem("sc_too_many_keywords", "at most 3 categories x 30 keywords")
        return None
    groups: dict[str, list[ShopeeScCompetingProductRow]] = defaultdict(list)
    for r in rows:
        if isinstance(r, ShopeeScCompetingProductRow):
            groups[r.own_itemid].append(r)
    for own, group in groups.items():
        if any(r.is_marker for r in group) and len(group) != 1:
            return _problem("sc_marker_not_alone", f"own item {own}: a marker row stands alone")
        if len(group) > MAX_MATCHES:
            return _problem("sc_too_many_matches", f"own item {own}: at most 5 matches")
    return None


def detail_hash(title: str | None, image: str | None) -> str:
    """The listing's details as one hash (D565: rewritten only when it changes)."""
    canonical = json.dumps({"title": title, "image": image}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


async def store_top_keywords(
    session: AsyncSession,
    shop_id: uuid.UUID,
    rows: list[ShopeeScTopKeywordRow],
    *,
    read_on: date,
    read_at: datetime,
    source_version: str | None,
    now: datetime,
) -> int:
    """One Top Từ Khóa read: the keyword rows (none for a marker) and ONE log row. Returns the
    data rows written. ``read_at`` / ``now`` are naive UTC."""
    log = ScReadLogRepo(session)
    if len(rows) == 1 and rows[0].is_marker:
        marker = rows[0]
        await log.add_many(
            shop_id,
            [
                {
                    "dataset": TOP_KEYWORDS,
                    "own_item_id": None,
                    "read_at": read_at,
                    "outcome": "empty" if marker.code == 0 else "refused",
                    "code": marker.code,
                    "n_rows": 0,
                    "source_version": source_version,
                }
            ],
        )
        return 0
    week = week_of(read_on)
    values = [
        {
            "id": uuid.uuid4(),
            "l1_cat_id": r.l1_cat_id,
            "l1_cat_name": r.l1_cat_title,
            "rank": r.rank,
            "keyword": r.keyword,
            "search_cnt": r.search_cnt,
            "score": r.score,
            "read_on": read_on,
            "read_week": week,
            "collected_at": read_at,
            "raw_extra": dict(r.extra),
            "source_version": source_version,
            "created_at": now,
            "updated_at": now,
        }
        for r in rows
    ]
    written = await ScKeywordSnapshotsRepo(session).upsert_week(shop_id, values)
    await log.add_many(
        shop_id,
        [
            {
                "dataset": TOP_KEYWORDS,
                "own_item_id": None,
                "read_at": read_at,
                "outcome": "ok",
                "code": 0,
                "n_rows": written,
                "source_version": source_version,
            }
        ],
    )
    return written


async def store_competing(
    session: AsyncSession,
    shop_id: uuid.UUID,
    rows: list[ShopeeScCompetingProductRow],
    *,
    read_on: date,
    read_at: datetime,
    source_version: str | None,
    now: datetime,
) -> int:
    """The Cạnh Tranh reads of one post (one per own product): listings (once, or on a hash
    change), facts (one per listing and day), the week's matches, ONE log row per own product.
    Returns the match rows written."""
    week = week_of(read_on)
    groups: dict[str, list[ShopeeScCompetingProductRow]] = defaultdict(list)
    for r in rows:
        groups[r.own_itemid].append(r)
    products: dict[tuple[str, str], dict[str, Any]] = {}
    facts: dict[tuple[str, str], dict[str, Any]] = {}
    logs: list[dict[str, Any]] = []
    matches = ScCompetitorMatchesRepo(session)
    written = 0
    for own, group in groups.items():
        if len(group) == 1 and group[0].is_marker:
            code = group[0].code
            logs.append(
                {
                    "dataset": COMPETING,
                    "own_item_id": own,
                    "read_at": read_at,
                    "outcome": "empty" if code == 0 else "refused",
                    "code": code,
                    "n_rows": 0,
                    "source_version": source_version,
                }
            )
            continue
        match_values: list[dict[str, Any]] = []
        for rank, r in enumerate(group, start=1):
            key = (str(r.shopid), str(r.itemid))
            products.setdefault(
                key,
                {
                    "id": uuid.uuid4(),
                    "competitor_shop_id": key[0],
                    "competitor_item_id": key[1],
                    "title": r.title,
                    "image_hash": r.image,
                    "first_seen_on": read_on,
                    "last_changed_on": read_on,
                    "detail_hash": detail_hash(r.title, r.image),
                    "created_at": now,
                    "updated_at": now,
                },
            )
            facts.setdefault(
                key,
                {
                    "id": uuid.uuid4(),
                    "competitor_shop_id": key[0],
                    "competitor_item_id": key[1],
                    "collected_on": read_on,
                    "price": r.price,
                    "price_min": r.price_min,
                    "price_max": r.price_max,
                    "units_sold": r.units_sold,
                    "created_at": now,
                },
            )
            match_values.append(
                {
                    "id": uuid.uuid4(),
                    "competitor_shop_id": key[0],
                    "competitor_item_id": key[1],
                    "rank": rank,
                    "collected_on": read_on,
                    "created_at": now,
                }
            )
        written += await matches.replace_week(shop_id, own, week, match_values)
        logs.append(
            {
                "dataset": COMPETING,
                "own_item_id": own,
                "read_at": read_at,
                "outcome": "ok",
                "code": 0,
                "n_rows": len(match_values),
                "source_version": source_version,
            }
        )
    competitors = ScCompetitorsRepo(session)
    await competitors.upsert_products(list(products.values()))
    await competitors.add_facts(list(facts.values()))
    await ScReadLogRepo(session).add_many(shop_id, logs)
    return written


async def write_post(
    session: AsyncSession,
    dataset: str,
    rows: list[Any],
    body: IngestBody,
    provenance: dict[str, Any],
) -> None:
    """The gateway's write step for both datasets (the post passed :func:`check_post`)."""
    kwargs: dict[str, Any] = {
        "read_on": body.period.end,
        "read_at": provenance["captured_at"],
        "source_version": body.source_version,
        "now": provenance["updated_at"],
    }
    shop_id = provenance["shop_id"]
    if dataset == TOP_KEYWORDS:
        kws = [r for r in rows if isinstance(r, ShopeeScTopKeywordRow)]
        await store_top_keywords(session, shop_id, kws, **kwargs)
    else:
        items = [r for r in rows if isinstance(r, ShopeeScCompetingProductRow)]
        await store_competing(session, shop_id, items, **kwargs)


async def log_drift(
    session: AsyncSession,
    shop_id: uuid.UUID,
    dataset: str,
    *,
    now: datetime,
    source_version: str | None,
) -> None:
    """A drift report of an advisor dataset: one ``drift`` log row, nothing else (C6)."""
    await ScReadLogRepo(session).add_many(
        shop_id,
        [
            {
                "dataset": dataset,
                "own_item_id": None,
                "read_at": now,
                "outcome": "drift",
                "code": None,
                "n_rows": 0,
                "source_version": source_version,
            }
        ],
    )


__all__ = [
    "COMPETING",
    "MAX_CATEGORIES",
    "MAX_KEYWORDS_PER_CATEGORY",
    "MAX_MATCHES",
    "TOP_KEYWORDS",
    "PostProblem",
    "check_post",
    "detail_hash",
    "is_sc_dataset",
    "log_drift",
    "read_day",
    "store_competing",
    "store_top_keywords",
    "week_of",
    "write_post",
]
