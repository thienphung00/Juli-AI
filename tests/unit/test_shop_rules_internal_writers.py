"""rules.py's internal-key writers (w5-r5 t1, D708 ask 2): the one writer of ``shop_rules``.

The Ops tunables, the OpenAI cap, the stock-alert switch, the board import job and the reviewer's
draft quota call these instead of writing the table; ``test_shop_rules_writers_pinned.py`` pins
that their rows did not change. Here: a seller rule key is refused (a seller value only comes in
through ``set_rule``'s validation), and ``update_keeps`` leaves exactly the named columns.
SQLite substrate, synthetic fixtures only.
"""

from __future__ import annotations

import uuid
from datetime import datetime

import pytest
from sqlalchemy import func, select

from juli_backend.models.run_changes import ShopRule
from juli_backend.services.shop_rules import rules
from tests.support.builders import make_tenant

NOW = datetime(2026, 12, 1, 3, 0)


async def test_a_seller_rule_key_is_refused_by_every_internal_writer(session):
    _, shop = await make_tenant(session)
    key = "max_open_cards"
    assert key in rules.RULE_KEYS
    common = {"set_by": "team", "set_by_user_id": None, "set_at": NOW}
    with pytest.raises(rules.RuleValidationError):
        await rules.put_internal_rule(session, shop.id, rule_key=key, value=5, **common)
    with pytest.raises(rules.RuleValidationError):
        await rules.claim_internal_rule(
            session, shop.id, rule_key=key, scope_ref="x", value=5, **common
        )
    with pytest.raises(rules.RuleValidationError):
        await rules.delete_internal_rule(session, shop.id, rule_key=key)
    with pytest.raises(rules.RuleValidationError):
        await rules.release_internal_rule(session, shop.id, rule_key=key, scope_ref="x")
    assert await session.scalar(select(func.count()).select_from(ShopRule)) == 0


async def test_update_keeps_leaves_only_the_named_columns(session):
    _, shop = await make_tenant(session)
    first, second = uuid.uuid4(), uuid.uuid4()
    row = await rules.put_internal_rule(
        session,
        shop.id,
        rule_key="t_key",
        value=1,
        set_by="seller",
        set_by_user_id=first,
        set_at=NOW,
    )
    later = datetime(2026, 12, 2)
    await rules.put_internal_rule(
        session,
        shop.id,
        rule_key="t_key",
        value=2,
        set_by="team",
        set_by_user_id=second,
        set_at=later,
        update_keeps=frozenset({"set_by"}),
    )
    assert (row.value, row.set_by, row.set_by_user_id, row.set_at) == (2, "seller", second, later)
    with pytest.raises(ValueError):
        await rules.put_internal_rule(
            session,
            shop.id,
            rule_key="t_key",
            value=3,
            set_by="team",
            set_by_user_id=None,
            set_at=NOW,
            update_keeps=frozenset({"value"}),
        )
    assert await rules.delete_internal_rule(session, shop.id, rule_key="t_key") is True
    assert await rules.delete_internal_rule(session, shop.id, rule_key="t_key") is False
