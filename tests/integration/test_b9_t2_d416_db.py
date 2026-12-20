"""D416 on real Postgres, as ``juli_app`` under RLS, through the gateway: the metrics upsert moves
``updated_at`` and reports a change only when a stored value changed (one ``RETURNING``), and a
partial capture lands. ETL-R2: the change rides on the ``shop.ingested`` event and the chain's
gold step marks the bump. Synthetic tenants and values only; the SQLite twin is
``tests/unit/test_b9_t2_connector_guards.py``.

Each test writes its OWN day (the module-scoped tenants keep every committed row)."""

from __future__ import annotations

from datetime import date, datetime

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services import ingest as svc
from tests.integration.test_ingest_two_tenant import juli_app_session
from tests.integration.test_shopee_precedence_db import _body, _query
from tests.support.postgres import requires_postgres

pytestmark = [requires_postgres]

CARD = "psd_label_product_card"
ROW = (
    "SELECT gmv::int, orders::int, extract(minute FROM captured_at)::int AS captured, "
    "extract(minute FROM updated_at)::int AS updated FROM public.platform_daily_metrics "
    "WHERE dataset = 'traffic_overview' AND day = :day AND segment = 'all'"
)


async def _post(shop_id, body: dict, minute: int) -> bool:
    """Post ``body`` at request time 2026-11-04 03:<minute> UTC, then run the chain's gold step
    on the event the gateway emitted, in the same transaction (ETL-R2: the gateway rebuilds
    nothing inline). True when a data-version bump is marked (``data_version.has_pending``
    before the commit); it must agree with the event's ``changed`` (D416)."""
    from juli_backend.services.ingest import events
    from juli_backend.services.kpi_cache import data_version
    from juli_backend.workers import shop_chain

    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            await svc.ingest(
                session,
                shop_id=shop_id,
                platform="shopee",
                dataset="traffic_overview",
                body=svc.IngestBody.model_validate(body),
                token_id=None,
                now=datetime(2026, 11, 4, 3, minute),
            )
            assert not data_version.has_pending(session), "the gateway marks no bump itself"
            emitted = events.take_pending(session)  # the chain's events, not a dispatcher's
            assert [e.dataset for e in emitted] == ["traffic_overview"]
            rebuilds = await shop_chain.apply_gold(session, shop_id, emitted)
        bumped = data_version.has_pending(session)
        assert bumped == emitted[0].changed == (rebuilds == 1)
        await session.commit()
    return bumped


def _traffic(day: str, captured_at: str, sales: int, **over) -> dict:
    rows = [{"date": day, "source": CARD, "sales": sales, "orders": 2}]
    return _body(
        rows,
        source="extension",
        day=day,
        captured_at=captured_at,
        order_type="confirmed",
        source_version="0.3.41",
        **over,
    )


async def test_d416_an_unchanged_figure_keeps_updated_at_and_marks_no_bump(shopee_tenants):
    a, _b = shopee_tenants
    day = "2026-10-25"
    assert await _query(a.shop_id, ROW, day=date.fromisoformat(day)) == []
    assert await _post(a.shop_id, _traffic(day, "2026-11-03T09:20:00+07:00", 900), 1) is True
    # the same figures again, partial (not a duplicate post): the capture moves, nothing else
    partial = _traffic(day, "2026-11-03T09:40:00+07:00", 900, complete=False)
    assert await _post(a.shop_id, partial, 2) is False
    (row,) = await _query(a.shop_id, ROW, day=date.fromisoformat(day))
    assert tuple(row) == (900, 2, 40, 1)
    # a changed figure lands, moves updated_at and marks the bump
    changed = _traffic(day, "2026-11-03T09:50:00+07:00", 950, complete=False)
    assert await _post(a.shop_id, changed, 3) is True
    (row,) = await _query(a.shop_id, ROW, day=date.fromisoformat(day))
    assert tuple(row) == (950, 2, 50, 3)
