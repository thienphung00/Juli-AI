"""S2 / S3 / S4 (owner #70): a TikTok shop's product names, price and stock on the shared screens.

No TikTok job writes ``platform_items``, so names come from ``products``; the product page's price
and stock come from ``products`` / ``inventory_items``. No stored value is ``None``, never 0.
A Shopee shop reads as before, and a masked reviewer pin sees none of the real identities.

The shop is the synthetic TikTok shop of the W3 golden fixture. Every figure is invented.
"""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import delete, select, update

from juli_backend.models.models import InventoryItem, Product
from juli_backend.models.platform_data import PlatformItem
from juli_backend.models.shopee_metrics import ShopeeProductMetricsDaily
from juli_backend.models.shopee_profit import PlatformItemSnapshot, ShopeeOrderLine
from juli_backend.repositories.shopee_analytics import PlatformItemsRepo
from tests.support import reviewer as rv
from tests.support.api import authenticate, build_app, client_for
from tests.support.builders import (
    make_product,
    make_shop,
    make_user,
    utc_now_naive,
)
from tests.support.shopee_analytics import CUR_END, ITEMS, seed_shopee_shop
from tests.unit import test_reviewer_analytics_reads as reads
from tests.unit import test_w3_t2_routes_golden as golden

#: pytest collects the golden module's TikTok shop fixture and client under these names
tiktok = golden.tiktok
client = golden.client
reviewer_env = reads.reviewer_env

DEMO = golden.DEMO
PERIOD = golden.PARAMS
#: sold (order lines and stored rows): titled, named only, and with the poll's placeholder
TITLED, NAMED, UNNAMED = "1001", "1002", "1003"
#: a product only the analytics' stored rows hold (no order line)
ANALYTICS_ONLY = "1729000000000009001"
#: a product the shop lists that sold nothing at all
UNSOLD = "1729000000000009002"
TITLES = {
    TITLED: "Khăn lau Quorvex sợi tre",
    NAMED: "Hộp cơm Zuvia giữ nhiệt",
    ANALYTICS_ONLY: "Bình nước Quorvex 900ml",
    UNSOLD: "Đèn ngủ Zuvia cảm ứng",
}
SKU_IDS = ("1729000000000007001", "1729000000000007002", "1729000000000007003")


async def _product(session, shop, item_id: str, **over: Any):
    values: dict[str, Any] = {"tiktok_product_id": item_id, "name": TITLES.get(item_id, "")}
    values.update(over)
    return await make_product(session, shop, **values)


async def _sku(session, shop_id, item_id: str, sku_id: str, quantity: int, seller_sku=None):
    session.add(
        InventoryItem(
            shop_id=shop_id,
            tiktok_product_id=item_id,
            tiktok_sku_id=sku_id,
            quantity=quantity,
            seller_sku=seller_sku,
            update_time=utc_now_naive(),
        )
    )
    await session.flush()


async def _analytics_only_rows(session, shop_id, item_id: str) -> None:
    """Stored product rows for a product no order line names."""
    t = ShopeeProductMetricsDaily
    rows = (
        (await session.execute(select(t).where(t.shop_id == shop_id, t.item_id == TITLED)))
        .scalars()
        .all()
    )
    for row in rows:
        values = {
            c.key: getattr(row, c.key)
            for c in t.__table__.columns
            if c.key not in ("id", "item_id")
        }
        session.add(t(id=uuid.uuid4(), item_id=item_id, **values))


@pytest.fixture
async def listed(session, tiktok):
    """The TikTok shop as production holds it: order lines that name their product by its id, no
    ``platform_items``, names in ``products``."""
    shop = tiktok.shop
    for item_id, (_, sku) in ITEMS.items():
        await session.execute(
            update(ShopeeOrderLine)
            .where(ShopeeOrderLine.shop_id == shop.id, ShopeeOrderLine.sku == sku)
            .values(item_id=item_id)
        )
    for model in (PlatformItem, PlatformItemSnapshot):
        await session.execute(delete(model).where(model.shop_id == shop.id))
    await _product(session, shop, TITLED, title=TITLES[TITLED], name="tên cũ")
    await _product(session, shop, NAMED, title=None)
    await _product(session, shop, UNNAMED, title="  ", name="Unknown")
    await _product(session, shop, ANALYTICS_ONLY, title=TITLES[ANALYTICS_ONLY])
    await _product(session, shop, UNSOLD, title=TITLES[UNSOLD], price=Decimal(99_000))
    await _sku(session, shop.id, UNSOLD, SKU_IDS[2], 5)
    await _analytics_only_rows(session, shop.id, ANALYTICS_ONLY)
    await session.commit()
    return tiktok


async def _get(client, route: str, **params: Any) -> dict[str, Any]:
    response = await client.get(f"{DEMO}/{route}", params={**PERIOD, **params})
    assert response.status_code == 200, (route, params, response.text[:300])
    return response.json()


def _expected(item_id: str) -> str:
    return TITLES.get(item_id, item_id)


# -- S2: names ------------------------------------------------------------------------------


async def test_the_product_picker_names_products_from_the_products_table(client, listed):
    products = (await _get(client, "channel-split/products"))["products"]
    names = {p["product_id"]: p["name"] for p in products}
    assert {TITLED, NAMED, UNNAMED, ANALYTICS_ONLY} <= set(names)
    assert names == {i: _expected(i) for i in names}
    assert names[UNNAMED] == UNNAMED


async def test_phan_tich_names_the_same_products(client, listed):
    view = await _get(client, "metric-view", metric="gmv")
    names = {p["product_id"]: p["name"] for p in view["products"]}
    assert {TITLED, NAMED, ANALYTICS_ONLY} <= set(names)
    assert names == {i: _expected(i) for i in names}


async def test_the_rankings_and_the_product_table_name_them(client, listed):
    ranking = await _get(client, "ranking", kind="products")
    rows = [*ranking["up"], *ranking["down"]]
    labels = {r["id"]: r["label"] for r in rows if r.get("id") in (TITLED, NAMED)}
    assert labels and labels == {i: TITLES[i] for i in labels}
    matrix = await _get(client, "matrix")
    names = {p["product_id"]: p["name"] for p in matrix["products"]}
    assert names[TITLED] == TITLES[TITLED] and names[NAMED] == TITLES[NAMED]
    critical = (await client.get(f"{DEMO}/critical", params=PERIOD)).text
    assert "tên cũ" not in critical


@pytest.mark.parametrize("item_id", [TITLED, NAMED, ANALYTICS_ONLY])
async def test_the_product_page_names_the_product(client, listed, item_id):
    body = await _get(client, f"products/{item_id}")
    assert body["header"]["title"] == TITLES[item_id]
    assert body["nguon"]["name"] == TITLES[item_id]


async def test_an_unnamed_product_stays_as_it_was(client, listed):
    body = await _get(client, f"products/{UNNAMED}")
    assert body["header"]["title"] is None
    assert body["nguon"]["name"] == UNNAMED


async def test_a_platform_items_name_wins_over_the_products_table(session, client, listed):
    session.add(
        PlatformItem(
            shop_id=listed.shop_id,
            platform="tiktok",
            item_id=NAMED,
            variation_id="",
            name="Tên trên sàn",
            extra={},
            source="api",
            source_rank=1,
            source_version="test",
            captured_at=utc_now_naive(),
            updated_at=utc_now_naive(),
        )
    )
    await session.commit()
    products = (await _get(client, "channel-split/products"))["products"]
    names = {p["product_id"]: p["name"] for p in products}
    assert names[NAMED] == "Tên trên sàn" and names[TITLED] == TITLES[TITLED]
    page = await _get(client, f"products/{NAMED}")
    assert page["header"]["title"] == page["nguon"]["name"] == "Tên trên sàn"


async def test_a_products_platform_status_reaches_the_matrix_row(session, client, listed):
    """A DELETED / PLATFORM_DEACTIVATED product is marked on the product list; the rest carry
    their own status (the price stays: owner 2026-12-05)."""
    for item_id, status in ((TITLED, "PLATFORM_DEACTIVATED"), (NAMED, "DELETED")):
        await session.execute(
            update(Product)
            .where(Product.shop_id == listed.shop_id, Product.tiktok_product_id == item_id)
            .values(status=status)
        )
    await session.commit()
    statuses = await PlatformItemsRepo(session).listed_statuses(listed.shop_id)
    assert statuses[TITLED] == "PLATFORM_DEACTIVATED" and statuses[NAMED] == "DELETED"
    assert statuses[UNSOLD] == "ACTIVE"
    matrix = await _get(client, "matrix")
    by_id = {p["product_id"]: p["status"] for p in matrix["products"]}
    assert by_id[TITLED] == "PLATFORM_DEACTIVATED"
    assert by_id[NAMED] == "DELETED"


async def test_another_shops_products_never_name_this_one(session, listed):
    other = await make_shop(session, await make_user(session), platform="tiktok")
    await _product(session, other, "1004", title="Của shop khác")
    names = await PlatformItemsRepo(session).listed_names(listed.shop_id)
    assert names == {i: t for i, t in TITLES.items()}


async def test_a_shopee_shop_never_reads_the_products_table(session):
    seeded = await seed_shopee_shop(session, rules=True)
    # an unnamed Shopee listing whose order lines name it by its id
    await session.execute(
        update(ShopeeOrderLine)
        .where(ShopeeOrderLine.shop_id == seeded.shop_id, ShopeeOrderLine.sku == ITEMS[TITLED][1])
        .values(item_id=TITLED)
    )
    await session.execute(
        delete(PlatformItem).where(
            PlatformItem.shop_id == seeded.shop_id, PlatformItem.item_id == TITLED
        )
    )
    await session.commit()
    app = build_app(session)
    authenticate(app, user=seeded.user, shop=seeded.shop)
    async with client_for(app) as c:
        before = (await c.get(f"{DEMO}/products/{TITLED}", params=PERIOD)).json()
        await _product(session, seeded.shop, TITLED, title=TITLES[TITLED], price=Decimal(1_000))
        await _sku(session, seeded.shop_id, TITLED, SKU_IDS[0], 4)
        await session.commit()
        text = (await c.get(f"{DEMO}/channel-split/products", params=PERIOD)).text
        page = (await c.get(f"{DEMO}/products/{TITLED}", params=PERIOD)).json()
    app.dependency_overrides.clear()
    repo = PlatformItemsRepo(session)
    assert await repo.listed_names(seeded.shop_id) == {}
    assert await repo.listed_product(seeded.shop_id, TITLED) is None
    assert TITLES[TITLED] not in text
    assert page["header"] == before["header"]
    assert page["header"]["title"] is None and page["header"]["stock"]["value"] is None
    # the Shopee header still takes its price from the newest order line
    assert page["header"]["price"]["source"] == "last_order_line"


# -- S3: price and stock ----------------------------------------------------------------------


async def _header(session, client, listed, *, price, quantities) -> dict[str, Any]:
    await session.execute(
        update(Product)
        .where(Product.shop_id == listed.shop_id, Product.tiktok_product_id == TITLED)
        .values(price=None if price is None else Decimal(price), inventory=999)
    )
    for n, quantity in enumerate(quantities):
        await _sku(session, listed.shop_id, TITLED, SKU_IDS[n], quantity)
    await session.commit()
    return (await _get(client, f"products/{TITLED}"))["header"]


async def test_one_variation_shows_the_stored_price_and_stock(session, client, listed):
    header = await _header(session, client, listed, price=150_000, quantities=(12,))
    assert header["price"]["list"] == 150_000 and header["price"]["current"] is None
    assert header["stock"]["value"] == 12


async def test_several_variations_show_no_price_and_the_summed_stock(session, client, listed):
    header = await _header(session, client, listed, price=150_000, quantities=(3, 4))
    assert header["price"]["list"] is None and header["price"]["current"] is None
    assert header["price"]["source"] is None
    assert header["stock"]["value"] == 7


async def test_a_stored_zero_stock_is_zero(session, client, listed):
    header = await _header(session, client, listed, price=150_000, quantities=(0,))
    assert header["stock"]["value"] == 0


async def test_no_stored_value_is_none_never_zero_and_never_an_order_price(session, client, listed):
    # the product has order lines: their price must not stand in
    header = await _header(session, client, listed, price=None, quantities=())
    assert header["price"]["list"] is None and header["price"]["current"] is None
    assert header["price"]["source"] is None
    assert header["stock"]["value"] is None


async def test_a_price_without_a_sku_row_is_not_shown(session, client, listed):
    """Without a SKU row the number of variations is unknown, and the stored price is only the
    first variation's."""
    header = await _header(session, client, listed, price=150_000, quantities=())
    assert header["price"]["list"] is None and header["stock"]["value"] is None


async def test_a_product_missing_from_the_products_table_shows_no_price(session, client, listed):
    await session.execute(
        delete(Product).where(
            Product.shop_id == listed.shop_id, Product.tiktok_product_id == TITLED
        )
    )
    await session.commit()
    header = (await _get(client, f"products/{TITLED}"))["header"]
    assert header["price"]["list"] is None and header["price"]["current"] is None
    assert header["stock"]["value"] is None


async def test_a_listed_product_that_sold_nothing_still_opens(client, listed):
    body = await _get(client, f"products/{UNSOLD}")
    assert body["header"]["title"] == TITLES[UNSOLD]
    assert body["header"]["price"]["list"] == 99_000 and body["header"]["stock"]["value"] == 5
    assert body["kpi_by_period"]["7d"]["gmv"]["value"] is None
    missing = await client.get(f"{DEMO}/products/1729000000000000000", params=PERIOD)
    assert missing.status_code == 404


# -- S4: the masked pin -------------------------------------------------------------------------


async def test_a_masked_pin_sees_no_real_tiktok_name_or_id(session, listed, monkeypatch):
    shop = listed.shop
    await _sku(session, shop.id, TITLED, SKU_IDS[0], 12, seller_sku="ZQSKU-M1")
    await session.execute(
        update(Product)
        .where(Product.shop_id == shop.id, Product.tiktok_product_id == TITLED)
        .values(price=Decimal(150_000))
    )
    reviewer_id = await rv.make_reviewer(session)
    await session.commit()
    header = await reads._pin(session, monkeypatch, shop, "masked")
    secrets = {*TITLES.values(), "tên cũ", "Quorvex", "Zuvia", "ZQSKU-M1"}
    secrets |= {ANALYTICS_ONLY, UNSOLD, *SKU_IDS, str(shop.id), str(shop.tiktok_shop_id)}
    async with client_for(build_app(session)) as client:
        headers = reads._headers(reviewer_id, header)
        picker = await client.get(f"{DEMO}/channel-split/products", params=PERIOD, headers=headers)
        shown = [p["product_id"] for p in picker.json()["products"]]
        # An unnamed product's name is its id, so the mask (unchanged) gives its row the title
        # label in both fields: no real id, but that row cannot be opened.
        assert all(a.startswith(("an-product-", "Sản phẩm ")) for a in shown), shown
        aliases = [a for a in shown if a.startswith("an-product-")]
        assert len(aliases) == len(shown) - 1, shown
        requests = [(r, e) for r, e in reads.READS if reads.ITEM not in r and "product_id" not in e]
        for alias in aliases:
            requests += [
                (f"products/{alias}", {}),
                ("channel-split", {"product_id": alias}),
                ("metric-view", {"metric": "gmv", "product_id": alias}),
            ]
        priced = []
        for route, extra in requests:
            response = await client.get(
                f"{DEMO}/{route}",
                params={**PERIOD, "as_of": CUR_END.isoformat(), **extra},
                headers=headers,
            )
            assert response.status_code == 200, (route, extra, response.text[:300])
            text = json.dumps(response.json(), ensure_ascii=False)
            found = sorted(s for s in secrets if s.casefold() in text.casefold())
            assert not found, (route, extra, found)
            for key, value in reads._strings(response.json()):
                if key in ("product_id", "item_id"):
                    assert value not in (TITLED, NAMED, UNNAMED), (route, key)
            if route.startswith("products/"):
                page = response.json()["header"]
                assert page["title"] is None or page["title"].startswith("Sản phẩm "), page["title"]
                priced.append((page["price"]["list"], page["stock"]["value"]))
    # the numbers stay real
    assert (150_000, 12) in priced
