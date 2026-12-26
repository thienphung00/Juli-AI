"""ETL-G4 (t1): the agent tables' chain step and writer, on a Shopee AND a TikTok shop (E19).

G4-A4: a rerun with no changed day writes nothing; a changed day (status change, late line)
rewrites that day only; two chains give one result. G4-A5: a failure is logged and the chain
goes on. G4-A6 / A7 through the real line reading (``to_shop_lines``): the seller pack rule, a
name pack, an unknown pack beside a pack-stating sibling, TikTok channel ``unknown``.
Invented values with the R8 probe's shapes; no client data. This is the SQLite session; the
Postgres half (RLS, grants, the direct-SQL equality) is
``tests/integration/test_g4_agent_tables_db.py``.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, update

from juli_backend.domains.agent_tables import writer
from juli_backend.jobs import shop_chain
from juli_backend.models.agent_tables import (
    AGENT_TABLE_MODELS,
    BasketMixDaily,
    OrderValueBandDaily,
    PackPriceDaily,
    SalesByHourDaily,
)
from juli_backend.models.platform_data import PlatformItem
from juli_backend.models.run_changes import ShopRule
from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services.shopee_analytics import agent_lines
from tests.support.builders import make_tenant

D1 = date(2026, 12, 18)
D2 = date(2026, 12, 19)


class _Factory:
    def __init__(self, session: Any) -> None:
        self.session = session

    def __call__(self) -> _Factory:
        return self

    async def __aenter__(self) -> Any:
        return self.session

    async def __aexit__(self, *exc: Any) -> bool:
        return False


def _line(shop, order: str, no: int, day: date, hour: int, item: str, **kw: Any) -> ShopeeOrderLine:
    at = datetime(day.year, day.month, day.day, hour, 15)  # naive = Vietnam local
    values: dict[str, Any] = {
        "shop_id": shop.id,
        "platform": shop.platform,
        "order_ref": order,
        "line_no": no,
        "ordered_at": at,
        "paid_at": at + timedelta(minutes=2),
        "status": "delivered",
        "item_id": item,
        "variation_id": "",
        "qty": 1,
        "original_price": Decimal(100_000),
        "deal_price": Decimal(100_000),
        "source": "api" if shop.platform == "tiktok" else "extension",
        "source_version": "test-1",
    }
    values.update(kw)
    return ShopeeOrderLine(**values)


async def _seed(session, platform: str):
    _, shop = await make_tenant(session, platform=platform, tiktok_shop_id=None)
    flagged = platform == "shopee"
    session.add_all(
        [
            # D1, o1: "Combo 3 hộp" x2 + a single, the single flagged affiliate
            _line(
                shop,
                "o1",
                0,
                D1,
                9,
                "100",
                variation_id="v3",
                variation_name="Combo 3 hộp",
                qty=2,
                deal_price=Decimal(30_000),
            ),
            _line(
                shop,
                "o1",
                1,
                D1,
                9,
                "200",
                variation_name="Màu đỏ",
                deal_price=Decimal(20_000),
                affiliate=flagged,
            ),
            # D1, o2: "Hộp x2" (bare xN) and its sibling with no pack word (unknown, D488)
            _line(
                shop,
                "o2",
                0,
                D1,
                21,
                "300",
                variation_id="x2",
                variation_name="Hộp x2",
                deal_price=Decimal(80_000),
            ),
            _line(
                shop,
                "o2",
                1,
                D1,
                21,
                "300",
                variation_id="x0",
                variation_name="Hộp lẻ",
                deal_price=Decimal(40_000),
            ),
            # D1, o3: cancelled, never paid, NULL status (counts as unknown)
            _line(
                shop,
                "o3",
                0,
                D1,
                22,
                "100",
                variation_id="v3",
                variation_name="Combo 3 hộp",
                status="cancelled",
            ),
            _line(shop, "o4", 0, D1, 22, "200", paid_at=None),
            _line(shop, "o5", 0, D1, 23, "400", status=None, deal_price=Decimal(0)),
            # D2, o6: a seller pack rule on 400 (pack 6)
            _line(
                shop,
                "o6",
                0,
                D2,
                8,
                "400",
                variation_id="b",
                variation_name="Thùng",
                qty=1,
                deal_price=Decimal(120_000),
            ),
        ]
    )
    session.add(
        ShopRule(
            shop_id=shop.id,
            rule_key="pack_count",
            scope_ref="400:b",
            value=6,
            set_by="seller",
            set_at=datetime(2026, 12, 1),
        )
    )
    if platform == "shopee":  # a TikTok shop's jobs write no platform_items (no catalogue)
        session.add_all(
            [
                PlatformItem(
                    shop_id=shop.id,
                    platform="shopee",
                    item_id="300",
                    variation_id=v,
                    name="Hộp",
                    variation_name=n,
                    source="extension",
                    source_rank=3,
                    source_version="test-1",
                    captured_at=datetime(2026, 12, 1),
                    updated_at=datetime(2026, 12, 1),
                )
                for v, n in (("x2", "Hộp x2"), ("x0", "Hộp lẻ"))
            ]
        )
    await session.flush()
    return shop


async def _rows(session, model, shop_id) -> list[Any]:
    return list((await session.execute(select(model).where(model.shop_id == shop_id))).scalars())


async def _run(session, shop, days, mode=shop_chain.MODE_EVENT) -> dict[str, Any]:
    ctx = shop_chain.new_context(shop.id, shop.platform, mode=mode)
    ctx["gold_days"] = [d.isoformat() for d in days]
    await shop_chain.run_step("windows", _Factory(session), ctx, now=datetime.now(UTC))
    return ctx


@pytest.mark.parametrize("platform", ["shopee", "tiktok"])
async def test_the_step_writes_the_five_tables_of_the_gold_days(session, platform):
    shop = await _seed(session, platform)
    ctx = await _run(session, shop, [D1, D2])
    assert ctx["agent_tables"]["days"] == 2
    for model in AGENT_TABLE_MODELS:
        rows = await _rows(session, model, shop.id)
        assert rows, model.__tablename__
        assert {r.platform for r in rows} == {platform}
        assert {r.business_id for r in rows} == {shop.business_id}
    bands = [r for r in await _rows(session, OrderValueBandDaily, shop.id) if r.item_id is None]
    # D1: o1 (80k) and o2 (120k) and o5 (NULL status, 0 value); o3 cancelled, o4 never paid
    assert sum(r.orders for r in bands if r.day == D1) == 3
    hours = await _rows(session, SalesByHourDaily, shop.id)
    channels = {r.channel for r in hours}
    # E19: a field the platform lacks is unknown, never a guess and never 0
    assert channels == ({"ttlk", "other"} if platform == "shopee" else {"unknown"})


@pytest.mark.parametrize("platform", ["shopee", "tiktok"])
async def test_the_pack_reading_is_the_engines(session, platform):
    shop = await _seed(session, platform)
    await _run(session, shop, [D1, D2])
    packs = {(r.item_id, r.variation_id): r for r in await _rows(session, PackPriceDaily, shop.id)}
    combo = packs[("100", "v3")]
    assert (combo.pack_count, combo.pack_source, combo.pack_units) == (3, "name", 6)
    assert (packs[("300", "x2")].pack_count, packs[("300", "x2")].pack_units) == (2, 2)
    loose = packs[("300", "x0")]
    if platform == "shopee":  # its catalogue sibling states a pack, it does not (D488): unknown
        assert (loose.pack_count, loose.pack_source, loose.pack_units, loose.units) == (
            None,
            "unknown",
            None,
            1,
        )
    else:  # no catalogue: the engine reads a genuine single, as the dashboard does
        assert (loose.pack_count, loose.pack_source, loose.pack_units) == (1, "single", 1)
    seller = packs[("400", "b")]
    assert (seller.pack_count, seller.pack_source, seller.pack_units) == (6, "seller", 6)
    baskets = {r.basket_key: r for r in await _rows(session, BasketMixDaily, shop.id)}
    basket = baskets["300:x0×1+300:x2×1"]
    # an unknown pack leaves the basket's pack units unknown (NULL), never 0
    assert basket.pack_units == (None if platform == "shopee" else 3)


async def test_a_rerun_with_no_changed_day_writes_nothing(session):
    shop = await _seed(session, "shopee")
    await _run(session, shop, [D1, D2])
    before = {
        (m.__tablename__, r.id)
        for m in AGENT_TABLE_MODELS
        for r in await _rows(session, m, shop.id)
    }
    ctx = await _run(session, shop, [D1, D2])
    assert set(ctx["agent_tables"]["days_written"].values()) == {0}
    after = {
        (m.__tablename__, r.id)
        for m in AGENT_TABLE_MODELS
        for r in await _rows(session, m, shop.id)
    }
    assert after == before  # no row replaced


async def test_a_status_change_rewrites_that_day_only(session):
    shop = await _seed(session, "shopee")
    await _run(session, shop, [D1, D2])
    d2_ids = {r.id for r in await _rows(session, OrderValueBandDaily, shop.id) if r.day == D2}
    await session.execute(
        update(ShopeeOrderLine)
        .where(ShopeeOrderLine.shop_id == shop.id, ShopeeOrderLine.order_ref == "o2")
        .values(status="returned")
    )
    ctx = await _run(session, shop, [D1, D2])
    assert ctx["agent_tables"]["days_written"]["order_value_bands_daily"] == 1
    rows = await _rows(session, OrderValueBandDaily, shop.id)
    assert {r.id for r in rows if r.day == D2} == d2_ids
    assert sum(r.orders for r in rows if r.day == D1 and r.item_id is None) == 2


async def test_a_late_line_rewrites_its_day(session):
    shop = await _seed(session, "shopee")
    await _run(session, shop, [D1, D2])
    session.add(_line(shop, "o7", 0, D2, 10, "200", variation_name="Màu đỏ"))
    await session.flush()
    ctx = await _run(session, shop, [D2])
    assert ctx["agent_tables"]["days_written"]["basket_mix_daily"] == 1
    d2 = [r for r in await _rows(session, OrderValueBandDaily, shop.id) if r.day == D2]
    assert sum(r.orders for r in d2 if r.item_id is None) == 2


async def test_two_chains_give_one_result(session):
    shop = await _seed(session, "shopee")
    await _run(session, shop, [D1])
    await _run(session, shop, [D1, D2])
    once = {
        m.__tablename__: sorted(
            str(sorted(writer_figures(m, r).items())) for r in await _rows(session, m, shop.id)
        )
        for m in AGENT_TABLE_MODELS
    }
    await writer.clear_shop(session, shop.id)
    await _run(session, shop, [D1, D2])
    again = {
        m.__tablename__: sorted(
            str(sorted(writer_figures(m, r).items())) for r in await _rows(session, m, shop.id)
        )
        for m in AGENT_TABLE_MODELS
    }
    assert again == once


def writer_figures(model, row) -> dict[str, Any]:
    from juli_backend.domains.agent_tables.repository import figures

    return figures(model, row)


async def test_no_gold_day_writes_nothing(session):
    shop = await _seed(session, "shopee")
    ctx = await _run(session, shop, [])
    assert "agent_tables" not in ctx
    for model in AGENT_TABLE_MODELS:
        assert await _rows(session, model, shop.id) == []


async def test_a_failure_is_logged_and_the_chain_goes_on(session, monkeypatch, caplog):
    async def boom(*a, **k):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(writer, "write_days", boom)
    shop = await _seed(session, "tiktok")
    with caplog.at_level(logging.ERROR):
        ctx = await _run(session, shop, [D1])
    assert "windows" in ctx["steps"]
    assert any("shop_chain_agent_tables_failed" in r.getMessage() for r in caplog.records)
    assert "synthetic failure" not in caplog.text  # type and frames only


async def test_a_dry_run_counts_and_writes_nothing(session):
    shop = await _seed(session, "shopee")
    lines = await agent_lines.load_agent_lines(session, shop.id, shop.platform, [D1, D2])
    report = await writer.write_days(session, shop.id, "shopee", [D1, D2], lines, write=False)
    assert report.rows["pack_prices_daily"] > 0
    for model in AGENT_TABLE_MODELS:
        assert await _rows(session, model, shop.id) == []


def test_the_step_adds_no_beat():
    assert "agent_tables" not in shop_chain.STEPS  # a sub-call of ``windows``, never its own job


# ---- G4-A10: the backfill script ---------------------------------------------------------------
def _script():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "scripts/rebuild_agent_tables.py"
    spec = importlib.util.spec_from_file_location("rebuild_agent_tables", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def _all_figures(session, shop_id) -> dict[str, list[str]]:
    return {
        m.__tablename__: sorted(
            str(sorted(writer_figures(m, r).items())) for r in await _rows(session, m, shop_id)
        )
        for m in AGENT_TABLE_MODELS
    }


@pytest.mark.parametrize("platform", ["shopee", "tiktok"])
async def test_the_backfill_equals_the_chain_and_is_idempotent(session, platform):
    script = _script()
    shop = await _seed(session, platform)
    await _run(session, shop, [D1, D2])
    by_chain = await _all_figures(session, shop.id)
    first = await script.rebuild_shop(session, shop.id, platform, dry_run=False)
    assert first.days == 2 and await _all_figures(session, shop.id) == by_chain
    await script.rebuild_shop(session, shop.id, platform, dry_run=False)
    assert await _all_figures(session, shop.id) == by_chain


async def test_the_backfill_dry_run_writes_nothing(session):
    script = _script()
    shop = await _seed(session, "shopee")
    report = await script.rebuild_shop(session, shop.id, "shopee", dry_run=True)
    assert report.days == 2 and report.rows["basket_mix_daily"] > 0
    for model in AGENT_TABLE_MODELS:
        assert await _rows(session, model, shop.id) == []


def test_the_backfill_takes_a_shop_or_all_and_a_dry_run_flag():
    script = _script()
    with pytest.raises(SystemExit):
        script.main(["--dsn-file", "x"])  # neither --shop nor --all
    with pytest.raises(SystemExit):
        script.main(["--all", "--shop", "00000000-0000-0000-0000-000000000001", "--dsn-file", "x"])
    assert "--dry-run" in (script.__doc__ or "")
