"""T1 (D787): the plan reads card payloads in two statements, not two per card.

Section timing on a real shop (2026-12-29): ``store.card_payload`` in a loop was 428 of the 636
statements one Tổng quan request made (plan_groups ``entries_of`` / ``_keys_of_group``). The batched
``card_payloads`` must return exactly what ``card_payload`` returns for every card.
"""

from __future__ import annotations

import inspect
import uuid
from datetime import datetime

from juli_backend.services.shopee_recommendations import plan_groups, store
from juli_backend.services.shopee_recommendations.cards import build_card
from juli_backend.services.shopee_recommendations.loader import load_env
from juli_backend.services.shopee_recommendations.model import Candidate
from tests.support.shopee_reco import AS_OF, seed_reco_shop
from tests.support.sql_counter import SqlCounter

NOW = datetime(2026, 10, 8, 3, 0)


async def _cards(session, n: int) -> tuple[uuid.UUID, list[uuid.UUID]]:
    seeded = await seed_reco_shop(session)
    await session.commit()
    env = await load_env(session, seeded.shop_id, as_of=AS_OF)
    ids = []
    for i in range(n):
        inputs = {"value": 3000 + 1000 * i, "min_spend": 90_000, "quantity": 50, "days": 14}
        card = build_card(
            env, Candidate("min_spend_voucher", ("1001",), inputs, wiring_key="aov"), now=NOW
        )
        assert card is not None
        ids.append(
            await store.save_card(session, seeded.shop_id, card, cycle="t1", position=i, now=NOW)
        )
    await store.set_meta(session, seeded.shop_id, ids[0], {"note": "a stored result"})
    await session.commit()
    return seeded.shop_id, ids


async def test_batched_payloads_equal_the_single_reads(session):
    shop_id, ids = await _cards(session, 3)
    unknown = uuid.uuid4()

    got = await store.card_payloads(session, shop_id, [*ids, ids[0], unknown])

    assert set(got) == {*ids, unknown}
    for cid in ids:
        assert got[cid] == await store.card_payload(session, shop_id, cid)
    assert got[unknown] is None
    assert await store.card_payloads(session, shop_id, []) == {}


async def test_batched_payloads_cost_two_statements_whatever_the_card_count(session):
    shop_id, ids = await _cards(session, 3)
    counter = SqlCounter.attach(session.bind)

    with counter.measure() as one:
        await store.card_payloads(session, shop_id, ids[:1])
    with counter.measure() as three:
        await store.card_payloads(session, shop_id, ids)

    assert one.statements == three.statements == 2, three.describe()


def test_plan_groups_never_reads_a_payload_per_card():
    source = inspect.getsource(plan_groups)
    assert "store.card_payload(" not in source, "use store.card_payloads for a list of cards"


def test_the_plan_read_path_reads_payloads_in_one_batch():
    """get_plan and _entries (the Tổng quan plan block, the plan page) batch their reads."""
    from juli_backend.services.shopee_recommendations import plans

    for fn in (plans.get_plan, plans._entries):
        assert "store.card_payload(" not in inspect.getsource(fn), fn.__name__


async def test_a_card_of_another_shop_reads_as_nothing(session):
    """The IN read filters by shop, not only by the caller's id list."""
    shop_a, ids_a = await _cards(session, 1)
    shop_b, ids_b = await _cards(session, 1)
    assert shop_a != shop_b

    got = await store.card_payloads(session, shop_a, [ids_a[0], ids_b[0]])

    assert got[ids_a[0]] is not None
    assert got[ids_b[0]] is None
