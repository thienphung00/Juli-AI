"""batch-1224-w5-shopee-reads-2 t2 round 2 (Q268, GAP-api-source-freezes-price-stock), SQLite.

- Q268: the Shopee API flash sale list -> ``promotions`` (promo_type ``Flash Sale``, the name
  "Flash Sale", twins on one start told apart by ``ordinal`` in flash sale id order, the slot's
  ids and counts in ``extra``); the follow prize list -> ``voucher_settings`` with ``voucher_id`` =
  the campaign id and ``purpose`` 3 (Shopee's own ``voucher_purpose`` code for shop_follow), so it
  stays apart from the shop's other vouchers. Both stay apart from seller-named programmes by the
  existing type columns (``promo_type`` flash_sale, ``extra.purpose``); no new column.
- GAP-api-source-freezes-price-stock: API > Connector on ``platform_item_snapshots`` holds only
  while the latest API snapshot is fresh (captured or confirmed within the products pull's cadence
  plus a margin, ``writers.API_PRECEDENCE_WINDOW``). A stale API snapshot no longer blocks the
  Connector, so a stopped API pull never freezes price and stock.

Answers come from the fixtures (Shopee's API reference field paths; the sandbox lists were empty)
through the real allowlist. Every value is synthetic.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from celery.schedules import crontab

from juli_backend.ingest.adapters import shopee_api
from juli_backend.ingest.adapters.shopee_api import endpoints as ep
from juli_backend.ingest.adapters.shopee_api.promotions import (
    FOLLOW_PRIZE_PURPOSE,
    map_flash_sales,
    map_follow_prizes,
)
from juli_backend.jobs.celery_app import celery_app
from juli_backend.models.platform_data import PlatformPromotion
from juli_backend.services.ingest import writers
from juli_backend.services.ingest.schemas import ShopeePromotionRow, ShopeeVoucherSettingRow
from tests.unit.test_sapi_r1_unhoused import (
    FIXTURES,
    PULL_NOW,
    T1,
    _answer,
    _api_row,
    _connector_row,
    _ingest,
    _snaps,
)
from tests.unit.test_shopee_api_puller import FakeShopee, promotion_answers
from tests.unit.test_shopee_file_datasets import _rows, _shop

START = 1_797_733_800  # 2026-12-20 09:30 Vietnam
FLASH = "/api/v2/shop_flash_sale/get_shop_flash_sale_list"
FOLLOW = "/api/v2/follow_prize/get_follow_prize_list"


@pytest.fixture(autouse=True)
def _gate():
    from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate

    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


def _flash(**over: Any) -> dict[str, Any]:
    answer = _answer("shop_flash_sale.get_shop_flash_sale_list_docschema.json", FLASH)
    entry = copy.deepcopy(answer["response"]["flash_sale_list"][0])
    entry.update(
        flash_sale_id=9002,
        timeslot_id=7001,
        start_time=START,
        end_time=START + 7200,
        item_count=5,
        enabled_item_count=4,
    )
    entry.update(over)
    return entry


def _follow(**over: Any) -> dict[str, Any]:
    answer = _answer("follow_prize.get_follow_prize_list_docschema.json", FOLLOW)
    entry = copy.deepcopy(answer["response"]["follow_prize_list"][0])
    entry.update(
        campaign_id=27,
        campaign_status="ongoing",
        follow_prize_name="Quà theo dõi",
        start_time=START,
        end_time=START + 86400 * 7,
        usage_quantity=2000,
        claimed=12,
    )
    entry.update(over)
    return entry


# -- Q268 mapping ------------------------------------------------------------------------------


def test_the_allowlist_keeps_the_flash_sale_and_follow_prize_fields_only():
    flash = _answer("shop_flash_sale.get_shop_flash_sale_list_docschema.json", FLASH)
    assert set(flash) == {"request_id", "error", "response"}  # the free-text message is dropped
    assert set(flash["response"]["flash_sale_list"][0]) == {
        "timeslot_id",
        "flash_sale_id",
        "status",
        "start_time",
        "end_time",
        "enabled_item_count",
        "item_count",
        "type",
    }
    follow = _answer("follow_prize.get_follow_prize_list_docschema.json", FOLLOW)
    assert set(follow["response"]["follow_prize_list"][0]) == {
        "campaign_id",
        "campaign_status",
        "follow_prize_name",
        "start_time",
        "end_time",
        "usage_quantity",
        "claimed",
    }


def test_a_flash_sale_is_a_flash_sale_programme_named_flash_sale():
    rows = map_flash_sales([_flash(), _flash(flash_sale_id=9001)], "ongoing")
    assert rows == [
        {
            "program_name": "Flash Sale",
            "promo_type": "Flash Sale",
            "starts_at": "2026-12-20T09:30:00",
            "ends_at": "2026-12-20T11:30:00",
            "ordinal": 0,
            "status": "ongoing",
            "extra": {
                "flash_sale_id": 9001,
                "timeslot_id": 7001,
                "item_count": 5,
                "enabled_item_count": 4,
            },
        },
        {
            "program_name": "Flash Sale",
            "promo_type": "Flash Sale",
            "starts_at": "2026-12-20T09:30:00",
            "ends_at": "2026-12-20T11:30:00",
            "ordinal": 1,
            "status": "ongoing",
            "extra": {
                "flash_sale_id": 9002,
                "timeslot_id": 7001,
                "item_count": 5,
                "enabled_item_count": 4,
            },
        },
    ]
    for row in rows:
        ShopeePromotionRow.model_validate(row)
    assert map_flash_sales([_flash(flash_sale_id=0), _flash(start_time=0)], "upcoming") == []


def test_a_follow_prize_is_a_shop_follow_voucher():
    (row,) = map_follow_prizes([_follow(), _follow()])
    assert row == {
        "voucher_id": "27",
        "program_name": "Quà theo dõi",
        "starts_at": "2026-12-20T09:30:00",
        "ends_at": "2026-12-27T09:30:00",
        "status": "ongoing",
        "usage_limit": 2000,
        "current_usage": 12,
        "purpose": FOLLOW_PRIZE_PURPOSE,
    }
    assert FOLLOW_PRIZE_PURPOSE == 3  # Shopee voucher_purpose 3: shop_follow
    ShopeeVoucherSettingRow.model_validate(row)
    assert map_follow_prizes([_follow(follow_prize_name="")]) == []


def _all_promotion_answers() -> dict[str, Any]:
    flash_raw = json.loads(
        (FIXTURES / "shop_flash_sale.get_shop_flash_sale_list_docschema.json").read_text("utf-8")
    )
    follow_raw = json.loads(
        (FIXTURES / "follow_prize.get_follow_prize_list_docschema.json").read_text("utf-8")
    )

    def flash(params: Mapping[str, Any], _body: Mapping[str, Any]) -> dict[str, Any]:
        out = copy.deepcopy(flash_raw)
        listed = [_flash()] if params["type"] == 2 else []
        out["response"].update(total_count=len(listed), flash_sale_list=listed)
        return out

    def follow(params: Mapping[str, Any], _body: Mapping[str, Any]) -> dict[str, Any]:
        out = copy.deepcopy(follow_raw)
        listed = [_follow()] if params["status"] == "ongoing" else []
        out["response"].update(more=False, follow_prize_list=listed)
        return out

    return {**promotion_answers(), FLASH: flash, FOLLOW: follow}


async def test_the_promotions_pull_lands_flash_sale_and_follow_prize_apart(session):
    shop = await _shop(session)
    client = FakeShopee(_all_promotion_answers())
    outcome = await shopee_api.pull(session, shop.id, "promotions", client=client, now=PULL_NOW)
    assert outcome.state == "ok"
    promos = await _rows(session, PlatformPromotion, shop)
    (flash,) = [p for p in promos if p.promo_type == "flash_sale"]
    assert (flash.program_name, flash.source, flash.extra["flash_sale_id"]) == (
        "Flash Sale",
        "api",
        9002,
    )
    vouchers = {p.program_name: p for p in promos if p.promo_type == "voucher"}
    assert vouchers["Quà theo dõi"].extra["purpose"] == 3
    assert vouchers["Quà theo dõi"].extra["voucher_id"] == 27
    assert "purpose" not in vouchers["Giảm 10K"].extra  # a gateway voucher stays apart
    # one list read per state (upcoming, ongoing) for each: +4 calls per shop per daily pull
    assert sorted(c[1]["type"] for c in client.calls if c[0] == FLASH) == [1, 2]
    assert sorted(c[1]["status"] for c in client.calls if c[0] == FOLLOW) == [
        "ongoing",
        "upcoming",
    ]


def test_every_promotions_endpoint_is_read():
    assert {FLASH, FOLLOW} <= set(ep.JOB_ENDPOINTS["promotions"][1])


# -- GAP-api-source-freezes-price-stock ---------------------------------------------------------


def test_the_precedence_window_is_the_products_pull_cadence_plus_a_margin():
    """Bound to the beat: the products pull runs hourly (``crontab(minute=26)``)."""
    entry = celery_app.conf.beat_schedule["shopee-products-pull"]
    assert entry["schedule"] == crontab(minute=26)
    assert writers.API_PRODUCTS_PULL_CADENCE == timedelta(hours=1)
    assert writers.API_PRECEDENCE_WINDOW == timedelta(hours=2)  # the offsets below assume it
    assert writers.API_PRECEDENCE_WINDOW == (
        writers.API_PRODUCTS_PULL_CADENCE + writers.API_PRECEDENCE_MARGIN
    )


def _after(hours: float) -> str:
    from datetime import datetime

    return (datetime.fromisoformat(T1) + timedelta(hours=hours)).isoformat()


async def test_a_fresh_api_snapshot_still_blocks_a_disagreeing_connector_read(session):
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], T1, "api")
    # 1 h 45 min later: inside the 2 h window
    await _ingest(session, shop, [_connector_row(price=90000, stock=30)], _after(1.75), "extension")
    (snap,) = await _snaps(session, shop)
    assert (snap.current_price, snap.stock, snap.source) == (Decimal(80000), 25, "api")


async def test_a_stale_api_snapshot_does_not_freeze_price_and_stock(session):
    """The API pull stopped: past the window the Connector's read moves the values again."""
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], T1, "api")
    # 3 h later: past the 2 h window (no API read since)
    await _ingest(session, shop, [_connector_row(price=90000, stock=30)], _after(3), "extension")
    first, second = await _snaps(session, shop)
    assert (second.current_price, second.stock, second.source) == (
        Decimal(90000),
        30,
        "extension",
    )
    assert (first.current_price, first.stock) == (Decimal(80000), 25)


async def test_an_api_read_that_confirms_keeps_its_snapshot_fresh(session):
    """An unchanged API read on a later day confirms instead of inserting; the window counts from
    the confirm, so a live API pull keeps its precedence."""
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], T1, "api")
    # 01:30 the next Vietnam day (a new period), then the Connector 1 h later
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], _after(16), "api")
    await _ingest(session, shop, [_connector_row(price=90000, stock=30)], _after(17), "extension")
    (snap,) = await _snaps(session, shop)
    assert (snap.current_price, snap.source) == (Decimal(80000), "api")
    assert snap.last_confirmed_at is not None


async def test_a_same_day_identical_api_read_is_a_duplicate_and_confirms_nothing(session):
    """Documents a limit (open question in the report): the gateway drops a same-day identical
    body before the writer (content hash of period + rows), so an unchanged API read later the same
    day does not refresh the window, and past it a disagreeing Connector read moves the values.
    The next day's API read (a new period) is not a duplicate and takes the values back."""
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], T1, "api")
    again = await _ingest(session, shop, [_api_row(price=80000, stock=25)], _after(2), "api")
    assert again.duplicate
    await _ingest(session, shop, [_connector_row(price=90000, stock=30)], _after(3), "extension")
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], _after(24), "api")
    prices = [(s.current_price, s.source) for s in await _snaps(session, shop)]
    assert prices == [
        (Decimal(80000), "api"),
        (Decimal(90000), "extension"),
        (Decimal(80000), "api"),
    ]
