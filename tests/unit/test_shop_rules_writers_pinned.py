"""The columns each non-seller ``shop_rules`` writer sets, pinned before they move to rules.py.

w5-r5 t1 (CL-T5-single-writers, D708 ask 2): the Ops tunables, the OpenAI cap, the stock-alert
switch, the board import job and the reviewer's draft quota wrote ``shop_rules`` themselves, each
with its own quirk on update (which of ``set_by`` / ``set_by_user_id`` it refreshes). They now
call rules.py's internal-key writers; these tests passed on the base before the move and must
pass unchanged after it. SQLite substrate, synthetic fixtures only.
"""

from __future__ import annotations

import importlib
import uuid
from datetime import datetime
from types import SimpleNamespace

from sqlalchemy import select

from juli_backend.domains.stock_alert.services import settings as stock_settings
from juli_backend.models.run_changes import ShopRule
from juli_backend.services.planned_changes import import_job
from juli_backend.services.reviewer import draft_quota
from tests.support.builders import make_tenant

# the package re-exports functions named like these modules: load the modules themselves
diag_tunables = importlib.import_module("juli_backend.services.shop_rules.diag_tunables")
openai_cap = importlib.import_module("juli_backend.services.shop_rules.openai_cap")

NOW = datetime(2026, 12, 1, 3, 0)


async def _rows(session, shop_id: uuid.UUID, key_prefix: str) -> list[ShopRule]:
    rows = await session.scalars(
        select(ShopRule)
        .where(ShopRule.shop_id == shop_id, ShopRule.rule_key.startswith(key_prefix))
        .order_by(ShopRule.scope_ref)
    )
    return list(rows)


async def test_diag_tunables_insert_then_update_keeps_the_user_and_empty_deletes(session):
    _, shop = await make_tenant(session)
    await diag_tunables.set_tunable_overrides(session, shop.id, {"a": 1})
    [row] = await _rows(session, shop.id, diag_tunables.DIAG_TUNABLES)
    assert (row.value, row.set_by, row.set_by_user_id, row.scope_ref) == (
        {"a": 1},
        "team",
        None,
        "",
    )
    user = uuid.uuid4()
    row.set_by, row.set_by_user_id = "seller", user
    await diag_tunables.set_tunable_overrides(session, shop.id, {"b": 2})
    [row] = await _rows(session, shop.id, diag_tunables.DIAG_TUNABLES)
    assert (row.value, row.set_by, row.set_by_user_id) == ({"a": 1, "b": 2}, "team", user)
    assert await diag_tunables.set_tunable_overrides(session, shop.id, {"a": None, "b": None}) == {}
    assert await _rows(session, shop.id, diag_tunables.DIAG_TUNABLES) == []


async def test_openai_cap_update_refreshes_the_user_and_clear_reports_the_row(session):
    _, shop = await make_tenant(session)
    first, second = uuid.uuid4(), uuid.uuid4()
    await openai_cap.set_openai_monthly_cap(session, shop.id, 7, set_by_user_id=first)
    [row] = await _rows(session, shop.id, openai_cap.OPENAI_MONTHLY_CAP_USD)
    assert (row.value, row.set_by, row.set_by_user_id) == (7, "team", first)
    row.set_by = "seller"
    await openai_cap.set_openai_monthly_cap(session, shop.id, 2.5, set_by_user_id=second)
    [row] = await _rows(session, shop.id, openai_cap.OPENAI_MONTHLY_CAP_USD)
    assert (row.value, row.set_by, row.set_by_user_id) == (2.5, "team", second)
    assert await openai_cap.clear_openai_monthly_cap(session, shop.id) is True
    assert await openai_cap.clear_openai_monthly_cap(session, shop.id) is False


async def test_stock_alert_switch_update_keeps_the_user(session):
    _, shop = await make_tenant(session)
    await stock_settings.set_status(session, shop.id, stock_settings.STATUS_PREVIEW, now=NOW)
    [row] = await _rows(session, shop.id, stock_settings.STATUS_KEY)
    assert (row.value, row.set_by, row.set_by_user_id, row.set_at) == (
        stock_settings.STATUS_PREVIEW,
        "team",
        None,
        NOW,
    )
    user = uuid.uuid4()
    row.set_by, row.set_by_user_id = "seller", user
    later = datetime(2026, 12, 2, 3, 0)
    await stock_settings.set_status(session, shop.id, stock_settings.STATUS_OFF, now=later)
    [row] = await _rows(session, shop.id, stock_settings.STATUS_KEY)
    assert (row.value, row.set_by, row.set_by_user_id, row.set_at) == (
        stock_settings.STATUS_OFF,
        "team",
        user,
        later,
    )


async def test_import_job_update_keeps_set_by_and_refreshes_the_user(session):
    _, shop = await make_tenant(session)
    first, second = uuid.uuid4(), uuid.uuid4()
    await import_job._store(session, shop.id, first, {"status": "running"}, NOW)
    [row] = await _rows(session, shop.id, import_job.RULE_KEY)
    assert (row.value, row.set_by, row.set_by_user_id) == ({"status": "running"}, "seller", first)
    row.set_by = "team"
    await import_job._store(session, shop.id, second, {"status": "done"}, NOW)
    [row] = await _rows(session, shop.id, import_job.RULE_KEY)
    assert (row.value, row.set_by, row.set_by_user_id) == ({"status": "done"}, "team", second)


async def test_draft_quota_success_is_claimed_once_and_release_frees_a_slot(session):
    tenant, shop_row = await make_tenant(session)
    user, shop = SimpleNamespace(id=tenant.id), SimpleNamespace(id=shop_row.id)
    kind = draft_quota.TITLE
    await draft_quota.succeeded(session, shop.id, kind, "p1", user_id=user.id, now=NOW)
    # the second success hits the unique key: its savepoint rolls back and nothing is added
    await draft_quota.succeeded(session, shop.id, kind, "p1", user_id=user.id, now=NOW)
    rows = await _rows(session, shop.id, draft_quota.RULE_PREFIX)
    assert [(r.set_by, r.set_by_user_id, r.value) for r in rows] == [
        ("seller", user.id, {"used_at": NOW.isoformat()})
    ]
    assert rows[0].scope_ref.endswith(":ok")
    await draft_quota.release(session, shop.id, kind, "p1", 1, user_id=user.id)  # no such slot
    assert len(await _rows(session, shop.id, draft_quota.RULE_PREFIX)) == 1
    session.add(
        ShopRule(
            shop_id=shop.id,
            rule_key=draft_quota.RULE_PREFIX + kind,
            scope_ref=f"{user.id.hex}:p1:1",
            value={},
            set_by="seller",
            set_by_user_id=user.id,
            set_at=NOW,
        )
    )
    await session.flush()
    await draft_quota.release(session, shop.id, kind, "p1", 1, user_id=user.id)
    session.expire_all()
    left = await _rows(session, shop.id, draft_quota.RULE_PREFIX)
    assert [r.scope_ref.rsplit(":", 1)[1] for r in left] == ["ok"]
