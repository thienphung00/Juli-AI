"""B4 (owner 30/11): an applied ads card's Thực tế vs Dự kiến (``running.build_ads_actual``,
stored on its change set as ``result["ads_actual"]``, one entry per ads card) reaches the
measurement API on that card, and only on that card."""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import update

from juli_backend.models.card_events import EVENT_EXECUTED, EVENT_VERIFIED
from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.models.shopee_plans import ShopRecoChangeSet
from juli_backend.services.shopee_recommendations import execution_state as es
from juli_backend.services.shopee_recommendations import service
from tests.support.api import authenticate, build_app, client_for
from tests.unit import test_p100_execution_state as p100
from tests.unit.test_shopee_reco_routes import NOW

shop = p100.shop
T0 = p100.T0


def _ads_actual(card_id: str) -> dict:
    metric = {
        "thuc_te": 120_000.0,
        "du_kien": 100_000.0,
        "delta": 20_000.0,
        "days_measured": 4,
        "days": 7,
    }
    return {
        "kind": "ads",
        "card_id": card_id,
        "campaign_key": "c1",
        "metrics": {k: dict(metric) for k in ("spend", "orders", "gmv", "cpa", "profit")},
        "profit_per_order": 50_000.0,
        "profit_per_order_basis": "stored",
        "days_measured": 4,
        "days": 7,
        "label": "Đã đo 4/7 ngày",
        "final": False,
        "from": "2026-11-12",
        "to": "2026-11-15",
    }


async def _change_set(session, shop_id, card_ids: list[str], result: dict) -> None:
    session.add(
        ShopRecoChangeSet(
            id=uuid.uuid4(),
            shop_id=shop_id,
            scope="product",
            product_id="1001",
            executed_on=T0.date(),
            started_at=T0,
            card_ids=card_ids,
            window_days=7,
            window_source="auto",
            status="measuring",
            with_shop_wide=False,
            predicted={},
            result=result,
            created_at=T0,
            updated_at=T0,
        )
    )
    await session.flush()


async def test_measurement_states_gives_each_card_its_own_ads_actual_and_none_to_others(
    session, shop
):
    seeded, _ids = shop
    ads_card, other_card = str(uuid.uuid4()), str(uuid.uuid4())
    await _change_set(
        session, seeded.shop_id, [ads_card, other_card], {"ads_actual": [_ads_actual(ads_card)]}
    )
    out = await service.measurement_states(
        session, seeded.shop_id, [uuid.UUID(ads_card), uuid.UUID(other_card)]
    )
    assert out[ads_card]["ads_actual"]["card_id"] == ads_card
    assert out[ads_card]["ads_actual"]["metrics"]["gmv"]["thuc_te"] == 120_000.0
    assert out[other_card]["ads_actual"] is None


async def test_a_set_without_ads_actual_gives_none(session, shop):
    seeded, _ids = shop
    card = str(uuid.uuid4())
    await _change_set(session, seeded.shop_id, [card], {"state": "running"})
    out = await service.measurement_states(session, seeded.shop_id, [uuid.UUID(card)])
    assert out[card]["ads_actual"] is None


async def _measured_card(session, seeded, card_id) -> None:
    await p100._approve(session, seeded, card_id)
    await p100._event(
        session,
        seeded.shop_id,
        card_id,
        EVENT_EXECUTED,
        T0,
        {"change": {"change_kind": "roas_target"}},
    )
    await p100._event(session, seeded.shop_id, card_id, EVENT_VERIFIED, T0 + timedelta(hours=4), {})
    await session.commit()
    await session.execute(
        update(ShopProposal).where(ShopProposal.id == card_id).values(status="executed")
    )
    await session.commit()


async def test_the_measurement_row_and_the_api_carry_the_cards_ads_actual(session, shop):
    seeded, ids = shop
    await _measured_card(session, seeded, ids[1])
    await _change_set(
        session, seeded.shop_id, [str(ids[1])], {"ads_actual": [_ads_actual(str(ids[1]))]}
    )
    await session.commit()

    out = await es.measurement_states(session, seeded.shop_id, now=NOW)
    (row,) = [c for c in out["cards"] if c["card_id"] == str(ids[1])]
    assert row["ads_actual"]["metrics"]["profit"]["du_kien"] == 100_000.0
    assert row["ads_actual"]["profit_per_order_basis"] == "stored"

    app = build_app(session)
    authenticate(app, user=seeded.user, shop=seeded.shop)
    async with client_for(app) as client:
        r = await client.get("/v1/demo/shopee/recommendations/measurements")
        assert r.status_code == 200
        body = r.json()
        body = body.get("data", body)
    app.dependency_overrides.clear()
    (api_row,) = [c for c in body["cards"] if c["card_id"] == str(ids[1])]
    assert api_row["ads_actual"]["label"] == "Đã đo 4/7 ngày"
    assert set(api_row["ads_actual"]["metrics"]) == {"spend", "orders", "gmv", "cpa", "profit"}
