"""GAP-reco-proposed-item-key-cost (owner Q213 A): an item a card PROPOSES (a gift, a combo
partner) is priced at its key cost, on both paths (``evaluate.eval_gift`` and
``combo._gift_cost``). The per-line rule (G3 / D528: a 0-price line whose giá vốn is only assumed
costs 0) applies to sold lines only.

Fixture: the reco shop with T1's (item 1003) seller cost removed, so its giá vốn is only assumed
(a share of its list price), and a newest 0-price T1 line (a gift that sold): the per-line rule
gives that line 0, the key keeps its assumed cost.
"""

from __future__ import annotations

from decimal import Decimal as D

import pytest
from sqlalchemy import delete

from juli_backend.models.run_changes import ShopRule
from juli_backend.services.shopee_recommendations import combo
from juli_backend.services.shopee_recommendations.cards import build_card
from juli_backend.services.shopee_recommendations.loader import load_env
from juli_backend.services.shopee_recommendations.model import Candidate
from tests.support.shopee_analytics import CUR_END, NOW, _line
from tests.support.shopee_reco import AS_OF, seed_reco_shop

GIFT_ITEM, GIFT_SKU = "1003", "T1"


@pytest.fixture
async def env(session):
    from juli_backend.services.shopee_analytics import materialize

    seeded = await seed_reco_shop(session, materialized=False)
    await session.execute(
        delete(ShopRule).where(
            ShopRule.shop_id == seeded.shop_id,
            ShopRule.rule_key == "sku_cost",
            ShopRule.scope_ref == GIFT_SKU,
        )
    )
    session.add(
        _line(seeded.shop_id, 9500, CUR_END, GIFT_SKU, original=0, deal=0, promo_kind="none")
    )
    await session.flush()
    await materialize.backfill_shop(session, seeded.shop_id)
    await session.commit()
    e = await load_env(session, seeded.shop_id, as_of=AS_OF)
    assert e is not None
    return e


def _assumed_key_cost(env) -> D:
    key = env.view.costs.by_key[GIFT_SKU]
    assert key.cogs is not None and key.cogs > 0
    assert not env.view.costs.cogs_is_real(GIFT_SKU)
    newest = max(
        (ln for ln, _ in env.view.pairs if ln.sku == GIFT_SKU), key=lambda ln: ln.order_date
    )
    assert newest.original_price == 0
    sold = env.costs.for_line(newest)
    assert sold is not None and sold.cogs == 0  # D528: the sold 0-price gift line costs 0
    return key.cogs + (key.packaging or D(0))


async def test_the_combo_gift_is_priced_at_the_key_cost_not_at_0(env) -> None:
    expected = _assumed_key_cost(env)
    cost, _ = combo._gift_cost(env, GIFT_ITEM)
    assert cost == expected and cost > 0


async def test_the_gift_card_is_priced_at_the_key_cost_not_at_0(env) -> None:
    expected = _assumed_key_cost(env)
    cand = Candidate("gift", ("1001",), {"min_spend": 100_000}, extra={"gift_item": GIFT_ITEM})
    card = build_card(env, cand, now=NOW)
    assert card is not None
    assert D(str(card["certain"]["gift"]["cost_per_gift"])) == expected.quantize(D(1))
