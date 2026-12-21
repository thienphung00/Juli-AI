"""F4.2: the Connector's hole list (``GET /v1/connector/shopee/read-days``). Synthetic values."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import pytest

from juli_backend.models.ingest import IngestRawPayload, PlatformDailyMetric
from juli_backend.models.shopee_connector import ShopeeConnectorState
from juli_backend.services.ingest import read_days
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.support.api import client_for
from tests.unit.test_ingest_gateway import _paired_client, _shopee_tenant

TODAY = date(2026, 11, 19)


@pytest.fixture(autouse=True)
def generous_gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


def test_the_window_is_the_30_days_before_today_oldest_first():
    days = read_days.window_days(TODAY)
    assert days[0] == date(2026, 10, 20) and days[-1] == date(2026, 11, 18) and len(days) == 30


def test_a_dataset_with_no_gap_is_left_out_and_holes_are_oldest_first():
    days = set(read_days.window_days(TODAY))
    covered = {
        "shop_overview": days,
        "item_performance": days - {date(2026, 11, 18), date(2026, 10, 25)},
    }
    out = read_days.missing_by_dataset(
        covered, TODAY, ("shop_overview", "item_performance", "order_lines")
    )
    assert "shop_overview" not in out
    assert out["item_performance"]["missing"] == ["2026-10-25", "2026-11-18"]
    assert len(out["order_lines"]["missing"]) == 30


def test_vietnam_today_rolls_over_at_17_utc():
    assert read_days.vietnam_today(datetime(2026, 11, 18, 16, 59, tzinfo=UTC)) == date(2026, 11, 18)
    assert read_days.vietnam_today(datetime(2026, 11, 18, 17, 0, tzinfo=UTC)) == date(2026, 11, 19)


def _post(shop_id, dataset, start, end, source="extension"):
    # D379: a post read before its last day ended (GMT+7) does not cover that day:
    # read the morning after
    captured = max(
        datetime(2026, 11, 19, 1, 0), datetime.combine(end + timedelta(days=1), time(1, 0))
    )
    return IngestRawPayload(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        dataset=dataset,
        source=source,
        source_version="0.3.29",
        captured_at=captured,
        received_at=datetime(2026, 11, 19, 1, 0),
        period_start=start,
        period_end=end,
        granularity="day",
        order_type="none",
        content_hash=uuid.uuid4().hex,
        row_count=0,
        payload={},
    )


def _metric(shop_id, day, segment, dataset="traffic_overview", stream="product_card"):
    return PlatformDailyMetric(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        dataset=dataset,
        day=day,
        stream=stream,
        segment=segment,
        order_type="confirmed",
        clicks=Decimal(1),
        source="extension",
        source_rank=3,
        source_version="0.3.29",
        confidence="high",
        captured_at=datetime(2026, 11, 19, 1, 0),
        updated_at=datetime(2026, 11, 19, 1, 0),
    )


async def test_the_route_lists_days_with_no_extension_post_and_traffic_without_sub_sources(
    session, monkeypatch
):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    user, shop = await _shopee_tenant(session)
    app, code = await _paired_client(session, shop, user)
    d = date
    session.add_all(
        [
            _post(shop.id, "shop_overview", d(2026, 10, 20), d(2026, 11, 18)),
            _post(shop.id, "item_performance", d(2026, 10, 25), d(2026, 11, 17)),
            _post(shop.id, "order_lines", d(2026, 11, 1), d(2026, 11, 18), source="file"),
            _metric(shop.id, d(2026, 11, 18), "all"),
            _metric(shop.id, d(2026, 11, 17), "all"),
            _metric(shop.id, d(2026, 11, 17), "shop_page"),
        ]
    )
    await session.commit()
    async with client_for(app) as ext:
        assert (await ext.get("/v1/connector/shopee/read-days")).status_code == 401
        paired = await ext.post("/v1/ingest/pair", json={"code": code, "platform": "shopee"})
        auth = {"Authorization": f"Bearer {paired.json()['token']}"}
        res = await ext.get("/v1/connector/shopee/read-days", headers=auth)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["window_days"] == 30 and body["as_of"] == "2026-11-19"
    sets = body["datasets"]
    # batch-1202-a1 R6: a 30-day shop totals post with no stored day row reads no day
    assert len(sets["shop_overview"]["missing"]) == 30
    assert sets["item_performance"]["missing"][0] == "2026-10-20"
    assert sets["item_performance"]["missing"][-1] == "2026-11-18"
    assert len(sets["order_lines"]["missing"]) == 30  # a file import is not a Connector read
    assert "2026-11-18" in sets["traffic_overview"]["missing"]  # totals only
    assert "2026-11-17" not in sets["traffic_overview"]["missing"]


async def test_flash_sale_days_are_judged_by_their_own_stored_row_not_by_other_promotion_posts(
    session, monkeypatch
):
    """F6.4: promotion_daily posts of other types do not cover a flash sale day; a stored
    Flash Sale row (an empty day is a zero row) does."""
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    user, shop = await _shopee_tenant(session)
    app, code = await _paired_client(session, shop, user)
    d = date
    session.add_all(
        [
            _post(shop.id, "promotion_daily", d(2026, 10, 20), d(2026, 11, 18)),
            _metric(shop.id, d(2026, 11, 17), "flash_sale", "promotion_daily", "promo"),
            _metric(shop.id, d(2026, 11, 16), "discount", "promotion_daily", "promo"),
        ]
    )
    await session.commit()
    async with client_for(app) as ext:
        paired = await ext.post("/v1/ingest/pair", json={"code": code, "platform": "shopee"})
        auth = {"Authorization": f"Bearer {paired.json()['token']}"}
        res = await ext.get("/v1/connector/shopee/read-days", headers=auth)
    sets = res.json()["datasets"]
    assert "promotion_daily" not in sets  # every day has a promotion post
    assert "2026-11-17" not in sets["flash_sale"]["missing"]
    assert (
        "2026-11-16" in sets["flash_sale"]["missing"]
    )  # another promotion type is not a flash read
    assert len(sets["flash_sale"]["missing"]) == 29


def test_progress_is_the_newest_day_held_and_the_day_before_the_oldest_hole():
    """C2: Ops shows the newest day Juli holds and, while the Connector has a hole, "Đang đọc
    đến dd/mm" = the day before its oldest hole (holes are read oldest first)."""
    days = read_days.window_days(TODAY)
    full = set(days)
    out = read_days.progress_of(
        {"shop_overview": full, "order_income": set(days[:12]), "order_lines": full},
        {"shop_overview": full, "order_income": set(), "order_lines": full - {days[20]}},
        TODAY,
    )
    assert out["shop_overview"] == {"held_through": "2026-11-18", "reading_through": None}
    # a file import holds days the Connector has not read itself: it still reads them
    assert out["order_income"] == {"held_through": "2026-10-31", "reading_through": "2026-10-19"}
    assert out["order_lines"] == {"held_through": "2026-11-18", "reading_through": "2026-11-08"}
    assert out["ads_campaign_daily"] == {"held_through": None, "reading_through": "2026-10-19"}


async def test_the_seller_status_carries_held_and_reading_days_per_daily_dataset(
    session, monkeypatch
):
    from tests.support.api import authenticate, build_app

    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    user, shop = await _shopee_tenant(session)
    d = date
    session.add_all(
        [
            _post(shop.id, "shop_overview", d(2026, 10, 20), d(2026, 11, 18)),
            _post(shop.id, "order_income", d(2026, 10, 20), d(2026, 10, 31), source="file"),
            ShopeeConnectorState(
                shop_id=shop.id,
                reader_blocks=[
                    {"reason": "login", "readers": ["item_traffic"], "section": "phan_tich"},
                    {"reason": "password_recheck", "readers": ["shop_totals"], "section": "pt"},
                ],
            ),
        ]
    )
    await session.commit()
    app = build_app(session)
    authenticate(app, user=user, shop=shop)
    async with client_for(app) as seller:
        res = await seller.get("/v1/ingest/shop-status")
    assert res.status_code == 200, res.text
    entries = {e["dataset"]: e for e in res.json()["datasets"]}
    assert entries["item_traffic_sources"]["blocked"] == "login"  # 1(a): the block, per dataset
    assert entries["shop_overview"]["blocked"] == "password_recheck"
    assert entries["order_lines"]["blocked"] is None
    assert entries["item_traffic_sources"]["reading_through"] == "2026-10-19"
    assert entries["shop_overview"]["held_through"] == "2026-11-18"
    # batch-1202-a1 R6: the 30-day post stored no day row, so the Connector has read no day
    assert entries["shop_overview"]["reading_through"] == "2026-10-19"
    # batch-1201-c R13 + fix1 F4: payments are judged by the settlements, never by a Connector
    # post's date, and a day counts only once something was read for it: here only the payment
    # file import (20/10-31/10, its own period); no order list was read, so the Connector's
    # catch-up has reached 19/10 (the same values as before batch-1201-c, for another reason)
    assert entries["order_income"]["held_through"] == "2026-10-31"
    assert entries["order_income"]["reading_through"] == "2026-10-19"


async def test_a_day_with_lines_that_name_no_item_is_read_again(session, monkeypatch):
    """C1: the triggered re-read of ``sku:unknown`` lines -- the day goes back on the hole list
    until a read names the items (the order reader then opens each order's detail)."""
    from tests.unit.test_ingest_composed_precedence import T1, T2, _catalogue, _write

    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _, shop = await _shopee_tenant(session)
    await _catalogue(session, shop.id)
    session.add(_post(shop.id, "order_lines", date(2026, 10, 20), date(2026, 11, 18)))
    await session.flush()
    at = datetime(2026, 11, 10, 3, 0)
    await _write(session, shop.id, "extension", 3, T1, sku=None, ordered_at=at)
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    missing = read_days.missing_by_dataset(covered, TODAY)
    assert missing["order_lines"] == {"missing": ["2026-11-10"]}
    held = await read_days.covered_days(session, shop.id, "shopee", TODAY, extension_only=False)
    assert date(2026, 11, 10) in held["order_lines"]  # still held, only read again
    await _write(session, shop.id, "extension", 3, T2, ordered_at=at)  # the detail read
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert "order_lines" not in read_days.missing_by_dataset(covered, TODAY)


def test_blocks_name_the_datasets_of_their_readers():
    blocks = [
        {"reason": "login", "readers": ["item_traffic", "traffic"], "section": "a"},
        {"reason": "captcha", "readers": ["traffic"], "section": "a"},
        {"reason": 3, "readers": ["orders"]},
    ]
    got = read_days.blocked_by_dataset(
        blocks, {"item_traffic": ("item_traffic_sources",), "traffic": ("traffic_overview",)}
    )
    assert got == {"item_traffic_sources": "login", "traffic_overview": "login"}
    assert read_days.blocked_by_dataset(None, {}) == {}


@pytest.mark.parametrize(
    "dataset",
    [
        "affiliate_content_period",
        "affiliate_partner_period",
        "affiliate_product_period",
        "affiliate_commission_period",
    ],
)
async def test_an_empty_affiliate_day_is_accepted_and_counts_as_read(session, dataset):
    """C3 (Connector 0.3.32): an empty affiliate page day (KOL content, partners, products,
    commissions) is posted with 0 rows; Juli keeps the post, so read-days no longer lists it."""
    from tests.unit.test_shopee_file_datasets import _body, _ingest, _shop

    shop = await _shop(session)
    body = _body(
        [],
        source="extension",
        source_version="0.3.32",
        period={"start": "2026-10-28", "end": "2026-10-28", "granularity": "period"},
        order_type=None,  # the Connector sends none for the affiliate pages
    )
    result = await _ingest(session, shop, dataset, body)
    assert result.rows == 0
    covered = await read_days.covered_days(session, shop.id, "shopee", date(2026, 10, 30))
    assert date(2026, 10, 28) in covered[dataset]


async def test_an_unresolved_item_day_is_not_handed_out_again_but_stays_a_hole_in_c2(
    session, monkeypatch, caplog
):
    """Connector 0.3.32: after 3 page reads that could not name a line, the Connector posts it as
    ``unresolved_item``: the day leaves the re-read hand-out (no budget spent on it daily) but the
    C2 status still shows the day as a hole; the write is logged."""
    from tests.unit.test_ingest_composed_precedence import T1, T2, _catalogue, _write

    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _, shop = await _shopee_tenant(session)
    await _catalogue(session, shop.id)
    session.add(_post(shop.id, "order_lines", date(2026, 10, 20), date(2026, 11, 18)))
    await session.flush()
    at = datetime(2026, 11, 10, 3, 0)
    await _write(session, shop.id, "extension", 3, T1, sku=None, ordered_at=at)
    with caplog.at_level("INFO"):
        await _write(session, shop.id, "extension", 3, T2, sku="unresolved_item", ordered_at=at)
    assert any(r.getMessage() == "order_line_unresolved_item" for r in caplog.records)
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert "order_lines" not in read_days.missing_by_dataset(covered, TODAY)
    progress = await read_days.progress(session, shop.id, "shopee")
    assert progress["order_lines"]["reading_through"] == "2026-11-09"


async def test_s1_the_order_days_an_older_connector_read_are_handed_out_once_from_0_3_46(
    session, monkeypatch
):
    """batch-1124-a S1, owner decision #48, moved to 0.3.36 by batch-1124-b CONN (owner Q4: the
    combo discount from the order page's list prices, combo lines with their SKUs), then to 0.3.46
    by batch-1220-w3 ETL-G2 (owner Q207 = i: R1, cancelled before confirmation): once the shop's
    Connector reports 0.3.46, every order day of the window read only by an older Connector
    (0.3.45 included) forms its own hole set, once: the re-read's own post closes
    each day, a later heartbeat does not reopen it, and a day with no order is never handed out."""
    from tests.unit.test_ingest_composed_precedence import T1, T2, _write

    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _, shop = await _shopee_tenant(session)
    old = _post(shop.id, "order_lines", date(2026, 10, 20), date(2026, 11, 18))
    old.source_version = "0.3.45"
    session.add(old)
    await session.flush()
    for day, captured in ((5, T1), (10, T2)):
        await _write(
            session,
            shop.id,
            "extension",
            3,
            captured,
            ordered_at=datetime(2026, 11, day, 3, 0),
            order_ref=f"{day:032x}",
        )

    async def backfill() -> list[str] | None:
        datasets = (await read_days.read_days(session, shop.id, "shopee"))["datasets"]
        assert isinstance(datasets, dict)
        entry = datasets.get(read_days.ORDER_LINES_BACKFILL)
        return entry["missing"] if entry else None

    assert await backfill() is None  # no Connector state yet
    state = ShopeeConnectorState(shop_id=shop.id, connector_version="0.3.45")
    session.add(state)
    await session.flush()
    assert await backfill() is None  # an older Connector: nothing to re-read
    state.connector_version = "0.3.46"
    await session.flush()
    assert await backfill() == ["2026-11-05", "2026-11-10"]  # days with lines only, oldest first
    new = _post(shop.id, "order_lines", date(2026, 11, 8), date(2026, 11, 18))
    new.source_version = "0.3.46"
    session.add(new)
    await session.flush()
    assert await backfill() == ["2026-11-05"]  # the re-read closed its day
    newer = _post(shop.id, "order_lines", date(2026, 11, 1), date(2026, 11, 6))
    newer.source_version = "0.3.47"
    session.add(newer)
    state.connector_version = "0.3.47"  # a later heartbeat / upgrade
    await session.flush()
    assert await backfill() is None  # done: never handed out again
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert "order_lines" not in read_days.missing_by_dataset(covered, TODAY)  # C2 unchanged


# -- 7b (owner #101): completed orders with no settlement ----------------------------------------

NOW_UTC = datetime(2026, 11, 19, 3, 0, tzinfo=UTC)  # 10:00 GMT+7 on TODAY


def _order_line(shop_id, ref, placed, *, completed=None, status="delivered", line_no=1):
    from juli_backend.models.shopee_profit import VN_TZ, ShopeeOrderLine

    return ShopeeOrderLine(
        shop_id=shop_id,
        platform="shopee",
        order_ref=ref,
        line_no=line_no,
        ordered_at=placed.replace(tzinfo=VN_TZ),
        day=placed.date(),
        status=status,
        item_id="1001",
        qty=1,
        original_price=Decimal(100000),
        deal_price=Decimal(100000),
        source="extension",
        source_version="0.3.36",
        completed_at=completed.replace(tzinfo=VN_TZ) if completed else None,
    )


def _settled(shop_id, ref):
    from juli_backend.models.shopee_profit import ShopeeOrderIncome

    return ShopeeOrderIncome(
        shop_id=shop_id,
        platform="shopee",
        order_ref=ref,
        source="extension",
        source_rank=3,
        source_version="0.3.36",
    )


async def _seed_unsettled(session, shop_id):
    d = datetime
    session.add_all(
        [
            # completed > 1 day ago, no settlement -> listed (placed 10/11)
            _order_line(shop_id, "a" * 64, d(2026, 11, 10, 9), completed=d(2026, 11, 12, 9)),
            # the same order again as a second line: counted once
            _order_line(
                shop_id, "a" * 64, d(2026, 11, 10, 9), completed=d(2026, 11, 12, 9), line_no=2
            ),
            # completed, settled -> not listed
            _order_line(shop_id, "b" * 64, d(2026, 11, 10, 9), completed=d(2026, 11, 12, 9)),
            _settled(shop_id, "b" * 64),
            # completed yesterday evening (under 1 day) -> not yet
            _order_line(shop_id, "c" * 64, d(2026, 11, 17, 9), completed=d(2026, 11, 18, 20)),
            # delivered, no completion time, placed 10 days ago (> N) -> listed
            _order_line(shop_id, "d" * 64, d(2026, 11, 9, 9)),
            # delivered, no completion time, placed 3 days ago (< N) -> not yet
            _order_line(shop_id, "e" * 64, d(2026, 11, 16, 9)),
            # cancelled: never settles
            _order_line(shop_id, "f" * 64, d(2026, 11, 10, 9), status="cancelled"),
            # placed before the window
            _order_line(shop_id, "g" * 64, d(2026, 9, 1, 9), completed=d(2026, 9, 3, 9)),
        ]
    )
    await session.commit()


async def test_unsettled_orders_lists_completed_without_a_settlement_once_per_order(session):
    _user, shop = await _shopee_tenant(session)
    await _seed_unsettled(session, shop.id)
    found = await read_days.unsettled_orders(session, shop.id, "shopee", now=NOW_UTC)
    assert {ref[0] for ref, _day in found} == {"a", "d"}
    assert len(found) == 2
    by_ref = {ref[0]: day for ref, day in found}
    assert by_ref["a"] == date(2026, 11, 10) and by_ref["d"] == date(2026, 11, 9)


async def test_read_days_hands_out_the_unsettled_days_and_their_refs(session, monkeypatch):
    # batch-1201-c R1: the day list goes only to Connector 0.3.38+ (an older one re-queues every
    # completed order from it); this test pinned it for every caller, so it now names 0.3.38
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _user, shop = await _shopee_tenant(session)
    await _seed_unsettled(session, shop.id)
    answer = await read_days.read_days(
        session, shop.id, "shopee", now=NOW_UTC, connector_version="0.3.38"
    )
    entry = answer["datasets"][read_days.ORDER_INCOME_UNSETTLED]
    assert entry["missing"] == ["2026-11-09", "2026-11-10"]
    assert sorted(r[0] for refs in answer["unsettled_orders"].values() for r in refs) == ["a", "d"]
    assert answer["unsettled_orders"]["2026-11-10"] == ["a" * 64]


async def test_no_unsettled_order_adds_nothing_to_the_answer(session, monkeypatch):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _user, shop = await _shopee_tenant(session)
    answer = await read_days.read_days(session, shop.id, "shopee", now=NOW_UTC)
    assert read_days.ORDER_INCOME_UNSETTLED not in answer["datasets"]
    assert "unsettled_orders" not in answer


async def test_the_refs_are_capped_oldest_first(session, monkeypatch):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    monkeypatch.setattr(read_days, "UNSETTLED_REFS_MAX", 2)
    _user, shop = await _shopee_tenant(session)
    d = datetime
    session.add_all(
        _order_line(shop.id, f"{n}" * 64, d(2026, 11, 1 + n, 9), completed=d(2026, 11, 2 + n, 9))
        for n in range(1, 5)
    )
    await session.commit()
    answer = await read_days.read_days(session, shop.id, "shopee", now=NOW_UTC)
    assert sorted(answer["unsettled_orders"]) == ["2026-11-02", "2026-11-03"]


async def test_unsettled_freshness_counts_orders_over_two_days_after_completion(session):
    _user, shop = await _shopee_tenant(session)
    d = datetime
    await _seed_unsettled(session, shop.id)
    session.add(_order_line(shop.id, "h" * 64, d(2026, 11, 14, 9), completed=d(2026, 11, 17, 9)))
    await session.commit()
    stat = await read_days.unsettled_status(session, shop.id, "shopee", now=NOW_UTC)
    # a (12/11) is over 2 days; h (completed 17/11 09:00, 2 days 1 h) is too; the delivered
    # order without a completion time (d) is not counted: its completion is unknown
    assert stat == {"count": 2, "oldest_completed_on": "2026-11-12"}
    assert await read_days.unsettled_status(session, uuid.uuid4(), "shopee", now=NOW_UTC) == {
        "count": 0,
        "oldest_completed_on": None,
    }


async def test_an_unknown_status_order_is_read_for_its_settlement_a_cancelled_one_is_not(session):
    """T8 round 3: a NULL-status line (an unmapped status text) is still an order to read for its
    payment: the status test is "not cancelled", NULL included."""
    _user, shop = await _shopee_tenant(session)
    d = datetime
    done = dict(completed=d(2026, 11, 10, 9))
    session.add_all(
        [
            _order_line(shop.id, "n" * 64, d(2026, 11, 9, 9), status=None, **done),
            _order_line(shop.id, "c" * 64, d(2026, 11, 9, 9), status="cancelled", **done),
        ]
    )
    await session.commit()
    answer = await read_days.read_days(session, shop.id, "shopee", now=NOW_UTC)
    assert answer["unsettled_orders"] == {"2026-11-09": ["n" * 64]}
    stat = await read_days.unsettled_status(session, shop.id, "shopee", now=NOW_UTC)
    assert stat == {"count": 1, "oldest_completed_on": "2026-11-10"}


# -- batch-1202-a1 (A1 server planner for Connector 0.3.37) --------------------------------------


@pytest.mark.parametrize("dataset", sorted(read_days.PER_DAY_DATASETS))
async def test_b1202_r6_a_multi_day_post_marks_no_day_only_a_1_day_post_does(
    session, monkeypatch, dataset
):
    """R6: ads per product, item_* and affiliate_* are per-day datasets: a 3, 7 or 9-day post is
    one total for its period and reads none of its days; a 1-day post (an empty one too) reads
    its day."""
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _user, shop = await _shopee_tenant(session)
    d = date
    session.add_all(
        [
            _post(shop.id, dataset, d(2026, 11, 13), d(2026, 11, 15)),
            _post(shop.id, dataset, d(2026, 11, 10), d(2026, 11, 16)),
            _post(shop.id, dataset, d(2026, 11, 8), d(2026, 11, 16)),
            _post(shop.id, dataset, d(2026, 11, 12), d(2026, 11, 12)),  # row_count 0
        ]
    )
    await session.commit()
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    holes = read_days.missing_by_dataset(covered, TODAY)[dataset]["missing"]
    assert "2026-11-12" not in holes
    assert {"2026-11-13", "2026-11-14", "2026-11-15", "2026-11-16"} <= set(holes)
    assert len(holes) == 29


@pytest.mark.parametrize("dataset", ["shop_overview", "shop_traffic"])
async def test_b1202_r6_shop_totals_and_shop_traffic_count_a_multi_day_post_by_its_stored_rows(
    session, monkeypatch, dataset
):
    """R6: a 7 or 30-day post of shop totals / shop traffic reads only the days it stored a row
    for (a newest day Shopee had not finished is no row, so it stays a hole); a 1-day post reads
    its day even when it was empty."""
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _user, shop = await _shopee_tenant(session)
    d = date
    session.add_all(
        [
            _post(shop.id, dataset, d(2026, 11, 12), d(2026, 11, 18)),
            *(
                _metric(shop.id, d(2026, 11, day), "all", dataset, "total")
                for day in range(12, 18)  # 12-17/11 stored, 18/11 not
            ),
            _post(shop.id, dataset, d(2026, 11, 1), d(2026, 11, 1)),  # an empty 1-day read
        ]
    )
    await session.commit()
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    holes = set(read_days.missing_by_dataset(covered, TODAY)[dataset]["missing"])
    assert "2026-11-18" in holes
    assert not {f"2026-11-{n}" for n in range(12, 18)} & holes
    assert "2026-11-01" not in holes
    assert len(holes) == 30 - 7
    # what Juli holds (the screen's "Số liệu đến ngày") still counts the whole post
    held = await read_days.covered_days(session, shop.id, "shopee", TODAY, extension_only=False)
    assert date(2026, 11, 18) in held[dataset]


async def test_b1202_r1_connector_0_3_37_keeps_its_refs_through_the_lease_and_gets_no_day_list(
    session, monkeypatch
):
    """R1 by version: below 0.3.38 no ``order_income_unsettled`` day list; the unpaid refs survive
    the lease filter (leased per order day); a settled order is never listed."""
    from juli_backend.services.ingest import read_day_claims as claims

    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    claims.set_read_day_claim_store(claims.InMemoryReadDayClaims())
    try:
        _user, shop = await _shopee_tenant(session)
        await _seed_unsettled(session, shop.id)
        for version, day_list in (("0.3.36", False), ("0.3.37", False), ("0.3.38", True)):
            answer = await read_days.read_days(
                session, shop.id, "shopee", now=NOW_UTC, connector_version=version
            )
            out = await claims.claim_holes(
                answer, shop_id=shop.id, token_id=uuid.uuid4(), now=NOW_UTC
            )
            claims.set_read_day_claim_store(claims.InMemoryReadDayClaims())
            assert (read_days.ORDER_INCOME_UNSETTLED in out["datasets"]) is day_list, version
            refs = [r for day_refs in out["unsettled_orders"].values() for r in day_refs]
            assert sorted(refs) == ["a" * 64, "d" * 64], version
            assert "b" * 64 not in refs  # settled
    finally:
        claims.set_read_day_claim_store(None)
