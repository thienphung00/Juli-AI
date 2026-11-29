"""One card's failure never sinks the shop's refresh, and no card is ever made on an ingest
placeholder item (``sku:…``, an order line whose SKU matched no listing).

- ``stale.rerun_stale`` and ``result_store.refresh_shop`` run each card in its own SAVEPOINT: a
  card that fails is rolled back alone, counted (with a reason code) and logged with type / step /
  frames only; the shop's other cards are refreshed and the shop commits.
- A card whose item is unknown (``ProposalError`` unknown item) is kept unchanged (never
  withdrawn) and counted ``skipped_missing_item``; the log names the card id only.
- ``is_placeholder_item`` is the one test every card path uses: the daily generation, the Chat
  card path (``generators.candidates_for``), the advisor's item choice and the builder picker.
"""

from __future__ import annotations

import logging
import uuid
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import select

from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.services.ingest.item_ids import is_placeholder_item
from juli_backend.services.shop_proposals import cycle as proposals
from juli_backend.services.shopee_recommendations import generators as gen
from juli_backend.services.shopee_recommendations import result_store, stale, store
from juli_backend.services.shopee_recommendations.loader import load_env
from juli_backend.services.shopee_recommendations.model import Candidate
from tests.support.shopee_reco import AS_OF, seed_reco_shop
from tests.unit.test_shopee_reco_fixes import NOW, voucher

SECRET = "secret 123"


@pytest.fixture
async def shop(session):
    seeded = await seed_reco_shop(session)
    await session.commit()
    env = await load_env(session, seeded.shop_id, as_of=AS_OF)
    return seeded, env


PLACEHOLDER = "sku:NO-LISTING-1"
TOUCHED = "touched"


async def _three_cards(session: Any, seeded: Any, env: Any) -> list[uuid.UUID]:
    ids = []
    for n in range(3):
        card = voucher(env, value=3000 + 1000 * n)
        card["rank"] = {"position": n + 1, "score": 1.0, "detail": {}, "mode": "x"}
        ids.append(
            await store.save_card(
                session, seeded.shop_id, card, cycle="2026-10", position=n + 1, now=NOW
            )
        )
    await session.commit()
    return ids


async def _cycles(session: Any, ids: list[uuid.UUID]) -> list[str]:
    session.expire_all()
    rows = {
        p.id: p.cycle
        for p in (await session.scalars(select(ShopProposal).where(ShopProposal.id.in_(ids)))).all()
    }
    return [rows[i] for i in ids]


async def _touch(session: Any, cid: uuid.UUID) -> None:
    p = await session.scalar(select(ShopProposal).where(ShopProposal.id == cid))
    p.cycle = TOUCHED
    await session.flush()


async def test_an_unknown_item_card_is_skipped_unchanged_and_the_others_refresh(
    session, shop, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    seeded, env = shop
    ids = await _three_cards(session, seeded, env)
    bad = ids[0]

    async def stale_ids(*_: Any, **__: Any) -> list[uuid.UUID]:
        return list(ids)

    async def one(session: Any, shop_id: Any, env: Any, cid: uuid.UUID, **_: Any) -> str:
        await _touch(session, cid)  # a write that must not survive for the failing card
        if cid == bad:
            raise proposals.ProposalError(proposals.ERROR_UNKNOWN_ITEM, 422, SECRET)
        return "revised"

    monkeypatch.setattr(stale, "stale_cards", stale_ids)
    monkeypatch.setattr(stale, "_rerun_one", one)
    with caplog.at_level(logging.WARNING, logger=stale.__name__):
        counts = await stale.rerun_stale(session, seeded.shop_id, now=NOW, resend=True, env=env)
    await session.commit()  # the shop commits

    assert counts["skipped_missing_item"] == 1 and counts["revised"] == 2
    assert counts["failed_cards"] == 0
    assert await _cycles(session, ids) == ["2026-10", TOUCHED, TOUCHED]  # bad card unchanged
    bad_card = await session.scalar(select(ShopProposal).where(ShopProposal.id == bad))
    assert bad_card.status != "withdrawn"
    [line] = [r.getMessage() for r in caplog.records if "missing_item" in r.getMessage()]
    assert str(bad) in line and SECRET not in line


async def test_a_generic_card_failure_is_counted_and_the_others_refresh(
    session, shop, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    seeded, env = shop
    ids = await _three_cards(session, seeded, env)
    bad = ids[1]

    async def stale_ids(*_: Any, **__: Any) -> list[uuid.UUID]:
        return list(ids)

    async def one(session: Any, shop_id: Any, env: Any, cid: uuid.UUID, **_: Any) -> str:
        await _touch(session, cid)
        if cid == bad:
            raise RuntimeError(SECRET)
        return "replaced"

    monkeypatch.setattr(stale, "stale_cards", stale_ids)
    monkeypatch.setattr(stale, "_rerun_one", one)
    with caplog.at_level(logging.WARNING, logger=stale.__name__):
        counts = await stale.rerun_stale(session, seeded.shop_id, now=NOW, env=env)
    await session.commit()

    assert counts["failed_cards"] == 1 and counts["failed_reasons"] == {"RuntimeError": 1}
    assert counts["replaced"] == 2
    assert await _cycles(session, ids) == [TOUCHED, "2026-10", TOUCHED]
    [line] = [r.getMessage() for r in caplog.records if "card_failed" in r.getMessage()]
    assert "type=RuntimeError" in line and "step=rerun_card" in line and SECRET not in line


async def test_a_failing_result_compute_is_rolled_back_alone(
    session, shop, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    seeded, env = shop
    ids = await _three_cards(session, seeded, env)
    bad = ids[2]

    async def one(session: Any, shop_id: Any, env: Any, p: Any, card: Any, **_: Any) -> Any:
        await _touch(session, p.id)
        if p.id == bad:
            raise RuntimeError(SECRET)
        return result_store._CardOutcome(updated=True, not_estimable=False)

    monkeypatch.setattr(result_store, "_refresh_one_result", one)
    with caplog.at_level(logging.WARNING, logger=result_store.__name__):
        counts = await result_store.refresh_shop(
            session, seeded.shop_id, env, now=NOW, force=True, card_ids=ids
        )
    await session.commit()

    assert counts.failed == 1 and counts.failed_reasons == {"RuntimeError": 1}
    assert counts.updated == 2
    assert await _cycles(session, ids) == [TOUCHED, TOUCHED, "2026-10"]
    [line] = [r.getMessage() for r in caplog.records if "card_failed" in r.getMessage()]
    assert "type=RuntimeError" in line and SECRET not in line


# ------------------------------------------------------------------ placeholder items


def test_the_placeholder_test_names_only_ingest_ids() -> None:
    assert is_placeholder_item(PLACEHOLDER) and not is_placeholder_item("1001")
    assert not is_placeholder_item(None) and not is_placeholder_item("")


def test_the_daily_generation_makes_no_card_on_a_placeholder(
    shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, env = shop
    real = gen.gen_title

    def with_placeholder(env: Any, crit: Any, item: str) -> list[Candidate]:
        return [*real(env, crit, item), Candidate("title", (PLACEHOLDER,))]

    monkeypatch.setattr(gen, "gen_title", with_placeholder)
    cands = gen.generate(env, {"items": []})
    assert cands and not any(gen.on_placeholder(c) for c in cands)


def test_the_chat_card_path_refuses_a_placeholder(shop) -> None:
    _, env = shop
    assert gen.candidates_for(env, [], "title", PLACEHOLDER) == ([], gen.PLACEHOLDER_ITEM)
    pool = [
        Candidate("min_spend_voucher", (PLACEHOLDER,)),
        Candidate("min_spend_voucher", ("1001",)),
    ]
    got, source = gen.candidates_for(env, pool, "min_spend_voucher", None)
    assert source == "engine_run" and [c.items for c in got] == [("1001",)]
    partner = Candidate("add_on", ("1001",), extra={"addon_item": PLACEHOLDER})
    assert gen.on_placeholder(partner)


def test_the_advisor_never_drafts_on_a_placeholder() -> None:
    from juli_backend.services.analytics_agent import advisor

    ctx = cast(Any, SimpleNamespace(known_items={PLACEHOLDER, "1001"}))
    assert advisor._known(ctx, "1001") == "1001"
    with pytest.raises(ValueError, match="placeholder_item") as excinfo:
        advisor._known(ctx, PLACEHOLDER)
    assert str(excinfo.value) == "placeholder_item"


async def test_a_sent_placeholder_card_is_withdrawn_and_the_others_refresh(session, shop) -> None:
    """Owner #132: a card built on a placeholder item is withdrawn by the refresh (the normal
    withdraw path), counted ``withdrawn_placeholder``; the shop's other cards refresh in the same
    run."""
    from juli_backend.models.run_changes import ShopRule
    from juli_backend.services import shopee_reco_refresh
    from juli_backend.services.shopee_recommendations import service

    seeded, env = shop
    ids = await _three_cards(session, seeded, env)
    await service.publish(session, seeded.shop_id, None, now=NOW)
    placeholder = await session.scalar(select(ShopProposal).where(ShopProposal.id == ids[0]))
    placeholder.item_id = PLACEHOLDER
    for r in (
        await session.scalars(
            select(ShopRule).where(
                ShopRule.shop_id == seeded.shop_id, ShopRule.rule_key == "sku_cost"
            )
        )
    ).all():
        r.value = 90_000  # the two real cards go stale
    await session.commit()

    out = await shopee_reco_refresh.refresh_shop(session, seeded.shop_id, now=NOW)
    await session.commit()

    assert out["withdrawn_placeholder"] == 1 and out["failed_cards"] == 0
    assert out["revised"] == 2
    session.expire_all()
    rows = (
        await session.scalars(select(ShopProposal).where(ShopProposal.shop_id == seeded.shop_id))
    ).all()
    by_id = {p.id: p for p in rows}
    assert by_id[ids[0]].status == "withdrawn"
    assert sum(1 for p in rows if p.status == "sent") == 2  # the two real cards, re-sent
