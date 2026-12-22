"""batch-1201-c fix2: the second verification's findings V1 and V5 on the deploy-1 server changes.

- V1: a payment try is counted from the ``order_income`` outcome strings the installed Connector
  0.3.37 really sends for an unpaid order (page path and replay path, alone and merged with a paid
  order), never from an invented one; a run that does not prove every order page it opened was
  read counts nothing (``income_final_not_shown:0``: the "Doanh thu" block never drew).
- V5: a ``complete=false`` post marks no day read on the paths judged by stored rows
  (``traffic_overview``, ``flash_sale``), in the ``order_lines_backfill`` set, nor as the order-list
  evidence of a payment try.

Every outcome string below was produced by the Connector's own code (0.3.37, the web connector app
read only): its reader (``reader.ts`` ``runReaderJob`` -> ``readOrderIncome`` / ``readOrderPage``,
1427-1470 and 1510-1575), ``Connector.postReader`` (``background/connector.ts`` 280-305) and
``jobOutcome`` / ``zeroRows`` / ``mergeOutcome`` (``background/scheduler.ts`` 371-405, 1781-1786),
run under vitest outside the repo (fix2 report, "V1 strings"). Synthetic values only (SQLite).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Any

import pytest

from juli_backend.models.ingest import IngestRawPayload
from juli_backend.models.shopee_connector import ShopeeConnectorState
from juli_backend.services.ingest import read_day_claims as claims
from juli_backend.services.ingest import read_days, unpaid_retry
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.support.api import client_for
from tests.unit.test_connector_read_days import TODAY, _metric, _order_line, _seed_unsettled
from tests.unit.test_connector_read_days_1201c_fix1 import (
    URL,
    V37,
    _order_post,
    _refs,
    _tick,
    _tokens,
)
from tests.unit.test_ingest_gateway import _paired_client, _shopee_tenant
from tests.unit.test_shopee_file_datasets import _shop

# -- the real 0.3.37 strings (vitest output pasted in the fix2 report) ----------------------------

#: Page path, unpaid: the order page drew its "Doanh thu" rows but not "Doanh Thu Đơn Hàng" within
#: PAGE_INCOME_WAIT_MS; ``readOrderPage`` returns ``incomeMissNote`` (reader.ts 1444, 1473-1476),
#: nothing is posted, so ``jobOutcome`` -> ``zeroRows`` takes the note as the step
#: (scheduler.ts 371-381, 399-403).
PAGE_UNPAID = (
    "error:order_income:0_rows:income_final_not_shown:3:gia san pham/phi co dinh/phi dich vu"
)
#: Page path, the "Doanh thu" block never drew (0 rows): the page showed its product lines only, so
#: nothing says whether the order is paid. NOT proof of a read (reader.ts 1531-1540).
PAGE_NO_INCOME_BLOCK = "error:order_income:0_rows:income_final_not_shown:0"
#: Replay path, unpaid: the page's own income call came back without a final amount; the mapper
#: skips it (posted ``ignored``), ``zeroRowsStep`` says ``no_mappable_order`` and the reader's note
#: ``income_not_final`` follows (reader.ts 1556-1575, orders-map.ts 554-560).
REPLAY_UNPAID = "error:order_income:0_rows:no_mappable_order|income_not_final"
#: A paid order (either path): its income posted.
PAID = "done:order_income=posted"
#: ``mergeOutcome`` puts the error head first whatever the order of the jobs.
PAGE_UNPAID_WITH_PAID = f"{PAGE_UNPAID}|{PAID}"
REPLAY_UNPAID_WITH_PAID = f"{REPLAY_UNPAID}|{PAID}"
#: One page read unpaid, another whose income block never drew.
UNPAID_AND_NOT_SHOWN = f"{PAGE_UNPAID}|{PAGE_NO_INCOME_BLOCK}"
#: The budget ran out before the last order pages (scheduler.ts 1116 merges ``waiting_budget``).
UNPAID_PAID_BUDGET = f"{PAGE_UNPAID}|{PAID}|waiting_budget"
#: The orders job read its list and posted its lines (``jobOutcome`` "orders").
ORDERS_DONE = "done:order_lines=posted"


@pytest.fixture(autouse=True)
def stores(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    set_ingest_rate_gate(InMemoryRateGate())
    claims.set_read_day_claim_store(claims.InMemoryReadDayClaims())
    unpaid_retry.set_unpaid_retry_store(unpaid_retry.InMemoryUnpaidRetries())
    yield
    unpaid_retry.set_unpaid_retry_store(None)
    claims.set_read_day_claim_store(None)
    set_ingest_rate_gate(None)


def _report(order_income: str, version: str = "0.3.37") -> dict[str, Any]:
    return {
        "outcomes": {"orders": ORDERS_DONE, "order_income": order_income},
        "source_version": version,
    }


# -- V1 -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "order_income",
    [PAGE_UNPAID, REPLAY_UNPAID, PAGE_UNPAID_WITH_PAID, REPLAY_UNPAID_WITH_PAID],
    ids=["page", "replay", "page+paid", "replay+paid"],
)
def test_v1_the_real_unpaid_strings_prove_a_read(order_income):
    assert unpaid_retry.read_orders(_report(order_income)) is True


@pytest.mark.parametrize(
    "order_income",
    [
        PAGE_NO_INCOME_BLOCK,
        UNPAID_AND_NOT_SHOWN,
        UNPAID_PAID_BUDGET,
        PAID,
        "blocked:captcha",
        # the step alone (its note lost): the answer held no usable order, not "not final"
        "error:order_income:0_rows:no_mappable_order",
        # cut at the Connector's 160-character cap: a part after the cut may say "not read"
        (PAGE_UNPAID_WITH_PAID + "|" + PAGE_UNPAID.replace(":3:", ":4:"))[:160],
    ],
    ids=["no_income_block", "one_not_shown", "budget", "paid_only", "blocked", "step", "cut"],
)
def test_v1_a_run_that_does_not_prove_every_page_was_read_counts_nothing(order_income):
    assert unpaid_retry.read_orders(_report(order_income)) is False


def test_v1_below_the_refs_version_and_without_order_jobs():
    assert unpaid_retry.read_orders(_report(PAGE_UNPAID, version="0.3.36")) is False
    assert unpaid_retry.read_orders({"outcomes": {"products": "done"}}) is None


@pytest.mark.parametrize(
    "order_income", [PAGE_UNPAID_WITH_PAID, REPLAY_UNPAID_WITH_PAID], ids=["page", "replay"]
)
async def test_v1_a_real_0337_run_pauses_the_order_it_read_and_rotates_the_rest(
    session, monkeypatch, order_income
):
    """The installed Connector's own report pauses order a (its list read covers 10/11) for 1 day;
    d (9/11, not covered) is handed out again at once."""
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    user, shop = await _shopee_tenant(session)
    await _seed_unsettled(session, shop.id)
    app, _ = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        (a, a_id), (b, _b_id) = await _tokens(session, ext, user, shop, 2)
        assert {"a", "d"} <= set(_refs((await ext.get(URL, headers={**a, **V37})).json()))
        session.add(_order_post(shop.id, a_id, date(2026, 11, 10), date(2026, 11, 18)))
        await session.commit()
        tick = _tick("finished", {"orders": ORDERS_DONE, "order_income": order_income})
        assert (
            await ext.post("/v1/ingest/connector-ticks", json=tick, headers={**a, **V37})
        ).status_code == 202
        after = (await ext.get(URL, headers={**b, **V37})).json()
    assert "a" not in _refs(after) and "d" in _refs(after)
    key = unpaid_retry._key(shop.id, "a" * 64)
    assert await unpaid_retry.get_unpaid_retry_store().load([key]) == {
        key: f"1|{TODAY + timedelta(days=1)}"
    }


async def test_v1_a_page_whose_income_never_drew_pauses_nothing(session, monkeypatch):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    user, shop = await _shopee_tenant(session)
    await _seed_unsettled(session, shop.id)
    app, _ = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        ((a, a_id),) = await _tokens(session, ext, user, shop, 1)
        await ext.get(URL, headers={**a, **V37})
        session.add(_order_post(shop.id, a_id, date(2026, 11, 1), date(2026, 11, 18)))
        await session.commit()
        tick = _tick("finished", {"orders": ORDERS_DONE, "order_income": PAGE_NO_INCOME_BLOCK})
        assert (
            await ext.post("/v1/ingest/connector-ticks", json=tick, headers={**a, **V37})
        ).status_code == 202
        after = (await ext.get(URL, headers={**a, **V37})).json()
    assert {"a", "d"} <= set(_refs(after))


async def test_v1_a_partial_order_list_post_is_no_evidence_of_a_read(session, monkeypatch):
    """V5 on the try path: an order-list post with ``complete=false`` does not cover a's day."""
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    user, shop = await _shopee_tenant(session)
    await _seed_unsettled(session, shop.id)
    app, _ = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        ((a, a_id),) = await _tokens(session, ext, user, shop, 1)
        await ext.get(URL, headers={**a, **V37})
        partial = _order_post(shop.id, a_id, date(2026, 11, 1), date(2026, 11, 18))
        partial.payload = {"complete": False}
        session.add(partial)
        await session.commit()
        tick = _tick("finished", {"orders": ORDERS_DONE, "order_income": PAGE_UNPAID_WITH_PAID})
        assert (
            await ext.post("/v1/ingest/connector-ticks", json=tick, headers={**a, **V37})
        ).status_code == 202
        after = (await ext.get(URL, headers={**a, **V37})).json()
    assert {"a", "d"} <= set(_refs(after))


# -- V5 -------------------------------------------------------------------------------------------


def _raw(shop_id, dataset, day: date, *, complete: bool, version="0.3.37") -> IngestRawPayload:
    at = datetime(2026, 11, 18, 1, 0)
    return IngestRawPayload(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        dataset=dataset,
        source="extension",
        source_version=version,
        captured_at=at,
        received_at=at,
        period_start=day,
        period_end=day,
        granularity="day",
        order_type="none",
        content_hash=uuid.uuid4().hex,
        row_count=1,
        payload={} if complete else {"complete": False},
    )


@pytest.mark.parametrize("complete", [False, True])
async def test_v5_a_partial_traffic_post_marks_no_day_read(session, monkeypatch, complete):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    shop = await _shop(session)
    day = date(2026, 11, 15)
    raw = _raw(shop.id, "traffic_overview", day, complete=complete)
    row = _metric(shop.id, day, "shop_page")
    row.raw_payload_id = raw.id
    session.add(raw)
    await session.flush()
    session.add(row)
    await session.commit()
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert (day in covered["traffic_overview"]) is complete


@pytest.mark.parametrize("complete", [False, True])
async def test_v5_a_partial_flash_sale_post_marks_no_day_read(session, monkeypatch, complete):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    shop = await _shop(session)
    day = date(2026, 11, 15)
    raw = _raw(shop.id, "promotion_daily", day, complete=complete)
    row = _metric(shop.id, day, "flash_sale", dataset="promotion_daily", stream="promotion")
    row.raw_payload_id = raw.id
    session.add(raw)
    await session.flush()
    session.add(row)
    await session.commit()
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert (day in covered["flash_sale"]) is complete


async def test_v5_a_partial_traffic_day_counts_once_a_complete_post_wrote_a_row(
    session, monkeypatch
):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    shop = await _shop(session)
    day = date(2026, 11, 15)
    partial = _raw(shop.id, "traffic_overview", day, complete=False)
    full = _raw(shop.id, "traffic_overview", day, complete=True)
    first = _metric(shop.id, day, "shop_page")
    first.raw_payload_id = partial.id
    second = _metric(shop.id, day, "search")
    second.raw_payload_id = full.id
    session.add_all([partial, full])
    await session.flush()
    session.add_all([first, second])
    await session.commit()
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert day in covered["traffic_overview"]


@pytest.mark.parametrize("complete", [False, True])
async def test_v5_a_partial_order_list_post_does_not_close_a_backfill_day(
    session, monkeypatch, complete
):
    shop = await _shop(session)
    day = date(2026, 11, 15)
    session.add(
        ShopeeConnectorState(
            shop_id=shop.id, connector_version="0.3.46", updated_at=datetime(2026, 11, 18)
        )
    )
    session.add(_order_line(shop.id, "a" * 64, datetime(2026, 11, 15, 9)))
    # batch-1220-w3 ETL-G2 (Q207): the backfill re-read is 0.3.46's, so the post is 0.3.46's
    session.add(_raw(shop.id, "order_lines", day, complete=complete, version="0.3.46"))
    await session.commit()
    days = await read_days.order_lines_backfill_days(session, shop.id, "shopee", TODAY)
    assert (day in days) is not complete
