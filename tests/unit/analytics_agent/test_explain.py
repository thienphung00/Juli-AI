"""T4 / E1: explain one card from its STORED forecast (synthetic figures, no recompute)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from juli_backend.services.analytics_agent import explain
from juli_backend.services.analytics_agent.types import Usage

DAYS = 7


def _metrics(gmv: tuple[float, float, float, float]) -> dict[str, Any]:
    h, d, lo, hi = gmv
    row = {"hien_tai": h, "du_kien": d, "low": lo, "high": hi, "delta": d - h, "days": DAYS}
    return {
        "gmv": row,
        "orders": {**row, "hien_tai": 20.0, "du_kien": 26.0, "low": 22.0, "high": 31.0},
        "profit": {
            **row,
            "hien_tai": 1_000_000.0,
            "du_kien": 1_300_000.0,
            "low": 1.1e6,
            "high": 1.6e6,
        },
        "aov": row,
        "margin_pct": row,
    }


def block(
    *, offers: list[dict[str, Any]], drivers: list[str], basis: str = "measured", **over: Any
) -> dict[str, Any]:
    total = sum(o["total"] for o in offers)
    b: dict[str, Any] = {
        "estimable": True,
        "basis": basis,
        "own": {"days": DAYS},
        "as_of": "2026-11-25",
        "engine_version": "x+card-result/2",
        "forecast": {
            "schema": "forecast/2",
            "days": DAYS,
            "estimable": True,
            "data_through": "2026-11-25",
            "coverage": {"days_with_data": 28, "window_days": 30},
            "within_noise": [],
            "metrics": _metrics((5e6, 6.2e6, 5.5e6, 7e6)),
        },
        "option": {
            "drivers_pct": [{"metric": m, "label": m, "pct": 4.5} for m in drivers],
            "cost": {"total": total, "offers": offers, "fixed": 0},
            "notes": ["Giả định khách dùng mã như 30 ngày trước."],
        },
    }
    b.update(over)
    return b


VOUCHER = block(
    offers=[
        {
            "label": "Voucher 10k",
            "per_use": 10_000.0,
            "expected_uses": 12.0,
            "total": 120_000.0,
            "takeup": {"rate": 0.2, "basis": "measured"},
        }
    ],
    drivers=["ctor", "aov"],
)
FAMILIES = {
    "voucher": VOUCHER,
    "combo": block(
        offers=[{"label": "Combo", "per_use": 8_000.0, "expected_uses": 9.0, "total": 72_000.0}],
        drivers=["aov"],
    ),
    "price": block(offers=[], drivers=["ctor"], basis="product_history"),
    "ads": block(
        offers=[
            {"label": "Quảng cáo", "per_use": 50_000.0, "expected_uses": 7.0, "total": 350_000.0}
        ],
        drivers=["views"],
        basis="prior",
    ),
}


def card(b: dict[str, Any], **kw: Any) -> dict[str, Any]:
    return {"code": "JC-2611-0001", "title": "Thẻ thử", "change_kind": "x", "result": b, **kw}


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_each_family_explains_all_five_parts(family):
    text = "\n".join(explain.render_vi(explain.explain(card(FAMILIES[family]))))
    assert "27/10 - 25/11" in text and "28/30 ngày" in text  # base: 30 days with dates
    assert "Yếu tố tác động" in text and "căn cứ" in text
    assert "Chi phí" in text and "Khoảng dự kiến" in text and "Giả định" in text
    assert "ước tính" not in text and ": —" not in text


def test_voucher_cost_is_per_use_times_uses_equals_total():
    text = "\n".join(explain.render_vi(explain.explain(card(VOUCHER))))
    assert "10,000 đ x 12 lượt = 120,000 đ" in text
    assert "5,500,000 đ - 7,000,000 đ" in text


def test_prior_basis_says_default_and_widens_range():
    x = explain.explain(card(FAMILIES["ads"]))
    text = "\n".join(explain.render_vi(x))
    assert "mặc định của Juli" in text and "Khoảng rộng hơn vì" in text


def test_f3_levels_with_sample_size():
    b = block(offers=[], drivers=["ctor"], evidence_levels={"ctor": {"level": "measured", "n": 18}})
    text = "\n".join(explain.render_vi(explain.explain(card(b))))
    assert "đo từ chính shop, n=18" in text and "n=18" in text.split("Khoảng rộng hơn vì")[-1]


def test_old_engine_result_without_forecast_reads_wire_detail():
    b = block(offers=[], drivers=["aov"], engine_version="old")
    del b["forecast"]
    b["option"]["detail"] = {
        "before": {"gmv": 5e6, "orders": 20, "profit": 1e6},
        "likely": {"gmv": 6e6, "orders": 25, "profit": 1.2e6},
        "low": {"gmv": 5.5e6, "orders": 22, "profit": 1.1e6},
        "high": {"gmv": 6.5e6, "orders": 28, "profit": 1.4e6},
    }
    text = "\n".join(explain.render_vi(explain.explain(card(b))))
    assert "5,500,000 đ - 6,500,000 đ" in text and "phiên bản tính cũ" in text


def test_title_not_estimable_gives_reason():
    b = {"estimable": False, "reason": "x", "forecast": {"reason_text": "Chưa đủ đơn để ước tính"}}
    out = explain.render_vi(explain.explain(card(b)))
    # owner #151: "—" and the short reason, never "ước tính" (the engine phrase is the writer's)
    assert len(out) == 1 and ": — Chưa đủ đơn" in out[0]


def test_code_in_text():
    assert explain.code_in("giải thích thẻ jc-2611-0196-V2 giúp") == "JC-2611-0196"
    assert explain.code_in("giải thích thẻ này") is None


@pytest.mark.parametrize(
    "t,ok", [("Đây là cách Juli tính.", True), ("Tăng 20 đơn.", False), ("A. B.", False)]
)
def test_lead_has_no_number_and_one_sentence(t, ok):
    assert explain.lead_ok(t) is ok


class _Engine:
    def __init__(self, cards):
        self.cards = cards

    async def stored_card(self, code):
        c = self.cards.get(code)
        return {"ok": c is not None, "card": c}


class _LLM:
    async def text(self, system, user):
        return "Có 99 đơn.", Usage()  # a number: refused, fallback lead used


def _run(text, engine, open_card=None):
    events: list[dict[str, Any]] = []

    async def emit(e):
        events.append(e)

    stop = asyncio.run(
        explain.run_explain(text=text, open_card=open_card, engine=engine, llm=_LLM(), emit=emit)
    )
    return stop, "\n".join(e["text"] for e in events)


def test_run_uses_open_card_and_drops_numeric_lead():
    _, text = _run("giải thích thẻ này", _Engine({"JC-2611-0001": card(VOUCHER)}), "JC-2611-0001")
    assert text.startswith(explain.LEAD_FALLBACK_VI) and "99" not in text


def test_foreign_or_unknown_card_is_one_line():
    _, text = _run("giải thích JC-2611-0999", _Engine({}))
    assert text == explain.NOT_FOUND_VI
    _, none = _run("giải thích thẻ này", _Engine({}))
    assert none == explain.NO_CARD_VI
