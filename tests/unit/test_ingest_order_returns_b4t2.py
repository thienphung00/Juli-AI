"""Batch 4 T2: the `order_returns` dataset (Connector returns list) overrides the STATUS of lines
that already exist, per order_ref. Rules: a status only moves up (refunded_not_received ->
returned; cancelled and returned are final), a lower-ranked post never overrides a higher-ranked
writer's line, an order the shop has no line for is counted and creates nothing (unknown stays
unknown), repeating a post changes nothing. Synthetic refs only; no buyer field."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services import ingest as svc
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.unit.test_ingest_order_discounts_1124a import _contract, _line, _lines_body
from tests.unit.test_shopee_file_datasets import _rows, _shop

NOW = datetime(2026, 12, 4, 3, 0)
REF = "0123456789abcdef0123456789abcdef"
OTHER = "fedcba9876543210fedcba9876543210"


@pytest.fixture(autouse=True)
def generous_gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


async def _ingest(session, shop, dataset: str, body: dict[str, Any]):
    return await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset=dataset,
        body=svc.IngestBody.model_validate(body),
        token_id=None,
        now=NOW,
    )


def _returns(rows: list[dict[str, Any]], **over: Any) -> dict[str, Any]:
    body = {
        "source": "extension",
        "source_version": "0.3.38",
        "captured_at": "2026-12-04T03:00:00.000Z",
        "period": {"start": "2026-12-04", "end": "2026-12-04", "granularity": "period"},
        "order_type": None,
        "rows": rows,
    }
    body.update(over)
    return body


async def _status(session, shop) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for line in await _rows(session, ShopeeOrderLine, shop):
        out.setdefault(line.order_ref, set()).add(line.status)
    return out


async def _seed(session, shop, status="delivered", **over):
    lines = [_line(0, 50_000, status=status), _line(1, 30_000, status=status)]
    await _ingest(session, shop, "order_lines", _lines_body(lines, **over))


async def test_a_returned_row_sets_every_line_of_the_order(session):
    shop = await _shop(session)
    await _seed(session, shop)
    await _ingest(
        session, shop, "order_returns", _returns([{"order_ref": REF, "status": "returned"}])
    )
    assert await _status(session, shop) == {REF: {"returned"}}


async def test_repeating_the_post_changes_nothing(session):
    shop = await _shop(session)
    await _seed(session, shop)
    body = _returns([{"order_ref": REF, "status": "refunded_not_received", "refund_amount": 80000}])
    await _ingest(session, shop, "order_returns", body)
    first = await _status(session, shop)
    await _ingest(session, shop, "order_returns", body)
    assert first == await _status(session, shop) == {REF: {"refunded_not_received"}}


async def test_a_status_only_moves_up_and_a_stale_page_never_downgrades(session):
    shop = await _shop(session)
    await _seed(session, shop)
    await _ingest(
        session, shop, "order_returns", _returns([{"order_ref": REF, "status": "returned"}])
    )
    later = _returns(
        [{"order_ref": REF, "status": "refunded_not_received"}], captured_at="2026-12-04T02:30:00Z"
    )
    await _ingest(session, shop, "order_returns", later)
    assert await _status(session, shop) == {REF: {"returned"}}


async def test_a_cancelled_order_stays_cancelled(session):
    shop = await _shop(session)
    await _seed(session, shop, status="cancelled")
    await _ingest(
        session, shop, "order_returns", _returns([{"order_ref": REF, "status": "returned"}])
    )
    assert await _status(session, shop) == {REF: {"cancelled"}}


async def test_an_order_with_no_line_creates_nothing(session):
    shop = await _shop(session)
    await _ingest(
        session, shop, "order_returns", _returns([{"order_ref": OTHER, "status": "returned"}])
    )
    assert await _status(session, shop) == {}


async def test_a_lower_ranked_post_never_overrides_a_higher_ranked_line(session):
    shop = await _shop(session)
    await _seed(session, shop, source="extension")
    file_post = _returns(
        [{"order_ref": REF, "status": "returned"}], source="file", source_version="x-1"
    )
    await _ingest(session, shop, "order_returns", file_post)
    assert await _status(session, shop) == {REF: {"delivered"}}


async def test_other_orders_and_shops_are_untouched(session):
    shop = await _shop(session)
    other_shop = await _shop(session)
    await _seed(session, shop)
    await _ingest(session, other_shop, "order_lines", _contract("order_lines.body.json"))
    before = await _status(session, other_shop)
    await _ingest(
        session, shop, "order_returns", _returns([{"order_ref": REF, "status": "returned"}])
    )
    assert await _status(session, other_shop) == before


async def test_the_row_has_no_field_for_a_buyer_and_refuses_an_unknown_status(session):
    shop = await _shop(session)
    with pytest.raises(Exception, match="invalid_rows") as buyer:
        await _ingest(
            session,
            shop,
            "order_returns",
            _returns([{"order_ref": REF, "status": "returned", "buyer_name": "x"}]),
        )
    assert "invalid_rows" in str(buyer.value)
    with pytest.raises(Exception, match="invalid_rows") as unknown:
        await _ingest(
            session, shop, "order_returns", _returns([{"order_ref": REF, "status": "delivered"}])
        )
    assert "invalid_rows" in str(unknown.value)


async def test_refunded_accepted_moves_up_to_returned_but_never_back(session):
    shop = await _shop(session)
    await _seed(session, shop)
    await _ingest(
        session,
        shop,
        "order_returns",
        _returns([{"order_ref": REF, "status": "refunded_accepted"}]),
    )
    assert await _status(session, shop) == {REF: {"refunded_accepted"}}
    await _ingest(
        session, shop, "order_returns", _returns([{"order_ref": REF, "status": "returned"}])
    )
    await _ingest(
        session,
        shop,
        "order_returns",
        _returns([{"order_ref": REF, "status": "refunded_accepted"}]),
    )
    assert await _status(session, shop) == {REF: {"returned"}}


async def test_keeps_own_and_unresolved_move_nothing_and_are_counted(session, caplog):
    shop = await _shop(session)
    await _seed(session, shop)
    rows = [
        {
            "order_ref": REF,
            "status": "keeps_own",
            "combo": "2|tra hang hoan tien|request_cancelled",
        },
        {"order_ref": OTHER, "status": "unresolved", "combo": "2|hoan tien ngay|request_refunded"},
        {
            "order_ref": "a" * 32,
            "status": "unresolved",
            "combo": "2|hoan tien ngay|request_refunded",
        },
    ]
    with caplog.at_level("INFO"):
        await _ingest(session, shop, "order_returns", _returns(rows))
    assert await _status(session, shop) == {REF: {"delivered"}}
    applied = [r for r in caplog.records if r.message == "order_returns_applied"]
    assert (applied[0].keeps_own, applied[0].unresolved) == (1, 2)
    assert applied[0].not_applied_by_combo == {
        "keeps_own:2|tra hang hoan tien|request_cancelled": 1,
        "unresolved:2|hoan tien ngay|request_refunded": 2,
    }
