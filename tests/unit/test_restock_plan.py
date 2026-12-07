"""Cần nhập thêm counting the plan's cards (owner 2026-12-07, batch 2): the pure math, the draft
plan's card windows, the product roll-up and the Excel "Tồn kho" sheet."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from juli_backend.services.exports import ke_hoach_xlsx as kh
from juli_backend.services.stock_alert import data as stock_data
from juli_backend.services.stock_alert import restock
from juli_backend.services.stock_alert import stock_basis as sb
from juli_backend.services.stock_alert.eligibility import SkuFacts
from juli_backend.services.stock_alert.forecast import CardEffect, base_rate

TODAY = date(2026, 12, 8)
HORIZON = restock.LEAD_DAYS + restock.COVER_DAYS


def _state(stock: int | None, base: float, effects=(), *, model: str = "m1") -> stock_data.SkuState:
    facts = SkuFacts(
        item_id="p1", model_id=model, product_name="Sản phẩm A", variation_name=f"Loại {model}",
        listing_status="NORMAL", orders_30=30, orders_total=90, history_days=90,
        stock=stock or 0, base=base, effects=tuple(effects), sku_code=f"SKU-{model}",
    )  # fmt: skip
    now = None if stock is None else sb.StockNow(stock, datetime(2026, 12, 8, 1), 0, 0)
    return stock_data.SkuState(facts, now)


# ------------------------------------------------------------------------------- the number


def test_need_is_rate_times_lead_plus_cover_minus_stock_rounded_up():
    assert restock.need_units(10, 2.0, TODAY) == 2 * 21 - 10
    assert restock.need_units(10, 1.05, TODAY) == 13  # 22.05 - 10 = 12.05, rounded up


def test_a_card_adds_its_units_on_the_days_it_runs_inside_the_horizon():
    card = CardEffect(TODAY + timedelta(days=5), TODAY + timedelta(days=14), 3.0)
    assert restock.need_units(10, 2.0, TODAY, [card]) == 2 * 21 + 10 * 3 - 10
    late = CardEffect(TODAY + timedelta(days=HORIZON), TODAY + timedelta(days=40), 5.0)
    assert restock.need_units(10, 2.0, TODAY, [late]) == 2 * 21 - 10


def test_enough_stock_needs_zero_and_unknown_stays_unknown():
    assert restock.need_units(500, 2.0, TODAY) == 0
    assert restock.need_units(None, 2.0, TODAY) is None
    assert restock.need_units(10, 0.0, TODAY) is None  # no sale, no card: "—", never 0
    sale = CardEffect(TODAY, TODAY + timedelta(days=1), 20.0)
    assert restock.need_units(10, 0.0, TODAY, [sale]) == 40 - 10


def test_sale_days_count_only_with_a_card():
    # a double day sells 10x; the base rate leaves it out, so the need does not grow from it
    daily = {TODAY - timedelta(days=n): 2.0 for n in range(1, 91)}
    double = date(2026, 11, 11)
    daily[double] = 20.0
    rate = base_rate(daily, TODAY, orders_30=60)
    assert rate == pytest.approx(2.0)
    assert restock.need_units(0, rate, TODAY) == 42


def test_sku_need_reads_stock_rate_run_out_and_need():
    card = CardEffect(TODAY, TODAY + timedelta(days=9), 1.0)
    n = restock.sku_need(_state(20, 2.0, [card]), TODAY)
    assert (n.stock, n.per_day, n.card_units, n.need) == (20, 2.0, 10.0, 42 + 10 - 20)
    assert n.runs_out_on == TODAY + timedelta(days=7)  # 3 / day for 7 days takes 21 > 20


def test_stopped_or_unread_sku_shows_a_dash():
    stopped = restock.sku_need(_state(20, 2.0), TODAY, stopped=True)
    assert (stopped.per_day, stopped.need, stopped.runs_out_on, stopped.stopped) == (
        None, None, None, True,
    )  # fmt: skip
    unread = restock.sku_need(_state(None, 2.0), TODAY)
    assert (unread.stock, unread.need, unread.runs_out_on) == (None, None, None)
    assert unread.per_day == 2.0
    silent = restock.sku_need(_state(5, 0.0), TODAY)
    assert (silent.per_day, silent.need) == (None, None)


def test_product_sums_its_skus_and_a_product_with_nothing_known_is_unknown():
    a = restock.sku_need(_state(20, 2.0, model="m1"), TODAY)
    b = restock.sku_need(_state(100, 1.0, model="m2"), TODAY)
    (p,) = restock.group_products([a, b], {})
    assert (p.stock, p.per_day, p.need) == (120, 3.0, 22 + 0)
    assert p.runs_out_on == a.runs_out_on
    (empty,) = restock.group_products([restock.sku_need(_state(None, 0.0), TODAY)], {})
    assert (empty.stock, empty.per_day, empty.need, empty.runs_out_on) == (None, None, None, None)
    out = restock.to_json([p])
    assert out["lead_days"] == 7 and out["cover_days"] == 14
    assert out["products"][0]["need"] == 22 and len(out["products"][0]["skus"]) == 2


# ------------------------------------------------------------------------- plan card windows


def _plan(*blocks: dict, cards: list[dict] | None = None) -> dict:
    return {
        "plan": {"status": "draft"},
        "cards": cards
        if cards is not None
        else [{"card_id": "c1", "product_id": "p1", "status": "proposed", "versions": []}],
        "aggregate": {"cards": list(blocks)},
        "groups": [],
    }


def _block(card_id: str = "c1", *, orders: float | None = 14.0, days: int = 7, dates=None,
           **extra) -> dict:  # fmt: skip
    return {
        "card_id": card_id,
        "product_id": "p1",
        "result": {"own": {"dates": dates, "days": days, "delta": {"p50": {"dorders": orders}}},
                   **extra},
    }  # fmt: skip


def test_a_draft_card_becomes_a_window_of_its_orders_per_day():
    dates = {"from": "2026-12-10", "to": "2026-12-16"}
    (w,) = restock.plan_windows(_plan(_block(dates=dates)), TODAY)
    assert (w.product_id, w.start, w.end, w.orders_per_day, w.skus) == (
        "p1", date(2026, 12, 10), date(2026, 12, 16), 2.0, (),
    )  # fmt: skip


def test_an_undated_draft_card_starts_today():
    (w,) = restock.plan_windows(_plan(_block("c1@v2")), TODAY)
    assert (w.start, w.end) == (TODAY, TODAY + timedelta(days=6))


def test_cards_left_out_of_the_plan_windows():
    assert restock.plan_windows(_plan(_block(orders=None)), TODAY) == []
    assert restock.plan_windows(_plan(_block(replaced_by="c2")), TODAY) == []
    assert restock.plan_windows(_plan(_block()), TODAY, skip={"c1"}) == []  # already running
    past = {"from": "2026-11-01", "to": "2026-11-07"}
    assert restock.plan_windows(_plan(_block(dates=past)), TODAY) == []


def test_a_per_sku_card_keeps_its_skus():
    card = {
        "card_id": "c1", "product_id": "p1", "status": "proposed", "chosen_version": 1,
        "versions": [{"version": 1, "inputs": {"variations": [{"sku": "SKU-m1"}]}}],
    }  # fmt: skip
    (w,) = restock.plan_windows(_plan(_block(), cards=[card]), TODAY)
    assert w.skus == ("SKU-m1",)


# ----------------------------------------------------------------------------------- Excel


def test_the_stock_sheet_has_one_row_per_sku_and_empty_cells_for_unknowns():
    data = kh.KeHoachData(
        TODAY, TODAY, ["Shop mẫu"],
        stock=[
            kh.StockRow("Shop mẫu", "Shopee", "Sản phẩm A", "Đỏ", "SKU-1", 20, 2.0,
                        TODAY + timedelta(days=10), 22),
            kh.StockRow("Shop mẫu", "Shopee", "Sản phẩm A", "Xanh", "SKU-2", None, None, None,
                        None),
        ],
    )  # fmt: skip
    ws = kh.build(data)[kh.SHEET_STOCK]
    assert [c.value for c in ws[3]] == kh.STOCK_HEADER
    assert [c.value for c in ws[4]][5:] == [20, 2.0, date(2026, 12, 18), 22]
    assert [c.value for c in ws[5]][5:] == [None, None, None, None]
