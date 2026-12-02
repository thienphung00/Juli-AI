"""F12 / F13 / F5 (Chat side), batch f: a Dịch vụ hiển thị Sản phẩm draft Chat makes is the
builder's own setup -- the same env (the builder's window anchor, the real clock), the same
``integrate.ads_result``, the same "—" and refusals, the one old-data rule ("Đơn hàng đến dd/mm":
day 2 not stale, day 3 stale). Synthetic shop only (invented figures)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import Any

import pytest

from juli_backend.services.analytics_agent.cards_service import ServiceCardEngine
from juli_backend.services.shopee_builder import ads_builder
from juli_backend.services.shopee_builder.specs_p98 import AdsRequest, AdsSetup
from tests.support.shopee_reco import AS_OF, seed_reco_shop

ITEM = "1001"
START = AS_OF + timedelta(days=3)
END = START + timedelta(days=6)


@pytest.fixture
async def shop(session):
    seeded = await seed_reco_shop(session)
    await session.commit()
    return seeded.shop_id


def _engine(session: Any, sid: Any, today: date) -> ServiceCardEngine:
    @asynccontextmanager
    async def factory() -> AsyncIterator[Any]:
        yield session

    return ServiceCardEngine(factory, sid, now=lambda: _at(today))


def _at(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 3)


def _spec(**kw: Any) -> dict[str, Any]:
    return {
        "kind": "ads_new",
        "campaign": "single",
        "item_ids": [ITEM],
        "daily_budget": 150_000,
        "roas_target": None,
        "start": START.isoformat(),
        "end": END.isoformat(),
        **kw,
    }


async def _builder(session: Any, sid: Any, today: date, **kw: Any) -> dict[str, Any]:
    setup = AdsSetup(
        campaign="single",
        item_ids=[ITEM],
        daily_budget=kw.get("daily_budget", 150_000),
        roas=kw.get("roas", {"mode": "system"}),
        start_date=START,
        end_date=END,
    )
    out = await ads_builder.build(session, sid, AdsRequest(setups=[setup]), now=_at(today))
    return dict(out["setups"][0])


def _same(a: Any) -> Any:
    return json.loads(json.dumps(a, default=str, ensure_ascii=False))


@pytest.mark.parametrize(
    ("budget", "roas"),
    [(150_000, None), (400_000, None), (150_000, 6.0)],
)
async def test_f13_chat_draft_forecast_is_the_builders_for_the_same_request(
    session, shop, budget, roas
):
    today = AS_OF + timedelta(days=1)
    # Chat's own as_of (yesterday by the VN clock) is not the builder's anchor: the ads draft
    # reads the builder's window whatever Chat passes
    built = await _engine(session, shop, today).build_custom(
        _spec(daily_budget=budget, roas_target=roas), AS_OF + timedelta(days=5)
    )
    assert built["ok"], built
    assert built["kind"] == "ads_new_campaign"
    version = built["card"]["versions"][0]
    block = version["result"]
    want = await _builder(
        session,
        shop,
        today,
        daily_budget=budget,
        roas={"mode": "custom", "target": roas} if roas else {"mode": "system"},
    )
    # the same OptionResult, figure for figure, and "—" exactly where the builder has none
    assert _same(block["option"]) == _same(want["result"])
    if want["result"] is None:
        assert block["estimable"] is False
        assert block["reason"] == (want["result_refusal"] or {}).get("code")
    # the card's own dates are the request's dates
    assert block["own"]["dates"] in (
        None,
        {"from": START.isoformat(), "to": END.isoformat(), "days": 7},
    )
    assert block["start"] == START.isoformat()
    assert version["inputs"]["start"] == START.isoformat()
    assert version["inputs"]["end"] == END.isoformat()
    if roas is None:
        assert version["inputs"]["roas_target"] is None  # Shopee-optimised unless said
    else:
        assert version["inputs"]["roas_target"] == roas


def _reason(block: dict[str, Any]) -> tuple[str | None, str | None]:
    fc = block.get("forecast") or {}
    return fc.get("reason_code"), fc.get("reason_text")


async def test_f5_day_two_is_not_old_data_in_chat_or_builder(session, shop):
    today = AS_OF + timedelta(days=2)
    built = await _engine(session, shop, today).build_custom(_spec(), AS_OF)
    block = built["card"]["versions"][0]["result"]
    code, text = _reason(block)
    assert code not in ("data_stale", "traffic_stale"), (code, text)
    want = await _builder(session, shop, today)
    assert (want["result_refusal"] or {}).get("code") not in ("data_stale", "traffic_stale")
    assert (want["result"] or {}).get("reason_code") == code  # the same blocking reason


async def test_f5_day_three_is_old_data_said_with_its_day_in_chat_as_in_the_builder(session, shop):
    today = AS_OF + timedelta(days=3)
    built = await _engine(session, shop, today).build_custom(_spec(), AS_OF)
    block = built["card"]["versions"][0]["result"]
    code, text = _reason(block)
    assert block["estimable"] is False
    assert code == "data_stale"
    assert text == f"Đơn hàng đến {AS_OF:%d/%m}"
    want = await _builder(session, shop, today)
    said = (want["result_refusal"] or {}).get("message") or (want["result"] or {}).get(
        "reason_text"
    )
    assert said == text


async def test_f5_other_chat_cards_judge_old_data_on_the_real_clock(session, shop):
    """engine_card (every other kind) loads its env with the real clock, not as_of 12:00."""
    eng = _engine(session, shop, AS_OF + timedelta(days=3))
    env, _ = await eng._env(AS_OF)
    assert env is not None and env.today == AS_OF + timedelta(days=3)


async def test_f13_an_estimable_forecast_is_the_builders_figure_for_figure(session, monkeypatch):
    """The same request with figures (the synthetic shop has no click rows: the product's own
    conversion is set alike for both paths, 40 orders on 400 clicks): Chat's draft holds the
    builder's orders, GMV, profit and cost."""
    from dataclasses import replace
    from decimal import Decimal

    from juli_backend.services.shopee_analytics.forecast_base import OwnConversion
    from juli_backend.services.shopee_builder.engine_families import integrate

    real = integrate.own_products

    def own(env: Any, item_ids: Any) -> Any:
        conv = OwnConversion(30, 7, Decimal(40), Decimal(400), Decimal(4_000_000))
        return {k: replace(v, conversion=conv) for k, v in real(env, item_ids).items()}

    monkeypatch.setattr(integrate, "own_products", own)
    seeded = await seed_reco_shop(session, traffic_days=True)
    await session.commit()
    sid, today = seeded.shop_id, AS_OF + timedelta(days=1)
    item = "1002"
    built = await _engine(session, sid, today).build_custom(_spec(item_ids=[item]), AS_OF)
    block = built["card"]["versions"][0]["result"]
    setup = AdsSetup(
        campaign="single", item_ids=[item], daily_budget=150_000, start_date=START, end_date=END
    )
    out = await ads_builder.build(session, sid, AdsRequest(setups=[setup]), now=_at(today))
    want = out["setups"][0]["result"]
    assert want is not None and want["estimable"], want
    assert _same(block["option"]) == _same(want)
    assert block["estimable"] is True
    fc = block["forecast"]["metrics"]
    assert fc["orders"]["delta"] is not None and fc["gmv"]["delta"] is not None


def test_f5_a_refused_version_says_old_data_with_its_day(monkeypatch):
    """A version refused for old data stores its code only; Chat says it with its day."""
    from juli_backend.services.analytics_agent import cards_service
    from juli_backend.services.shopee_analytics.forecast_base import StaleMarker
    from juli_backend.services.shopee_recommendations import loader

    monkeypatch.setattr(loader, "forecast_stale", lambda env: StaleMarker("orders", AS_OF))
    undated = {"reason_code": "data_stale", "reason_text": "Đơn hàng chưa đủ mới để dự báo."}
    other = {"reason_code": "ads_no_clicks", "reason_text": "x"}
    card = {
        "forecast": dict(undated),
        "versions": [
            {"result": {"forecast": dict(undated)}},
            {"result": {"forecast": dict(other)}},
        ],
    }
    cards_service.dated_stale(card, object())
    assert card["forecast"]["reason_text"] == f"Đơn hàng đến {AS_OF:%d/%m}"
    assert card["versions"][0]["result"]["forecast"]["reason_text"] == f"Đơn hàng đến {AS_OF:%d/%m}"
    assert card["versions"][1]["result"]["forecast"] == other


async def test_f12_the_sent_ads_draft_keeps_the_builders_setup_and_its_forecast(
    session, monkeypatch
):
    """Gửi: the seller's approval in the card makes the same card "Chọn" saves -- the version
    carries the builder's spec, so Đề xuất reads the same new-campaign forecast, never "no spec"."""
    import uuid as _uuid
    from dataclasses import replace
    from decimal import Decimal

    from sqlalchemy import select

    from juli_backend.models.agent_chat import AgentCardDraft
    from juli_backend.services.juli_agent_api import send_card
    from juli_backend.services.shopee_analytics.forecast_base import OwnConversion
    from juli_backend.services.shopee_builder.engine_families import integrate
    from juli_backend.services.shopee_recommendations import store
    from tests.unit.juli_agent_api.test_juli_agent_send_card import _seed_draft

    real = integrate.own_products

    def own(env: Any, item_ids: Any) -> Any:
        conv = OwnConversion(30, 7, Decimal(40), Decimal(400), Decimal(4_000_000))
        return {k: replace(v, conversion=conv) for k, v in real(env, item_ids).items()}

    monkeypatch.setattr(integrate, "own_products", own)
    seeded = await seed_reco_shop(session, traffic_days=True)
    await session.commit()
    sid, user, today, item = seeded.shop_id, seeded.user.id, AS_OF + timedelta(days=1), "1002"
    built = await _engine(session, sid, today).build_custom(_spec(item_ids=[item]), AS_OF)
    drafted = built["card"]["versions"][0]["result"]
    assert drafted["estimable"]
    ref = await _seed_draft(session, sid, user)
    row = await session.scalar(select(AgentCardDraft).where(AgentCardDraft.draft_ref == ref))
    assert row is not None
    row.card = {
        "draft_ref": ref,
        "kind": "ads_new_campaign",
        "item_id": item,
        "recommended": built["card"]["versions"][0]["label"],
        "engine_card": built["card"],
    }
    await session.commit()
    out = await send_card(
        session,
        shop_id=sid,
        user_id=user,
        draft_ref=ref,
        version_label=None,
        now=_at(today),
        acknowledge_breaches=True,
    )
    await session.commit()
    card = await store.card_payload(session, sid, _uuid.UUID(out["card_id"]))
    assert card["change_kind"] == "ads_new_campaign"
    sent = card["versions"][0]["result"]
    assert sent["reason"] != "no_spec" and sent["estimable"], sent.get("reason")
    assert _same(sent["option"]) == _same(drafted["option"])
    # the stored row, read the way ``ServiceData.open_cards`` reads it, is found as an open
    # campaign of that product (the coarse kind is "ads"; the card's own kind is change_after's)
    from juli_backend.models.shop_proposals import ShopProposal
    from juli_backend.services.analytics_agent.create_card import _open_campaign

    p = await session.get(ShopProposal, _uuid.UUID(out["card_id"]))
    assert p is not None and p.kind == "ads" and p.item_id == item
    row = {
        "kind": p.kind,
        "change_kind": p.change_after["change_kind"],
        "item_id": p.item_id,
        "status": p.status,
        "change_after": json.dumps(p.change_after),
        "code": p.code,
    }
    assert row["change_kind"] == "ads_new_campaign" and item in p.change_after["items"]
    hit = _open_campaign([row], item)
    assert hit is not None and hit["existing_card_code"] == p.code
    assert _open_campaign([row], "other-item") is None
