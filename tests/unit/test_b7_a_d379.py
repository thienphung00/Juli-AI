"""Batch 7 track A, D379 (owner 2026-12-08): the server side of the orders / affiliate / budget
fixes.

- A Connector post read before its last day ended (GMT+7) does not cover that day (an order list
  read at 18:00 misses the evening's orders), so the day stays a hole and is planned again.
- An affiliate KOL / product / commission period day whose only post is an early 0-row answer while
  the shop's affiliate dashboard shows data for that day is re-opened as a hole (automatic repair:
  no manual step, no shop id); an empty answer read 3+ days after the day is accepted.
- The Ops alert row and e-mail name orders / order_income no computer read today for 6+ hours.
- Ops problems carry ``reason`` (the outcome after its head) and ``day``; ``waiting_data`` is no
  error.
- One computer per page and day (Connector >= 0.3.39): ``skip_readers``; a standby acts for the
  primary's failed readers only; older Connectors keep the 0.3.38 rule.
Synthetic values only (SQLite).
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from juli_backend.models.ops import OpsAuditLog
from juli_backend.services.ingest import freshness, min_version, read_day_claims, read_days
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.reader_status import status_of
from juli_backend.services.shopee_recommendations.reader_problems import problems_of, reason_of
from tests.unit.test_connector_read_days import _metric, _post
from tests.unit.test_ingest_gateway import _shopee_tenant

TODAY = date(2026, 12, 12)
#: 10:00 VN
NOW = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)
YDAY = TODAY - timedelta(days=1)


@pytest.fixture(autouse=True)
def stores(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


def _vn(day: date, hour: int) -> datetime:
    """``hour`` o'clock VN of ``day`` as naive UTC (the stored captured_at)."""
    return datetime(day.year, day.month, day.day, hour) - timedelta(hours=7)


def _read_at(shop_id, dataset, start, end, captured: datetime, rows: int = 0):
    post = _post(shop_id, dataset, start, end)
    post.captured_at = post.received_at = captured
    post.row_count = rows
    return post


async def _covered(session, shop_id) -> dict[str, set[date]]:
    return await read_days.covered_days(session, shop_id, "shopee", TODAY, now=NOW)


# -- a read before the day ended does not cover it ------------------------------------------------


async def test_an_order_post_read_before_its_last_day_ended_does_not_cover_that_day(session):
    _user, shop = await _shopee_tenant(session)
    # read at 18:14 VN of YDAY, naming YDAY as its newest order day: YDAY's evening is not in it
    session.add(_read_at(shop.id, "order_lines", YDAY - timedelta(days=3), YDAY, _vn(YDAY, 18), 5))
    await session.flush()
    covered = (await _covered(session, shop.id)).get("order_lines", set())
    assert YDAY not in covered
    assert {YDAY - timedelta(days=n) for n in (1, 2, 3)} <= covered


async def test_the_same_post_read_after_midnight_covers_its_last_day(session):
    _user, shop = await _shopee_tenant(session)
    session.add(_read_at(shop.id, "order_lines", YDAY - timedelta(days=3), YDAY, _vn(TODAY, 0), 5))
    await session.flush()
    assert YDAY in (await _covered(session, shop.id))["order_lines"]


async def test_a_file_import_is_not_cut_by_its_capture_time(session):
    _user, shop = await _shopee_tenant(session)
    post = _read_at(shop.id, "order_lines", YDAY, YDAY, _vn(YDAY, 9), 5)
    post.source = "file"
    session.add(post)
    await session.flush()
    covered = await read_days.covered_days(
        session, shop.id, "shopee", TODAY, now=NOW, extension_only=False
    )
    assert YDAY in covered.get("order_lines", set())


async def test_a_two_day_post_read_on_its_last_day_stays_multi_day_for_r6(session):
    """Verifier (b): a D-1..D post read on day D is cut to D-1 but is still a 2-day post: it reads
    no single day of a per-day dataset (R6), so D-1 is not covered by it."""
    _user, shop = await _shopee_tenant(session)
    dataset = "item_performance"
    session.add(_read_at(shop.id, dataset, YDAY - timedelta(days=1), YDAY, _vn(YDAY, 18), 5))
    await session.flush()
    covered = (await _covered(session, shop.id)).get(dataset, set())
    assert YDAY - timedelta(days=1) not in covered and YDAY not in covered


async def test_a_one_day_post_read_after_its_day_still_covers_it(session):
    _user, shop = await _shopee_tenant(session)
    dataset = "item_performance"
    session.add(_read_at(shop.id, dataset, YDAY, YDAY, _vn(TODAY, 1), 5))
    await session.flush()
    assert YDAY in (await _covered(session, shop.id)).get(dataset, set())


# -- affiliate: an early empty answer on a day the dashboard shows data is a hole -----------------

KOL = "affiliate_partner_period"


def _dashboard(shop_id, day, orders: int):
    row = _metric(shop_id, day, "all", dataset="affiliate_shop_period", stream="affiliate")
    row.orders = Decimal(orders)
    return row


async def test_an_early_empty_affiliate_day_with_dashboard_data_is_reopened(session):
    _user, shop = await _shopee_tenant(session)
    day = TODAY - timedelta(days=2)
    session.add(_read_at(shop.id, KOL, day, day, _vn(TODAY, 8)))  # 0 rows, read 2 days after
    session.add(_dashboard(shop.id, day, orders=4))
    await session.flush()
    assert day not in (await _covered(session, shop.id)).get(KOL, set())


async def test_an_early_empty_affiliate_day_without_dashboard_data_is_read(session):
    _user, shop = await _shopee_tenant(session)
    day = TODAY - timedelta(days=2)
    session.add(_read_at(shop.id, KOL, day, day, _vn(TODAY, 8)))
    session.add(_dashboard(shop.id, day, orders=0))
    await session.flush()
    assert day in (await _covered(session, shop.id))[KOL]


async def test_an_empty_affiliate_answer_read_three_days_later_is_accepted(session):
    _user, shop = await _shopee_tenant(session)
    day = TODAY - timedelta(days=4)
    session.add(_read_at(shop.id, KOL, day, day, _vn(day + timedelta(days=3), 8)))
    session.add(_dashboard(shop.id, day, orders=4))
    await session.flush()
    assert day in (await _covered(session, shop.id))[KOL]


async def test_an_affiliate_day_with_rows_is_read_whatever_the_dashboard(session):
    _user, shop = await _shopee_tenant(session)
    day = TODAY - timedelta(days=2)
    session.add(_read_at(shop.id, KOL, day, day, _vn(TODAY, 8), rows=3))
    session.add(_dashboard(shop.id, day, orders=4))
    await session.flush()
    assert day in (await _covered(session, shop.id))[KOL]


# -- Ops alert: orders unread for 6+ hours --------------------------------------------------------


async def _run(session, shop_id, at: datetime, outcomes: dict[str, str]):
    from juli_backend.services.ops import audit

    await audit.record(
        session,
        audit.SYSTEM_ACTOR,
        "system_connector_tick",
        shop_id=shop_id,
        after={"kind": "run", "trigger": "daily", "day": TODAY.isoformat(), "outcomes": outcomes},
        at=at,
    )


async def test_orders_no_computer_read_today_for_six_hours_are_in_the_alert_row_and_mail(session):
    _user, shop = await _shopee_tenant(session)
    await _run(
        session, shop.id, _vn(TODAY, 6), {"orders": "open_failed", "order_income": "open_failed"}
    )
    await _run(session, shop.id, _vn(TODAY, 9), {"orders": "open_failed", "ads": "done:ads=posted"})
    await session.flush()
    at_13 = _vn(TODAY, 13).replace(tzinfo=UTC)
    assert await freshness.unread_orders(session, shop.id, now=at_13) == {
        "orders": 7,
        "order_income": 7,
    }
    after = await freshness.alert_content(session, shop.id, now=at_13)
    assert after is not None and after["orders_unread_hours"] == {"orders": 7, "order_income": 7}
    _subject, body = freshness.alert_body([(shop.id, after)])
    assert "đơn hàng chưa đọc quá 6 giờ (order_income 7 giờ, orders 7 giờ)" in body


async def test_orders_read_by_another_computer_or_within_six_hours_raise_nothing(session):
    _user, shop = await _shopee_tenant(session)
    await _run(
        session, shop.id, _vn(TODAY, 6), {"orders": "open_failed", "order_income": "open_failed"}
    )
    await session.flush()
    # 5 h after the first report: too early
    assert (
        await freshness.unread_orders(session, shop.id, now=_vn(TODAY, 11).replace(tzinfo=UTC))
        == {}
    )
    # a second computer read both (an empty income queue is a read)
    await _run(
        session,
        shop.id,
        _vn(TODAY, 9),
        {"orders": "done:order_lines=posted", "order_income": "no_orders"},
    )
    await session.flush()
    assert (
        await freshness.unread_orders(session, shop.id, now=_vn(TODAY, 14).replace(tzinfo=UTC))
        == {}
    )


async def test_no_run_report_today_is_not_an_orders_alert(session):
    _user, shop = await _shopee_tenant(session)
    await _run(session, shop.id, _vn(YDAY, 6), {"orders": "open_failed"})
    await session.flush()
    assert (
        await freshness.unread_orders(session, shop.id, now=_vn(TODAY, 14).replace(tzinfo=UTC))
        == {}
    )


# -- Ops: the reason beside the label; waiting_data is no error -----------------------------------


def test_the_reason_is_what_follows_the_head():
    assert (
        reason_of("error:affiliate_commissions:empty_with_data")
        == "affiliate_commissions:empty_with_data"
    )
    assert reason_of("needs_template:shop_key_metrics|x") == "shop_key_metrics"
    assert reason_of("open_failed") is None


def test_problems_carry_reason_and_run_day():
    row = OpsAuditLog(
        id=uuid.uuid4(),
        action="system_connector_tick",
        at=datetime(2026, 12, 12, 3, 0),
        after={
            "kind": "run",
            "day": "2026-12-12",
            "outcomes": {"orders": "error:orders:0_rows:no_ids_from_page"},
        },
    )
    (problem,) = problems_of([row])
    assert problem["reason"] == "orders:0_rows:no_ids_from_page"
    assert problem["day"] == "2026-12-12" and problem["outcome"].startswith("error:")


def test_waiting_data_is_a_wait_not_an_error():
    assert status_of("waiting_data:affiliate_kols") == {
        "status": "blocked",
        "reason": "waiting_data:affiliate_kols",
    }


# -- one computer per page and day (>= 0.3.39) ----------------------------------------------------

PRIMARY, STANDBY = str(uuid.uuid4()), str(uuid.uuid4())
AFTER_TAKEOVER = datetime(2026, 12, 12, 6, 0, tzinfo=UTC)  # 13:00 VN


def _report(outcomes: dict[str, str], result: str = "finished") -> tuple[datetime, dict]:
    return (
        datetime(2026, 12, 12, 1, 0),
        {
            "kind": "run",
            "trigger": "daily",
            "result": result,
            "day": TODAY.isoformat(),
            "outcomes": outcomes,
        },
    )


PRIMARY_RUN = {
    "orders": "open_failed",
    "order_income": "open_failed",
    "ads": "done:ads_campaign_daily=posted",
    "traffic": "done:traffic_overview=posted",
}


def _assign(caller: str, decision, version: str):
    return read_day_claims._assigned_readers(
        decision,
        caller=caller,
        primary=PRIMARY,
        reports={PRIMARY: [_report(PRIMARY_RUN)]},
        now=AFTER_TAKEOVER,
        connector_version=version,
    )


def test_two_computers_never_read_a_page_twice_and_the_standby_takes_the_failed_orders():
    standby = _assign(
        STANDBY,
        read_day_claims.RoleDecision(read_day_claims.ROLE_STANDBY, takeover_at=AFTER_TAKEOVER),
        "0.3.39",
    )
    assert standby.role == read_day_claims.ROLE_ACTING
    # it reads the primary's failed pages only: orders and order_income
    from juli_backend.services.shopee_recommendations.connector_state import READER_DATASETS

    assert set(READER_DATASETS) - standby.skip_readers == {"orders", "order_income"}
    assert {"ads", "traffic"} <= standby.skip_readers
    assert {"order_lines", "order_income", read_day_claims.UNSETTLED} <= standby.only_datasets
    # the standby's answer: its holes are the order datasets only, and the skip list rides along
    answer = {
        "datasets": {"order_lines": {"missing": ["d"]}, "traffic_overview": {"missing": ["d"]}},
        "unsettled_orders": {"2026-12-10": ["aa"]},
    }
    out = read_day_claims.restrict(answer, standby)
    assert list(out["datasets"]) == ["order_lines"] and out["unsettled_orders"]
    assert "orders" not in out["skip_readers"] and "ads" in out["skip_readers"]

    # the primary then skips what the standby read (its second pass does not read orders again)
    primary = read_day_claims._assigned_readers(
        read_day_claims.RoleDecision(read_day_claims.ROLE_PRIMARY),
        caller=PRIMARY,
        primary=PRIMARY,
        reports={
            PRIMARY: [_report(PRIMARY_RUN)],
            STANDBY: [_report({"orders": "done:order_lines=posted", "order_income": "done"})],
        },
        now=AFTER_TAKEOVER,
        connector_version="0.3.39",
    )
    assert primary.skip_readers == {"orders", "order_income"}


def test_a_standby_skips_what_the_primary_read_when_it_acts_for_a_primary_that_did_not_run():
    acting = _assign(STANDBY, read_day_claims.RoleDecision(read_day_claims.ROLE_ACTING), "0.3.39")
    assert acting.skip_readers == {"ads", "traffic"}


def test_a_standby_with_nothing_failed_stays_standby():
    decision = read_day_claims._assigned_readers(
        read_day_claims.RoleDecision(read_day_claims.ROLE_STANDBY, takeover_at=AFTER_TAKEOVER),
        caller=STANDBY,
        primary=PRIMARY,
        reports={
            PRIMARY: [_report({"orders": "done:order_lines=posted", "order_income": "no_orders"})]
        },
        now=AFTER_TAKEOVER,
        connector_version="0.3.39",
    )
    assert decision.role == read_day_claims.ROLE_STANDBY and decision.skip_readers is None


@pytest.mark.parametrize("version", ["0.3.38", None])
def test_an_older_connector_keeps_the_0338_rule(version):
    decision = read_day_claims.RoleDecision(
        read_day_claims.ROLE_STANDBY, takeover_at=AFTER_TAKEOVER
    )
    assert _assign(STANDBY, decision, version) == decision
    out = read_day_claims.restrict({"datasets": {}}, decision)
    assert "skip_readers" not in out


def test_a_skipping_computer_gets_no_hole_days_of_the_skipped_pages():
    """Verifier (a): the hole datasets only a skipped reader reads are dropped from the answer, and
    the unsettled refs go with order_income."""
    from juli_backend.services.shopee_recommendations.connector_state import READER_DATASETS

    decision = read_day_claims.RoleDecision(
        read_day_claims.ROLE_PRIMARY, skip_readers=frozenset({"order_income", "traffic"})
    )
    traffic = READER_DATASETS["traffic"][0]
    answer = {
        "datasets": {traffic: {"missing": ["d"]}, "ads_campaign_daily": {"missing": ["d"]}},
        "unsettled_orders": {"2026-12-10": ["aa"]},
    }
    out = read_day_claims.restrict(answer, decision)
    assert list(out["datasets"]) == ["ads_campaign_daily"]
    assert "unsettled_orders" not in out
    assert out["skip_readers"] == ["order_income", "traffic"]


def test_no_skip_list_keeps_every_hole():
    answer = {"datasets": {"ads_campaign_daily": {"missing": ["d"]}}, "unsettled_orders": {}}
    out = read_day_claims.restrict(
        answer, read_day_claims.RoleDecision(read_day_claims.ROLE_PRIMARY)
    )
    assert out["datasets"] == answer["datasets"] and "unsettled_orders" in out


def test_the_connector_package_is_at_least_the_skip_readers_gate():
    """The server answers skip_readers from 0.3.39: a Connector release below it would never send
    the version that switches it on. Fails until the batch merge bumps package.json + manifest
    (B7-merge-wiring), so a missed bump fails CI."""
    root = Path(__file__).resolve().parents[2] / "apps/connector"
    for name in ("package.json", "public/manifest.json"):
        version = json.loads((root / name).read_text())["version"]
        parts = tuple(int(x) for x in version.split(".")[:3])
        assert parts >= min_version.VERSION_0_3_39, (name, version)
