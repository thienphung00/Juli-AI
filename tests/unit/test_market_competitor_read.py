"""ETL-I2 (Connector 0.3.48): competitor reads -- shop type, brand, category path, pins.

Every value is synthetic. The ``session`` fixture is SQLite (no RLS, no roles): the real role
path (``juli_app`` + RLS + the 163 grant) is ``tests/integration/test_competitor_pins_pg.py``.

- A1 (D495, Q223, Q242): each listing row stores ``shop_type`` (``official`` / ``other``; NULL
  when the card had no ``seller_flag`` field) and ``brand`` in the 161 columns, the raw flag in
  ``extra.seller_flag``;
- A2 (D494, Q243): the card's category path (``global_cat``, root first) in
  ``extra.category_path``;
- A3 (Q224): a keyword with no prices stores ``median_price_page1`` NULL, not 0;
- A5 (D494, Q223, Q232): Ops pins or removes one competitor for one shop, flips it back, audited,
  ``operator`` only; ``competitor_overrides(shop)`` returns the pins and removals for t3;
- A6: migration 163 grants UPDATE (plus the UPDATE policy the grant needs) and reverses exactly.
"""

from __future__ import annotations

import importlib.util
import re
import sys
import uuid
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.features.market.models.market import ShopCompetitorPin
from juli_backend.features.market.repositories.competitor_pins import CompetitorPinsRepo
from juli_backend.models.market import MarketListingSnapshot
from juli_backend.models.ops import OpsAuditLog
from juli_backend.services.ingest import market
from juli_backend.services.ingest.gateway import IngestRejected
from tests.domains.market_forecast import test_shopee_market_search as _search
from tests.domains.market_forecast.test_shopee_market_search import _body, _card, _seed
from tests.support.migration_tail import deferred_tail_down_revision
from tests.unit.test_shopee_file_datasets import _ingest, _shop

gate_and_switch = _search.gate_and_switch  # autouse: rate gate + switch on

REPO = Path(__file__).resolve().parents[2]
VERSIONS = REPO / "backend/src/juli_backend/database/migrations/versions"
MIGRATION = VERSIONS / "163_etl_i2_pins_update.py"
DEFERRED = REPO / "backend/src/juli_backend/database/migrations/deferred/101_write_mode_backfill.py"
F_STRING = re.compile(r"""\bf["']""")
PIN_ROUTE = "/v1/ops/shops/{shop}/competitor-pins"


async def _listings(session) -> dict[int, MarketListingSnapshot]:
    stmt = select(MarketListingSnapshot).execution_options(populate_existing=True)
    return {c.pos: c for c in (await session.execute(stmt)).scalars()}


# =========================================================================== A1 / A2: the mapping


async def test_shop_type_brand_raw_flag_and_category_path_land_on_the_listing_row(session):
    shop = await _shop(session)
    await _seed(session, shop)
    rows = [
        _card(
            1,
            100_000,
            shop_type="official",
            seller_flag="OFFICIAL_SHOP",
            brand="Thương hiệu Mẫu A",
            category_path=["100001", "100011", "100111"],
        ),
        _card(2, 110_000, shop_type="other", seller_flag="PREFERRED_PLUS", brand="Brand Mẫu B"),
        _card(3, 120_000, shop_type="other"),  # Shopee stated no label: other, no raw flag
        _card(4, 130_000),  # no seller_flag field on the card: unknown
    ]
    await _ingest(session, shop, "market_search", _body(rows))
    by_pos = await _listings(session)
    assert [(by_pos[p].shop_type, by_pos[p].brand) for p in (1, 2, 3, 4)] == [
        ("official", "Thương hiệu Mẫu A"),
        ("other", "Brand Mẫu B"),
        ("other", None),
        (None, None),
    ]
    assert by_pos[1].extra["seller_flag"] == "OFFICIAL_SHOP"
    assert by_pos[1].extra["category_path"] == ["100001", "100011", "100111"]
    assert by_pos[2].extra["seller_flag"] == "PREFERRED_PLUS"
    for pos in (3, 4):
        assert "seller_flag" not in by_pos[pos].extra
        assert "category_path" not in by_pos[pos].extra


async def test_a_card_with_no_badge_or_brand_is_stored_not_refused(session):
    """G-NOBLOCK: the new fields are optional; an older Connector's post is accepted as before."""
    shop = await _shop(session)
    await _seed(session, shop)
    result = await _ingest(session, shop, "market_search", _body([_card(1, 1000)]))
    assert result.rows == 1
    (row,) = (await _listings(session)).values()
    assert (row.shop_type, row.brand) == (None, None)


@pytest.mark.parametrize(
    "bad",
    [
        {"shop_type": "distributor"},  # Q242: no distributor in W4
        {"shop_type": "Official"},
        {"seller_flag": "official shop"},
        {"seller_flag": "X" * 40},
        {"shop_type": "other", "seller_flag": "OFFICIAL_SHOP"},  # contradicts the flag
        {"shop_type": "official", "seller_flag": "PREFERRED"},
        {"seller_flag": "PREMIUM"},  # a raw flag without its shop type
        {"brand": "B" * 201},
        {"category_path": ["100001", "x"]},
        {"category_path": []},
        {"category_path": [str(i) for i in range(9)]},
    ],
)
async def test_the_row_model_refuses_a_bad_shop_type_flag_brand_or_path(session, bad):
    shop = await _shop(session)
    await _seed(session, shop)
    with pytest.raises(IngestRejected):
        await _ingest(session, shop, "market_search", _body([_card(1, 1000, **bad)]))
    assert (await session.execute(select(MarketListingSnapshot))).first() is None


async def test_a_repost_without_the_new_fields_never_clears_stored_ones(session):
    shop = await _shop(session)
    await _seed(session, shop)
    full = _card(1, 1000, shop_type="official", seller_flag="OFFICIAL_SHOP", brand="Brand Mẫu B")
    await _ingest(session, shop, "market_search", _body([full]))
    # the same card key and capture time, from a Connector that states neither
    await _ingest(session, shop, "market_search", _body([_card(1, 1001)]))
    (row,) = (await _listings(session)).values()
    assert row.price == Decimal("1001")
    assert (row.shop_type, row.brand) == ("official", "Brand Mẫu B")


# =========================================================================== A3: Q224


def _summary_card(price: Any, **over: Any) -> SimpleNamespace:
    base = {
        "keyword": "k",
        "sort": "relevancy",
        "page": 1,
        "pos": 1,
        "is_ad": False,
        "price": price,
        "price_before_discount": None,
        "discount_pct": None,
        "sold_monthly": None,
        "shop_id": "1",
        "category": None,
    }
    return SimpleNamespace(**{**base, **over})


def test_q224_a_keyword_with_no_prices_stores_a_null_median_not_zero():
    from datetime import date

    (summary,) = market.keyword_summaries(
        [_summary_card(None, pos=1), _summary_card(None, pos=2)], date(2026, 12, 23)
    )
    assert summary["median_price_page1"] is None
    assert summary["n_cards"] == 2
    assert summary["share_discounted"] == Decimal("0")


def test_q224_a_real_price_still_gives_its_median():
    from datetime import date

    (summary,) = market.keyword_summaries(
        [_summary_card(Decimal("1000"), pos=1), _summary_card(None, pos=2)], date(2026, 12, 23)
    )
    assert summary["median_price_page1"] == Decimal("1000")


# =========================================================================== A5: pins repository


async def test_the_repository_pins_removes_flips_and_reads_overrides_for_one_shop(session):
    shop = await _shop(session)
    other = await _shop(session)
    repo = CompetitorPinsRepo(session)
    staff = uuid.uuid4()
    first = await repo.set_action(
        shop_id=shop.id,
        platform="shopee",
        platform_shop_id="1000001",
        platform_item_id=None,
        action="pin",
        set_by=staff,
    )
    await repo.set_action(
        shop_id=shop.id,
        platform="shopee",
        platform_shop_id="1000002",
        platform_item_id="2000000002",
        action="remove",
        set_by=staff,
    )
    await repo.set_action(
        shop_id=other.id,
        platform="shopee",
        platform_shop_id="1000003",
        platform_item_id=None,
        action="pin",
        set_by=staff,
    )
    # the same competitor again flips the one row in place (ON CONFLICT on the 161 index)
    flipped = await repo.set_action(
        shop_id=shop.id,
        platform="shopee",
        platform_shop_id="1000001",
        platform_item_id=None,
        action="remove",
        set_by=staff,
    )
    assert flipped.id == first.id and flipped.action == "remove"
    back = await repo.set_action(
        shop_id=shop.id,
        platform="shopee",
        platform_shop_id="1000001",
        platform_item_id=None,
        action="pin",
        set_by=staff,
    )
    assert back.id == first.id and back.action == "pin"

    overrides = await repo.competitor_overrides(shop.id)
    assert [(p.platform_shop_id, p.platform_item_id) for p in overrides.pins] == [("1000001", None)]
    assert [(p.platform_shop_id, p.platform_item_id) for p in overrides.removals] == [
        ("1000002", "2000000002")
    ]
    count = (await session.execute(select(ShopCompetitorPin))).scalars().all()
    assert len(count) == 3
    assert [p.platform_shop_id for p in (await repo.competitor_overrides(other.id)).pins] == [
        "1000003"
    ]


async def test_a_whole_shop_and_one_of_its_items_are_two_separate_entries(session):
    shop = await _shop(session)
    repo = CompetitorPinsRepo(session)
    kwargs = {"shop_id": shop.id, "platform": "shopee", "platform_shop_id": "1000001"}
    await repo.set_action(**kwargs, platform_item_id=None, action="pin", set_by=None)
    await repo.set_action(**kwargs, platform_item_id="2000000001", action="remove", set_by=None)
    overrides = await repo.competitor_overrides(shop.id)
    assert [(p.platform_item_id) for p in overrides.pins] == [None]
    assert [(p.platform_item_id) for p in overrides.removals] == ["2000000001"]


# =========================================================================== A5: the Ops route


async def _ops_client(session, monkeypatch, role):
    from juli_backend.api.routes.ops import get_ops_user
    from juli_backend.core.security import get_current_user
    from juli_backend.models.ops import OpsStaff
    from tests.support.api import build_app
    from tests.support.builders import make_user

    monkeypatch.setenv("OPS_CF_ACCESS_BYPASS", "1")
    monkeypatch.setenv("ENVIRONMENT", "development")
    email = f"{role}-{uuid.uuid4().hex[:6]}@app-juli.com"
    user = await make_user(session, email=email)
    staff = OpsStaff(id=uuid.uuid4(), email=email, role=role, active=True)
    session.add(staff)
    await session.flush()
    app = build_app(session)

    async def current():
        await session.refresh(user)
        return user

    app.dependency_overrides[get_current_user] = current
    app.dependency_overrides[get_ops_user] = current
    return app, staff


async def test_an_operator_pins_removes_and_undoes_and_every_write_is_audited(session, monkeypatch):
    from tests.support.api import client_for

    shop = await _shop(session)
    app, staff = await _ops_client(session, monkeypatch, "operator")
    url = PIN_ROUTE.format(shop=shop.id)
    async with client_for(app) as client:
        pinned = await client.put(url, json={"platform_shop_id": "1000001", "action": "pin"})
        removed = await client.put(
            url,
            json={
                "platform_shop_id": "1000002",
                "platform_item_id": "2000000002",
                "action": "remove",
            },
        )
        # undo the pin: the same competitor flipped back in place
        undone = await client.put(url, json={"platform_shop_id": "1000001", "action": "remove"})
        listed = await client.get(url)
    app.dependency_overrides.clear()

    assert pinned.status_code == 200, pinned.text
    assert pinned.json()["pin"]["action"] == "pin" and pinned.json()["before"] is None
    assert removed.status_code == 200, removed.text
    assert undone.status_code == 200, undone.text
    assert undone.json()["before"] == "pin" and undone.json()["pin"]["action"] == "remove"
    assert undone.json()["pin"]["id"] == pinned.json()["pin"]["id"]
    body = listed.json()
    assert body["pins"] == []
    assert sorted((r["platform_shop_id"], r["platform_item_id"]) for r in body["removals"]) == [
        ("1000001", None),
        ("1000002", "2000000002"),
    ]
    stored = (await session.scalars(select(ShopCompetitorPin))).all()
    assert {p.set_by for p in stored} == {staff.id}
    audits = (
        await session.scalars(select(OpsAuditLog).where(OpsAuditLog.action == "competitor_pin_set"))
    ).all()
    assert len(audits) == 3
    assert all(a.shop_id == shop.id for a in audits)
    assert {(a.after["platform_shop_id"], a.after["action"]) for a in audits} == {
        ("1000001", "pin"),
        ("1000002", "remove"),
        ("1000001", "remove"),
    }


@pytest.mark.parametrize(
    "bad",
    [
        {"platform_shop_id": "abc", "action": "pin"},
        {"platform_shop_id": "1000001", "action": "keep"},
        {"platform_shop_id": "1000001", "platform_item_id": "x1", "action": "pin"},
        {"platform_shop_id": "1000001", "action": "pin", "shop_id": str(uuid.uuid4())},
        {"action": "pin"},
    ],
)
async def test_a_bad_pin_body_is_refused_and_writes_nothing(session, monkeypatch, bad):
    from tests.support.api import client_for

    shop = await _shop(session)
    app, _ = await _ops_client(session, monkeypatch, "operator")
    async with client_for(app) as client:
        response = await client.put(PIN_ROUTE.format(shop=shop.id), json=bad)
    app.dependency_overrides.clear()
    assert response.status_code == 422
    assert (await session.execute(select(ShopCompetitorPin))).first() is None


async def test_a_viewer_can_read_but_cannot_pin(session, monkeypatch):
    from tests.support.api import client_for

    shop = await _shop(session)
    app, _ = await _ops_client(session, monkeypatch, "viewer")
    url = PIN_ROUTE.format(shop=shop.id)
    async with client_for(app) as client:
        refused = await client.put(url, json={"platform_shop_id": "1000001", "action": "pin"})
        listed = await client.get(url)
    app.dependency_overrides.clear()
    assert refused.status_code == 403
    assert listed.status_code == 200 and listed.json() == {"pins": [], "removals": []}
    assert (await session.execute(select(ShopCompetitorPin))).first() is None


async def test_an_unknown_shop_is_404(session, monkeypatch):
    from tests.support.api import client_for

    app, _ = await _ops_client(session, monkeypatch, "operator")
    async with client_for(app) as client:
        response = await client.put(
            PIN_ROUTE.format(shop=uuid.uuid4()),
            json={"platform_shop_id": "1000001", "action": "pin"},
        )
    app.dependency_overrides.clear()
    assert response.status_code == 404


# =========================================================================== A6: migration 163


def _module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sql(part: str) -> str:
    body = MIGRATION.read_text("utf-8").split(f"def {part}")[1]
    if part == "upgrade":
        body = body.split("def downgrade")[0]
    return " ".join(body.split())


def test_163_chains_on_161_and_the_deferred_tail_follows_it():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module(MIGRATION, "m163")
    assert mig.revision == "163_etl_i2_pins_update" and len(mig.revision) <= 32
    assert mig.down_revision == "161_etl_i1_market_raw"
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert deferred_tail_down_revision() in DEFERRED.read_text("utf-8")


def test_163_sql_is_literal_and_only_grants_update_with_its_policy():
    assert F_STRING.search(MIGRATION.read_text("utf-8")) is None
    up = _sql("upgrade")
    assert "GRANT UPDATE ON public.shop_competitor_pins TO juli_app" in up
    assert "CREATE POLICY shop_competitor_pins_update_public ON public.shop_competitor_pins" in up
    assert "FOR UPDATE USING (shop_id = app_current_shop_id())" in up
    assert "WITH CHECK (shop_id = app_current_shop_id())" in up
    for verb in ("DELETE", "INSERT", "DROP ", "ALTER TABLE", "juli_ops"):
        assert verb not in up, verb


def test_163_downgrade_reverses_exactly_the_grant_and_the_policy():
    down = _sql("downgrade")
    assert "REVOKE UPDATE ON public.shop_competitor_pins FROM juli_app" in down
    assert "DROP POLICY IF EXISTS shop_competitor_pins_update_public ON" in down
    assert "REVOKE ALL" not in down and "DROP TABLE" not in down


def test_the_additive_gate_accepts_163():
    sys.path.insert(0, str(REPO / "infra/scripts"))
    from migration_additive_gate import evaluate_migration_paths

    result = evaluate_migration_paths([MIGRATION])
    assert [finding.render() for finding in result.findings] == []
    assert result.accepted is True


def test_the_update_call_site_is_registered():
    from tests.unit.test_juli_app_grants_cover_mutations import GRANT_REQUIRED

    sites = [
        s for s in GRANT_REQUIRED if (s.table, s.privilege) == ("shop_competitor_pins", "UPDATE")
    ]
    assert len(sites) == 1
    assert sites[0].path.endswith("features/market/repositories/competitor_pins.py")
