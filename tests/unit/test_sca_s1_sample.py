"""SCA-S1 (spec G-1221-sc-advisor v1 §6.1 "Sample fixture", acceptance C11): the sample shop's
Seller Centre advisor rows, loaded by the sample loader into the same five tables a Connector
post fills, with a spy on the Shopee client proving zero calls. SQLite; synthetic values."""

from __future__ import annotations

import inspect
from datetime import date, datetime

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.integrations.shopee.client import ShopeeClient
from juli_backend.models.sc_advisor import (
    ScCompetitorFact,
    ScCompetitorMatch,
    ScCompetitorProduct,
    ScKeywordSnapshot,
    ScReadLog,
)
from juli_backend.services.ingest import sc_due
from juli_backend.services.sample_shop import loader, reset
from juli_backend.services.sample_shop import sc_advisor as sample_sc
from juli_backend.services.sample_shop.catalog import (
    PRODUCTS,
    SAMPLE_SHOPEE_SHOP_ID_MAX,
    SAMPLE_SHOPEE_SHOP_ID_MIN,
)
from juli_backend.services.sample_shop.generator import generate
from tests.support import public_repo_names

pytestmark = pytest.mark.timeout(180)

END = date(2026, 11, 10)  # a Tuesday: the sample read is dated Monday 2026-11-09
NOW = datetime(2026, 11, 11, 3, 0)


async def _spy_call(self, path, *, params=None, body=None):
    """Bound to ``ShopeeClient.call``'s real signature (checked below), not ``**kwargs``."""
    raise AssertionError(f"the sample shop must never call Shopee ({path})")


async def _spy_send(
    self,
    request,
    *,
    stream=False,
    auth=httpx.USE_CLIENT_DEFAULT,
    follow_redirects=httpx.USE_CLIENT_DEFAULT,
):
    """Bound to ``httpx.AsyncClient.send``'s real signature (checked below)."""
    raise AssertionError(f"the sample shop must never reach the network ({request.url})")


def _parameters(fn) -> list[tuple[str, object]]:
    return [(p.name, p.kind) for p in inspect.signature(fn).parameters.values()]


def test_the_spies_take_exactly_the_real_signatures():
    assert _parameters(_spy_call) == _parameters(ShopeeClient.call)
    assert _parameters(_spy_send) == _parameters(httpx.AsyncClient.send)


@pytest.fixture
def shopee_spy(monkeypatch):
    """Counts every Shopee client call and every outbound HTTP request (C11)."""
    calls: list[str] = []

    async def _call(self, path, *, params=None, body=None):
        calls.append(path)
        return await _spy_call(self, path, params=params, body=body)

    async def _send(
        self,
        request,
        *,
        stream=False,
        auth=httpx.USE_CLIENT_DEFAULT,
        follow_redirects=httpx.USE_CLIENT_DEFAULT,
    ):
        calls.append(str(request.url))
        return await _spy_send(
            self, request, stream=stream, auth=auth, follow_redirects=follow_redirects
        )

    assert _parameters(_call) == _parameters(ShopeeClient.call)
    assert _parameters(_send) == _parameters(httpx.AsyncClient.send)
    monkeypatch.setattr(ShopeeClient, "call", _call)
    monkeypatch.setattr(httpx.AsyncClient, "send", _send)
    return calls


async def _counts(factory, shop_id) -> dict[str, int]:
    out: dict[str, int] = {}
    async with factory() as session:
        async with with_shop_scope(session, shop_id):
            for model in (ScKeywordSnapshot, ScCompetitorMatch, ScReadLog):
                out[model.__tablename__] = int(
                    await session.scalar(
                        select(func.count()).select_from(model).where(model.shop_id == shop_id)
                    )
                )
            for model in (ScCompetitorProduct, ScCompetitorFact):
                out[model.__tablename__] = int(
                    await session.scalar(select(func.count()).select_from(model))
                )
        await session.commit()
    return out


async def test_c11_the_sample_loader_fills_the_advisor_tables_with_zero_shopee_calls(
    engine, shopee_spy
):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    report = await loader.load(factory, generate(END), now=NOW)
    counts = await _counts(factory, report.shop_id)
    matched = sum(sample_sc.MATCHES_PER_PRODUCT)
    assert counts == {
        "sc_keyword_snapshots": 90,
        "sc_competitor_matches": matched,
        "sc_read_log": 1 + len(PRODUCTS),
        "sc_competitor_products": matched,
        "sc_competitor_facts": matched,
    }
    assert shopee_spy == []
    async with factory() as session:
        async with with_shop_scope(session, report.shop_id):
            logs = (
                await session.execute(
                    select(ScReadLog.own_item_id, ScReadLog.outcome, ScReadLog.n_rows).where(
                        ScReadLog.shop_id == report.shop_id
                    )
                )
            ).all()
            read_on = {
                r for (r,) in (await session.execute(select(ScKeywordSnapshot.read_on))).all()
            }
        await session.commit()
    assert read_on == {date(2026, 11, 9)}
    # the last catalogue product has no match: an empty read, shown as "chưa có dữ liệu"
    assert (PRODUCTS[-1].item_id, "empty", 0) in logs
    assert (None, "ok", 90) in logs

    # a reload in the same week writes nothing more; the tables are kept on a reload
    await loader.load(factory, generate(END), now=NOW)
    assert await _counts(factory, report.shop_id) == counts
    assert shopee_spy == []


def test_the_advisor_tables_are_kept_on_a_reload_and_wiped_by_a_reset():
    for table in ("sc_keyword_snapshots", "sc_competitor_matches", "sc_read_log"):
        assert f"public.{table}" in reset.SEED_TABLES
        assert f"public.{table}" not in reset.GENERATED_TABLES


def test_the_fixture_has_a_real_reads_shape_and_only_synthetic_ids():
    keywords = sample_sc.keyword_rows()
    assert len(keywords) == 90
    assert len({r.l1_cat_id for r in keywords}) == 3
    assert len({r.keyword for r in keywords}) == 90
    competing = sample_sc.competing_rows()
    shops = {int(r.shopid) for r in competing if r.shopid is not None}
    assert shops and all(SAMPLE_SHOPEE_SHOP_ID_MIN <= s <= SAMPLE_SHOPEE_SHOP_ID_MAX for s in shops)
    per_own = {p.item_id: 0 for p in PRODUCTS}
    for r in competing:
        if not r.is_marker:
            per_own[r.own_itemid] += 1
    assert list(per_own.values()) == list(sample_sc.MATCHES_PER_PRODUCT)
    assert max(per_own.values()) <= 5
    text = " ".join(
        [r.keyword or "" for r in keywords] + [r.title or "" for r in competing]
    ).casefold()
    assert not public_repo_names.has_hit(text, public_repo_names.load_hashes())


async def test_the_sample_shop_is_never_offered_a_due_list_it_cannot_use(engine):
    """No Connector reads for the sample shop: it holds no item snapshot with a category path,
    so its due list is empty even when asked (the route itself needs an ingest token it lacks)."""
    factory = async_sessionmaker(engine, expire_on_commit=False)
    report = await loader.load(factory, generate(END), now=NOW)
    async with factory() as session:
        async with with_shop_scope(session, report.shop_id):
            fields = await sc_due.due_fields(session, report.shop_id, NOW)
        await session.commit()
    assert fields["sc_due_items"] == []
    assert fields["sc_keywords_due"] is False  # its read (Monday of END's week) is NOW's week
