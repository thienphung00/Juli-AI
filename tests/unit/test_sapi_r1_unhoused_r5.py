"""batch-1224-w5-shopee-reads-2 t2 round 5 (GAP-api-stale-handover: verifier M1, L4, staleness),
SQLite, through the real gateway.

Once an API snapshot is stale (past ``writers.API_PRECEDENCE_WINDOW``):
- M1: a Connector row never states the gallery (it carries no image ids) when the stored snapshot
  holds image hashes, so a cover-only read is no gallery change. A Connector-only shop never holds
  hashes, so its cover rule is unchanged.
- Handover: the Connector's first read that agrees with a stale API snapshot inserts a copy under
  the Connector's source; its later reads confirm that copy, so the as-of reader's
  ``OFFER_PRICE_STALE_DAYS`` does not refuse an unchanged item. The API snapshot is never
  confirmed by the Connector (L1 stays fixed).
- L4: after the Connector moved the values, a same-day identical API post (a gateway duplicate)
  writes its rows through the writer, so the API takes the values back.

Every value is synthetic.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.shopee_profit.as_of_list_price import pick_snapshot, resolve_list_price
from juli_backend.services.shopee_profit.as_of_store import load_history
from tests.unit.test_sapi_r1_unhoused import (
    IDS,
    T1,
    URLS,
    _api_row,
    _connector_row,
    _ingest,
    _snaps,
)
from tests.unit.test_shopee_file_datasets import _shop


@pytest.fixture(autouse=True)
def _gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


def _after(hours: float, start: str = T1) -> str:
    return (datetime.fromisoformat(start) + timedelta(hours=hours)).isoformat()


def _naive_utc(iso: str) -> datetime:
    return datetime.fromisoformat(iso).astimezone(UTC).replace(tzinfo=None)


# -- M1: a Connector read never states the gallery over stored image hashes -------------------


async def test_a_stale_api_gallery_is_not_replaced_by_a_connector_cover(session):
    """The verifier's M1 case: API gallery, the API pull stops, a Connector read 3 h later with
    the same price and stock and the cover = the first URL. No gallery change is recorded (the
    Connector's handover copy keeps the gallery), and the API's next read adds none either."""
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25, gallery=(URLS, IDS))], T1, "api")
    await _ingest(
        session,
        shop,
        [_connector_row(price=80000, stock=25, cover=URLS[0])],
        _after(3),
        "extension",
    )
    await _ingest(
        session, shop, [_api_row(price=80000, stock=25, gallery=(URLS, IDS))], _after(4), "api"
    )
    snaps = await _snaps(session, shop)
    assert [(s.image_urls, s.image_hashes) for s in snaps] == [(URLS, IDS)] * len(snaps)


async def test_a_connector_read_without_any_image_never_clears_a_stale_api_gallery(session):
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25, gallery=(URLS, IDS))], T1, "api")
    await _ingest(
        session, shop, [_connector_row(price=90000, stock=30, likes=3)], _after(3), "extension"
    )
    *_, latest = await _snaps(session, shop)
    assert (latest.current_price, latest.source) == (Decimal(90000), "extension")
    assert (latest.image_urls, latest.image_hashes) == (URLS, IDS)


async def test_a_connector_only_shop_keeps_its_cover_rule(session):
    """No API snapshot, so no image hashes: a cover change is still a new snapshot, as before."""
    shop = await _shop(session)
    await _ingest(session, shop, [_connector_row(cover="vn-img-one")], T1, "extension")
    await _ingest(session, shop, [_connector_row(cover="vn-img-two")], _after(1), "extension")
    await _ingest(session, shop, [_connector_row(likes=4)], _after(2), "extension")
    snaps = await _snaps(session, shop)
    assert [(s.image_urls, s.image_hashes, s.source) for s in snaps] == [
        (["vn-img-one"], [], "extension"),
        (["vn-img-two"], [], "extension"),
        ([], [], "extension"),
    ]


# -- handover: the Connector takes over a stale API snapshot ----------------------------------

#: four days before the ingest clock, so the as-of stale limit (3 days) can lapse
A0 = "2026-12-16T09:30:00+07:00"


async def test_a_stale_api_snapshot_is_handed_over_and_the_as_of_reader_keeps_the_item(session):
    shop = await _shop(session)
    await _ingest(
        session, shop, [_connector_row(price=90000, stock=30, likes=7)], _after(-1, A0), "extension"
    )
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], A0, "api")
    agreeing = _connector_row(price=80000, stock=25, likes=7)
    # the API pull stopped: the Connector's first agreeing read past the window is a handover copy
    await _ingest(session, shop, [agreeing], _after(3, A0), "extension")
    _, api, copy = await _snaps(session, shop)
    assert (api.source, api.last_confirmed_at) == ("api", None)
    assert (copy.source, copy.current_price, copy.stock, copy.likes) == (
        "extension",
        Decimal(80000),
        25,
        7,
    )
    # its later reads (four days on, a new period) confirm the copy, never the API snapshot
    later = _after(96, A0)
    await _ingest(session, shop, [agreeing], later, "extension")
    _, api, copy = await _snaps(session, shop)
    assert (api.last_confirmed_at, copy.last_confirmed_at) == (None, _naive_utc(later))
    line = ShopeeOrderLine(
        shop_id=shop.id,
        platform="shopee",
        item_id="1001",
        variation_id="",
        ordered_at=datetime.fromisoformat(_after(98, A0)),
    )
    history = await load_history(session, shop.id, [line])
    ordered_at = datetime.fromisoformat(_after(98, A0)).astimezone(UTC)
    snapshot = pick_snapshot(history[("shopee", "1001", "")], ordered_at)
    resolution = resolve_list_price(snapshot, ordered_at, Decimal(80000))
    assert resolution.list_price == Decimal(100000)


async def test_an_agreeing_connector_read_on_a_fresh_api_snapshot_is_no_handover(session):
    shop = await _shop(session)
    await _ingest(
        session, shop, [_connector_row(price=90000, stock=30, likes=7)], _after(-1), "extension"
    )
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], T1, "api")
    await _ingest(
        session, shop, [_connector_row(price=80000, stock=25, likes=7)], _after(1.5), "extension"
    )
    _, api = await _snaps(session, shop)
    assert (api.source, api.last_confirmed_at) == ("api", None)


# -- L4: a same-day duplicate API post takes the values back -----------------------------------


async def test_a_same_day_api_recovery_takes_the_values_back(session):
    """The verifier's L4 case: the Connector moved the values while the API was stale; the API's
    identical same-day post is a duplicate, and it still writes its rows, fresh from its own
    read, so a disagreeing Connector read right after is held."""
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], T1, "api")
    await _ingest(session, shop, [_connector_row(price=90000, stock=30)], _after(3), "extension")
    again = await _ingest(session, shop, [_api_row(price=80000, stock=25)], _after(4), "api")
    assert again.duplicate
    *_, latest = await _snaps(session, shop)
    assert (latest.current_price, latest.stock, latest.source) == (Decimal(80000), 25, "api")
    assert latest.captured_at == _naive_utc(_after(4))
    await _ingest(session, shop, [_connector_row(price=95000, stock=31)], _after(4.5), "extension")
    *_, latest = await _snaps(session, shop)
    assert (latest.current_price, latest.source) == (Decimal(80000), "api")


async def test_a_duplicate_api_post_writes_nothing_when_the_connector_agrees(session):
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], T1, "api")
    await _ingest(
        session, shop, [_connector_row(price=80000, stock=25, likes=2)], _after(3), "extension"
    )
    count = len(await _snaps(session, shop))
    assert (
        await _ingest(session, shop, [_api_row(price=80000, stock=25)], _after(4), "api")
    ).duplicate
    assert len(await _snaps(session, shop)) == count
