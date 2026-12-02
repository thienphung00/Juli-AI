"""batch-1201: the analytics screens' reads (Tổng quan / Phân tích / Sản phẩm) on the reviewer's
TikTok pins (owner decisions #159 Q4 and #160; 403 seen on the sandbox pin 2026-11-30).

The sandbox pin reads them unmasked; a masked pin reads them with identity masked and numbers
real. Neither read writes anything. The Excel exports stay off the masked pin; the sandbox pin
(batch-1201 #177: every seller route) gets the seller's own 409 on a TikTok shop. Synthetic
shop only.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select, update

from juli_backend.integrations.tiktok import TikTokCapability
from juli_backend.models.platform_data import PlatformItem, PlatformPromotion
from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.repositories import TikTokCredentialRepo
from juli_backend.services.reviewer.config import shop_alias_id
from tests.support import reviewer as rv
from tests.support.api import build_app, client_for
from tests.support.builders import utc_now_naive
from tests.unit import test_w3_t2_routes_golden as golden
from tests.unit.test_reviewer_no_write import _snapshot

#: pytest collects the golden module's TikTok shop fixture under this name
tiktok = golden.tiktok

DEMO = golden.DEMO
PERIOD = golden.PARAMS
ITEM = "1001"
SHOP_NAME = "Zetamart Official Store"
#: a product the Products table does not hold: only the analytics tables name it
UNLISTED_NAME = "Bình giữ nhiệt Quorvex 900ml"
KOL_HANDLE = "linh.review.zq"
KOL_KEY = "zqkolkey01"
VOUCHER_CODE = "ZETAXQ50K"
SKU = "ZQSKU-N1"
#: the fixture's group ad campaign
CAMPAIGN_NAME = "Chiến dịch nhóm"
VARIATION_ID = "79000000101"
VARIATION_NAME = "Xanh Zuvia 900ml"

READS: tuple[tuple[str, dict[str, str]], ...] = (
    ("overview", {}),
    ("matrix", {}),
    ("critical", {}),
    *(("ranking", {"kind": k}) for k in ("products", "campaigns", "kols", "vouchers", "keywords")),
    (f"products/{ITEM}", {}),
    ("kols", {}),
    (f"products/{ITEM}/kols", {}),
    ("channel-split", {}),
    ("channel-split", {"product_id": ITEM}),
    ("channel-split/products", {}),
    *(("metric-view", {"metric": m}) for m in ("views", "ctr", "ctor", "aov", "orders", "gmv")),
    ("metric-view", {"metric": "gmv", "product_id": ITEM}),
    ("kol-section", {}),
)
EXPORTS = ("exports/tong-quan.xlsx", "exports/ke-hoach.xlsx")


@pytest.fixture(autouse=True)
def reviewer_env(monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_SECRET", rv.JWT_SECRET)
    monkeypatch.setenv("REVIEWER_ACCOUNT_CACHE_SECONDS", "0")
    monkeypatch.setenv("TIKTOK_APP_KEY", "app-key")
    monkeypatch.setenv("TIKTOK_APP_SECRET", "app-secret")
    for name in ("REVIEWER_SHOP_ID", "REVIEWER_SHOP_IDS", "REVIEWER_SAMPLE_SHOP_IDS"):
        monkeypatch.delenv(name, raising=False)
    rv.reset_caches()
    yield
    rv.reset_caches()


@pytest.fixture
async def world(session, tiktok):
    """The TikTok shop with identities in every place a payload names one."""
    shop = tiktok.shop
    shop.shop_name = SHOP_NAME
    shop.tiktok_shop_id = "7400000000000000001"
    await session.execute(
        update(PlatformItem)
        .where(PlatformItem.shop_id == shop.id, PlatformItem.item_id == "1002")
        .values(name=UNLISTED_NAME)
    )
    await session.execute(
        update(ShopeeOrderLine)
        .where(ShopeeOrderLine.shop_id == shop.id, ShopeeOrderLine.affiliate.is_(True))
        .values(kol_key=KOL_KEY, kol_handle=KOL_HANDLE, affiliate_channel="video")
    )
    await session.execute(
        update(ShopeeOrderLine)
        .where(ShopeeOrderLine.shop_id == shop.id)
        .values(voucher_code=VOUCHER_CODE)
    )
    await session.execute(
        update(PlatformItem)
        .where(PlatformItem.shop_id == shop.id, PlatformItem.seller_sku == "N1")
        .values(seller_sku=SKU)
    )
    await session.execute(
        update(ShopeeOrderLine)
        .where(ShopeeOrderLine.shop_id == shop.id, ShopeeOrderLine.sku == "N1")
        .values(sku=SKU, item_id=f"sku:{SKU}")
    )
    session.add(
        PlatformItem(
            shop_id=shop.id,
            platform="tiktok",
            item_id=ITEM,
            variation_id=VARIATION_ID,
            variation_name=VARIATION_NAME,
            extra={},
            source="api",
            source_rank=1,
            source_version="test",
            captured_at=utc_now_naive(),
            updated_at=utc_now_naive(),
        )
    )
    reviewer_id = await rv.make_reviewer(session)
    await session.commit()
    return tiktok, reviewer_id


async def _pin(session, monkeypatch, shop, mode: str) -> uuid.UUID:
    """Pins the shop and returns the ``X-Shop-Id`` the reviewer sends."""
    if mode == "sandbox":
        await TikTokCredentialRepo(session).create(
            shop.id,
            "sandbox-token",
            "sandbox-refresh",
            utc_now_naive() + timedelta(days=30),
            merchant_authorization_id="sandbox",
            capability=TikTokCapability.SANDBOX_WRITE.value,
            shop_cipher="cipher-sandbox",
            scopes="seller.product.basic",
        )
        await session.commit()
    monkeypatch.setenv("REVIEWER_SHOP_IDS", str(shop.id))
    rv.reset_caches()
    return shop.id if mode == "sandbox" else shop_alias_id(shop.id)


def _headers(reviewer_id: uuid.UUID, shop_header: uuid.UUID) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {rv.token(reviewer_id, platform='shopee')}",
        "X-Shop-Id": str(shop_header),
    }


@pytest.mark.parametrize("mode", ["sandbox", "masked"])
async def test_every_analytics_read_answers_a_tiktok_pin_and_writes_nothing(
    session, world, monkeypatch, mode
):
    seeded, reviewer_id = world
    header = await _pin(session, monkeypatch, seeded.shop, mode)
    before = await _snapshot(session, reviewer_id=reviewer_id)
    async with client_for(build_app(session)) as client:
        for route, extra in READS:
            path = f"{DEMO}/{route}"
            if mode == "masked" and ITEM in route:
                continue  # the masked pin only ever holds aliases: the next test
            if mode == "masked" and "product_id" in extra:
                continue
            response = await client.get(
                path, params={**PERIOD, **extra}, headers=_headers(reviewer_id, header)
            )
            assert response.status_code == 200, (mode, route, extra, response.text)
    after = await _snapshot(session, reviewer_id=reviewer_id)
    assert [n for n in before if before[n] != after[n]] == []


@pytest.mark.parametrize(("mode", "answer"), [("sandbox", 409), ("masked", 403)])
async def test_no_tiktok_pin_gets_an_excel_export(session, world, monkeypatch, mode, answer):
    seeded, reviewer_id = world
    header = await _pin(session, monkeypatch, seeded.shop, mode)
    async with client_for(build_app(session)) as client:
        for route in EXPORTS:
            response = await client.get(f"{DEMO}/{route}", headers=_headers(reviewer_id, header))
            assert response.status_code == answer, (mode, route, response.text)
            if mode == "masked":
                assert response.headers["x-juli-reviewer-denied"] == "read_only"
            else:
                assert response.json()["detail"]["code"] == "not_a_shopee_shop"


def _strings(value: Any, key: str = ""):
    if isinstance(value, dict):
        for k, v in value.items():
            yield f"{key}#key", str(k)
            yield from _strings(v, str(k))
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item, key)
    elif isinstance(value, str):
        yield key, value


async def test_a_masked_pin_never_sees_a_real_identity(session, world, monkeypatch):
    seeded, reviewer_id = world
    shop = seeded.shop
    header = await _pin(session, monkeypatch, shop, "masked")
    items = (
        await session.execute(select(PlatformItem.name).where(PlatformItem.shop_id == shop.id))
    ).scalars()
    secrets = {SHOP_NAME, "Zetamart", UNLISTED_NAME, "Quorvex", KOL_HANDLE, KOL_KEY, VOUCHER_CODE}
    secrets |= {name for name in items if name}
    programmes = {
        name
        for name in (
            await session.execute(
                select(PlatformPromotion.program_name).where(PlatformPromotion.shop_id == shop.id)
            )
        ).scalars()
        if name
    }
    assert programmes, "the fixture names its voucher programmes"
    secrets |= {str(shop.id), str(shop.tiktok_shop_id), SKU, CAMPAIGN_NAME, *programmes}
    secrets |= {VARIATION_ID, VARIATION_NAME}
    listed_variations = 0
    async with client_for(build_app(session)) as client:
        listed = await client.get(
            f"{DEMO}/channel-split/products",
            params=PERIOD,
            headers=_headers(reviewer_id, header),
        )
        aliases = [p["product_id"] for p in listed.json()["products"]]
        requests = [(r, e) for r, e in READS if ITEM not in r and "product_id" not in e]
        for alias in aliases:
            requests += [
                (f"products/{alias}", {}),
                (f"products/{alias}/kols", {}),
                ("channel-split", {"product_id": alias}),
                ("metric-view", {"metric": "gmv", "product_id": alias}),
            ]
        for route, extra in requests:
            response = await client.get(
                f"{DEMO}/{route}",
                params={**PERIOD, **extra},
                headers=_headers(reviewer_id, header),
            )
            assert response.status_code == 200, (route, extra, response.text)
            text = json.dumps(response.json(), ensure_ascii=False)
            found = sorted(s for s in secrets if s.casefold() in text.casefold())
            assert not found, (route, extra, found)
            for key, value in _strings(response.json()):
                if key in ("product_id", "item_id"):
                    assert not re.fullmatch(r"(sku:)?\w{2,}", value), (route, key, value)
            if route.startswith("products/") and not route.endswith("/kols"):
                listed_variations += len(response.json()["header"]["variations"])
    assert listed_variations, "the fixture lists a variation on a product page"


async def test_a_masked_pin_opens_a_product_by_its_alias_with_the_real_numbers(
    session, world, monkeypatch
):
    seeded, reviewer_id = world
    header = await _pin(session, monkeypatch, seeded.shop, "masked")
    async with client_for(build_app(session)) as client:
        headers = _headers(reviewer_id, header)
        listed = (
            await client.get(f"{DEMO}/channel-split/products", params=PERIOD, headers=headers)
        ).json()["products"]
        assert listed
        top = listed[0]
        alias = top["product_id"]
        assert alias.startswith("an-product-"), alias
        page = await client.get(f"{DEMO}/products/{alias}", params=PERIOD, headers=headers)
        assert page.status_code == 200, page.text
        assert page.json()["header"]["product_id"] == alias
        split = await client.get(
            f"{DEMO}/channel-split", params={**PERIOD, "product_id": alias}, headers=headers
        )
        assert split.json()["level"] == "product"
        organic = next(r for r in split.json()["rows"] if r["key"] == "organic")
        affiliate = next(r for r in split.json()["rows"] if r["key"] == "affiliate")
        assert (organic["gmv"] or 0) + (affiliate["gmv"] or 0) == top["gmv"] and top["gmv"]
        view = await client.get(
            f"{DEMO}/metric-view",
            params={**PERIOD, "metric": "gmv", "product_id": alias},
            headers=headers,
        )
        assert view.json()["total"]["now"] is not None, view.text
        # an alias that names no product of this shop is not found, never another product
        unknown = await client.get(
            f"{DEMO}/products/an-product-00000000", params=PERIOD, headers=headers
        )
        assert unknown.status_code == 404, unknown.text
