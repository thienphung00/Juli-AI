"""ETL-I3 product groups (D495, D597, D602, D659 Q3): pure, on invented listings.

A brand store and its distributors selling one product at one size are ONE group with every
seller and its shop type; another net size or another pack count is another group. Keyword
demand, rank and the category price band count groups, not listings. A listing without a brand
is its own group (never dropped); a group with no category path is left out of the band and
counted. Every name, id and price here is invented.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from juli_backend.features.market.services import market_groups as mg

BRAND = "Thương Hiệu Mẫu"


def _listing(item: str, shop: str, **over: Any) -> mg.Listing:
    values: dict[str, Any] = {
        "keyword": "nước rửa chén",
        "item_id": item,
        "shop_id": shop,
        "shop_type": "other",
        "brand": BRAND,
        "title": f"Nước rửa chén {BRAND} hương chanh 750ml",
        "price": Decimal("50000"),
        "sold_monthly": Decimal("10"),
        "category_leaf": "300003",
        "page": 1,
        "pos": int(item[-2:]),
    }
    values.update(over)
    return mg.Listing(**values)


def _store_and_two_distributors() -> list[mg.Listing]:
    return [
        _listing("i-01", "s-brand", shop_type="official", price=Decimal("52000")),
        # a distributor writes the same product its own way: promo tag, word order, "0,75l"
        _listing(
            "i-02",
            "s-dist-1",
            title=f"[Freeship] {BRAND} nước rửa chén 0,75l hương chanh chính hãng",
            price=Decimal("48000"),
            sold_monthly=Decimal("30"),
        ),
        _listing(
            "i-03",
            "s-dist-2",
            title=f"NƯỚC RỬA CHÉN {BRAND.upper()} HƯƠNG CHANH 750 ML",
            price=Decimal("50000"),
            sold_monthly=None,
        ),
    ]


# =========================================================================== A1


def test_a_brand_store_and_two_distributors_are_one_group_with_three_sellers():
    groups = mg.build_groups(_store_and_two_distributors())
    assert len(groups) == 1
    (group,) = groups
    assert group.net_size == "750ml" and group.pack_count == 1
    assert group.brand == BRAND
    assert [(s.shop_id, s.shop_type) for s in group.sellers] == [
        ("s-brand", "official"),
        ("s-dist-1", "other"),
        ("s-dist-2", "other"),
    ]
    assert group.seller_count == 3 and group.listing_count == 3
    assert group.price == Decimal("50000")  # median of the three seller prices
    assert group.sold_monthly == Decimal("40")  # known sellers only; unknown is not 0


def test_a_second_net_size_and_a_second_pack_count_are_their_own_groups():
    listings = [
        *_store_and_two_distributors(),
        _listing("i-04", "s-brand", title=f"Nước rửa chén {BRAND} hương chanh 1,5l"),
        _listing("i-05", "s-brand", title=f"Combo 2 chai nước rửa chén {BRAND} hương chanh 750ml"),
    ]
    groups = mg.build_groups(listings)
    keys = sorted((g.net_size, g.pack_count, g.listing_count) for g in groups)
    assert keys == [("1500ml", 1, 1), ("750ml", 1, 3), ("750ml", 2, 1)]
    assert len({g.group_key for g in groups}) == 3


def test_the_same_item_seen_twice_is_one_listing():
    once = _store_and_two_distributors()
    twice = [*once, _listing("i-01", "s-brand", shop_type="official", pos=40)]
    (group,) = mg.build_groups(twice)
    assert group.listing_count == 3 and group.seller_count == 3


def test_the_group_key_does_not_depend_on_listing_order():
    listings = _store_and_two_distributors()
    first = mg.build_groups(listings)
    second = mg.build_groups(list(reversed(listings)))
    assert [g.group_key for g in first] == [g.group_key for g in second]
    assert first == second


def test_model_normalisation_strips_brand_noise_sizes_packs_and_tags():
    a = mg.model_key(f"[Mã giảm] Combo 2 chai {BRAND} nước rửa chén hương chanh 750ml x2", BRAND)
    b = mg.model_key(f"nước rửa chén hương chanh {BRAND.lower()} 1,5l chính hãng", BRAND)
    assert a == b == "chanh chen huong nuoc rua"


# =========================================================================== A8: no brand


def test_a_listing_without_a_brand_is_its_own_group_and_never_dropped():
    listings = [
        _listing("i-11", "s-a", brand=None, title="Nước rửa chén hương chanh 750ml"),
        _listing("i-12", "s-b", brand=None, title="Nước rửa chén hương chanh 750ml"),
    ]
    groups = mg.build_groups(listings)
    assert len(groups) == 2
    assert all(g.brand is None and g.seller_count == 1 for g in groups)


# =========================================================================== A2: counted once


def test_keyword_demand_and_rank_count_groups_not_listings():
    listings = [
        *_store_and_two_distributors(),
        _listing("i-21", "s-other", brand="Brand Khác", title="Nước rửa chén Brand Khác 500ml"),
    ]
    groups = mg.build_groups(listings)
    demand = mg.keyword_demand("nước rửa chén", listings, groups)
    assert demand.listing_count == 4
    assert demand.group_count == 2
    assert demand.seller_count == 4
    assert [r["rank"] for r in demand.group_ranks] == [1, 2]
    # the 3-listing group's best card is pos 1; the other brand's is pos 21
    assert demand.group_ranks[0]["pos"] == 1 and demand.group_ranks[1]["pos"] == 21


def test_the_category_band_has_one_price_point_per_group():
    listings = _store_and_two_distributors()
    bands, no_category = mg.category_bands(mg.build_groups(listings))
    (band,) = bands
    assert band.category_leaf == "300003"
    assert band.group_count == 1
    assert band.price_min == band.price_median == band.price_max == Decimal("50000")
    assert band.left_out_count == 0 and no_category == 0


def test_band_quantiles_are_over_group_prices():
    listings = [
        _listing("i-31", "s-1", brand="B1", title="Nước rửa chén B1 500ml", price=Decimal("10000")),
        _listing("i-32", "s-2", brand="B2", title="Nước rửa chén B2 500ml", price=Decimal("20000")),
        _listing("i-33", "s-3", brand="B3", title="Nước rửa chén B3 500ml", price=Decimal("30000")),
        _listing("i-34", "s-4", brand="B3", title="Nước rửa chén B3 500ml", price=Decimal("30000")),
        _listing("i-35", "s-5", brand="B4", title="Nước rửa chén B4 500ml", price=None),
    ]
    (band,) = mg.category_bands(mg.build_groups(listings))[0]
    assert band.group_count == 3
    assert band.left_out_count == 1  # the B4 group has no price
    assert (band.price_min, band.price_p25, band.price_median) == (
        Decimal("10000"),
        Decimal("15000"),
        Decimal("20000"),
    )
    assert (band.price_p75, band.price_max) == (Decimal("25000"), Decimal("30000"))


# =========================================================================== A8: Q3 category


def test_a_group_without_a_category_path_is_left_out_of_the_band_and_counted():
    listings = [
        *_store_and_two_distributors(),
        _listing("i-41", "s-x", brand="B9", title="Nước rửa chén B9 500ml", category_leaf=None),
    ]
    bands, no_category = mg.category_bands(mg.build_groups(listings))
    assert [b.category_leaf for b in bands] == ["300003"]
    assert bands[0].group_count == 1
    assert no_category == 1


def test_the_category_leaf_is_the_last_id_of_the_path():
    assert mg.category_leaf_of({"category_path": ["300001", "300002", "300003"]}) == "300003"
    assert mg.category_leaf_of({"category_path": []}) is None
    assert mg.category_leaf_of({}) is None
    assert mg.category_leaf_of(None) is None


# =========================================================================== verify F1: numbers


def _keys(*titles: str, brand: str = "Mẫu Z") -> set[str]:
    return {
        mg.item_group_key(_listing(f"i-{n:02d}", f"s-{n}", brand=brand, title=t))
        for n, t in enumerate(titles, start=60)
    }


def test_a_model_number_is_kept_so_two_products_of_one_size_stay_apart():
    assert len(_keys("Kem chống nắng Mẫu Z SPF 30 50ml", "Kem chống nắng Mẫu Z SPF 50 50ml")) == 2
    assert len(_keys("Điện thoại Mẫu Z 13 128GB", "Điện thoại Mẫu Z 14 128GB")) == 2


def test_the_same_model_number_written_two_ways_is_still_one_group():
    assert (
        len(_keys("Kem chống nắng Mẫu Z SPF 50 50ml", "[Sale] Mẫu Z kem chống nắng SPF 50 50 ml"))
        == 1
    )


# =========================================================================== verify F2: multipacks


def test_a_two_pack_and_a_single_are_different_groups():
    single = "Nước rửa chén Mẫu Z hương chanh 500ml"
    for pack in (
        "Nước rửa chén Mẫu Z hương chanh 500ml x2",
        "Nước rửa chén Mẫu Z hương chanh 2 chai 500ml",
        "Nước rửa chén Mẫu Z hương chanh 2 lọ 500ml",
    ):
        assert len(_keys(single, pack)) == 2, pack
    assert len(_keys(single, "Nước rửa chén Mẫu Z hương chanh 500ml")) == 1


def test_the_multipack_reading_gives_the_pack_count():
    assert mg.pack_count_of("Nước rửa chén Mẫu Z 500ml x2") == 2
    assert mg.pack_count_of("Nước rửa chén Mẫu Z 2 hộp 500ml") == 2
    assert mg.pack_count_of("Combo 3 hộp găng tay Mẫu Z") == 3
    assert mg.pack_count_of("Nước rửa chén Mẫu Z 500ml") == 1
    assert mg.pack_count_of("Găng tay Mẫu Z hộp 100 cái") == 1
    assert mg.pack_count_of("Màng bọc Mẫu Z 30 x 40cm") == 1


def test_two_two_packs_written_two_ways_are_one_group():
    assert len(_keys("Nước rửa chén Mẫu Z 500ml x2", "Mẫu Z nước rửa chén 2 chai 500ml")) == 1
