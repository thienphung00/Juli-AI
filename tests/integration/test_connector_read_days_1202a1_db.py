"""batch-1202-a1 on real Postgres, as ``juli_app`` under the shop's RLS scope.

- R6: a multi-day post marks no day of a per-day dataset (ads per product, item and affiliate
  datasets); shop totals and shop traffic count a multi-day post only on the days it stored a row
  for, and a 1-day post (an empty one too) reads its day;
- R13: payment days are judged by the settlements, not by the post dates: a payment post dated
  the day it was read covers nothing, a settled order day is no hole, an unpaid due one is.

Synthetic tenants only; every write is rolled back with the session.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services.ingest import read_days
from tests.integration.test_ingest_two_tenant import juli_app_session, shopee_tenants
from tests.support.postgres import requires_postgres
from tests.unit.test_connector_read_days import (
    NOW_UTC,
    TODAY,
    _metric,
    _order_line,
    _post,
    _settled,
)

pytestmark = [requires_postgres]

__all__ = ["shopee_tenants"]  # the module fixture, used below


async def test_r6_per_day_and_shop_totals_and_r13_settlements_on_postgres(shopee_tenants):
    shop_id = shopee_tenants[0].shop_id
    d = date
    posts = [
        _post(shop_id, "order_lines", d(2026, 10, 20), d(2026, 11, 18)),
        _post(shop_id, "order_income", d(2026, 11, 18), d(2026, 11, 18)),
    ]
    for dataset in sorted(read_days.PER_DAY_DATASETS):
        posts += [
            _post(shop_id, dataset, d(2026, 11, 13), d(2026, 11, 16)),
            _post(shop_id, dataset, d(2026, 11, 12), d(2026, 11, 12)),
        ]
    for dataset in ("shop_overview", "shop_traffic"):
        posts += [
            _post(shop_id, dataset, d(2026, 11, 12), d(2026, 11, 18)),
            _post(shop_id, dataset, d(2026, 11, 1), d(2026, 11, 1)),  # empty 1-day read
            *(
                _metric(shop_id, d(2026, 11, n), "all", dataset, "total")
                for n in range(12, 18)  # 18/11 has no row
            ),
        ]
    dt = datetime
    ref_paid, ref_due = uuid.uuid4().hex * 2, uuid.uuid4().hex * 2
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            session.add_all(posts)
            session.add_all(
                [
                    _order_line(
                        shop_id, ref_due, dt(2026, 11, 10, 9), completed=dt(2026, 11, 12, 9)
                    ),
                    _order_line(
                        shop_id, ref_paid, dt(2026, 11, 11, 9), completed=dt(2026, 11, 12, 9)
                    ),
                    _settled(shop_id, ref_paid),
                ]
            )
            await session.flush()
            covered = await read_days.covered_days(session, shop_id, "shopee", TODAY, now=NOW_UTC)
            held = await read_days.covered_days(
                session, shop_id, "shopee", TODAY, extension_only=False, now=NOW_UTC
            )
    missing = read_days.missing_by_dataset(covered, TODAY)
    for dataset in read_days.PER_DAY_DATASETS:
        holes = set(missing[dataset]["missing"])
        assert "2026-11-12" not in holes, dataset
        assert {"2026-11-13", "2026-11-14", "2026-11-15", "2026-11-16"} <= holes, dataset
        assert len(holes) == 29, dataset
    for dataset in ("shop_overview", "shop_traffic"):
        holes = set(missing[dataset]["missing"])
        assert "2026-11-18" in holes and "2026-11-01" not in holes, dataset
        assert not {f"2026-11-{n}" for n in range(12, 18)} & holes, dataset
        assert date(2026, 11, 18) in held[dataset], dataset  # held still counts the post
    assert missing["order_income"] == {"missing": ["2026-11-10"]}
    assert len(held["order_income"]) == 29
