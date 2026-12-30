"""t6a A7 / A8 (batch-1227-connector-0357, S1 ruling 2026-12-30 points 2 and 5): the extra re-derive
restores ``extra`` keys a later post wiped, from the append-only raw payloads, through the gateway
upsert (so the rank rules hold), without editing the raw, and without moving a provenance or KPI
column of the stored row.

The wipe itself can no longer happen through the gateway (A1), so each test reproduces the stored
state the base code left behind with one owner-side UPDATE (the keys removed), exactly as the
0.3.46 post left client rows. Synthetic tenants and numbers only; each test writes its own day.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import text

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.models.ingest import SOURCE_RANK
from juli_backend.services.ingest import extra_rederive
from tests.integration.test_shopee_precedence_db import _body, _post, _query
from tests.support.postgres import juli_app_async_sessionmaker, requires_postgres

pytestmark = [requires_postgres]

EARLY = "2026-11-02T07:00:00+07:00"
LATE = "2026-11-03T07:00:00+07:00"
TODAY = date(2026, 11, 4)

STATE = (
    "SELECT source, source_rank, source_version, raw_payload_id, captured_at, updated_at, "
    "gmv, orders, visitors, (extra->>'cancelled_sales')::int, (extra->>'cancelled_orders')::int "
    "FROM public.platform_daily_metrics WHERE dataset = 'shop_overview' AND day = :day "
    "AND order_type = 'confirmed'"
)
RAW = "SELECT id, payload FROM public.ingest_raw_payloads ORDER BY id"


def _overview(day: str, captured_at: str, version: str, source: str = "extension", **fields):
    body = _body(
        [{"date": day, **fields}],
        source=source,
        day=day,
        captured_at=captured_at,
        order_type="confirmed",
    )
    body["source_version"] = version
    return body


def _wipe(owner_engine, shop_id, day: str, *, demote_to_file: bool = False) -> None:
    """The base code's state after the 0.3.46 post: the keys gone from the stored ``extra``
    (``demote_to_file``: the stored row is also marked as a file-ranked writer)."""
    params = {"s": shop_id, "d": date.fromisoformat(day)}
    with owner_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE public.platform_daily_metrics "
                "SET extra = extra - 'cancelled_sales' - 'cancelled_orders' "
                "WHERE shop_id = :s AND day = :d AND dataset = 'shop_overview'"
            ),
            params,
        )
        if demote_to_file:
            conn.execute(
                text(
                    "UPDATE public.platform_daily_metrics SET source = 'file', source_rank = :r "
                    "WHERE shop_id = :s AND day = :d AND dataset = 'shop_overview'"
                ),
                {**params, "r": SOURCE_RANK["file"]},
            )


async def _run(shop_id):
    async with juli_app_async_sessionmaker() as factory, factory() as session:
        async with with_shop_scope(session, shop_id):
            done = await extra_rederive.rederive_shop(session, shop_id, today=TODAY)
            await session.commit()
    return done


async def _state(shop_id, day: str):
    return [tuple(r) for r in await _query(shop_id, STATE, day=date.fromisoformat(day))]


async def test_restores_wiped_day_from_raw_and_second_run_changes_nothing(
    shopee_tenants, owner_engine
):
    """A7 + A8: the equal-rank OLDER raw (0.3.45) restores the keys; source, rank, version,
    raw id, capture, updated_at and every KPI column stay the stored row's (0.3.46); the raw is
    not edited; a second run changes nothing."""
    a, _b = shopee_tenants
    day = "2026-10-20"
    stated = {"cancelled_sales": 50000, "cancelled_orders": 2}
    await _post(a.shop_id, "shop_overview", _overview(day, EARLY, "0.3.45", sales=900, **stated))
    await _post(a.shop_id, "shop_overview", _overview(day, LATE, "0.3.46", sales=1000, orders=9))
    _wipe(owner_engine, a.shop_id, day)
    (before,) = await _state(a.shop_id, day)
    assert before[-2:] == (None, None)
    raw_before = [tuple(r) for r in await _query(a.shop_id, RAW)]

    done = await _run(a.shop_id)

    (after,) = await _state(a.shop_id, day)
    assert after[:-2] == before[:-2]  # A8: every provenance and KPI column unchanged
    assert after[-2:] == (50000, 2)
    assert done.rows == 1 and done.days == {date.fromisoformat(day)}
    assert [tuple(r) for r in await _query(a.shop_id, RAW)] == raw_before  # D436
    again = await _run(a.shop_id)
    assert again.rows == 0 and await _state(a.shop_id, day) == [after]


async def test_lower_rank_raw_adds_only_missing_key(shopee_tenants, owner_engine):
    """Coordinator ruling (lower rank): a file raw under a stored Connector row adds only the
    missing keys; no provenance or KPI column moves."""
    a, _b = shopee_tenants
    day = "2026-10-21"
    await _post(
        a.shop_id,
        "shop_overview",
        _overview(day, LATE, "file-1", source="file", sales=900, cancelled_sales=40000),
    )
    await _post(a.shop_id, "shop_overview", _overview(day, EARLY, "0.3.46", sales=1000))
    _wipe(owner_engine, a.shop_id, day)
    (before,) = await _state(a.shop_id, day)
    assert before[0] == "extension" and before[-2:] == (None, None)

    done = await _run(a.shop_id)

    (after,) = await _state(a.shop_id, day)
    assert after[:-2] == before[:-2]
    assert after[-2:] == (40000, None)
    assert done.rows == 1


async def test_equal_or_newer_and_higher_rank_raws_are_skipped(shopee_tenants, owner_engine):
    """An equal-rank raw with the stored row's own capture, and a raw ranked above the stored
    row, are never re-applied (they would be the winner and move its provenance)."""
    a, _b = shopee_tenants
    same, higher = "2026-10-22", "2026-10-23"
    await _post(
        a.shop_id, "shop_overview", _overview(same, LATE, "0.3.45", sales=900, cancelled_sales=1)
    )
    _wipe(owner_engine, a.shop_id, same)
    await _post(
        a.shop_id, "shop_overview", _overview(higher, EARLY, "0.3.45", sales=900, cancelled_sales=2)
    )
    _wipe(owner_engine, a.shop_id, higher, demote_to_file=True)
    before = (await _state(a.shop_id, same), await _state(a.shop_id, higher))

    done = await _run(a.shop_id)

    assert done.rows == 0
    assert (await _state(a.shop_id, same), await _state(a.shop_id, higher)) == before


async def test_raw_outside_the_bound_is_not_read(shopee_tenants, owner_engine):
    """Bounded: a raw received before ``today - REDERIVE_DAYS`` is not re-applied."""
    a, _b = shopee_tenants
    day = "2026-10-24"
    await _post(
        a.shop_id, "shop_overview", _overview(day, EARLY, "0.3.45", sales=900, cancelled_sales=3)
    )
    await _post(a.shop_id, "shop_overview", _overview(day, LATE, "0.3.46", sales=1000))
    _wipe(owner_engine, a.shop_id, day)
    with owner_engine.begin() as conn:
        conn.execute(
            text("UPDATE public.ingest_raw_payloads SET received_at = :old WHERE shop_id = :s"),
            {"old": datetime(2026, 8, 1), "s": a.shop_id},
        )
    assert (await _run(a.shop_id)).rows == 0


async def test_plan_shop_counts_without_writing(shopee_tenants, owner_engine):
    """The dry-run read path: counts the rows a run would restore and writes nothing."""
    a, _b = shopee_tenants
    day = "2026-10-25"
    await _post(
        a.shop_id, "shop_overview", _overview(day, EARLY, "0.3.45", sales=900, cancelled_sales=4)
    )
    await _post(a.shop_id, "shop_overview", _overview(day, LATE, "0.3.46", sales=1000))
    _wipe(owner_engine, a.shop_id, day)
    before = await _state(a.shop_id, day)
    async with juli_app_async_sessionmaker() as factory, factory() as session:
        async with with_shop_scope(session, a.shop_id):
            planned = await extra_rederive.plan_shop(session, a.shop_id, today=TODAY)
            await session.rollback()
    assert planned == 1
    assert await _state(a.shop_id, day) == before
    assert (await _run(a.shop_id)).rows == 1  # leaves no wiped row for the next test


async def test_chain_run_restores_and_rebuilds_the_gold_day(shopee_tenants, owner_engine):
    """A7 end to end, as ``juli_app``: the chain's ``run_shop`` restores the wiped keys and the
    gold step's ``_rebuild_restored`` puts ``detail.cancelled_*`` back on the day."""
    from juli_backend.jobs import shop_chain
    from juli_backend.services.shopee_analytics import materialize

    a, _b = shopee_tenants
    day = "2026-10-26"
    on = date.fromisoformat(day)
    stated = {"cancelled_sales": 50000, "cancelled_orders": 2}
    await _post(a.shop_id, "shop_overview", _overview(day, EARLY, "0.3.45", sales=900, **stated))
    await _post(a.shop_id, "shop_overview", _overview(day, LATE, "0.3.46", sales=1000, orders=9))
    _wipe(owner_engine, a.shop_id, day)
    detail = (
        "SELECT detail::jsonb->>'cancelled_gmv', detail::jsonb->>'cancelled_orders' "
        "FROM public.shop_metrics_daily WHERE day = :day AND order_type = 'confirmed'"
    )
    async with juli_app_async_sessionmaker() as factory:
        async with factory() as session:
            async with with_shop_scope(session, a.shop_id):
                await materialize.rebuild_days(session, a.shop_id, [on])
                await session.commit()
        assert [tuple(r) for r in await _query(a.shop_id, detail, day=on)] == [(None, None)]
        done = await extra_rederive.run_shop(
            factory, a.shop_id, now=datetime(2026, 11, 4, 3, 0, tzinfo=UTC)
        )
        assert on in done.days  # (a day an earlier test left wiped may come back too)
        await shop_chain._rebuild_restored(factory, a.shop_id, sorted(done.days))
    assert [tuple(r) for r in await _query(a.shop_id, detail, day=on)] == [("50000", "2")]


async def test_the_latest_stated_value_is_restored(shopee_tenants, owner_engine):
    """Two older raws state the key: the newer of them (the latest stated figure) comes back,
    never an earlier one (owner rule: keep the earlier STATED figure, the last one stated)."""
    a, _b = shopee_tenants
    day = "2026-10-27"
    await _post(
        a.shop_id,
        "shop_overview",
        _overview(day, "2026-11-01T07:00:00+07:00", "0.3.44", sales=800, cancelled_sales=111),
    )
    await _post(
        a.shop_id, "shop_overview", _overview(day, EARLY, "0.3.45", sales=900, cancelled_sales=222)
    )
    await _post(a.shop_id, "shop_overview", _overview(day, LATE, "0.3.46", sales=1000))
    _wipe(owner_engine, a.shop_id, day)

    await _run(a.shop_id)

    (after,) = await _state(a.shop_id, day)
    assert after[-2] == 222


_WHERE = "WHERE shop_id = :s AND day = :d AND dataset = 'shop_overview'"
DROP_NEW_BUYERS_AND_RETURNED = (
    "UPDATE public.platform_daily_metrics SET extra = extra - 'new_buyers' - 'returned_orders' "
    + _WHERE
)
NULL_CANCELLED_ORDERS = (
    "UPDATE public.platform_daily_metrics "
    "SET extra = extra || jsonb_build_object('cancelled_orders', null) " + _WHERE
)


def _extra(owner_engine, shop_id, day: str, sql: str) -> None:
    """One owner-side edit (a fixed statement above) of the day's stored shop_overview ``extra``."""
    with owner_engine.begin() as conn:
        conn.execute(text(sql), {"s": shop_id, "d": date.fromisoformat(day)})


async def test_a_refused_all_zero_capture_is_never_reapplied(shopee_tenants, owner_engine):
    """Verifier MED-1: good raw (cancelled 2), then an all-zero capture the gateway refused (its
    raw stays stored), then the wiping post. The re-derive runs the gateway's all-zero rule, so
    the good figure comes back, never the refused 0."""
    a, _b = shopee_tenants
    day = "2026-10-28"
    await _post(
        a.shop_id,
        "shop_overview",
        _overview(
            day, "2026-11-01T07:00:00+07:00", "0.3.45", sales=900, orders=3, cancelled_orders=2
        ),
    )
    zero = {"sales": 0, "orders": 0, "cancelled_orders": 0, "cancelled_sales": 0}
    await _post(a.shop_id, "shop_overview", _overview(day, EARLY, "0.3.45", **zero))
    (kept,) = await _state(a.shop_id, day)
    assert kept[-1] == 2  # the gateway refused the all-zero capture
    await _post(a.shop_id, "shop_overview", _overview(day, LATE, "0.3.46", sales=1000, orders=9))
    _wipe(owner_engine, a.shop_id, day)

    await _run(a.shop_id)

    (after,) = await _state(a.shop_id, day)
    assert after[-1] == 2


async def test_a_key_outside_the_allowlist_is_not_restored(shopee_tenants, owner_engine):
    """Verifier MED-2: only the audited wipe comes back (shop_overview / shop_overview_period,
    ``cancelled_*`` / ``returned_*``); another key a later post dropped stays dropped."""
    a, _b = shopee_tenants
    day = "2026-10-29"
    await _post(
        a.shop_id,
        "shop_overview",
        _overview(day, EARLY, "0.3.45", sales=900, new_buyers=7, returned_orders=1),
    )
    await _post(a.shop_id, "shop_overview", _overview(day, LATE, "0.3.46", sales=1000))
    _extra(owner_engine, a.shop_id, day, DROP_NEW_BUYERS_AND_RETURNED)

    done = await _run(a.shop_id)

    keys = (
        "SELECT jsonb_exists(extra, 'new_buyers'), (extra->>'returned_orders')::int "
        + STATE[STATE.index("FROM") :]
    )
    assert [tuple(r) for r in await _query(a.shop_id, keys, day=date.fromisoformat(day))] == [
        (False, 1)
    ]
    assert done.key_names == {"returned_orders"}
    assert "new_buyers" not in extra_rederive.REDERIVE_KEY_PREFIXES
    assert extra_rederive.REDERIVE_DATASETS == frozenset({"shop_overview", "shop_overview_period"})


async def test_an_explicit_null_key_is_left_alone(shopee_tenants, owner_engine):
    """Verifier LOW-6: a stored key holding an explicit null is stated, not missing: the re-derive
    leaves it null."""
    a, _b = shopee_tenants
    day = "2026-10-30"
    await _post(
        a.shop_id, "shop_overview", _overview(day, EARLY, "0.3.45", sales=900, cancelled_orders=4)
    )
    await _post(a.shop_id, "shop_overview", _overview(day, LATE, "0.3.46", sales=1000))
    _extra(owner_engine, a.shop_id, day, NULL_CANCELLED_ORDERS)
    (before,) = await _state(a.shop_id, day)
    assert before[-1] is None

    await _run(a.shop_id)

    nulls = (
        "SELECT jsonb_exists(extra, 'cancelled_orders'), jsonb_typeof(extra->'cancelled_orders') "
        + STATE[STATE.index("FROM") :]
    )
    assert [tuple(r) for r in await _query(a.shop_id, nulls, day=date.fromisoformat(day))] == [
        (True, "null")
    ]
