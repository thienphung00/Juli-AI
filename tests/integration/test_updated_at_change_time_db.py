"""GAP-updated-at-not-bumped-by-fills on real Postgres (``IS DISTINCT FROM`` on jsonb,
``jsonb ||``), as ``juli_app`` under RLS, through the gateway. The SQLite twin is
``tests/unit/test_updated_at_change_time.py``.

- a settlement and an order line: a lower rank's NULL fill moves ``updated_at``; a no-op re-post
  (same rank, newer capture, same values) keeps it;
- ``platform_promotions`` (``merge_extra``): a re-post that only LEAVES OUT a key of ``extra``
  changes nothing (the merge keeps the stored key), so ``updated_at`` stays; the change time is
  read over the FINAL values, after the merge (S2/S5 agreement), not the post's own values.

Synthetic tenants and values only. ``shopee_tenants`` is module-scoped and every post commits, so
each case writes its OWN order ref or programme name. A row is aged through the owner engine, so
"kept" (still the aged time) and "moved" read apart; the settlement and line writers stamp the
database's ``now()``, the gateway (promotions) the post's own write time.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import text

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services import ingest as svc
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.integration.test_ingest_two_tenant import juli_app_session
from tests.support.postgres import requires_postgres
from tests.unit.test_ingest_order_discounts_1124a import _income, _line, _lines_body
from tests.unit.test_promotion_extra_merge_1201c import EARLY, LATE, _combo_post

pytestmark = [requires_postgres]

FIRST = datetime(2026, 11, 4, 3, 0)  # naive UTC write times
SECOND = datetime(2026, 11, 5, 3, 0)
OLD = datetime(2026, 1, 1, 0, 0)  # no post stamps this: "moved" = no longer this
LATER = "2026-11-05T03:00:00.000Z"


@pytest.fixture(autouse=True)
def generous_gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


async def _post(shop_id, dataset: str, body: dict[str, Any], now: datetime):
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            result = await svc.ingest(
                session,
                shop_id=shop_id,
                platform="shopee",
                dataset=dataset,
                body=svc.IngestBody.model_validate(body),
                token_id=None,
                now=now,
            )
        await session.commit()
    assert not result.duplicate  # every post here reaches the writer
    return result


def _age(owner_engine, table: str, column: str, value: str) -> None:
    with owner_engine.begin() as conn:
        # a naive time reads as UTC in a timestamptz column and stays as is in a naive one
        conn.execute(text("SET LOCAL TIME ZONE 'UTC'"))
        conn.execute(
            text(f"UPDATE public.{table} SET updated_at = :old WHERE {column} = :value"),  # noqa: S608
            {"old": OLD, "value": value},
        )


async def _time(shop_id, table: str, column: str, value: str) -> list[datetime]:
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            got = await session.execute(
                text(f"SELECT updated_at FROM public.{table} WHERE {column} = :value"),  # noqa: S608
                {"value": value},
            )
            return [_utc(t) for (t,) in got.all()]


def _utc(t: datetime) -> datetime:
    """Naive UTC: the settlement and line columns are timestamptz, the promotion one naive UTC."""
    return t.astimezone(UTC).replace(tzinfo=None) if t.tzinfo else t


def _ref() -> str:
    return uuid.uuid4().hex


def _settlement(ref: str, **over: Any) -> dict[str, Any]:
    body = _income(**over)
    body["rows"][0]["order_ref"] = ref
    return body


# -- order_settlements ---------------------------------------------------------------------------


async def test_a_lower_rank_fill_of_a_settlement_moves_its_change_time(
    shopee_tenants, owner_engine
):
    a, _b = shopee_tenants
    ref = _ref()
    await _post(a.shop_id, "order_income", _settlement(ref, product_price=None), FIRST)
    _age(owner_engine, "order_settlements", "order_ref", ref)
    filler = _settlement(ref)
    filler.update(source="file", captured_at=LATER)
    await _post(a.shop_id, "order_income", filler, SECOND)
    assert await _time(a.shop_id, "order_settlements", "order_ref", ref) != [OLD]  # now()


async def test_a_no_op_settlement_re_post_keeps_its_change_time(shopee_tenants, owner_engine):
    a, _b = shopee_tenants
    ref, other = _ref(), _ref()
    await _post(a.shop_id, "order_income", _settlement(ref), FIRST)
    _age(owner_engine, "order_settlements", "order_ref", ref)
    again = _settlement(ref)
    again["captured_at"] = LATER  # same rank, newer capture: it wins, and changes nothing
    again["rows"].append({**again["rows"][0], "order_ref": other})  # a new content hash
    await _post(a.shop_id, "order_income", again, SECOND)
    assert await _time(a.shop_id, "order_settlements", "order_ref", ref) == [OLD]
    assert await _time(a.shop_id, "order_settlements", "order_ref", other) != [OLD]  # inserted


# -- order_lines ---------------------------------------------------------------------------------


async def test_a_lower_rank_fill_of_a_line_moves_its_change_time(shopee_tenants, owner_engine):
    a, _b = shopee_tenants
    ref = _ref()
    await _post(a.shop_id, "order_lines", _lines_body([_line(0, 100_000, order_ref=ref)]), FIRST)
    _age(owner_engine, "order_lines", "order_ref", ref)
    filled = _line(0, 100_000, order_ref=ref, completed_at="2026-11-04T10:00:00")
    body = _lines_body([filled], source="file", captured_at=LATER)
    await _post(a.shop_id, "order_lines", body, SECOND)
    assert await _time(a.shop_id, "order_lines", "order_ref", ref) != [OLD]  # now()


async def test_a_no_op_line_re_post_keeps_its_change_time(shopee_tenants, owner_engine):
    a, _b = shopee_tenants
    ref, other = _ref(), _ref()
    await _post(a.shop_id, "order_lines", _lines_body([_line(0, 100_000, order_ref=ref)]), FIRST)
    _age(owner_engine, "order_lines", "order_ref", ref)
    rows = [_line(0, 100_000, order_ref=ref), _line(0, 100_000, order_ref=other)]
    await _post(a.shop_id, "order_lines", _lines_body(rows, captured_at=LATER), SECOND)
    assert await _time(a.shop_id, "order_lines", "order_ref", ref) == [OLD]
    assert await _time(a.shop_id, "order_lines", "order_ref", other) != [OLD]  # inserted


# -- platform_promotions: the extra merge --------------------------------------------------------


def _combo(name: str, captured_at: str, **row: Any) -> dict[str, Any]:
    body = _combo_post(captured_at)
    body["rows"][0].update(program_name=name, **row)
    return body


async def test_a_re_post_that_only_leaves_out_an_extra_key_keeps_the_change_time(
    shopee_tenants, owner_engine
):
    a, _b = shopee_tenants
    name = f"Combo absent key {_ref()[:8]}"
    await _post(a.shop_id, "combo_settings", _combo(name, EARLY), FIRST)
    _age(owner_engine, "platform_promotions", "program_name", name)
    # newer capture, same rank; usage_limit left out: the merge keeps the stored key, so the final
    # values equal the stored ones. The post's own extra (no usage_limit) differs from the stored.
    await _post(a.shop_id, "combo_settings", _combo(name, LATE, usage_limit=None), SECOND)
    (extra,) = [
        row[0]
        for row in await _rows(a.shop_id, "SELECT extra FROM public.platform_promotions", name)
    ]
    assert extra["usage_limit"] == 5 and extra["combo_id"] == 7001
    assert await _time(a.shop_id, "platform_promotions", "program_name", name) == [OLD]


async def test_a_re_post_that_changes_an_extra_key_moves_the_change_time(
    shopee_tenants, owner_engine
):
    a, _b = shopee_tenants
    name = f"Combo changed key {_ref()[:8]}"
    await _post(a.shop_id, "combo_settings", _combo(name, EARLY), FIRST)
    _age(owner_engine, "platform_promotions", "program_name", name)
    await _post(a.shop_id, "combo_settings", _combo(name, LATE, usage_limit=6), SECOND)
    assert await _time(a.shop_id, "platform_promotions", "program_name", name) == [SECOND]


async def test_an_older_post_that_adds_a_missing_extra_key_moves_the_change_time(
    shopee_tenants, owner_engine
):
    """The S2/S5 agreement (t6a, D416): an equal-rank OLDER post keeps every column but may add
    keys the stored ``extra`` lacks; when it adds one, the row changed and ``updated_at`` moves
    (the change time is read after the merge, not inside the older branch)."""
    a, _b = shopee_tenants
    name = f"Combo older adds {_ref()[:8]}"
    await _post(a.shop_id, "combo_settings", _combo(name, LATE, usage_limit=None), FIRST)
    _age(owner_engine, "platform_promotions", "program_name", name)
    await _post(a.shop_id, "combo_settings", _combo(name, EARLY), SECOND)
    (extra,) = [
        row[0]
        for row in await _rows(a.shop_id, "SELECT extra FROM public.platform_promotions", name)
    ]
    assert extra["usage_limit"] == 5
    assert await _time(a.shop_id, "platform_promotions", "program_name", name) == [SECOND]


async def _rows(shop_id, select_sql: str, name: str) -> list[tuple]:
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            got = await session.execute(
                text(f"{select_sql} WHERE program_name = :name"), {"name": name}
            )
            return [tuple(row) for row in got.all()]
