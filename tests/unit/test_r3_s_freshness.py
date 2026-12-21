"""R3 s_freshness (D468b, coordinator answer 2026-12-21): one freshness for the screens.

The screens' payload keeps, per dataset, its newest STORED day exactly as before (no screen
change, D453 pt 2). The daily Connector datasets additionally carry what
``ingest.freshness.freshness`` / ``dataset_freshness`` say about them: the newest day read, whether
no day of the window is left to read, and how many days are. Period, order-line and snapshot
datasets keep only their stored-row newest day. ``loaders.load_freshness`` delegates to
``freshness.s_freshness``; there is no second computation. Synthetic shop.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from juli_backend.repositories import (
    PlatformDailyMetricsRepo,
    PlatformItemSnapshotsRepo,
    PlatformPeriodMetricsRepo,
    ShopeeOrderLinesRepo,
)
from juli_backend.services.ingest import freshness as fr
from juli_backend.services.ingest.read_days import vietnam_today
from juli_backend.services.shopee_analytics import loaders
from juli_backend.services.shopee_analytics.queries import freshness_json
from tests.support.shopee_analytics import CUR_END, CUR_START, seed_shopee_shop

pytestmark = pytest.mark.timeout(180)

ADDED = {"last_read", "complete", "gaps"}
NOW = datetime(2026, 10, 8, 3, 0, tzinfo=UTC)


async def _stored_reference(session, shop_id) -> dict[str, Any]:
    """The payload as ``loaders.load_freshness`` built it on 2de870514 (the reference)."""
    daily = await PlatformDailyMetricsRepo(session).latest_days(shop_id)
    periods = await PlatformPeriodMetricsRepo(session).latest_ends(shop_id)
    bounds = await ShopeeOrderLinesRepo(session).day_bounds(shop_id)
    snap = await PlatformItemSnapshotsRepo(session).latest_capture(shop_id)
    out: dict[str, Any] = {
        **{d: {"kind": "daily", "latest_day": day} for d, day in daily.items()},
        **{d: {"kind": "period", "latest_day": end} for d, end in periods.items()},
    }
    if bounds is not None:
        out["order_lines"] = {"kind": "orders", "latest_day": bounds[1]}
    if snap is not None:
        out["item_snapshots"] = {"kind": "snapshot", "latest_day": snap.date()}
    return out


async def test_the_payload_is_unchanged_apart_from_the_added_read_fields(session):
    seeded = await seed_shopee_shop(session, rules=True)
    got = await loaders.load_freshness(session, seeded.shop_id, now=NOW)
    ref = await _stored_reference(session, seeded.shop_id)
    assert {k: {f: v[f] for f in ("kind", "latest_day")} for k, v in got.items()} == ref
    before = freshness_json(ref, CUR_END)
    after = freshness_json(got, CUR_END)
    assert after["as_of"] == before["as_of"]
    for name, row in after["datasets"].items():
        assert {k: v for k, v in row.items() if k not in ADDED} == before["datasets"][name]


async def test_daily_datasets_carry_the_connector_read_record(session):
    seeded = await seed_shopee_shop(session, rules=True)
    got = await loaders.load_freshness(session, seeded.shop_id, now=NOW)
    record = fr.dataset_freshness(
        await fr.freshness(session, seeded.shop_id, "shopee", today=vietnam_today(NOW), now=NOW)
    )
    daily = [name for name, v in got.items() if v["kind"] == "daily" and name in record]
    assert daily, "the synthetic shop has daily Connector datasets"
    for name in daily:
        assert got[name]["last_read"] == record[name]["last_day"]
        assert got[name]["complete"] is record[name]["complete"]
        assert got[name]["gaps"] == len(record[name]["gaps"])
    for name, v in got.items():
        if v["kind"] != "daily":
            assert not ADDED & set(v), name  # period / orders / snapshot: stored day only


async def test_a_shop_on_another_platform_gets_no_shopee_read_fields(session):
    """Verifier finding 2: the read record is the Shopee Connector's; for a TikTok shop the
    stored days stand alone (no ``last_read`` / ``complete`` / ``gaps`` judged as Shopee)."""
    seeded = await seed_shopee_shop(session, rules=True)
    shopee = await loaders.load_freshness(session, seeded.shop_id, now=NOW)
    other = await loaders.load_freshness(session, seeded.shop_id, platform="tiktok", now=NOW)
    assert any(ADDED & set(v) for v in shopee.values())
    assert not any(ADDED & set(v) for v in other.values())
    assert {k: (v["kind"], v["latest_day"]) for k, v in other.items()} == {
        k: (v["kind"], v["latest_day"]) for k, v in shopee.items()
    }


async def test_the_tiktok_channel_split_asks_tiktok_stored_days_only(session, monkeypatch):
    from datetime import timedelta

    from juli_backend.services.shopee_analytics import channel_split, materialize
    from tests.unit.test_b6_x1_tiktok_parity import DAY, FIRST, _tiktok_shop

    seen: list[tuple[str, bool]] = []
    real = fr.s_freshness

    async def spy(session, shop_id, *, platform="shopee", now=None, read_record=True):
        seen.append((str(platform), read_record))
        return await real(session, shop_id, platform=platform, now=now, read_record=read_record)

    monkeypatch.setattr(fr, "s_freshness", spy)
    shop = await _tiktok_shop(session, settled=6)
    await materialize.rebuild_days(
        session, shop.id, [FIRST + timedelta(days=i) for i in range(6)] + [DAY]
    )
    await channel_split.channel_split(
        session, shop.id, period="custom", start=FIRST, end=DAY, platform="tiktok"
    )
    # G-SPEED: "Số liệu đến" shows only the stored day, so the split skips the read record
    assert seen and set(seen) == {("tiktok", False)}


async def test_without_the_read_record_only_the_stored_days_are_read(session):
    seeded = await seed_shopee_shop(session, rules=True)
    got = await loaders.load_freshness(session, seeded.shop_id, now=NOW, read_record=False)
    ref = await _stored_reference(session, seeded.shop_id)
    assert got == ref


async def test_the_overview_reads_the_stored_days_only_until_a_screen_shows_the_record(
    session, monkeypatch
):
    """G-SPEED (coordinator decision a, 2026-12-21): no screen shows last_read / complete / gaps
    yet, so the overview's freshness payload keeps the base cost (the stored days only)."""
    from juli_backend.services.shopee_analytics import queries

    seen: list[bool] = []
    real = fr.s_freshness

    async def spy(session, shop_id, *, platform="shopee", now=None, read_record=True):
        seen.append(read_record)
        return await real(session, shop_id, platform=platform, now=now, read_record=read_record)

    monkeypatch.setattr(fr, "s_freshness", spy)
    seeded = await seed_shopee_shop(session, rules=True)
    body = await queries.overview(
        session, seeded.shop_id, period="custom", start=CUR_START, end=CUR_END
    )
    assert seen == [False]
    assert not any(ADDED & set(v) for v in body["freshness"]["datasets"].values())
