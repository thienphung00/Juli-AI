"""Market Search product groups (ETL-I3; D495, D597, D600, D659 Q3). Pure: no I/O.

A **duplicate product** (D495) is one branded product listed by the brand's own store and by its
distributors. It becomes ONE group, keyed on the folded brand, the normalised model, the pack
count and the net size (D597: each size is its own product). Every seller in the group keeps its
shop type. Keyword demand, rank and the category price band count groups, not listings.

- **model normalisation** (:func:`model_key`): ``core.net_size.fold`` (the one folding), text in
  ``[...]`` / ``【...】`` dropped (promo tags), then the words that are not the product are dropped:
  ``decompose.NOISE`` (the promo lexicon the keyword decomposer already uses), the brand's own
  words, every size the kernel reads, the pack expressions (``combo|set|bộ N`` and the count word
  after it) and the multipack words. Numbers stay ("SPF 30" vs "SPF 50", a model number: verify
  F1), and so does a year. The model is the sorted, de-duplicated
  rest, so the order a seller writes the words in does not split a group;
- **pack count** (:func:`pack_count_of`): ``core.pack_text.pack_count_from_name``, else a
  multipack the name states as ``xN`` or ``N chai|hộp|gói|lọ|tuýp`` (verify F2), else 1;
- **net size**: ``core.net_size.net_size_from_name`` (``1,5l`` and ``1500 ml`` are one size);
- a listing **without a brand** is its own group (keyed on its item id): never dropped, never
  merged on a guess (G-NOBLOCK);
- the **category leaf** is the last id of the card's ``extra.category_path`` (Q3); a group with
  none is left out of every band and counted, never guessed;
- **Cạnh Tranh** listings (SCA-M1, D671) come with ``source = "sc"`` and no keyword: they add no
  keyword demand and no rank. :func:`merge_competitors` keeps ONE listing per (shop id, item id):
  when the day's search cards hold the item, the card wins (shop type, brand, price, rank) and
  is tagged ``"both"``. A seller's JSON names its source only when Cạnh Tranh touched it
  (``"sc"`` / ``"both"``): an I2-only row stays byte-equal to what ETL-I3 wrote (A6).
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

from juli_backend.core import net_size
from juli_backend.core.pack_text import MAX_PACK_COUNT, pack_count_from_name
from juli_backend.features.market.services.market_stats import percentile
from juli_backend.services.shop_keywords.decompose import NOISE

_TAG = re.compile(r"\[[^\]]*\]|【[^】]*】")
_MULTIPLIER = re.compile(r"^[x×](\d+)$")
#: Count words a multipack states after its number ("2 chai"); folded.
_MULTIPACK_UNITS = frozenset({"chai", "hop", "goi", "lo", "tuyp"})
_NOISE: tuple[tuple[str, ...], ...] = tuple(
    sorted({tuple(net_size.name_keys(entry)) for entry in NOISE}, key=len, reverse=True)
)
_Q = Decimal("0.0001")
#: Where a listing came from: the Market Search page (I2), Cạnh Tranh, or both (D671).
SOURCE_I2 = "i2"
SOURCE_SC = "sc"
SOURCE_BOTH = "both"


@dataclass(frozen=True)
class Listing:
    """One search card, as the grouping reads it (the gold writer maps a stored row to it). A
    Cạnh Tranh listing has no keyword (``None``) and ``source`` :data:`SOURCE_SC`."""

    keyword: str | None
    item_id: str
    shop_id: str | None
    shop_type: str | None
    brand: str | None
    title: str | None
    price: Decimal | None
    sold_monthly: Decimal | None
    category_leaf: str | None
    page: int
    pos: int
    source: str = SOURCE_I2


@dataclass(frozen=True)
class Seller:
    shop_id: str
    shop_type: str | None
    items: tuple[str, ...]
    price: Decimal | None
    sold_monthly: Decimal | None
    #: ``None`` = I2 only (the key is not written); else :data:`SOURCE_SC` / :data:`SOURCE_BOTH`
    source: str | None = None

    def as_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "shop_id": self.shop_id,
            "shop_type": self.shop_type,
            "items": list(self.items),
            "price": None if self.price is None else str(self.price),
            "sold_monthly": None if self.sold_monthly is None else str(self.sold_monthly),
        }
        if self.source is not None:
            out["source"] = self.source
        return out


@dataclass(frozen=True)
class ProductGroup:
    group_key: str
    brand: str | None
    brand_key: str | None
    model: str
    pack_count: int
    net_size: str | None
    category_leaf: str | None
    items: tuple[str, ...]
    sellers: tuple[Seller, ...]
    price: Decimal | None
    sold_monthly: Decimal | None
    keywords: tuple[str, ...]

    @property
    def listing_count(self) -> int:
        return len(self.items)

    @property
    def seller_count(self) -> int:
        return len(self.sellers)


@dataclass(frozen=True)
class KeywordDemand:
    keyword: str
    listing_count: int
    group_count: int
    seller_count: int
    sold_monthly_total: Decimal | None
    group_ranks: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class CategoryBand:
    category_leaf: str
    group_count: int
    left_out_count: int
    price_min: Decimal | None
    price_p25: Decimal | None
    price_median: Decimal | None
    price_p75: Decimal | None
    price_max: Decimal | None


def category_leaf_of(extra: Mapping[str, Any] | None) -> str | None:
    """The last id of ``extra.category_path`` (Q3), else ``None``."""
    path = (extra or {}).get("category_path")
    if not isinstance(path, list) or not path:
        return None
    return str(path[-1])


def _brand_key(brand: str | None) -> str | None:
    if not brand:
        return None
    key = " ".join(net_size.name_keys(brand))
    return key or None


def _strip_phrases(keys: list[str], phrases: Iterable[tuple[str, ...]]) -> list[str]:
    out: list[str] = []
    i = 0
    ordered = list(phrases)
    while i < len(keys):
        hit = next((len(p) for p in ordered if p and tuple(keys[i : i + len(p)]) == p), 0)
        if hit:
            i += hit
            continue
        out.append(keys[i])
        i += 1
    return out


def _multipack(keys: Sequence[str]) -> tuple[int | None, frozenset[int]]:
    """Verify F2: a multipack the name states without a pack word, read here (features/market,
    not ``core.pack_text``): a bare ``xN`` (not after a number: "30 x40" is a dimension) or
    ``N chai|hộp|gói|lọ|tuýp`` (not right after combo / set / bộ, which ``pack_text`` reads).
    Returns the count and the word positions it consumed."""
    for i, key in enumerate(keys):
        after_number = i > 0 and net_size.NUMBER.match(keys[i - 1]) is not None
        bare = _MULTIPLIER.match(key)
        if bare and not after_number:
            count = int(bare.group(1))
            if 2 <= count <= MAX_PACK_COUNT:
                return count, frozenset({i})
        if (
            key.isdigit()
            and i + 1 < len(keys)
            and keys[i + 1] in _MULTIPACK_UNITS
            and not (i > 0 and keys[i - 1] in net_size.PACK_WORDS)
        ):
            count = int(key)
            if 1 <= count <= MAX_PACK_COUNT:
                return count, frozenset({i, i + 1})
    return None, frozenset()


def pack_count_of(title: str | None) -> int:
    """The pack count of a listing: ``pack_count_from_name`` ("Combo 3 hộp"), else the
    multipack reading ("500ml x2", "2 chai"), else 1."""
    named = pack_count_from_name(title)
    if named is not None:
        return named
    count, _ = _multipack(net_size.name_keys(_TAG.sub(" ", title or "")))
    return count or 1


def model_key(title: str | None, brand: str | None) -> str:
    """The normalised model of a listing name (see the module docstring). Numbers stay (verify
    F1: "SPF 30" and "SPF 50" are two products); only the words the size and pack readers
    consume are dropped."""
    keys = net_size.name_keys(_TAG.sub(" ", title or ""))
    # the size and pack readers' words go first, on the full name ("combo" is also a noise word,
    # so stripping noise first would leave "2 chai" to be misread as a multipack)
    _, multipack = _multipack(keys)
    rest: list[str] = []
    i = 0
    while i < len(keys):
        key = keys[i]
        if i in multipack:
            i += 1
            continue
        size = net_size.size_at(keys, i)
        if size is not None:
            i += size[0]
            continue
        if key in net_size.PACK_WORDS and i + 1 < len(keys) and net_size.NUMBER.match(keys[i + 1]):
            i += 2
            if i < len(keys) and keys[i] in net_size.COUNT_UNITS:
                i += 1  # "combo 2 chai": the count word belongs to the pack
            continue
        rest.append(key)
        i += 1
    brand_words = tuple(net_size.name_keys(brand or ""))
    kept = _strip_phrases(rest, [*([brand_words] if brand_words else []), *_NOISE])
    return " ".join(sorted(set(kept)))


def _digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:32]


def _median(values: Sequence[Decimal]) -> Decimal | None:
    found = percentile([float(v) for v in values], 0.5)
    return None if found is None else Decimal(str(found)).quantize(_Q)


def _most_common(values: Iterable[str | None]) -> str | None:
    counts = Counter(v for v in values if v)
    if not counts:
        return None
    return min(counts, key=lambda v: (-counts[v], v))


def _distinct(listings: Iterable[Listing]) -> dict[str, list[Listing]]:
    """Every listing of one item (the same card under two keywords or sorts), by item id."""
    by_item: dict[str, list[Listing]] = {}
    for listing in listings:
        by_item.setdefault(listing.item_id, []).append(listing)
    return by_item


def _seller_key(listing: Listing) -> str:
    return listing.shop_id or f"item:{listing.item_id}"


def _seller_source(rows: Sequence[Listing]) -> str | None:
    sources = {r.source for r in rows}
    if sources == {SOURCE_I2}:
        return None
    return SOURCE_SC if sources == {SOURCE_SC} else SOURCE_BOTH


def merge_competitors(cards: Iterable[Listing], competitors: Iterable[Listing]) -> list[Listing]:
    """The day's search cards plus the Cạnh Tranh listings they do not hold, one listing per
    (shop id, item id) (D671 Q2): a card the competitors also hold keeps its own values and is
    tagged :data:`SOURCE_BOTH`."""
    rivals = {(c.shop_id, c.item_id): c for c in competitors}
    out: list[Listing] = []
    for card in cards:
        if (card.shop_id, card.item_id) in rivals:
            out.append(replace(card, source=SOURCE_BOTH))
        else:
            out.append(card)
    held = {(c.shop_id, c.item_id) for c in out}
    out.extend(c for key, c in sorted(rivals.items(), key=lambda kv: kv[0][1]) if key not in held)
    return out


def _sellers(items: Mapping[str, Listing]) -> tuple[Seller, ...]:
    per_shop: dict[str, list[Listing]] = {}
    for listing in items.values():
        per_shop.setdefault(_seller_key(listing), []).append(listing)
    out: list[Seller] = []
    for shop_id in sorted(per_shop):
        rows = sorted(per_shop[shop_id], key=lambda r: r.item_id)
        prices = [r.price for r in rows if r.price is not None]
        sold = [r.sold_monthly for r in rows if r.sold_monthly is not None]
        out.append(
            Seller(
                shop_id=shop_id,
                shop_type=_most_common(r.shop_type for r in rows),
                items=tuple(r.item_id for r in rows),
                price=min(prices) if prices else None,
                sold_monthly=sum(sold, Decimal(0)) if sold else None,
                source=_seller_source(rows),
            )
        )
    return tuple(out)


def item_group_key(listing: Listing, platform: str = "shopee") -> str:
    """The group key of one listing (the same for every seller of one product at one size)."""
    brand = _brand_key(listing.brand)
    pack = pack_count_of(listing.title)
    size = net_size.net_size_from_name(listing.title) or ""
    if brand is None:
        return _digest(platform, "", f"item:{listing.item_id}", str(pack), size)
    return _digest(platform, brand, model_key(listing.title, listing.brand), str(pack), size)


def build_groups(listings: Iterable[Listing], platform: str = "shopee") -> list[ProductGroup]:
    """The day's product groups, sorted by group key (order of the listings does not matter)."""
    by_item = _distinct(listings)
    members: dict[str, dict[str, Listing]] = {}
    keywords: dict[str, set[str]] = {}
    for item_id, seen in by_item.items():
        first = min(seen, key=lambda r: (r.keyword is None, r.keyword or "", r.page, r.pos))
        key = item_group_key(first, platform)
        members.setdefault(key, {})[item_id] = first
        keywords.setdefault(key, set()).update(r.keyword for r in seen if r.keyword is not None)
    groups: list[ProductGroup] = []
    for key in sorted(members):
        items = members[key]
        rows = [items[i] for i in sorted(items)]
        first = rows[0]
        sellers = _sellers(items)
        prices = [s.price for s in sellers if s.price is not None]
        sold = [s.sold_monthly for s in sellers if s.sold_monthly is not None]
        groups.append(
            ProductGroup(
                group_key=key,
                brand=_most_common(r.brand for r in rows),
                brand_key=_brand_key(first.brand),
                model=model_key(first.title, first.brand),
                pack_count=pack_count_of(first.title),
                net_size=net_size.net_size_from_name(first.title),
                category_leaf=_most_common(r.category_leaf for r in rows),
                items=tuple(sorted(items)),
                sellers=sellers,
                price=_median(prices),
                sold_monthly=sum(sold, Decimal(0)) if sold else None,
                keywords=tuple(sorted(keywords[key])),
            )
        )
    return groups


def keyword_demand(
    keyword: str, listings: Iterable[Listing], groups: Sequence[ProductGroup]
) -> KeywordDemand:
    """One keyword's page in groups: distinct listings, groups, sellers, rank by group."""
    group_of = {item: g.group_key for g in groups for item in g.items}
    mine = _distinct(lk for lk in listings if lk.keyword == keyword)
    best: dict[str, tuple[int, int]] = {}
    for item_id, rows in mine.items():
        at = min((r.page, r.pos) for r in rows)
        key = group_of[item_id]
        best[key] = min(best.get(key, at), at)
    ranked = sorted(best, key=lambda k: (best[k], k))
    sold = [rows[0].sold_monthly for rows in mine.values() if rows[0].sold_monthly is not None]
    return KeywordDemand(
        keyword=keyword,
        listing_count=len(mine),
        group_count=len(best),
        seller_count=len({_seller_key(rows[0]) for rows in mine.values()}),
        sold_monthly_total=sum(sold, Decimal(0)) if sold else None,
        group_ranks=tuple(
            {"group_key": k, "rank": n, "page": best[k][0], "pos": best[k][1]}
            for n, k in enumerate(ranked, start=1)
        ),
    )


def _q(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(value)).quantize(_Q)


def category_bands(groups: Sequence[ProductGroup]) -> tuple[list[CategoryBand], int]:
    """Per category leaf: min / p25 / median / p75 / max over GROUP prices. Returns the bands and
    the number of groups left out for having no category path (Q3: never guessed)."""
    by_leaf: dict[str, list[ProductGroup]] = {}
    no_category = 0
    for group in groups:
        if group.category_leaf is None:
            no_category += 1
            continue
        by_leaf.setdefault(group.category_leaf, []).append(group)
    bands: list[CategoryBand] = []
    for leaf in sorted(by_leaf):
        prices = [float(g.price) for g in by_leaf[leaf] if g.price is not None]
        bands.append(
            CategoryBand(
                category_leaf=leaf,
                group_count=len(prices),
                left_out_count=len(by_leaf[leaf]) - len(prices),
                price_min=_q(min(prices)) if prices else None,
                price_p25=_q(percentile(prices, 0.25)),
                price_median=_q(percentile(prices, 0.5)),
                price_p75=_q(percentile(prices, 0.75)),
                price_max=_q(max(prices)) if prices else None,
            )
        )
    return bands, no_category


__all__ = [
    "SOURCE_BOTH",
    "SOURCE_I2",
    "SOURCE_SC",
    "CategoryBand",
    "KeywordDemand",
    "Listing",
    "ProductGroup",
    "Seller",
    "build_groups",
    "category_bands",
    "category_leaf_of",
    "item_group_key",
    "keyword_demand",
    "merge_competitors",
    "model_key",
    "pack_count_of",
]
