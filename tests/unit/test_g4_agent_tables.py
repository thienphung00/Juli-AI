"""ETL-G4 (t1): the pure day compute of the five agent tables (``domains/agent_tables``).

Fixtures copy the R8 probe's shapes with invented values (no client data): NULL status,
cancelled / refunded / returned lines, TikTok lines, an order of three products, deal price 0,
an unknown pack beside a pack-stating sibling, a seller pack rule.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from juli_backend.domains.agent_tables import compute
from juli_backend.domains.agent_tables.compute import AgentLine
from juli_backend.facts.order_status import OrderStatus

DAY = date(2026, 12, 20)


def line(
    order: str,
    item: str,
    *,
    variation: str = "",
    qty: int = 1,
    price: int = 100_000,
    status: OrderStatus = OrderStatus.DELIVERED,
    affiliate: bool = False,
    hour: int = 10,
    pack: int | None = 1,
    source: str = "single",
) -> AgentLine:
    return AgentLine(
        order_ref=order,
        day=DAY,
        hour=hour,
        item_id=item,
        variation_id=variation,
        qty=qty,
        value=Decimal(price) * qty,
        status=status,
        affiliate=affiliate,
        pack_count=pack,
        pack_source=source,
    )


# -- basis and channel (one place each, D693) ---------------------------------------------------


@pytest.mark.parametrize(
    ("status", "counted"),
    [
        (OrderStatus.DELIVERED, True),
        (OrderStatus.IN_TRANSIT, True),
        (OrderStatus.UNKNOWN, True),  # a NULL stored status counts, as the dashboard
        (OrderStatus.CANCELLED, False),
        (OrderStatus.RETURNED, False),
        (OrderStatus.REFUNDED_ACCEPTED, False),
        (OrderStatus.REFUNDED_NOT_RECEIVED, False),
    ],
)
def test_the_basis_is_the_product_basis(status: OrderStatus, counted: bool) -> None:
    assert compute.in_basis(line("o1", "A", status=status)) is counted


def test_a_zero_qty_line_is_outside_the_basis() -> None:
    assert compute.in_basis(line("o1", "A", qty=0)) is False


def test_channel_shopee_flag_only_and_tiktok_unknown() -> None:
    assert compute.channel_of("shopee", affiliate=True) == "ttlk"
    assert compute.channel_of("shopee", affiliate=False) == "other"
    # TikTok lines carry no channel flag: never invented
    assert compute.channel_of("tiktok", affiliate=True) == "unknown"
    assert compute.channel_of("tiktok", affiliate=False) == "unknown"


def test_band_floor_steps_of_50k() -> None:
    assert compute.band_floor(Decimal(0)) == 0
    assert compute.band_floor(Decimal("49999.99")) == 0
    assert compute.band_floor(Decimal(50_000)) == 50_000
    assert compute.band_floor(Decimal(149_000)) == 100_000


# -- the five tables ----------------------------------------------------------------------------


def _lines() -> list[AgentLine]:
    return [
        # o1: A x2 + B, affiliate on one line -> basket channel ttlk
        line("o1", "A", variation="a1", qty=2, price=30_000, hour=9, pack=3, source="name"),
        line("o1", "B", qty=1, price=20_000, hour=9, affiliate=True),
        # o2: A alone
        line("o2", "A", variation="a1", qty=2, price=30_000, hour=21, pack=3, source="name"),
        # o3: three products, one with unknown pack and deal price 0
        line("o3", "A", variation="a2", qty=1, price=40_000, hour=21, pack=None, source="unknown"),
        line("o3", "B", qty=1, price=0, hour=21),
        line("o3", "C", qty=1, price=70_000, hour=21, pack=2, source="seller"),
        # out of basis: cancelled and returned
        line("o4", "A", variation="a1", qty=5, status=OrderStatus.CANCELLED),
        line("o5", "C", qty=1, status=OrderStatus.RETURNED),
    ]


def test_basket_mix() -> None:
    rows = compute.day_rows("shopee", _lines())["basket_mix_daily"]
    by_key = {(r["basket_key"], r["channel"]): r for r in rows}
    assert set(by_key) == {
        ("A:a1×2+B:×1", "ttlk"),
        ("A:a1×2", "other"),
        ("A:a2×1+B:×1+C:×1", "other"),
    }
    o1 = by_key[("A:a1×2+B:×1", "ttlk")]
    assert (o1["orders"], o1["units"], o1["pack_units"], o1["gmv"], o1["products"]) == (
        1,
        3,
        7,
        Decimal(80_000),
        2,
    )
    o3 = by_key[("A:a2×1+B:×1+C:×1", "other")]
    assert o3["pack_units"] is None  # one line's pack is unknown: never guessed
    assert o3["products"] == 3


def test_order_value_bands_shop_and_product() -> None:
    rows = compute.day_rows("shopee", _lines())["order_value_bands_daily"]
    shop = {r["band_floor"]: r for r in rows if r["item_id"] is None}
    # o1 = 80k, o2 = 60k -> band 50k; o3 = 110k -> band 100k
    assert shop[50_000]["orders"] == 2 and shop[50_000]["multi_product_orders"] == 1
    assert shop[50_000]["gmv"] == Decimal(140_000)
    assert shop[100_000]["orders"] == 1 and shop[100_000]["multi_product_orders"] == 1
    prod = {(r["item_id"], r["band_floor"]): r for r in rows if r["item_id"] is not None}
    # A: o1 60k, o2 60k -> 50k band x2; o3 40k -> band 0
    assert prod[("A", 50_000)]["orders"] == 2
    assert prod[("A", 50_000)]["multi_product_orders"] == 1
    assert prod[("A", 0)]["orders"] == 1
    assert prod[("B", 0)]["orders"] == 2  # 20k and the 0 deal price
    assert sum(r["orders"] for r in shop.values()) == 3  # cancelled / returned left out


def test_product_pairs() -> None:
    rows = compute.day_rows("shopee", _lines())["product_pairs_daily"]
    pairs = {(r["item_a"], r["item_b"]): r for r in rows}
    assert set(pairs) == {("A", "B"), ("A", "C"), ("B", "C")}
    assert pairs[("A", "B")]["orders"] == 2
    assert pairs[("A", "B")]["gmv"] == Decimal(60_000 + 20_000 + 40_000 + 0)
    assert pairs[("A", "C")]["orders"] == 1
    assert all(r["item_a"] < r["item_b"] for r in rows)


def test_sales_by_hour() -> None:
    rows = compute.day_rows("shopee", _lines())["sales_by_hour_daily"]
    shop = {(r["hour"], r["channel"]): r for r in rows if r["item_id"] is None}
    # o1 has one flagged and one unflagged line: ONE channel for the order (ttlk), counted once
    assert set(shop) == {(9, "ttlk"), (21, "other")}
    assert shop[(9, "ttlk")]["orders"] == 1
    assert shop[(21, "other")]["orders"] == 2
    assert shop[(21, "other")]["units"] == 5
    assert shop[(21, "other")]["gmv"] == Decimal(60_000 + 40_000 + 0 + 70_000)
    item_a = [r for r in rows if r["item_id"] == "A"]
    assert {(r["hour"], r["orders"]) for r in item_a} == {(9, 1), (21, 2)}


def test_hour_channel_rows_add_up_to_the_order_total() -> None:
    """A mixed order (one affiliate line, one other) is counted in one channel, so the channel
    rows of an hour add up to its distinct orders: Shopee, and the TikTok `unknown` channel
    (E19)."""
    for platform in ("shopee", "tiktok"):
        rows = compute.day_rows(platform, _lines())["sales_by_hour_daily"]
        for item in (None, "A", "B"):
            for hour in (9, 21):
                got = [r for r in rows if r["item_id"] == item and r["hour"] == hour]
                expect = {
                    (None, 9): 1,
                    (None, 21): 2,
                    ("A", 9): 1,
                    ("A", 21): 2,
                    ("B", 9): 1,
                    ("B", 21): 1,
                }[(item, hour)]
                assert sum(r["orders"] for r in got) == expect, (platform, item, hour)


def test_sales_by_hour_tiktok_channel_is_unknown() -> None:
    rows = compute.day_rows("tiktok", _lines())["sales_by_hour_daily"]
    assert {r["channel"] for r in rows} == {"unknown"}
    basket = compute.day_rows("tiktok", _lines())["basket_mix_daily"]
    assert {r["channel"] for r in basket} == {"unknown"}


def test_pack_prices() -> None:
    rows = compute.day_rows("shopee", _lines())["pack_prices_daily"]
    by = {(r["item_id"], r["variation_id"]): r for r in rows}
    a1 = by[("A", "a1")]
    assert (a1["orders"], a1["units"], a1["pack_count"], a1["pack_units"]) == (2, 4, 3, 12)
    assert a1["pack_source"] == "name" and a1["gmv"] == Decimal(120_000)
    a2 = by[("A", "a2")]
    # unknown pack: the row is kept and counted, pack units NULL (Q9)
    assert (a2["units"], a2["pack_count"], a2["pack_units"], a2["pack_source"]) == (
        1,
        None,
        None,
        "unknown",
    )
    assert by[("C", "")]["pack_source"] == "seller" and by[("C", "")]["pack_units"] == 2


def test_no_ratio_is_stored() -> None:
    tables = compute.day_rows("shopee", _lines())
    columns = {table: sorted({k for r in rows for k in r}) for table, rows in tables.items()}
    # counts and sums only: no aov, unit price, price per pack unit or share column (D500)
    assert columns == {
        "basket_mix_daily": [
            "basket_key",
            "channel",
            "gmv",
            "orders",
            "pack_units",
            "products",
            "units",
        ],
        "order_value_bands_daily": [
            "band_floor",
            "gmv",
            "item_id",
            "multi_product_orders",
            "orders",
        ],
        "product_pairs_daily": ["gmv", "item_a", "item_b", "orders"],
        "sales_by_hour_daily": ["channel", "gmv", "hour", "item_id", "orders", "units"],
        "pack_prices_daily": [
            "gmv",
            "item_id",
            "orders",
            "pack_count",
            "pack_source",
            "pack_units",
            "units",
            "variation_id",
        ],
    }


def test_a_day_without_basis_lines_has_no_rows() -> None:
    tables = compute.day_rows(
        "shopee", [line("o9", "A", status=OrderStatus.CANCELLED), line("o8", "B", qty=0)]
    )
    assert tables == {table: [] for table in compute.TABLES}


def test_pack_source_of_the_engine_reading() -> None:
    assert compute.pack_source_of("set") == "seller"
    assert compute.pack_source_of("name") == "name"
    assert compute.pack_source_of("single") == "single"
    assert compute.pack_source_of("unknown") == "unknown"
