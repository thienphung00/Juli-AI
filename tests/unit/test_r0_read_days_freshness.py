"""R0.B6 / B8 / B9 / B11 (batch 1215): settled re-reads of the last REREAD_SETTLE_DAYS finished
days for every daily dataset, the freshness record (last day, complete, gaps), "no data" is
never 0, and the Ops flag for a shop below the R0 Connector release. Synthetic data only."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest

from juli_backend.models.ingest import IngestRawPayload
from juli_backend.services.ingest import freshness, min_version, read_days
from tests.support.builders import make_tenant

TODAY = date(2026, 12, 15)
NOW = datetime(2026, 12, 15, 3, 0, tzinfo=UTC)  # 10:00 GMT+7 on TODAY
DATASET = "item_traffic_sources"  # a daily dataset judged by its one-day posts


def _vn(day: date, hour: int) -> datetime:
    """A naive-UTC capture time at ``hour`` GMT+7 on ``day``."""
    return datetime(day.year, day.month, day.day, hour) - timedelta(hours=7)


def _post(shop_id, day: date, captured: datetime, dataset: str = DATASET) -> IngestRawPayload:
    return IngestRawPayload(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        dataset=dataset,
        source="extension",
        source_version="0.3.42",
        captured_at=captured,
        received_at=captured,
        period_start=day,
        period_end=day,
        granularity="day",
        order_type="none",
        content_hash=uuid.uuid4().hex,
        row_count=1,
        payload={},
    )


async def _covered(session, shop_id, *, settle: bool) -> set[date]:
    got = await read_days.covered_days(session, shop_id, "shopee", TODAY, now=NOW, settle=settle)
    return got.get(DATASET, set())


def test_every_daily_dataset_has_reread_days():
    first = TODAY - timedelta(days=read_days.WINDOW_DAYS)
    for dataset in read_days.DAILY_DATASETS:
        cut = read_days.settle_from(dataset, TODAY, first)
        if dataset in read_days.SETTLING_DATASETS:
            assert cut == first  # the settling datasets keep their whole-window rule
        elif dataset == "order_income":
            assert cut is None  # judged by its settlements, not by a read day
        else:
            assert (
                cut
                == TODAY - timedelta(days=read_days.REREAD_SETTLE_DAYS)
                == TODAY - timedelta(days=7)
            )


async def test_a_day_read_before_it_settled_is_handed_out_again(session):
    _user, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    early, old, yesterday = date(2026, 12, 10), date(2026, 12, 1), TODAY - timedelta(days=1)
    session.add_all(
        [
            _post(shop.id, early, _vn(early + timedelta(days=1), 1)),  # 1 h after close
            _post(shop.id, old, _vn(old + timedelta(days=1), 1)),  # early, but > 7 days ago
            _post(shop.id, yesterday, _vn(TODAY, 1)),  # yesterday: not settled yet anyway
        ]
    )
    await session.flush()
    held = await _covered(session, shop.id, settle=True)
    assert early not in held  # read again, settled
    assert old in held and yesterday in held
    # the freshness record / Ops progress side (settle=False) keeps counting the early read
    assert {early, old, yesterday} <= await _covered(session, shop.id, settle=False)


async def test_later_post_replaces_partial(session):
    """A settled re-read (>= 24 h after close) covers the day an early read left open."""
    _user, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    day = date(2026, 12, 10)
    session.add(_post(shop.id, day, _vn(day + timedelta(days=1), 1)))
    await session.flush()
    assert day not in await _covered(session, shop.id, settle=True)
    session.add(_post(shop.id, day, _vn(day + timedelta(days=2), 2)))
    await session.flush()
    assert day in await _covered(session, shop.id, settle=True)


def test_refuses_capture_does_not_block_fuller_value():
    stored = {"clicks": 5, "orders": 1}
    # G1: a zero / empty capture never replaces a settled non-zero row
    assert read_days.refuses_capture(stored, settled=True, new={"clicks": 0, "orders": None})
    # a fuller (non-zero) capture always lands, settled or not
    assert not read_days.refuses_capture(stored, settled=True, new={"clicks": 9, "orders": 2})
    # an early stored read is replaced even by a zero capture (the settled read wins)
    assert not read_days.refuses_capture(stored, settled=False, new={"clicks": 0})


def _status(status: str, reason: str | None = None) -> freshness.DayStatus:
    return {"status": status, "reason": reason, "expires_on": TODAY + timedelta(days=30)}


def test_freshness_record_last_day_complete_gaps():
    d = date
    record = {
        "item_performance": {
            d(2026, 12, 12): _status(freshness.READ),
            d(2026, 12, 13): _status(freshness.MISSING),
            d(2026, 12, 14): _status(freshness.NOT_AVAILABLE, "no_data"),
        },
        "shop_traffic": {d(2026, 12, 14): _status(freshness.READ)},
    }
    got = freshness.dataset_freshness(record)
    item = got["item_performance"]
    assert item["last_day"] == d(2026, 12, 12)
    assert item["complete"] is False and item["gaps"] == [d(2026, 12, 13)]
    assert item["not_available"] == {d(2026, 12, 14): "no_data"}
    assert got["shop_traffic"] == {
        "last_day": d(2026, 12, 14),
        "complete": True,
        "gaps": [],
        "not_available": {},
    }


def test_missing_day_returns_no_data_not_zero():
    # a day never read is a gap with no figure: there is no 0 anywhere in its record
    record = {"item_performance": {date(2026, 12, 13): _status(freshness.MISSING)}}
    got = freshness.dataset_freshness(record)["item_performance"]
    assert got["last_day"] is None and got["gaps"] == [date(2026, 12, 13)]
    assert not any(type(v) is int for v in got.values())  # no figure, never a 0


@pytest.mark.parametrize(
    ("known", "flag"),
    [
        (["0.3.38", "0.3.42"], "0.3.42"),
        (["0.3.42", "0.3.43"], None),
        (["0.3.44"], None),
        ([], None),
    ],
)
def test_ops_flags_shop_below_r0_version(known, flag):
    assert freshness.below_release(known) == flag


def test_hard_minimum_unchanged():
    # R0 adds a release flag, never a new hard minimum (D473 Q1, G-NOBLOCK)
    assert min_version.MIN_SUPPORTED == min_version.VERSION_0_3_38
    assert min_version.at_least("0.3.42", min_version.MIN_SUPPORTED)


async def test_connector_release_reports_the_flag_without_refusing(session):
    _user, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    session.add(_post(shop.id, date(2026, 12, 14), _vn(TODAY, 1)))
    await session.flush()
    got = await freshness.connector_release(session, shop.id, now=NOW)
    assert got["newest_version"] == "0.3.42" and got["release"] == "0.3.43"
    assert got["below_release"] is True and got["below_minimum"] is False
