"""T1 (D787): the read memo is request-scoped, read-only and cleared by a write (S1 guards)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from juli_backend.core import request_memo
from juli_backend.core.request_memo import ReadMemoMiddleware, memoised
from tests.support.sql_counter import SqlCounter


async def test_two_requests_for_two_shops_share_no_entry():
    loads: list[str] = []
    seen: dict[str, object] = {}

    async def one_request(shop: str) -> None:
        with request_memo.request_memo() as memo:

            async def load() -> dict[str, str]:
                loads.append(shop)
                await asyncio.sleep(0.01)  # the other request runs meanwhile
                return {"shop": shop}

            first = await memoised(("figure", "same-key"), load)
            second = await memoised(("figure", "same-key"), load)
            assert first == second == {"shop": shop}
            seen[shop] = memo

    await asyncio.gather(one_request("a"), one_request("b"))

    assert sorted(loads) == ["a", "b"]  # each request loaded its own, once
    assert seen["a"] is not seen["b"]
    assert request_memo._MEMO.get() is None  # nothing left behind


async def test_without_an_open_memo_every_call_loads():
    calls = []

    async def load() -> int:
        calls.append(1)
        return 1

    await memoised("k", load)
    await memoised("k", load)
    assert len(calls) == 2


async def test_a_hit_is_a_copy_the_consumer_cannot_change():
    with request_memo.request_memo():

        async def load() -> dict[str, list[int]]:
            return {"cards": [1]}

        first = await memoised("k", load)
        first["cards"].append(2)
        assert await memoised("k", load) == {"cards": [1]}


async def test_only_read_requests_get_a_memo():
    async def probe(request: Request) -> JSONResponse:
        return JSONResponse({"memo": request_memo._MEMO.get() is not None})

    app = Starlette(routes=[Route("/p", probe, methods=["GET", "POST"])])
    app.add_middleware(ReadMemoMiddleware)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/p")).json() == {"memo": True}
        assert (await c.post("/p")).json() == {"memo": False}


async def test_a_write_clears_the_memo(session):
    from tests.support.shopee_reco import seed_reco_shop

    with request_memo.request_memo() as memo:
        calls = []

        async def load() -> str:
            calls.append(1)
            return "before the write"

        await memoised("k", load)
        assert memo
        await seed_reco_shop(session)
        await session.flush()  # any write in the request
        assert not memo
        await memoised("k", load)
        assert len(calls) == 2


async def test_the_second_get_plan_in_a_request_costs_no_statement(session):
    from juli_backend.services.shopee_recommendations import plans
    from tests.support.shopee_reco import seed_reco_shop

    seeded = await seed_reco_shop(session)
    await session.commit()
    now = datetime(2026, 10, 8, 3, 0)
    counter = SqlCounter.attach(session.bind)
    with request_memo.request_memo():
        with counter.measure() as first:
            a = await plans.get_plan(session, seeded.shop_id, None, now=now, audience="seller")
        with counter.measure() as second:
            b = await plans.get_plan(session, seeded.shop_id, None, now=now, audience="seller")
        with counter.measure() as other_shop:
            await plans.get_plan(session, uuid.uuid4(), None, now=now, audience="seller")
    assert a == b
    assert first.statements > 0
    assert second.statements == 0, second.describe()
    assert other_shop.statements > 0  # keyed by shop
