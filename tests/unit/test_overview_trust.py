"""D712/D713 (GAP-overview-untrusted-one-day-r1, GAP-unknown-overview-reread-r1): the unknown
shop totals day marker. A ``shop_overview`` day is untrusted when a Connector row of it comes
from a ONE-DAY post and the row's own version is older than 0.3.54 (those Connectors posted the
last hour of the hourly one-day answer), and no row of the day carries 0.3.54 or later. The rule
has no window (the gold writer shows such a day as unknown however old); the 0.3.54 re-read uses
the same rule inside the shop_overview window. An identical 0.3.54 re-post (a gateway duplicate)
stamps its version on the rows, so the day becomes trusted, and the post counts as changed so
the day is rebuilt in gold. Synthetic shop, no client data."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.services.ingest import events, gateway, read_days
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.schemas import IngestBody
from juli_backend.workers import shop_chain
from tests.support.overview_trust import one_day_extension_post
from tests.unit.test_shopee_file_datasets import _shop

TODAY = date(2026, 12, 29)
START, END = date(2026, 9, 1), date(2026, 12, 28)
OLD_ONE_DAY = date(2026, 12, 25)
OCTOBER_ONE_DAY = date(2026, 10, 20)  # past the 30-day re-read window: stays unknown


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


async def _marked(session, shop_id, start: date = START, end: date = END) -> set[date]:
    return await read_days.untrusted_overview_days(
        session, shop_id=shop_id, platform="shopee", start=start, end=end
    )


async def test_a_one_day_row_of_an_older_connector_is_marked(session):
    shop = await _shop(session)
    one_day_extension_post(session, shop_id=shop.id, day=OLD_ONE_DAY, version="0.3.53")
    await session.commit()
    assert await _marked(session, shop.id) == {OLD_ONE_DAY}


async def test_the_marker_has_no_window(session):
    shop = await _shop(session)
    one_day_extension_post(session, shop_id=shop.id, day=OCTOBER_ONE_DAY, version="0.3.11")
    await session.commit()
    assert OCTOBER_ONE_DAY in await _marked(session, shop.id)
    # the re-read (inside the shop_overview window) does not ask for it: it stays unknown
    assert OCTOBER_ONE_DAY not in await read_days.one_day_totals_days(
        session, shop.id, "shopee", TODAY
    )


async def test_a_multi_day_post_is_not_marked(session):
    shop = await _shop(session)
    one_day_extension_post(
        session,
        shop_id=shop.id,
        day=date(2026, 12, 22),
        version="0.3.48",
        period_start=date(2026, 12, 20),
        period_end=date(2026, 12, 23),
    )
    await session.commit()
    assert await _marked(session, shop.id) == set()


async def test_a_day_written_by_0354_is_trusted(session):
    shop = await _shop(session)
    one_day_extension_post(session, shop_id=shop.id, day=OLD_ONE_DAY, version="0.3.54")
    await session.commit()
    assert await _marked(session, shop.id) == set()


async def test_the_row_version_decides_not_the_payload_version(session):
    # D713: an identical 0.3.54 re-read keeps the old payload but stamps 0.3.54 on the rows
    shop = await _shop(session)
    one_day_extension_post(
        session, shop_id=shop.id, day=OLD_ONE_DAY, version="0.3.53", row_version="0.3.54"
    )
    await session.commit()
    assert await _marked(session, shop.id) == set()


async def test_each_order_type_must_be_re_read(session):
    # verify M1: each order type is its own post; a 0.3.54 run that re-posted "placed" and stopped
    # leaves the "confirmed" last hour in place, so the day stays untrusted (and is re-read)
    shop = await _shop(session)
    one_day_extension_post(
        session, shop_id=shop.id, day=OLD_ONE_DAY, version="0.3.53", order_types=("confirmed",)
    )
    one_day_extension_post(
        session, shop_id=shop.id, day=OLD_ONE_DAY, version="0.3.54", order_types=("placed",)
    )
    await session.commit()
    assert await _marked(session, shop.id) == {OLD_ONE_DAY}
    one_day_extension_post(
        session, shop_id=shop.id, day=OLD_ONE_DAY, version="0.3.53", order_types=("paid",)
    )
    one_day_extension_post(
        session,
        shop_id=shop.id,
        day=date(2026, 12, 26),
        version="0.3.53",
        row_version="0.3.54",
    )
    await session.commit()
    assert await _marked(session, shop.id) == {OLD_ONE_DAY}


async def test_a_stale_paid_row_alone_does_not_mark_the_day(session):
    # verify-r2 M2: gold reads placed and confirmed; 0.3.54 may never re-post "paid" (no
    # headline), so a stale paid row must not keep the day unknown and re-read for ever
    shop = await _shop(session)
    one_day_extension_post(
        session,
        shop_id=shop.id,
        day=OLD_ONE_DAY,
        version="0.3.54",
        order_types=("placed", "confirmed"),
    )
    one_day_extension_post(
        session, shop_id=shop.id, day=OLD_ONE_DAY, version="0.3.53", order_types=("paid",)
    )
    one_day_extension_post(
        session, shop_id=shop.id, day=date(2026, 12, 24), version="0.3.53", order_types=("paid",)
    )
    await session.commit()
    assert await _marked(session, shop.id) == set()


async def test_a_row_with_no_raw_payload_is_not_marked(session):
    shop = await _shop(session)
    one_day_extension_post(session, shop_id=shop.id, day=OLD_ONE_DAY)
    await session.flush()
    await session.execute(
        PlatformDailyMetric.__table__.update()
        .where(PlatformDailyMetric.shop_id == shop.id)
        .values(raw_payload_id=None)
    )
    await session.commit()
    assert await _marked(session, shop.id) == set()


async def test_a_one_day_row_with_an_unreadable_version_is_marked(session):
    # a version that does not parse is not known to be 0.3.54 or later: the day is untrusted
    shop = await _shop(session)
    one_day_extension_post(session, shop_id=shop.id, day=OLD_ONE_DAY, version="dev")
    await session.commit()
    assert await _marked(session, shop.id) == {OLD_ONE_DAY}


async def test_the_range_and_the_shop_bound_the_answer(session):
    shop, other = await _shop(session), await _shop(session)
    one_day_extension_post(session, shop_id=shop.id, day=OLD_ONE_DAY)
    one_day_extension_post(session, shop_id=other.id, day=date(2026, 12, 24))
    await session.commit()
    assert await _marked(session, shop.id) == {OLD_ONE_DAY}
    assert await _marked(session, shop.id, end=date(2026, 12, 24)) == set()
    assert await _marked(session, shop.id, start=OLD_ONE_DAY, end=OLD_ONE_DAY) == {OLD_ONE_DAY}


async def test_a_file_row_is_never_marked(session):
    shop = await _shop(session)
    one_day_extension_post(session, shop_id=shop.id, day=OLD_ONE_DAY)
    await session.flush()
    await session.execute(
        PlatformDailyMetric.__table__.update()
        .where(PlatformDailyMetric.shop_id == shop.id)
        .values(source="file", source_rank=1)
    )
    await session.commit()
    assert await _marked(session, shop.id) == set()


async def test_the_re_read_and_the_marker_share_one_rule(session):
    shop = await _shop(session)
    for day, version in (
        (OLD_ONE_DAY, "0.3.53"),
        (date(2026, 12, 24), "0.3.48"),
        (date(2026, 12, 23), "0.3.54"),
        (OCTOBER_ONE_DAY, "0.3.11"),
    ):
        one_day_extension_post(session, shop_id=shop.id, day=day, version=version)
    await session.commit()
    window = await read_days.one_day_totals_days(session, shop.id, "shopee", TODAY)
    assert window == {OLD_ONE_DAY, date(2026, 12, 24)}
    assert window == await _marked(session, shop.id, start=date(2026, 11, 29), end=END)


# -- the identical >= 0.3.54 re-post: trusted AND rebuilt (D713) ----------------------------------

ZERO_DAY = date(2026, 12, 20)


def _body(version: str, captured: str) -> dict[str, Any]:
    """A one-day shop totals post of a zero day (the last hour equals the day: identical rows)."""
    return {
        "source": "extension",
        "source_version": version,
        "captured_at": captured,
        "period": {
            "start": ZERO_DAY.isoformat(),
            "end": ZERO_DAY.isoformat(),
            "granularity": "day",
        },
        "order_type": "confirmed",
        "rows": [{"date": ZERO_DAY.isoformat(), "sales": 0, "orders": 0, "visitors": 0}],
    }


async def _post(session, shop, version: str, captured: str, now: datetime):
    result = await gateway.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="shop_overview",
        body=IngestBody.model_validate(_body(version, captured)),
        token_id=None,
        now=now,
    )
    return result, events.take_pending(session)


async def _first_post(session, shop, version: str = "0.3.53"):
    await _post(session, shop, version, "2026-12-23T03:00:00+00:00", datetime(2026, 12, 23, 3, 1))
    await session.commit()


async def _gold_built_at(session, shop_id) -> list[datetime]:
    stmt = select(ShopeeShopMetricsDaily.built_at).where(
        ShopeeShopMetricsDaily.shop_id == shop_id, ShopeeShopMetricsDaily.day == ZERO_DAY
    )
    return list((await session.execute(stmt)).scalars())


async def test_an_identical_0354_re_post_makes_the_day_trusted_and_rebuilt(session):
    shop = await _shop(session)
    await _first_post(session, shop)
    assert await _marked(session, shop.id) == {ZERO_DAY}

    result, posted = await _post(
        session, shop, "0.3.54", "2026-12-29T02:00:00+00:00", datetime(2026, 12, 29, 2, 1)
    )
    assert result.duplicate  # the gateway duplicate path: no value is written twice
    assert [(e.dataset, e.start, e.end, e.changed) for e in posted] == [
        ("shop_overview", ZERO_DAY, ZERO_DAY, True)
    ]
    rebuilt: set[date] = set()
    assert await shop_chain.apply_gold(session, shop.id, posted, rebuilt) == 1
    await session.commit()
    assert rebuilt == {ZERO_DAY}  # the stamped day is rebuilt in gold
    assert await _gold_built_at(session, shop.id)
    assert await _marked(session, shop.id) == set()  # and is trusted


async def test_a_same_version_duplicate_rebuilds_nothing(session):
    shop = await _shop(session)
    await _first_post(session, shop)
    result, posted = await _post(
        session, shop, "0.3.53", "2026-12-29T02:00:00+00:00", datetime(2026, 12, 29, 2, 1)
    )
    assert result.duplicate
    assert [e.changed for e in posted] == [False]
    assert await _marked(session, shop.id) == {ZERO_DAY}


async def test_an_older_duplicate_rebuilds_nothing_and_never_moves_the_version_back(session):
    shop = await _shop(session)
    await _first_post(session, shop, version="0.3.54")
    result, posted = await _post(
        session, shop, "0.3.53", "2026-12-29T02:00:00+00:00", datetime(2026, 12, 29, 2, 1)
    )
    assert result.duplicate
    assert [e.changed for e in posted] == [False]
    assert await _marked(session, shop.id) == set()
