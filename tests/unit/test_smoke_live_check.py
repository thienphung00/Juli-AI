"""fasttrack/bin/smoke_deploy.py and live_check.py: content checks and mismatch labelling.

Fake API and fixture rows only: no network, no database, no shop data.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

BIN = Path(__file__).resolve().parents[2] / "fasttrack" / "bin"


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, BIN / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


smoke = _load("smoke_deploy")
live = _load("live_check")


def run(coro: Any) -> Any:
    return asyncio.run(coro)


GOOD_CARD = {
    "ok": True,
    "source": "engine_run",
    "card": {
        "title": "Tăng ngân sách",
        "versions": [{"label": "A", "result": {"forecast": {"profit": 120000}, "_spec": {"x": 9}}}],
    },
}


# ------------------------------------------------------------------ smoke: catalogue
def test_catalogue_is_imported_not_listed() -> None:
    kinds, templates = smoke.load_catalogue()
    from juli_backend.services.analytics_agent.levers import card_kinds
    from juli_backend.services.analytics_agent.types import TEMPLATES

    assert kinds == card_kinds()
    assert [t.key for t in templates] == [t.key for t in TEMPLATES]
    assert len(kinds) > 0 and len(templates) > 0
    src = (BIN / "smoke_deploy.py").read_text()
    assert "improve_gmv" not in src and "min_spend_voucher" not in src


# ------------------------------------------------------------------ smoke: card content
def test_good_card_passes() -> None:
    assert smoke.check_card(GOOD_CARD)[0] == smoke.PASS


@pytest.mark.parametrize(
    "resp",
    [
        None,
        {"ok": False, "reason": "no_generator_for_kind"},
        {"ok": True, "card": {"versions": [{"result": {"a": 1}}]}},  # no title
        {"ok": True, "card": {"title": "t", "versions": []}},
        {"ok": True, "card": {"title": "t", "versions": [{"result": {"a": 0, "b": 0.0}}]}},
        {"ok": True, "card": {"title": "t", "versions": [{"result": {"_spec": {"n": 5}}}]}},
    ],
)
def test_empty_or_zero_card_fails(resp: Any) -> None:
    assert smoke.check_card(resp)[0] == smoke.FAIL


def test_status_alone_never_passes_a_forced_empty_card() -> None:
    forced_empty = {"ok": True, "card": {"title": "t", "versions": [{"result": {"profit": 0}}]}}

    async def fetch(kind: str) -> dict[str, Any]:
        return forced_empty if kind == "bad" else GOOD_CARD

    rows = run(smoke.run_smoke(["good", "bad"], [], [smoke.ShopCards("s", fetch)], None, []))
    assert [r.status for r in rows] == [smoke.PASS, smoke.FAIL]


def test_a_raising_kind_fails_but_others_still_run() -> None:
    async def fetch(kind: str) -> dict[str, Any]:
        if kind == "boom":
            raise RuntimeError("x")
        return GOOD_CARD

    rows = run(smoke.run_smoke(["boom", "ok"], [], [smoke.ShopCards("s", fetch)], None, []))
    assert rows[0].status == smoke.FAIL and "RuntimeError" in rows[0].detail
    assert rows[1].status == smoke.PASS


# ------------------------------------------------------------------ smoke: templates
def test_template_answer_checks() -> None:
    terms = ["gmv", "biên lợi nhuận"]
    assert smoke.check_template("GMV tăng 12 % so với tuần trước", terms)[0] == smoke.PASS
    assert smoke.check_template("   ", terms)[0] == smoke.FAIL
    assert smoke.check_template("Xin chào, tôi giúp được gì?", terms)[0] == smoke.FAIL


def test_templates_run_once_each_and_cost_is_summed() -> None:
    _, templates = smoke.load_catalogue()
    seen: list[str] = []

    async def fetch(kind: str) -> dict[str, Any]:
        return GOOD_CARD

    async def tpl(key: str) -> tuple[str, float]:
        seen.append(key)
        return ("" if key == templates[0].key else "GMV tăng"), 0.004

    rows = run(smoke.run_smoke([], templates, [smoke.ShopCards("s", fetch)], tpl, ["gmv"]))
    assert seen == [t.key for t in templates]
    assert rows[0].status == smoke.FAIL and all(r.status == smoke.PASS for r in rows[1:])
    text = smoke.render(rows, True, len(templates))
    assert "fail=1" in text and "0.0200 USD" in text


def test_render_without_templates_states_estimate_and_zero_cost() -> None:
    text = smoke.render([smoke.Row("card", "k", smoke.PASS, "ok")], False, 5)
    assert "0.0000 USD" in text and "estimated" in text


def test_sse_answer_text_replace_wins_and_cost_read() -> None:
    lines = [
        "id: 1", "event: text_delta", 'data: {"text": "GM"}', "",
        "id: 2", "event: text_delta", 'data: {"text": "V ok"}', "",
        "id: 3", "event: text_replace", 'data: {"text": "GMV tăng 5"}', "",
        "id: 4", "event: done", 'data: {"cost_usd": 0.0031}', "",
    ]  # fmt: skip
    text, cost = smoke.answer_of(smoke.parse_sse(lines))
    assert text == "GMV tăng 5" and cost == pytest.approx(0.0031)


def test_sse_error_event_raises() -> None:
    with pytest.raises(RuntimeError):
        smoke.answer_of([("error", {"code": "busy"})])


def test_yesterday_uses_vietnam_time() -> None:
    from zoneinfo import ZoneInfo

    # 18:00 UTC on 1 Dec is already 2 Dec 01:00 in Vietnam, so "yesterday" is 1 Dec
    now = datetime(2026, 12, 1, 18, 0, tzinfo=ZoneInfo("UTC"))
    assert smoke.yesterday_vn(now) == date(2026, 12, 1)


# ------------------------------------------------------------------ live_check
WIN = live.window_of("7d", date(2026, 11, 29))
PLAT = {"gmv": 1_000_000, "orders": 10, "days": 7}
DAILY = {
    "ads_spend": 50_000, "net_revenue_known": 900_000, "cogs": 300_000, "packaging": 10_000,
    "fees": 90_000, "shipping_net": 40_000, "ads_spend_known": 50_000,
    "affiliate_commission_known": 20_000, "other_marketing": 0, "cogs_known_gmv": 1_000_000,
    "days": 7,
}  # fmt: skip


def good_api() -> dict[str, Decimal | None]:
    ref = live.reference_from_rows(PLAT, DAILY, WIN)
    return {k: ref[k] for k, _, _ in live.METRICS}


def by(checks: list[Any]) -> dict[str, Any]:
    return {c.metric: c for c in checks}


def test_window_is_inclusive_and_printed() -> None:
    assert WIN.days == 7 and WIN.start == date(2026, 11, 23)
    assert "2026-11-23..2026-11-29" in WIN.text() and "Asia/Ho_Chi_Minh" in WIN.text()
    assert live.window_of("28d", date(2026, 11, 29)).days == 28


def test_reference_follows_the_registry_formulas() -> None:
    ref = live.reference_from_rows(PLAT, DAILY, WIN)
    assert ref["aov"] == Decimal(100_000)
    assert ref["profit"] == Decimal(900_000 - 300_000 - 10_000 - 90_000 - 40_000 - 50_000 - 20_000)
    assert ref["margin_gross"] == Decimal(590_000) / Decimal(900_000) * 100
    assert ref["margin_contribution"] == Decimal(460_000) / Decimal(900_000) * 100
    assert ref["gated"] is False


def test_matching_numbers_all_ok() -> None:
    checks = live.compare(good_api(), live.reference_from_rows(PLAT, DAILY, WIN))
    assert {c.status for c in checks} == {live.OK}


def test_rounding_inside_tolerance_is_not_a_mismatch() -> None:
    api = good_api()
    api["gmv"] = api["gmv"] + Decimal("0.6")
    api["margin"] = api["margin"] + Decimal("0.09")
    checks = live.compare(api, live.reference_from_rows(PLAT, DAILY, WIN))
    assert all(c.status == live.OK for c in checks)


def test_orders_must_match_exactly() -> None:
    api = good_api()
    api["orders"] = Decimal(11)
    c = by(live.compare(api, live.reference_from_rows(PLAT, DAILY, WIN)))["orders"]
    assert c.status == live.MISMATCH and c.cause


def test_gmv_mismatch_is_caught_and_labelled_with_coverage_cause() -> None:
    plat = {**PLAT, "days": 6}
    api = good_api()
    api["gmv"] = Decimal(1_000_000)
    ref = live.reference_from_rows({**plat, "gmv": 850_000}, DAILY, WIN)
    c = by(live.compare(api, ref))["gmv"]
    assert c.status == live.MISMATCH and "coverage" in c.cause and "6 of 7" in c.cause


def test_one_day_off_is_labelled_window_or_timezone() -> None:
    api = good_api()
    api["gmv"] = Decimal(1_000_000) + Decimal(1_000_000) / 7
    c = by(live.compare(api, live.reference_from_rows(PLAT, DAILY, WIN)))["gmv"]
    assert c.status == live.MISMATCH and "time zone" in c.cause


def test_missing_vs_zero_is_labelled() -> None:
    api = good_api()
    api["ads"] = None
    c = by(live.compare(api, live.reference_from_rows(PLAT, DAILY, WIN)))["ads"]
    assert c.status == live.MISMATCH and "missing vs zero" in c.cause


def test_profit_mismatch_names_coverage_when_costs_are_partial() -> None:
    daily = {**DAILY, "cogs_known_gmv": 800_000}
    ref = live.reference_from_rows(PLAT, daily, WIN)
    api = good_api()
    api["profit"] = ref["profit"] + 5_000
    c = by(live.compare(api, ref))["profit"]
    assert c.status == live.MISMATCH and "coverage" in c.cause


def test_r1_gate_withholds_profit_and_margins_and_is_not_a_mismatch() -> None:
    daily = {**DAILY, "cogs_known_gmv": 500_000}  # 50 % known share: outside 70-100 %
    ref = live.reference_from_rows(PLAT, daily, WIN)
    assert ref["gated"] is True
    api = {
        **good_api(),
        "profit": None,
        "margin_gross": None,
        "margin_contribution": None,
        "margin": None,
    }
    checks = by(live.compare(api, ref))
    assert checks["profit"].status == live.WITHHELD and checks["margin"].status == live.WITHHELD
    assert checks["gmv"].status == live.OK
    api["margin"] = Decimal(10)  # the screen shows what the gate withholds
    assert by(live.compare(api, ref))["margin"].status == live.MISMATCH


def test_api_values_read_the_dashboard_payloads() -> None:
    overview = {
        "kpi_strip": {"gmv": {"value": 1000}, "orders": {"value": 10}, "aov": {"value": 100}}
    }
    split = {"kpis": {"cost_ads": 5, "profit": 7, "margin_gross_pct": 60.5,
                      "margin_contribution_pct": 40.0, "margin_pct": 12.3}}  # fmt: skip
    v = live.api_values(overview, split)
    assert v["gmv"] == 1000 and v["margin_gross"] == Decimal("60.5") and v["ads"] == 5
    assert live.api_values({}, {})["gmv"] is None


def test_summary_line_counts_mismatches_and_holds_no_ids() -> None:
    api = good_api()
    api["gmv"] = Decimal(5)
    bad = live.ShopResult(
        "shop 1 (shopee)", live.compare(api, live.reference_from_rows(PLAT, DAILY, WIN))
    )
    ok = live.ShopResult(
        "shop 2 (shopee)", live.compare(good_api(), live.reference_from_rows(PLAT, DAILY, WIN))
    )
    text = live.render(WIN, [bad, ok], "in-process")
    last = text.splitlines()[-1]
    assert last.startswith("LIVE_CHECK window=2026-11-23..2026-11-29 shops=2 metrics=16 mismatch=")
    assert "mismatch=1" in last or "mismatch=2" in last  # gmv, and aov unaffected
    assert "MISMATCH" in text


def test_ro_engine_pins_read_only_and_never_prints_the_dsn() -> None:
    src = (BIN / "smoke_deploy.py").read_text()
    assert "default_transaction_read_only" in src and "print(dsn" not in src


# ------------------------------------------------------------------ owner decisions #1-#3
NO_GEN = {"ok": False, "reason": "no_generator_for_kind"}
NO_TRIGGER = {"ok": False, "reason": "generator_returned_none"}
ZERO_CARD = {"ok": True, "card": {"title": "t", "versions": [{"result": {"profit": 0}}]}}


def one(kind: str, shops: list[Any]) -> Any:
    return run(smoke.run_smoke([kind], [], shops, None, []))[0]


def shop(label: str, resp: dict[str, Any], fallback: Any = None) -> Any:
    async def fetch(kind: str) -> dict[str, Any]:
        return resp

    return smoke.ShopCards(label, fetch, fallback)


def fb(resp: dict[str, Any]) -> Any:
    async def build(kind: str) -> dict[str, Any]:
        return resp

    return build


def test_no_generator_is_a_deferred_gap_and_not_a_failure() -> None:
    row = one("k", [shop("s", NO_GEN)])
    assert row.status == smoke.GAP and "deferred" in row.detail
    text = smoke.render([row], False, 5)
    assert "fail=0" in text and "gap=1" in text


def test_no_trigger_builds_the_top_product_card_and_passes() -> None:
    row = one("k", [shop("s", NO_TRIGGER, fb(GOOD_CARD))])
    assert row.status == smoke.PASS and "NO TRIGGER" in row.detail


@pytest.mark.parametrize(
    "built", [{"ok": False, "reason": "engine_refused"}, ZERO_CARD], ids=["refused", "empty"]
)
def test_no_trigger_fails_only_when_the_card_cannot_be_built_or_is_empty(built: Any) -> None:
    row = one("k", [shop("s", NO_TRIGGER, fb(built))])
    assert row.status == smoke.FAIL and "NO TRIGGER" in row.detail


def test_no_trigger_without_a_builder_fails_and_says_so() -> None:
    row = one("k", [shop("s", NO_TRIGGER)])
    assert row.status == smoke.FAIL and "no builder" in row.detail


def test_other_reasons_still_fail() -> None:
    row = one("k", [shop("s", {"ok": False, "reason": "kind_needs_a_product"})])
    assert row.status == smoke.FAIL


def test_a_kind_passes_if_it_passes_on_any_shop_and_the_table_shows_each() -> None:
    row = one("k", [shop("shop1", NO_GEN), shop("shop2", GOOD_CARD)])
    assert row.status == smoke.PASS
    assert "shop1" in row.detail and "shop2" in row.detail


def test_multi_shop_status_rules() -> None:
    assert one("k", [shop("a", NO_GEN), shop("b", NO_GEN)]).status == smoke.GAP
    assert one("k", [shop("a", NO_GEN), shop("b", ZERO_CARD)]).status == smoke.FAIL
    assert one("k", [shop("a", ZERO_CARD), shop("b", ZERO_CARD)]).status == smoke.FAIL


def test_top_product_variant_uses_slider_midpoints_and_the_top_item() -> None:
    from juli_backend.services.shopee_recommendations.kinds import KINDS

    item_kind = next(k for k, s in KINDS.items() if s.subject_type == "item" and s.sliders)
    v = smoke.top_product_variant(item_kind, "ITEM1", None)
    assert v["change_kind"] == item_kind and v["items"] == ["ITEM1"]
    for sl in KINDS[item_kind].sliders:
        assert sl.minimum <= v["inputs"][sl.key] <= sl.maximum
    shop_kind = next((k for k, s in KINDS.items() if s.subject_type == "shop"), None)
    if shop_kind:
        assert smoke.top_product_variant(shop_kind, "ITEM1", None)["items"] == []
