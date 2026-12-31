"""ETL-B5 t1, D690 as implemented by D853: the signals read applies only to a shop whose
``bottleneck_engine`` switch is on (``shop_rules.rules.bottleneck_engine_on``; an Ops-only shop
rule, off by default -- not ``decision_read_switches``, which the decisions backfill sets).

A shop that is not switched on gets exactly today's answer from today's picker on every switched
route, even with signal rows stored that name another bottleneck:
- builder ``weakest_metric``: ``channel_split``'s value, the product list unchanged;
- exports' critical items: the old ``queries.critical`` read;
- Phân tích (TikTok ``/v1/demo/analysis``) and Shopee ``/metric-view``: every pre-existing key
  unchanged, and the ``bottleneck`` block in state ``off`` (no signals, no window);
- seller and Ops alike.
The switch is looked up once per request (request memo) and an unswitched shop's request makes
no signals read at all. A1 on a switched-on shop is ``tests/unit/test_b5_signal_reads.py``.
Synthetic shops and figures only.
"""

from __future__ import annotations

import sys
from datetime import datetime
from typing import Any

import pytest
from fastapi.encoders import jsonable_encoder

from juli_backend.api.routes.shopee_analytics_common import window_args
from juli_backend.core.request_memo import request_memo
from juli_backend.domains.exports.services import collect
from juli_backend.domains.exports.services import report_sheets as rs
from juli_backend.services import bottleneck_signals as signals_read
from juli_backend.services.bottleneck_signals import reads
from juli_backend.services.shop_rules import rules as shop_rules
from juli_backend.services.shopee_analytics import channel_split, metric_view, queries
from tests.support.api import authenticate, build_app, client_for
from tests.support.shopee_analytics import CUR_END, seed_shopee_shop
from tests.unit.test_b5_signal_reads import DEMO, PARAMS, _seed, _store_report, switch_on

OFF = {"state": "off", "window_days": None, "end_day": None, "stale": None, "signals": []}
OFF_STATE = {k: v for k, v in OFF.items() if k != "signals"}
ARGS = window_args("7d", None, None, None, CUR_END)


@pytest.fixture
async def unswitched(session):
    """A shop that is NOT switched on, with signal rows stored that name another bottleneck
    (product 1002's CTR first): none of them may reach its screens."""
    shop = await seed_shopee_shop(session, rules=True)
    await session.commit()
    await _seed(session, shop.shop_id)
    await _store_report(session, shop.shop_id)
    return shop


def _same(body: dict[str, Any], today: dict[str, Any]) -> None:
    """Every key of today's answer is in the body with today's value."""
    want = jsonable_encoder(today)
    assert {k: body.get(k) for k in want} == want


async def _get(session, shop, path: str, params: dict[str, Any] | None = None) -> Any:
    app = build_app(session)
    authenticate(app, user=shop.user, shop=shop.shop)
    async with client_for(app) as client:
        res = await client.get(path, params=params)
    app.dependency_overrides.clear()
    assert res.status_code == 200, res.text[:300]
    return res


# -- an unswitched shop gets today's answer ------------------------------------------------------


async def test_unswitched_builder_products_keep_todays_weakest_metric(session, unswitched):
    body = (await _get(session, unswitched, f"{DEMO}/channel-split/products", PARAMS)).json()
    today = await channel_split.channel_split_products(
        session, unswitched.shop_id, platform="shopee", **ARGS
    )
    _same(body, today)
    assert body["products"] == jsonable_encoder(today["products"])  # weakest_metric included
    assert body["bottleneck"] == OFF_STATE


async def test_unswitched_metric_view_keeps_every_key_and_is_off(session, unswitched):
    body = (await _get(session, unswitched, f"{DEMO}/metric-view", PARAMS)).json()
    today = await metric_view.metric_view(
        session, unswitched.shop_id, audience="seller", platform="shopee", **ARGS
    )
    _same(body, today)
    assert body["bottleneck"] == OFF


async def test_unswitched_tiktok_analysis_is_off(session, unswitched):
    body = (await _get(session, unswitched, "/v1/demo/analysis")).json()
    assert set(body) == {"as_of", "built_at", "ranking", "report", "bottleneck"}
    assert body["report"]["shop_name"] == "synthetic"
    assert body["bottleneck"] == OFF


async def test_unswitched_exports_keep_the_old_critical_read(session, unswitched):
    data = await collect.collect_tong_quan(
        session,
        unswitched.shop_id,
        shop_name="Mẫu",
        now=datetime(2026, 10, 8),
        as_of=CUR_END,
        signals_switch=shop_rules.bottleneck_engine_on,
    )
    window = await queries.resolve_window(session, unswitched.shop_id, as_of=CUR_END)
    crit = await queries.critical(
        session, unswitched.shop_id, period="custom", start=window.start, end=window.end
    )
    today = rs.analysis_rows(crit["items"], [])

    def base(r: rs.AnalysisRow) -> tuple[Any, ...]:
        return (r.metric, r.scope, r.target, r.current, r.reference, r.at_stake_per_day, r.cause)

    assert [base(r) for r in data.analysis] == [base(r) for r in today]
    notes = rs.product_issue_texts(crit["items"])
    for row in data.products:
        if row.product_id in notes:
            assert (row.cause, row.fix) == notes[row.product_id]


async def test_unswitched_ops_twins_answer_todays_values(session, unswitched, monkeypatch):
    from tests.unit.test_ops_shopee_dashboards import _ops_client

    app = await _ops_client(session, monkeypatch, "viewer")
    base = f"/v1/ops/shops/{unswitched.shop_id}/shopee/analytics"
    async with client_for(app) as client:
        view = await client.get(f"{base}/metric-view", params=PARAMS)
        products = await client.get(f"{base}/channel-split/products", params=PARAMS)
    app.dependency_overrides.clear()
    assert view.status_code == 200 and products.status_code == 200
    assert view.json()["bottleneck"] == OFF
    today = await channel_split.channel_split_products(
        session, unswitched.shop_id, platform="shopee", **ARGS
    )
    assert products.json()["products"] == jsonable_encoder(today["products"])
    assert products.json()["bottleneck"] == OFF_STATE


# -- the switch lookup: once per request, and nothing more for an unswitched shop ----------------


async def test_an_unswitched_request_makes_no_signals_read(session, unswitched, monkeypatch):
    signal_reads: list[Any] = []

    async def recording_read(*a: Any, **kw: Any) -> Any:
        signal_reads.append(a)
        return []

    monkeypatch.setattr(reads, "_read", recording_read)
    for path in (f"{DEMO}/metric-view", f"{DEMO}/channel-split/products"):
        await _get(session, unswitched, path, PARAMS)
    await _get(session, unswitched, "/v1/demo/analysis")
    await collect.collect_tong_quan(
        session, unswitched.shop_id, shop_name="Mẫu", now=datetime(2026, 10, 8), as_of=CUR_END,
        signals_switch=shop_rules.bottleneck_engine_on,
    )  # fmt: skip
    assert signal_reads == [], "an unswitched shop read the signals table"


@pytest.mark.parametrize("on", [False, True])
async def test_the_signals_step_looks_the_switch_up_once_per_request(
    session, unswitched, monkeypatch, on
):
    """Counted are the lookups made through the signals step (``reads.switched_on`` on the
    stack); another reader of the switch (t3's card sync) is not this step's."""
    if on:
        await switch_on(session, unswitched.shop_id)
    calls: list[Any] = []
    real = shop_rules.bottleneck_engine_on

    async def counting(s: Any, shop_id: Any) -> bool:
        frames = {f.f_code for f in _frames()}
        if reads.switched_on.__code__ in frames:
            calls.append(shop_id)
        return await real(s, shop_id)

    monkeypatch.setattr(shop_rules, "bottleneck_engine_on", counting)
    for path, params in (
        (f"{DEMO}/metric-view", PARAMS),
        (f"{DEMO}/channel-split/products", PARAMS),
        ("/v1/demo/analysis", None),
        (f"{DEMO}/exports/tong-quan.xlsx", PARAMS),
    ):
        calls.clear()
        await _get(session, unswitched, path, params)
        assert calls == [unswitched.shop_id], path


def _frames() -> list[Any]:
    """The Python frames of the running coroutine chain (an awaited coroutine's caller frames
    are on the stack while it runs)."""
    out = []
    frame = sys._getframe(1)
    while frame is not None:
        out.append(frame)
        frame = frame.f_back
    return out


async def test_the_switch_is_memoised_inside_one_request(session, unswitched, monkeypatch):
    calls: list[Any] = []

    async def counting(s: Any, shop_id: Any) -> bool:
        calls.append(shop_id)
        return False

    with request_memo():
        for _ in range(3):
            assert not await signals_read.switched_on(session, unswitched.shop_id, counting)
    assert len(calls) == 1
    # no switch given (a caller outside the screens): off, no lookup
    assert not await signals_read.switched_on(session, unswitched.shop_id, None)
