"""B10 (D432): the seven real-shop data gaps (D10-real-shop-data-gaps-x) are named by Chat, never
shown as 0 or filled with a guess.

Each gap is reproduced in the bank's sample-shop fixture world (the world already carries gaps
1-6; gap 7 is a copy with one product's product rows removed). Each test first asserts the gap is
there (a read-only SQL precondition), then asks Chat (the default path, `runner.ask`, and the
tool loop, `metric_tools.run_tool`) and checks the gap wording: "Chưa có dữ liệu …" beside a "—",
"Juli chưa có số liệu …", or a named remainder line. The data itself is D's to fix; these pin
Chat's side. Fixture numbers only."""

from __future__ import annotations

import re
import shutil
import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.unit.analytics_agent.bank import combos, runner
from tests.unit.analytics_agent.bank.sqlite_data import SqliteServiceData
from tests.unit.analytics_agent.bank.world import build_sqlite, sqlite_factory

TW_A, TW_B = date(2026, 10, 1), date(2026, 10, 7)  # the tool loop's window
GAP_LEAD = re.compile(r"^Chưa có dữ liệu .+ cho đủ kỳ này\.$")
NO_DATA = "Juli chưa có số liệu này"
#: a figure that reads as zero: "0", "0 đ", "0.0 %", "ROAS 0.00"
ZERO = re.compile(r"(?<![\d.,])[−-]?0(?:[.,]0+)?(?: đ| %|\b)(?![.,]?\d)")


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Any]:
    path = tmp_path_factory.mktemp("gaps") / "shop.sqlite"
    return path, build_sqlite(path)


@pytest.fixture(scope="module")
def world_gap7(
    world: tuple[Path, Any], tmp_path_factory: pytest.TempPathFactory
) -> tuple[Path, Any]:
    """Gap 7: product 1003 keeps its funnel (source) views but has no product row at all."""
    path = tmp_path_factory.mktemp("gap7") / "shop.sqlite"
    shutil.copy(world[0], path)
    with sqlite3.connect(path) as c:
        c.execute("delete from product_metrics_daily where item_id = '1003'")
        # its funnel: one product-card source row a day, copied from the shop's rows
        c.execute(
            """insert into source_metrics_daily (id, shop_id, day, item_id, source, views, clicks,
                   orders, gmv, scaled_to_totals, built_at)
               select lower(hex(randomblob(16))), shop_id, day, '1003', source, 50, 5, 0, 0, 0,
                   built_at
                 from source_metrics_daily
                where item_id is null and source = 'the_san_pham_khac'"""
        )
    return path, world[1]


@pytest.fixture(autouse=True)
def _ungated(monkeypatch: pytest.MonkeyPatch) -> None:
    from juli_backend.services.shopee_profit import shop_profit

    monkeypatch.setattr(shop_profit, "MIN_KNOWN_GMV_SHARE_PCT", Decimal(0))


def _sql(path: Path, q: str) -> list[tuple[Any, ...]]:
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as c:
        return c.execute(q).fetchall()


async def _chat(path: Path, shop_id: Any, scope: str, metric: str, output: str = "value") -> Any:
    case = combos.data_case("explicit_range", scope, metric, output)
    async with sqlite_factory(path) as factory:
        return await runner.ask(factory, SqliteServiceData(factory, shop_id), shop_id, case)


async def _tool(path: Path, shop_id: Any, metric: str, item: str | None) -> dict[str, Any]:
    from juli_backend.services.analytics_agent import metric_tools

    async with sqlite_factory(path) as factory:
        reader = metric_tools.DataPortReader(SqliteServiceData(factory, shop_id))
        return await metric_tools.run_tool(
            reader,
            {
                "metric": metric,
                "scope": "product" if item else "shop",
                "start": str(TW_A),
                "end": str(TW_B),
                "item_id": item,
            },
            TW_B,
        )


def _named_gap(out: Any) -> None:
    """One total, shown as "—" with the gap in words, and no figure."""
    (ans,) = out.of("data_answer")
    assert ans.get("value_raw") is None and ans["value"] == "—", ans
    assert GAP_LEAD.match(ans.get("lead_vi") or ""), ans.get("lead_vi")


def _refused(res: dict[str, Any], label: str) -> None:
    assert res.get("no_data") and res.get("value") is None, res
    assert res["refusal_vi"].startswith(f"Juli chưa có số liệu {label}"), res["refusal_vi"]


def _texts(out: Any) -> list[str]:
    vals: list[str] = []
    for e in out.of("data_answer"):
        vals.append(str(e.get("value") or ""))
        vals += [str(r.get("value_vi") or "") for r in e.get("rows") or []]
    return vals


async def test_gap1_product_registry_columns_null_named_not_zero(world: tuple[Path, Any]) -> None:
    path, sid = world
    # ETL-B8 (D663) fills the product cost parts (net_revenue_known, cogs, fees); product
    # net_revenue and ads_gmv stay NULL, and that is the gap Chat still has to name
    nonnull = _sql(path, "select count(net_revenue) + count(ads_gmv) from product_metrics_daily")
    assert nonnull == [(0,)]  # the gap is in the world
    _named_gap(await _chat(path, sid, "product_id", "cost_marketing_pct"))
    _refused(await _tool(path, sid, "net_revenue", "1001"), "Doanh thu thực")
    for m in ("cost_cogs", "cost_fees"):
        res = await _tool(path, sid, m, "1001")
        assert res.get("value") is None, res


async def test_gap2_no_campaign_rows_reads_the_ads_view_never_zero(
    world: tuple[Path, Any],
) -> None:
    path, sid = world
    assert _sql(path, "select count(*) from campaign_metrics_daily") == [(0,)]
    out = await _chat(path, sid, "campaign", "roas")
    (ans,) = out.of("data_answer")
    labels = [r["label_vi"] for r in ans["rows"]]
    assert "Chiến dịch nhóm" in labels  # the campaign from the ads view (view.ads.campaigns)
    assert not [v for v in _texts(out) if ZERO.search(v)], _texts(out)


async def test_gap3_unassigned_ads_spend_is_a_named_line_without_a_verdict(
    world: tuple[Path, Any],
) -> None:
    path, sid = world
    out = await _chat(path, sid, "campaign", "cost_ads")
    rows = {r["label_vi"]: r["value_vi"] for r in out.of("data_answer")[0]["rows"]}
    rest = rows["Khác"]  # the spend no campaign row carries (likely DVHT Shop+)
    assert rest.startswith("chi ") and "ROAS" not in rest and not rest.startswith(("Lãi", "Lỗ"))
    total = await _chat(path, sid, "shop", "cost_ads")
    (shop,) = total.of("data_answer")
    assert rows["Tổng chi phí quảng cáo"] == "chi " + shop["value"]  # the whole spend, not a part


async def test_gap4_no_product_ads_gmv_no_product_roas(world: tuple[Path, Any]) -> None:
    path, sid = world
    assert _sql(path, "select count(ads_gmv) from product_metrics_daily") == [(0,)]
    for m in ("roas", "roas_direct"):
        out = await _chat(path, sid, "product_id", m)
        assert out.stop_reasons == ["data_missing"] and not out.of("data_answer")
        assert out.of("label")[0]["text_vi"] == NO_DATA
    res = await _tool(path, sid, "roas", "1001")
    assert res.get("value") is None and (res.get("no_data") or res.get("error")), res


async def test_gap5_partial_product_funnel_is_named_never_a_partial_sum(
    world: tuple[Path, Any],
) -> None:
    path, sid = world
    days = _sql(
        path,
        "select count(*), count(views) from product_metrics_daily where item_id = '1002'"
        " and day between '2026-10-02' and '2026-10-05'",
    )
    assert days[0][1] < days[0][0]  # some days of the window have no product funnel
    for m in ("views", "clicks", "ctr"):
        _named_gap(await _chat(path, sid, "product_id", m))


async def test_gap6_confirmed_orders_only_no_placed_figure(world: tuple[Path, Any]) -> None:
    path, sid = world
    kinds = {t for (t,) in _sql(path, "select distinct order_type from product_metrics_daily")}
    assert kinds == {"confirmed"}
    out = await _chat(path, sid, "shop", "orders")
    (ans,) = out.of("data_answer")
    async with sqlite_factory(path) as factory:
        want = await runner.screen_value(
            factory, sid, {"screen": "overview.orders", "from": "2026-10-02", "to": "2026-10-05"}
        )
    assert ans["value_raw"] == want  # the confirmed figure, as Tổng quan
    _refused(await _tool(path, sid, "placed_ad_gmv", "1001"), "GMV Quảng cáo (đặt hàng)")


async def test_gap7_product_without_product_rows_is_named_never_zero(
    world_gap7: tuple[Path, Any],
) -> None:
    path, sid = world_gap7
    assert _sql(path, "select count(*) from product_metrics_daily where item_id = '1003'") == [(0,)]
    assert _sql(path, "select count(views) from source_metrics_daily where item_id = '1003'")[0][
        0
    ]  # the product still has funnel views
    for m in ("gmv", "orders", "units"):
        _named_gap(await _chat(path, sid, "product_sku", m))
    for m, label in (("gmv", "GMV"), ("orders", "Đơn")):
        res = await _tool(path, sid, m, "1003")
        assert res.get("value") is None and res.get("no_data"), res
        assert res["refusal_vi"].startswith("Juli chưa có số liệu"), (label, res)
