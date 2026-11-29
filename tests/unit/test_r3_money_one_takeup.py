"""Tag 3 "money": the daily card generator reads the voucher take-up the engine uses (owner #116,
one take-up per shop: ``adapters.shop_voucher_takeup``), and a daily voucher card shows the same
take-up and uses as the builder's voucher option on the same environment (the seeded synthetic
shop, invented figures)."""

from __future__ import annotations

import pytest

from juli_backend.services.shopee_analytics import materialize
from juli_backend.services.shopee_builder import service as builder
from juli_backend.services.shopee_builder.engine_families.adapters import shop_voucher_takeup
from juli_backend.services.shopee_recommendations import manual, result_store
from juli_backend.services.shopee_recommendations.loader import load_env
from tests.support.shopee_reco import AS_OF, seed_reco_shop
from tests.unit.test_shopee_reco_plan import NOW, VOUCHER


@pytest.fixture
async def shop(session):
    seeded = await seed_reco_shop(session)
    await materialize.backfill_shop(session, seeded.shop_id)  # the stored funnel (P98)
    await session.commit()
    return seeded, await load_env(session, seeded.shop_id, as_of=AS_OF)


async def test_the_daily_voucher_card_and_the_builder_option_give_one_takeup_and_uses(
    session, shop
):
    seeded, env = shop
    card, why = manual.build_variant(env, VOUCHER, now=NOW)
    assert card is not None, why
    # the daily generator's path: the card's engine result is computed and written onto it
    [blocks] = await result_store.compute_many(
        session, seeded.shop_id, env, [result_store.Job(card)], now=NOW
    )
    result_store.write_into(card, blocks)
    rate, basis = shop_voucher_takeup(env)
    detail = card["certain"]["voucher_detail"]
    # the card's own (certain-layer) take-up is the engine's one per shop, never the old
    # per-minimum measure or a default 1
    assert card["certain"]["usage_rate"] == pytest.approx(float(rate), abs=1e-4)
    assert detail["usage"]["takeup"] == {"rate": pytest.approx(float(rate)), "basis": basis}

    # the builder's voucher option on the same environment and the same spec
    spec = result_store.spec_of_version(card, 1, NOW.date(), None)  # as compute_many
    assert spec is not None and spec.kind == "voucher"
    ctx = await builder.build_context(session, seeded.shop_id, [spec], as_of=AS_OF, now=NOW)
    option, _ = builder.evaluate_version(ctx, spec, 0, NOW, str(seeded.shop_id))
    offer = next(o for o in option["result"]["cost"]["offers"] if o["label"] == "voucher")
    assert offer["takeup"] == {"rate": pytest.approx(float(rate)), "basis": basis}
    assert option["voucher"]["usage"]["used"] == pytest.approx(offer["expected_uses"])
    # one take-up, one number of uses on both screens
    assert detail["usage"]["used"] == pytest.approx(option["voucher"]["usage"]["used"])
    assert detail["usage"]["takeup"] == option["voucher"]["usage"]["takeup"]
    assert detail["cost"] == pytest.approx(option["voucher"]["cost"])
