"""ETL-I2 (D494, D495, D735, D737): the market price pool is ``competitors_for``'s choice.

Pure tests over ``market_price.compute``. Every id, title and price is invented."""

from __future__ import annotations

import random
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any

from juli_backend.features.market.models.market import (
    COMPETITOR_PIN,
    COMPETITOR_REMOVE,
    ShopCompetitorPin,
)
from juli_backend.features.market.repositories.competitor_pins import CompetitorOverrides
from juli_backend.features.market.services import competitors as comp
from juli_backend.services.shopee_builder import market_price as mp
from tests.domains.market_forecast.test_shopee_market_price import CAPTURED, KW, TODAY

TITLE = "Nước rửa chén hương chanh 500ml"
NAME = "Nước rửa chén ClientShopB 500ml"


def _row(pos: int, price: int, *, shop: str | None = None, item: str | None = None, ad=False):
    return SimpleNamespace(
        platform_item_id=item or str(7000 + pos),
        platform_shop_id=shop if shop is not None else f"s{pos}",
        keyword=KW,
        title=TITLE,
        price=price,
        sold_monthly=10,
        sold_lifetime=100,
        pos=pos,
        collected_at=CAPTURED,
        extra={"is_ad": ad, "shop_title": f"Shop {pos}"},
    )


def _pin(action: str, shop: str, item: str | None = None) -> ShopCompetitorPin:
    return ShopCompetitorPin(
        platform="shopee", platform_shop_id=shop, platform_item_id=item, action=action
    )


def _ov(*rows: ShopCompetitorPin) -> CompetitorOverrides:
    return CompetitorOverrides(
        pins=[r for r in rows if r.action == COMPETITOR_PIN],
        removals=[r for r in rows if r.action == COMPETITOR_REMOVE],
    )


def _compute(cards, **over: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "item_id": "1002",
        "name": NAME,
        "keywords": [KW],
        "captures": {KW: (CAPTURED, cards)},
        "variation_rows": [{"variation_id": "", "selling_price": 90_000, "pack_count": 1}],
        "variation_id": None,
        "draft_price": None,
        "today": TODAY,
    }
    args.update(over)
    return mp.compute(**args)


def _page(n: int) -> list[SimpleNamespace]:
    return [_row(i, 80_000 + i * 1_000) for i in range(1, n + 1)]


def _ids(out: dict[str, Any]) -> set[str]:
    return {c["item_id"] for c in out["closest"] or []}


def test_p1_the_ten_best_ranked_distinct_groups_count():
    out = _compute(_page(14))
    assert out["market"]["n_similar"] == 10
    assert out["keywords"][0]["n_similar"] == 14  # the capture's own count is before the cut


def test_p1_a_brand_store_and_four_distributors_take_one_place_and_all_five_count():
    cards = _page(14)  # positions 1-5 are one product
    groups = {str(7000 + i): frozenset({"brand-x"}) for i in range(1, 6)}
    out = _compute(cards, groups=groups)
    # 1 group (5 cards) + groups of pos 6..14 = 9 more groups: 10 groups, 14 cards in the pool
    assert out["market"]["n_similar"] == 14
    out2 = _compute(_page(20), groups=groups)
    assert out2["market"]["n_similar"] == 5 + 9  # 10 groups: brand-x and pos 6..14


def test_p1_a_card_with_no_group_is_its_own_group():
    assert _compute(_page(12), groups={})["market"]["n_similar"] == 10


def test_p2_a_pinned_shop_and_a_pinned_item_beyond_rank_ten_are_kept():
    cards = _page(16)
    out = _compute(
        cards, overrides=_ov(_pin(COMPETITOR_PIN, "s13"), _pin(COMPETITOR_PIN, "s15", "7015"))
    )
    assert out["market"]["n_similar"] == 12
    chosen = comp.competitors_for(
        [
            comp.Candidate(KW, c.platform_item_id, c.platform_shop_id, c.pos, date(2026, 11, 3), {})
            for c in cards
        ],
        groups={},
        overrides=_ov(_pin(COMPETITOR_PIN, "s13"), _pin(COMPETITOR_PIN, "s15", "7015")),
        page_ids={KW: {c.platform_item_id for c in cards}},
        today=TODAY,
        pin_max_age_days=14,
    )
    why = {c.candidate.item_id: c.why for c in chosen}
    assert why["7013"] == why["7015"] == "pin" and why["7001"] == "top" and len(chosen) == 12


def test_p3_a_removed_shop_and_item_are_gone_from_pool_closest_and_matches():
    cards = _page(6)
    ov = _ov(_pin(COMPETITOR_REMOVE, "s1"), _pin(COMPETITOR_REMOVE, "s2", "7002"))
    out = _compute(cards, overrides=ov)
    assert out["market"]["n_similar"] == 4
    assert {"7001", "7002"}.isdisjoint(_ids(out))
    match = SimpleNamespace(
        item_id="8801001", shop_id="s3", title="Nước rửa chén 500ml", price=70_000,
        price_min=None, price_max=None, units_sold=1, rank=1, read_on=date(2026, 11, 4),
    )  # fmt: skip
    kept = _compute(cards, competitors=[mp.CompetitorCard(**match.__dict__)], overrides=ov)
    assert "8801001" in {c["item_id"] for c in kept["closest"]}
    gone = _compute(
        cards,
        competitors=[mp.CompetitorCard(**{**match.__dict__, "shop_id": "s9"})],
        overrides=_ov(_pin(COMPETITOR_REMOVE, "s9")),
    )
    assert "8801001" not in {c["item_id"] for c in gone["closest"]}
    pinned = _compute(
        cards, competitors=[], overrides=_ov(_pin(COMPETITOR_PIN, "s77"))
    )  # a pin adds no Cạnh Tranh row
    assert all(c.get("source") != "sc" for c in pinned["closest"])


def test_p3_removals_come_before_the_cut_and_an_item_entry_beats_a_shop_entry():
    # owner D739/D740: the next-ranked product takes a removed one's place
    out = _compute(_page(11), overrides=_ov(_pin(COMPETITOR_REMOVE, "s1")))
    assert out["market"]["n_similar"] == 10
    chosen = comp.competitors_for(
        [
            comp.Candidate(KW, c.platform_item_id, c.platform_shop_id, c.pos, date(2026, 11, 3), {})
            for c in _page(11)
        ],
        groups={},
        overrides=_ov(_pin(COMPETITOR_REMOVE, "s1")),
        page_ids={KW: {str(7000 + i) for i in range(1, 12)}},
        today=TODAY,
        pin_max_age_days=14,
    )
    assert {c.candidate.item_id for c in chosen} == {str(7000 + i) for i in range(2, 12)}
    # with only 10 ranked, a removal leaves 9: nothing is invented
    assert (
        _compute(_page(10), overrides=_ov(_pin(COMPETITOR_REMOVE, "s1")))["market"]["n_similar"]
        == 9
    )
    # a pin inside the top 10 sits on top of the 10: rank 11 still comes in
    assert (
        _compute(_page(12), overrides=_ov(_pin(COMPETITOR_PIN, "s1")))["market"]["n_similar"] == 11
    )
    both = _ov(_pin(COMPETITOR_REMOVE, "s4"), _pin(COMPETITOR_PIN, "s4", "7004"))
    assert comp.stance(both, "s4", "7004") == "pin" and comp.stance(both, "s4", "7005") == "remove"


def _earlier(days_ago: int, *, item: str = "7900", shop: str = "sp", price: int = 85_000):
    at = CAPTURED - timedelta(days=days_ago)
    row = _row(3, price, shop=shop, item=item)
    row.collected_at = at
    return row


def test_p4_a_pinned_card_missing_today_enters_from_its_newest_earlier_card():
    pins = _ov(_pin(COMPETITOR_PIN, "sp"))
    base = _compute(_page(3))
    older = [_earlier(9, price=60_000), _earlier(4, price=85_000)]
    out = _compute(_page(3), overrides=pins, earlier=older)
    assert out["market"]["n_similar"] == base["market"]["n_similar"] + 1
    pinned = next(c for c in out["closest"] if c["item_id"] == "7900")
    assert pinned["price_per_unit"] == 85_000  # the newest earlier card, not the 9-day-old one
    assert pinned["why"] == "pin" and pinned["collected_on"] == "2026-10-30"
    assert out["market"]["median"] == 82_500  # 81 000, 82 000, 83 000, 85 000 -> counts in it
    assert out["market"]["p25"] == 81_750 and out["market"]["average"] == 82_750


def test_p4_the_fourteen_fifteen_day_edge():
    pins = _ov(_pin(COMPETITOR_PIN, "sp"))
    # the capture is 2026-11-03 (GMT+7), today 2026-11-05: ``days_ago`` counts from the capture
    ok = _compute(_page(3), overrides=pins, earlier=[_earlier(12)])  # 14 days before today
    late = _compute(_page(3), overrides=pins, earlier=[_earlier(13)])  # 15 days
    assert ok["market"]["n_similar"] == 4
    assert late["market"]["n_similar"] == 3 and "7900" not in _ids(late)


def test_p4_a_pinned_card_on_todays_page_is_never_replaced_by_an_older_one():
    cards = _page(3) + [_row(4, 70_000, shop="sp", item="7900")]
    out = _compute(cards, overrides=_ov(_pin(COMPETITOR_PIN, "sp")), earlier=[_earlier(4)])
    pinned = next(c for c in out["closest"] if c["item_id"] == "7900")
    assert pinned["price_per_unit"] == 70_000 and pinned["collected_on"] == "2026-11-03"


def test_the_switch_lists_or_hides_an_earlier_pinned_card_without_changing_the_numbers(monkeypatch):
    pins = _ov(_pin(COMPETITOR_PIN, "sp"))
    listed = _compute(_page(3), overrides=pins, earlier=[_earlier(4)])
    monkeypatch.setattr(mp, "LIST_EARLIER_PINS", False)
    hidden = _compute(_page(3), overrides=pins, earlier=[_earlier(4)])
    assert "7900" in _ids(listed) and "7900" not in _ids(hidden)
    assert listed["market"] == hidden["market"]


def test_p5_every_search_pool_card_carries_why_collected_on_and_keyword():
    out = _compute(_page(4))
    for card in out["closest"]:
        assert card["why"] == "top" and card["collected_on"] == "2026-11-03"
        assert card["keyword"] == KW


def test_p6_no_overrides_gives_todays_pool_cut_to_ten_groups():
    cards = _page(14)
    cut = _compute(cards, overrides=_ov())
    assert cut["market"]["n_similar"] == 10
    # the same ten cards a plain top-ten of the filtered page gives, statistics included
    plain = _compute(cards[:10])
    assert cut["market"] == plain["market"]


def test_p7_the_statistics_do_not_depend_on_the_input_order():
    cards = _page(14)
    pins = _ov(_pin(COMPETITOR_PIN, "s13"), _pin(COMPETITOR_REMOVE, "s2"))
    want = _compute(cards, overrides=pins)["market"]
    for seed in range(5):
        shuffled = cards[:]
        random.Random(seed).shuffle(shuffled)
        assert _compute(shuffled, overrides=pins)["market"] == want


def test_p10_a_capture_of_only_ad_cards_is_counted_and_unusable():
    ads = [_row(i, 80_000, ad=True) for i in range(1, 61)]
    out = _compute(ads)
    assert out["available"] is False and out["reason"] == "no_similar"
    row = out["keywords"][0]
    assert (row["n_cards"], row["n_ads"], row["n_similar"]) == (60, 60, 0)
    flag_off = _compute([_row(i, 80_000 + i) for i in range(1, 61)])
    assert flag_off["available"] is True and flag_off["keywords"][0]["n_ads"] == 0


def test_t1_the_diff_helper_labels_the_cause_of_a_loss():
    assert comp.loss_cause(before=5, after_cut=2, final=2, min_similar=3) == "cut"
    assert comp.loss_cause(before=5, after_cut=4, final=2, min_similar=3) == "removal"
    assert comp.loss_cause(before=5, after_cut=4, final=3, min_similar=3) is None
    assert comp.loss_cause(before=2, after_cut=2, final=2, min_similar=3) is None


def test_p11_a_pinned_ad_card_is_in_the_pool_and_an_unpinned_one_is_not():
    cards = _page(3) + [_row(4, 70_000, shop="sp", item="7900", ad=True)]
    cards.append(_row(5, 60_000, shop="sq", item="7901", ad=True))
    out = _compute(cards, overrides=_ov(_pin(COMPETITOR_PIN, "sp")))
    assert out["market"]["n_similar"] == 4  # 3 + the pinned ad; the unpinned ad stays out
    assert "7900" in _ids(out) and "7901" not in _ids(out)
    assert out["keywords"][0]["n_ads"] == 2  # every flagged card, pinned or not
    assert _compute(cards)["market"]["n_similar"] == 3


def test_p11_the_median_counts_the_pinned_ad_card():
    cards = _page(3) + [_row(4, 70_000, shop="sp", item="7900", ad=True)]
    out = _compute(cards, overrides=_ov(_pin(COMPETITOR_PIN, "sp")))
    assert out["market"]["median"] == 81_500  # 70 000, 81 000, 82 000, 83 000


def test_p11_a_pinned_ad_card_of_another_unit_is_still_out():
    other = _row(4, 50_000, shop="sp", item="7900", ad=True)
    other.title = "Găng tay cao su hộp 100 cái"
    out = _compute(_page(3) + [other], overrides=_ov(_pin(COMPETITOR_PIN, "sp")))
    assert out["market"]["n_similar"] == 3 and "7900" not in _ids(out)
