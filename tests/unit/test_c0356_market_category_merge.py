"""c0356 x ETL-I2 merge: a keyword page and a category page keep their own path through
``keyword_summaries`` (kind, subject, sort), each carries the post's ``source_version``, and an
all-ads page of either kind gets its own no-usable-cards record. The repository read for a keyword
sees keyword captures only. Needs both sides: the version/no-usable-cards record (c0356 t4) and
the category grouping (ETL-I2)."""

from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from typing import Any

from juli_backend.models.market import MarketListingSnapshot
from juli_backend.repositories.shopee_analytics import MarketListingsReadRepo
from juli_backend.services.ingest import market

TODAY = date(2026, 12, 27)
FIXED = "0.3.57"
CAT = "100017"


def _row(*, category: bool, is_ad: bool, pos: int = 1, subject: str = "kw-a") -> SimpleNamespace:
    base: dict[str, Any] = {
        "sort": "relevancy",
        "page": 1,
        "pos": pos,
        "is_ad": is_ad,
        "price": 1000,
        "sold_monthly": 5,
        "shop_id": f"s{pos}",
        "category": None,
        "discount_pct": None,
        "price_before_discount": None,
    }
    if category:
        base.update(capture_kind="category", category_id=subject, keyword=None)
    else:
        base.update(capture_kind="keyword", category_id=None, keyword=subject)
    return SimpleNamespace(**base)


def test_all_ads_category_page_gets_a_no_usable_cards_record():
    rows = [_row(category=True, is_ad=True, pos=p, subject=CAT) for p in (1, 2)]
    (record,) = market.keyword_summaries(rows, TODAY, source_version=FIXED)
    assert record["capture_kind"] == "category"
    assert record["category_id"] == CAT
    assert record["keyword"] is None
    assert record["n_cards"] == 0
    assert record["extra"]["reason"] == market.REASON_NO_ORGANIC_CARDS
    assert record["extra"]["source_version"] == FIXED


def test_keyword_and_category_pages_keep_their_own_path_in_one_call():
    rows = [
        _row(category=False, is_ad=False, pos=1, subject="kw-organic"),
        _row(category=True, is_ad=False, pos=1, subject="100001"),
        _row(category=False, is_ad=True, pos=1, subject="kw-ads"),
        _row(category=True, is_ad=True, pos=1, subject="100002"),
    ]
    out = market.keyword_summaries(rows, TODAY, source_version=FIXED)
    by = {(r.get("capture_kind", "keyword"), r["keyword"] or r["category_id"]): r for r in out}
    assert set(by) == {
        ("keyword", "kw-organic"),
        ("category", "100001"),
        ("keyword", "kw-ads"),
        ("category", "100002"),
    }
    for key, record in by.items():
        assert record["extra"]["source_version"] == FIXED
        if key[0] == "category":
            assert record["keyword"] is None and record["category_id"] == key[1]
        else:
            assert record["keyword"] == key[1]
            assert record.get("category_id") is None
    assert by[("keyword", "kw-organic")]["n_cards"] == 1
    assert by[("category", "100001")]["n_cards"] == 1
    assert by[("keyword", "kw-ads")]["n_cards"] == 0
    assert by[("category", "100002")]["n_cards"] == 0


async def test_keyword_read_ignores_category_captures_and_prefers_the_fixed_one(session):
    at = datetime(2026, 12, 27, 3)
    newer = datetime(2026, 12, 28, 3)

    def card(kw: str | None, cat: str | None, when: datetime, version: str):
        return MarketListingSnapshot(
            platform="shopee", keyword=kw, capture_kind="category" if cat else "keyword",
            category_id=cat, sort="relevancy", page=1, pos=1, collected_at=when,
            platform_item_id="i1", collector="extension",
            extra={"is_ad": False, "source_version": version},
        )  # fmt: skip

    session.add_all(
        [
            card("k", None, at, "0.3.56"),
            card("k", None, newer, "0.3.55"),
            card(None, "k", newer, FIXED),
        ]
    )
    await session.flush()
    at_out, cards = (await MarketListingsReadRepo(session).latest_page1(["k"]))["k"]
    assert at_out == at
    assert [c.capture_kind for c in cards] == ["keyword"]
