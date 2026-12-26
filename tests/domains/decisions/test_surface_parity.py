"""ETL-R5 A4: the three W5 surfaces read ``decision_cards`` once the shop is mirrored, and show
the same cards and statuses as the legacy read did (D708 ask 5).

Real cards are made by ``store.save_card``; their decision rows are then dropped (the shop as it
stands before the deploy: legacy rows only), the legacy rows moved to several statuses (sent,
approved, withdrawn as expired, executed and closed), and each surface is read on the legacy
path; then the backfill mirrors the shop, the source switches, and every
surface must answer the same:

- Quyết định / Ops card list: ``service._list_cards`` (the read cache bypassed, so a cached answer
  cannot fake the match), seller and Ops audiences, top queue and every card;
- the card page: ``service.card_detail``;
- Chat: ``metric_view.open_cards`` and ``ServiceCardEngine.stored_card`` / ``_stored``;
- Ops proposals: ``cycle.list_cycle`` on the ``decision_cards`` rows.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import datetime

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm.attributes import flag_modified

from juli_backend.domains.decisions import backfill, reader
from juli_backend.models.card_events import CardEvent
from juli_backend.models.decision_cards import DecisionCard
from juli_backend.models.models import ActionCard
from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.services.shop_proposals import cycle
from juli_backend.services.shopee_analytics import metric_view
from juli_backend.services.shopee_recommendations import card_source, service, store, versions
from juli_backend.services.shopee_recommendations.cards import build_card
from juli_backend.services.shopee_recommendations.loader import load_env
from juli_backend.services.shopee_recommendations.model import Candidate
from tests.support.shopee_reco import AS_OF, seed_reco_shop

pytestmark = pytest.mark.anyio
NOW = datetime(2026, 10, 8, 3, 0)
#: different target metrics on one product (ctor, aov, ctr): no D690 engine-key twin
CANDS = (
    Candidate("product_discount", ("1001",), {"discount_pct": 15}, wiring_key="ctor"),
    Candidate(
        "min_spend_voucher",
        ("1001",),
        {"value": 3000, "min_spend": 90_000, "quantity": 50, "days": 14},
        wiring_key="aov",
    ),
    Candidate("product_discount", ("1002",), {"discount_pct": 10}, wiring_key="ctor"),
    Candidate("product_discount", ("1003",), {"discount_pct": 12}, wiring_key="ctor"),
)


async def _seed(session):
    seeded = await seed_reco_shop(session)
    await session.commit()
    env = await load_env(session, seeded.shop_id, as_of=AS_OF)
    sid = seeded.shop_id
    ids = []
    for n, cand in enumerate(CANDS, 1):
        card = build_card(env, cand, now=NOW)
        assert card is not None, cand.kind
        card["versions"] = versions.build_versions(env, cand, card, now=NOW)
        card["rank"] = {
            "position": n,
            "score": 3.0 - n,
            "detail": {},
            "mode": "x",
            "explore": False,
        }
        ids.append(await store.save_card(session, sid, card, cycle="2026-10", position=n, now=NOW))
    # statuses as the live probe shows them, written the legacy way
    rows = {p.id: p for p in await session.scalars(select(ShopProposal))}
    rows[ids[0]].status = "sent"
    rows[ids[1]].status = "approved"
    rows[ids[2]].status = "withdrawn"
    rows[ids[3]].status = "executed"
    for cid, patch in (
        (ids[2], {"withdrawn": {"reason_code": "expired"}}),
        (ids[3], {"lifecycle": {"closed_at": "2026-10-07T00:00:00", "closed_reason": "finished"}}),
    ):
        await store.set_meta(session, sid, cid, patch)
    # an open engine card whose proposed payload names no metric (3 such cards live): its
    # decision row has metric NULL, and every surface must show it as the legacy read did
    ev = await session.scalar(
        select(CardEvent).where(CardEvent.card_id == ids[0], CardEvent.event_type == "proposed")
    )
    assert ev is not None
    ev.payload = {**ev.payload, "metric": {**(ev.payload.get("metric") or {}), "key": "none"}}
    flag_modified(ev, "payload")
    # the shop as it stands before the deploy: legacy rows only (``save_card`` also wrote the
    # decision rows, and the statuses above were set on the legacy rows directly)
    await session.execute(delete(DecisionCard).where(DecisionCard.shop_id == sid))
    await session.commit()
    return sid, ids


async def _read_all(session, sid, ids) -> dict:
    out: dict = {}
    for audience in ("seller", "ops"):
        for queue in ("top", "all"):
            got = await service._list_cards(session, sid, audience=audience, queue=queue, now=NOW)
            out[f"list:{audience}:{queue}"] = json.dumps(got, sort_keys=True, default=str)
    for cid in ids:
        try:
            detail = await service.card_detail(session, sid, cid, audience="ops")
            out[f"detail:{cid}"] = json.dumps(detail, sort_keys=True, default=str)
        except Exception as exc:  # the same refusal on both reads is parity too
            out[f"detail:{cid}"] = type(exc).__name__
    for audience in ("seller", "ops"):
        refs = await metric_view.open_cards(session, sid, audience=audience)
        out[f"chat_open:{audience}"] = json.dumps(
            [(repr(r), c) for r, c in refs], sort_keys=True, default=str
        )
    src = await card_source.source(session, sid)
    rows = await reader.cycle_cards(session, sid) if src.decisions else None
    listed = await cycle.list_cycle(session, sid, rows=rows)
    stamps = [p["created_at"] for p in listed]
    assert stamps == sorted(stamps, reverse=True)  # newest first on both reads
    # the legacy read leaves cards with one created_at in heap order: compare them as a set
    out["ops_cycle"] = json.dumps(
        sorted(listed, key=lambda p: (p["created_at"], p["id"])), sort_keys=True, default=str
    )
    return out


async def _chat_engine(session, sid):
    from juli_backend.services.analytics_agent.cards_service import ServiceCardEngine

    @asynccontextmanager
    async def factory():
        yield session

    return ServiceCardEngine(factory, sid, now=lambda: NOW)


async def test_the_three_surfaces_show_the_same_cards_after_the_switch(session):
    sid, ids = await _seed(session)
    assert not (await card_source.source(session, sid)).decisions
    before = await _read_all(session, sid, ids)
    legacy = [await session.get(ShopProposal, i) for i in ids]
    assert [p.id if p is not None else None for p in legacy] == list(ids)
    codes = [p.code for p in legacy if p is not None]
    engine = await _chat_engine(session, sid)
    chat_before = [await engine.stored_card(c) for c in codes]
    got = await backfill.backfill_shop(session, sid)
    await session.commit()
    assert got.cards == len(ids)
    assert (await card_source.source(session, sid)).decisions  # the switch happened
    after = await _read_all(session, sid, ids)
    chat_after = [await engine.stored_card(c) for c in codes]
    assert after.keys() == before.keys()
    for key in before:
        assert after[key] == before[key], key
    assert chat_after == chat_before
    no_metric = await session.get(DecisionCard, ids[0])
    assert no_metric is not None and (no_metric.metric, no_metric.status) == (None, "sent")
    listed = json.loads(after["list:ops:all"])
    assert str(ids[0]) in {c["id"] for c in listed["cards"]}  # shown, as before
    assert [c["ok"] for c in chat_after] == [True, True, True, True]
    assert chat_after[2]["status"] == "expired"


async def test_after_the_switch_the_surfaces_read_the_new_table(session):
    """Proof the read moved: a status changed on decision_cards only (never in production: the
    writer mirrors) shows on every surface, and the legacy row is not read."""
    sid, ids = await _seed(session)
    await backfill.backfill_shop(session, sid)
    await session.commit()
    row = await session.get(DecisionCard, ids[0])
    assert row is not None
    row.status = "rejected"  # direct edit, test only
    await session.commit()
    got = await service._list_cards(session, sid, audience="ops", queue="all", now=NOW)
    status = {c["id"]: c["status"] for c in got["cards"]}
    assert status[str(ids[0])] == "rejected"
    cyc = await cycle.list_cycle(session, sid, rows=await reader.cycle_cards(session, sid))
    assert {p["id"]: p["status"] for p in cyc}[str(ids[0])] == "rejected"
    legacy = await session.get(ShopProposal, ids[0])
    assert legacy is not None and legacy.status == "sent"
    a = await session.scalar(select(ActionCard).where(ActionCard.id == ids[0]))
    assert a is not None
