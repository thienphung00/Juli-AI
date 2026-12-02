"""batch-1201-c A3 (C10, owner D8 (a)): keyword seeds get roles by fixed rules, no model call,
and the market search serves keywords with no manual step; the server switch is on by default
(owner 21/11). Synthetic values only (SQLite)."""

from __future__ import annotations

import uuid
from datetime import datetime

import pytest
from sqlalchemy import select

from juli_backend.models.shop_keywords import ShopKeywordSeed
from juli_backend.services.ingest import market
from juli_backend.services.shop_keywords import roles
from tests.support.api import client_for
from tests.unit.test_ingest_gateway import _paired_client, _shopee_tenant

NOW = datetime(2026, 12, 1, 3, 0)


def _seed(shop_id, keyword: str, pattern: str, items: list[str], **over) -> ShopKeywordSeed:
    return ShopKeywordSeed(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        keyword=keyword,
        pattern=pattern,
        item_ids=items,
        enabled=over.get("enabled", True),
        role=over.get("role"),
        item_scope=over.get("item_scope"),
        created_at=NOW,
        updated_at=NOW,
    )


@pytest.fixture(autouse=True)
def switch_default(monkeypatch):
    monkeypatch.delenv(market.ENV_FLAG, raising=False)
    monkeypatch.delenv(market.ENV_SHOPS, raising=False)
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")


def test_brand_seeds_are_brand_core_is_capped_at_five_per_product_and_set_roles_stay():
    shop = uuid.uuid4()
    seeds = [
        _seed(shop, "mẫu găng tay", "brand_type", ["1"]),
        _seed(shop, "găng tay cao su", "type_material", ["1", "2"]),
        _seed(shop, "găng tay nitrile", "type_material", ["1"]),
        _seed(shop, "găng tay y tế", "type_function", ["1"]),
        _seed(shop, "găng tay size m", "type_size", ["1"]),
        _seed(shop, "găng tay dày", "common_phrase", ["1"]),
        _seed(shop, "găng tay mỏng", "common_phrase", ["1"]),
        _seed(shop, "găng tay đen", "common_phrase", ["2"]),
        _seed(shop, "găng tay ops", "common_phrase", ["1"], role="loai_tru"),
        _seed(shop, "găng tay tắt", "type_function_material", ["1"], enabled=False),
        _seed(shop, "găng tay sẵn", "type_function", ["2"], role="chinh", item_scope="2"),
    ]
    changed = roles.assign(seeds)
    got = {s.keyword: s.role for s in seeds}
    assert got["mẫu găng tay"] == "thuong_hieu"
    core_1 = [s.keyword for s in seeds if s.role == "chinh" and "1" in s.item_ids]
    assert len(core_1) == roles.MAX_CORE
    # decomposer priority: type_function_material < type_function < type_material < ...
    assert got["găng tay y tế"] == "chinh" and got["găng tay cao su"] == "chinh"
    assert got["găng tay mỏng"] == "phu"  # product 1 already has five core keywords
    assert got["găng tay đen"] == "chinh"  # product 2: one set by hand + cao su + this
    assert got["găng tay ops"] == "loai_tru" and got["găng tay sẵn"] == "chinh"  # never changed
    assert got["găng tay tắt"] is None  # disabled: no role
    assert all(s.role is not None for s in changed) and len(changed) == 8
    assert roles.assign(seeds) == []  # nothing left to set
    assert "loai_tru" not in {s.role for s in changed}


async def test_the_market_keywords_are_served_with_no_manual_role_step(session):
    user, shop = await _shopee_tenant(session)
    session.add_all(
        [
            _seed(shop.id, "găng tay cao su", "type_material", ["1001"]),
            _seed(shop.id, "mẫu găng tay", "brand_type", ["1001"]),
            _seed(shop.id, "găng tay bếp", "type_function", ["1002"], enabled=False),
        ]
    )
    await session.commit()
    app, code = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        paired = await ext.post("/v1/ingest/pair", json={"code": code, "platform": "shopee"})
        # batch-1201-c M1: the version header is new here; a request that names none, or one below
        # 0.3.38, now gets no keyword
        auth = {
            "Authorization": f"Bearer {paired.json()['token']}",
            "X-Connector-Version": "0.3.38",
        }
        res = await ext.get("/v1/ingest/market/keywords", headers=auth)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["enabled"] is True  # on by default (owner 21/11)
    assert body["products"] == [
        {"item_id": "1001", "keywords": ["găng tay cao su", "mẫu găng tay"]}
    ]
    assert body["due_keywords"] == ["găng tay cao su", "mẫu găng tay"]
    stored = {
        s.keyword: s.role
        for s in (
            await session.execute(
                select(ShopKeywordSeed)
                .where(ShopKeywordSeed.shop_id == shop.id)
                .execution_options(populate_existing=True)
            )
        ).scalars()
    }
    # fix1 (F7): the GET is a read path and writes nothing (this assertion pinned the roles being
    # stored by it); the roles are stored by an accepted market post or by seed generation
    assert stored == {"găng tay cao su": None, "mẫu găng tay": None, "găng tay bếp": None}


@pytest.mark.parametrize(("value", "on"), [(None, True), ("1", True), ("0", False), ("off", False)])
def test_the_server_switch_is_on_unless_turned_off(monkeypatch, value, on):
    if value is not None:
        monkeypatch.setenv(market.ENV_FLAG, value)
    assert market.enabled(uuid.uuid4()) is on


async def test_generating_seeds_gives_them_roles(session, monkeypatch):
    from juli_backend.services.shop_keywords import seeds as seed_service
    from juli_backend.services.shop_keywords.decompose import Candidate

    _user, shop = await _shopee_tenant(session)
    monkeypatch.setattr(
        seed_service,
        "decompose",
        lambda titles, brand=None: [Candidate("găng tay cao su", "type_material", ("1001",))],
    )
    monkeypatch.setattr(seed_service, "shop_titles", _titles)
    result = await seed_service.generate(
        session, shop.id, "shopee", brand=None, staff_id=None, now=NOW, client=None
    )
    assert result.created == 1
    (stored,) = (
        await session.execute(select(ShopKeywordSeed).where(ShopKeywordSeed.shop_id == shop.id))
    ).scalars()
    assert stored.role == "chinh"


async def _titles(session, shop_id, platform):
    from juli_backend.services.shop_keywords.decompose import Title

    return [Title("1001", "Găng tay cao su")]
