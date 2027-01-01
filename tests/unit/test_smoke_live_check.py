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
#: stored day rows summed over the window: only columns that have a writer (materialize.py)
DAILY = {
    "gmv": 1_000_000, "orders": 10, "ads_spend": 50_000, "profit": 400_000,
    "buyer_paid_known": 900_000, "line_gmv": 1_000_000, "line_orders": 10,
    "known_cost_gmv": 950_000, "key_days": 7, "line_days": 7, "profit_days": 7, "days": 7,
}  # fmt: skip


def good_api() -> dict[str, Decimal | None]:
    ref = live.reference_from_rows(PLAT, DAILY, WIN)
    api = {k: ref[k] for k, _, _ in live.METRICS}
    api["margin_gross"] = Decimal("60.0")  # the ladder components have no stored writer
    api["margin_contribution"] = Decimal("45.0")
    return api


def by(checks: list[Any]) -> dict[str, Any]:
    return {c.metric: c for c in checks}


def cmp(api: dict[str, Any], plat: dict[str, Any] = PLAT, daily: dict[str, Any] = DAILY) -> Any:
    return by(live.compare(api, live.reference_from_rows(plat, daily, WIN)))


def test_window_is_inclusive_and_printed() -> None:
    assert WIN.days == 7 and WIN.start == date(2026, 11, 23)
    assert "2026-11-23..2026-11-29" in WIN.text() and "Asia/Ho_Chi_Minh" in WIN.text()
    assert live.window_of("28d", date(2026, 11, 29)).days == 28


def test_reference_uses_stored_written_columns_only() -> None:
    ref = live.reference_from_rows(PLAT, DAILY, WIN)
    assert ref["aov"] == Decimal(100_000)
    assert ref["profit"] == Decimal(400_000)  # sum of the stored raw day profits
    assert ref["margin"] == Decimal(400_000) / Decimal(900_000) * 100  # / buyer_paid_known
    assert ref["margin_gross"] is None and ref["margin_contribution"] is None
    assert ref["gated"] is False and ref["gate_unverifiable"] is False
    for col in ("cogs_known_gmv", "net_revenue_known", "ads_spend_known"):
        assert col not in live.SQL_DAILY  # no writer: never read


def test_matching_numbers_are_ok_and_unwritten_margins_are_unverifiable() -> None:
    c = cmp(good_api())
    assert {
        k: v.status for k, v in c.items() if k not in ("margin_gross", "margin_contribution")
    } == {k: live.OK for k in c if k not in ("margin_gross", "margin_contribution")}
    assert c["margin_gross"].status == live.UNVERIFIABLE
    assert "writer" in c["margin_gross"].cause


def test_rounding_inside_tolerance_is_not_a_mismatch() -> None:
    api = good_api()
    api["gmv"] += Decimal("0.6")
    api["margin"] += Decimal("0.09")
    api["profit"] += Decimal("3")  # per-day stored rounding: up to 0.5 per day
    c = cmp(api)
    assert c["gmv"].status == c["margin"].status == c["profit"].status == live.OK


def test_orders_must_match_exactly() -> None:
    api = good_api()
    api["orders"] = Decimal(11)
    c = cmp(api)["orders"]
    assert c.status == live.MISMATCH and c.cause


def test_gmv_mismatch_is_caught_and_labelled_with_coverage_cause() -> None:
    plat = {"gmv": 850_000, "orders": 10, "days": 6}
    daily = {**DAILY, "line_days": 6}  # the lines do not cover the window: totals stand
    c = cmp(good_api(), plat, daily)["gmv"]
    assert c.status == live.MISMATCH and "coverage" in c.cause and "6 of 7" in c.cause


def test_one_day_off_is_labelled_window_or_timezone() -> None:
    api = good_api()
    api["gmv"] = Decimal(1_000_000) + Decimal(1_000_000) / 7
    c = cmp(api)["gmv"]
    assert c.status == live.MISMATCH and "time zone" in c.cause


def test_missing_vs_zero_is_labelled() -> None:
    api = good_api()
    api["ads"] = None
    c = cmp(api)["ads"]
    assert c.status == live.MISMATCH and "missing vs zero" in c.cause


def test_profit_mismatch_is_labelled() -> None:
    api = good_api()
    api["profit"] += 5_000
    c = cmp(api)["profit"]
    assert c.status == live.MISMATCH and c.cause


def test_r1_gate_uses_stored_known_cost_gmv_over_headline_gmv() -> None:
    low = {**DAILY, "known_cost_gmv": 500_000}  # 50 %: outside 70-100
    ref = live.reference_from_rows(PLAT, low, WIN)
    assert ref["gated"] is True and ref["share_pct"] == Decimal("50.0")
    api = {
        **good_api(),
        "profit": None,
        "margin": None,
        "margin_gross": None,
        "margin_contribution": None,
    }
    c = cmp(api, PLAT, low)
    assert c["profit"].status == live.WITHHELD and c["margin"].status == live.WITHHELD
    api["margin"] = Decimal(10)  # the screen shows what the gate withholds
    assert cmp(api, PLAT, low)["margin"].status == live.MISMATCH
    edge = {**DAILY, "known_cost_gmv": 700_000}  # exactly 70.0 passes
    assert live.reference_from_rows(PLAT, edge, WIN)["gated"] is False


def test_rows_without_known_cost_gmv_are_unverifiable_not_a_mismatch() -> None:
    old = {**DAILY, "key_days": 5}  # two days predate the key
    ref = live.reference_from_rows(PLAT, old, WIN)
    assert ref["gate_unverifiable"] is True
    c = cmp(good_api(), PLAT, old)
    assert c["profit"].status == live.UNVERIFIABLE and "known_cost_gmv" in c["profit"].cause
    assert c["gmv"].status == live.OK


def test_partial_daily_totals_with_lines_covering_the_window_is_a_fallback() -> None:
    plat = {"gmv": 600_000, "orders": 6, "days": 5}  # totals for 5 of 7 days
    api = good_api()  # the API shows the line sums (1 000 000 / 10)
    c = cmp(api, plat, DAILY)
    assert c["gmv"].status == live.FALLBACK and "partial_daily" in c["gmv"].cause
    assert c["orders"].status == live.FALLBACK
    assert c["aov"].status in (live.FALLBACK, live.OK)


def test_partial_daily_totals_without_line_cover_a_higher_api_is_a_real_mismatch() -> None:
    plat = {"gmv": 600_000, "orders": 6, "days": 5}
    daily = {**DAILY, "line_days": 5}
    c = cmp(good_api(), plat, daily)
    assert c["gmv"].status == live.MISMATCH and "coverage" in c["gmv"].cause


def test_partial_daily_fallback_still_fails_when_the_api_differs_from_the_lines() -> None:
    plat = {"gmv": 600_000, "orders": 6, "days": 5}
    api = good_api()
    api["gmv"] = Decimal(700_000)
    assert cmp(api, plat, DAILY)["gmv"].status == live.MISMATCH


def test_api_values_read_the_dashboard_payloads() -> None:
    overview = {
        "kpi_strip": {"gmv": {"value": 1000}, "orders": {"value": 10}, "aov": {"value": 100}}
    }
    split = {"kpis": {"cost_ads": 5, "profit": 7, "margin_gross_pct": 60.5,
                      "margin_contribution_pct": 40.0, "margin_pct": 12.3}}  # fmt: skip
    v = live.api_values(overview, split)
    assert v["gmv"] == 1000 and v["margin_gross"] == Decimal("60.5") and v["ads"] == 5
    assert live.api_values({}, {})["gmv"] is None


def _bad_and_ok() -> list[Any]:
    api = good_api()
    api["gmv"] = Decimal(5)
    ref = live.reference_from_rows(PLAT, DAILY, WIN)
    return [
        live.ShopResult("shop 1 (shopee)", live.compare(api, ref)),
        live.ShopResult("shop 2 (shopee)", live.compare(good_api(), ref)),
    ]


def test_summary_line_counts_new_and_pre_existing_separately() -> None:
    results = _bad_and_ok()
    last = live.render(WIN, results, "in-process").splitlines()[-1]
    assert last.startswith("LIVE_CHECK window=2026-11-23..2026-11-29 shops=2 metrics=16 ")
    assert "new=1 pre_existing=0" in last
    base = live.baseline_of(results)
    live.apply_baseline(results, base)
    last = live.render(WIN, results, "in-process").splitlines()[-1]
    assert "new=0 pre_existing=1" in last
    assert "PRE-EXISTING" in live.render(WIN, results, "in-process")


def test_baseline_matches_on_shop_metric_and_cause_only() -> None:
    results = _bad_and_ok()
    base = live.baseline_of(results)
    assert base == [
        {"shop": "shop 1 (shopee)", "metric": "gmv", "cause": results[0].checks[0].cause}
    ]
    other_cause = [{**base[0], "cause": "something else"}]
    live.apply_baseline(results, other_cause)
    assert results[0].mismatches  # a changed cause is a NEW mismatch
    live.apply_baseline(results, base)
    assert not results[0].mismatches


def test_baseline_file_roundtrip_and_exit_code(tmp_path: Path) -> None:
    results = _bad_and_ok()
    path = tmp_path / "baseline.json"
    live.write_baseline(path, results)
    assert live.exit_code(results) == 1
    live.apply_baseline(results, live.read_baseline(path))
    assert live.exit_code(results) == 0
    assert live.read_baseline(tmp_path / "missing.json") == []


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


# ------------------------------------------------------------------ owner Q7: NO DATA, real inputs
def refused(code: str) -> dict[str, Any]:
    return {"ok": False, "reason": f"refused:{code}", "refusal": code}


def test_no_data_codes_come_from_the_engine_not_the_smoke() -> None:
    from juli_backend.services.shopee_recommendations import manual

    codes = smoke.no_source_data_codes()
    assert codes == set(manual.NO_SOURCE_DATA) | {smoke.SMOKE_NO_KEYWORD_DATA}
    assert "no_keywords" not in codes  # the engine's input refusal is never "no data"
    assert {"no_campaign_report", "no_kol_data"} <= codes
    assert "invalid_inputs" not in codes and "title_length" not in codes
    for forbidden in ("no_campaign_report", "no_kol_data"):
        assert forbidden not in (BIN / "smoke_deploy.py").read_text()


def test_a_data_missing_refusal_is_no_data_and_does_not_fail() -> None:
    for code in sorted(smoke.no_source_data_codes()):
        row = one("k", [shop("s", NO_TRIGGER, fb(refused(code)))])
        assert row.status == smoke.NO_DATA and code in row.detail
    text = smoke.render([row], False, 5)
    assert "fail=0" in text and "no_data=1" in text


@pytest.mark.parametrize(
    "code", ["invalid_inputs", "title_length", "no_keyword", "no_keywords", "engine_refused"]
)
def test_any_other_refusal_stays_a_failure(code: str) -> None:
    row = one("k", [shop("s", NO_TRIGGER, fb(refused(code)))])
    assert row.status == smoke.FAIL


def test_a_forced_empty_result_still_fails_after_no_data_handling() -> None:
    assert one("k", [shop("s", NO_TRIGGER, fb(ZERO_CARD))]).status == smoke.FAIL


def test_no_data_combines_with_gap_and_never_hides_a_failure() -> None:
    nd = refused(sorted(smoke.no_source_data_codes())[0])
    assert one("k", [shop("a", NO_GEN), shop("b", NO_TRIGGER, fb(nd))]).status == smoke.NO_DATA
    assert one("k", [shop("a", ZERO_CARD), shop("b", NO_TRIGGER, fb(nd))]).status == smoke.FAIL
    assert one("k", [shop("a", GOOD_CARD), shop("b", NO_TRIGGER, fb(nd))]).status == smoke.PASS


class _Kw:
    def __init__(self, keyword: str, role: str) -> None:
        self.keyword, self.role = keyword, role


class _Listing:
    def __init__(self, title: str | None, keywords: tuple[Any, ...]) -> None:
        self.title, self.keywords = title, keywords

    def core(self) -> list[Any]:
        return [k for k in self.keywords if k.role == "chinh"]


def test_title_input_is_the_products_real_title() -> None:
    listing = _Listing("Real product title from the shop", ())
    inputs, extra, code = smoke.listing_inputs("title", listing)
    assert code is None and inputs["title"] == "Real product title from the shop"
    assert extra["current_title"] == "Real product title from the shop"


def test_keyword_input_is_a_real_keyword_of_the_shop() -> None:
    listing = _Listing("t", (_Kw("core one", "chinh"), _Kw("side two", "phu")))
    inputs, extra, code = smoke.listing_inputs("keyword", listing)
    assert code is None and inputs["promote"] == "side two"
    assert extra["core_before"] == ["core one"]


def test_a_shop_without_keyword_data_is_no_data_decided_before_the_engine() -> None:
    _, _, code = smoke.listing_inputs("keyword", _Listing("t", ()))
    assert code == smoke.SMOKE_NO_KEYWORD_DATA
    _, _, code2 = smoke.listing_inputs("keyword", None)
    assert code2 == smoke.SMOKE_NO_KEYWORD_DATA
    # the fallback reports it as NO DATA, and it came from the smoke, not from an engine refusal
    row = one("keyword", [shop("s", NO_TRIGGER, fb(refused(smoke.SMOKE_NO_KEYWORD_DATA)))])
    assert row.status == smoke.NO_DATA


def test_the_builder_never_calls_the_engine_for_a_shop_without_keyword_data() -> None:
    src = (BIN / "smoke_deploy.py").read_text()
    guard = src.index("listing_inputs(kind, listing)")
    assert guard < src.index("manual.build_variant(env, variant")


def test_variant_carries_the_listing_inputs() -> None:
    listing = _Listing("Real title", (_Kw("k1", "phu"),))
    v = smoke.top_product_variant("title", "ITEM1", None, listing)
    assert v["inputs"]["title"] == "Real title" and v["extra"]["current_title"] == "Real title"
    other = smoke.top_product_variant("keyword", "ITEM1", None, listing)
    assert other["inputs"]["promote"] == "k1"


def test_a_raised_error_prints_type_and_sqlstate_only() -> None:
    class _DbError(Exception):
        sqlstate = "25006"

    detail = smoke._raised(_DbError("row value 123 at host db.example"))
    assert detail == "raised _DbError (sqlstate 25006)"
    assert "db.example" not in smoke._raised(ValueError("db.example"))


# ------------------------------------------------------------------ G1: one RO connection, guards
class _FakeCursor:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def execute(self, statement: str) -> None:
        self.log.append(statement)

    def close(self) -> None:
        self.log.append("close")


class _FakeDbapi:
    @staticmethod
    def await_(value: Any) -> Any:
        return value

    def __init__(self) -> None:
        self.log: list[str] = []

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self.log)

    def commit(self) -> None:
        self.log.append("commit")


@pytest.fixture
def ro_eng(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    dsn = tmp_path / "ro.dsn"
    dsn.write_text("postgresql://u:p@localhost:6543/db?sslmode=require")
    monkeypatch.setattr(smoke, "DSN_FILE", dsn)
    return smoke.ro_engine()


def test_ro_engine_is_one_connection_with_an_acquire_timeout(ro_eng: Any) -> None:
    pool = ro_eng.sync_engine.pool
    assert pool.size() == 1
    assert pool._max_overflow == 0
    assert pool._timeout == 30


def test_ro_session_settings_are_issued_on_every_new_connection(ro_eng: Any) -> None:
    fake = _FakeDbapi()
    assert len(ro_eng.sync_engine.pool.dispatch.connect) >= 1  # dialect adds its own
    smoke.apply_ro_settings(fake, smoke.ro_session_settings())
    settings = list(smoke.ro_session_settings())
    assert any("idle_in_transaction_session_timeout" in s and "120s" in s for s in settings)
    assert fake.log == [*settings, "close", "commit"]


def test_a_second_checkout_while_the_first_is_held_times_out_not_a_second_session() -> None:
    from sqlalchemy.exc import TimeoutError as PoolTimeout
    from sqlalchemy.pool import QueuePool

    opened: list[int] = []

    def creator() -> object:
        opened.append(1)
        return object()

    pool = QueuePool(creator, pool_size=1, max_overflow=0, timeout=0.2)
    first = pool.connect()
    with pytest.raises(PoolTimeout):
        pool.connect()
    assert len(opened) == 1
    first.close()


def test_the_wall_limit_fires_with_a_clear_message_and_exit_3(
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def hang() -> int:
        await asyncio.sleep(30)
        return 0

    code = run(smoke.with_wall_limit(hang(), 0.05))
    assert code == 3
    assert "wall-clock limit of 0.05s" in capsys.readouterr().err


def test_a_run_inside_the_limit_returns_its_own_exit_code() -> None:
    async def done() -> int:
        return 1

    assert run(smoke.with_wall_limit(done(), 5)) == 1


def test_limit_seconds_defaults_to_600_on_both_tools() -> None:
    assert smoke.DEFAULT_LIMIT_SECONDS == 600
    assert live.smoke.DEFAULT_LIMIT_SECONDS == 600


def test_live_check_holds_no_transaction_while_waiting_on_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uuid as _uuid

    events: list[str] = []

    class Sess:
        async def __aenter__(self) -> Sess:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def execute(self, *a: Any, **k: Any) -> Any:
            class R:
                def scalar_one(self) -> str:
                    return "shopee"

            return R()

        async def rollback(self) -> None:
            events.append("rollback")

    async def fake_ro(_s: Any) -> None:
        return None

    async def fake_sql(*a: Any, **k: Any) -> tuple[dict, dict]:
        return {}, {}

    async def fake_http(*a: Any, **k: Any) -> dict:
        events.append("http")
        return {}

    async def _dispose() -> None:
        events.append("dispose")

    class FakeEngine:
        dispose = staticmethod(_dispose)

    monkeypatch.setattr(live.smoke, "ro_engine", lambda: FakeEngine())
    monkeypatch.setattr(live.smoke, "assert_read_only", fake_ro)
    monkeypatch.setattr("sqlalchemy.ext.asyncio.async_sessionmaker", lambda *a, **k: Sess)
    monkeypatch.setattr(live, "sql_rows", fake_sql)

    async def fake_built(*a: Any, **k: Any) -> list[date]:
        return []  # no day row: the whole window, as before t13

    monkeypatch.setattr(live, "built_days", fake_built)
    monkeypatch.setattr(live, "http_api", fake_http)
    monkeypatch.setattr(live, "reference_from_rows", lambda *a, **k: {})
    monkeypatch.setattr(live, "compare", lambda *a, **k: [])
    monkeypatch.setattr(live, "render", lambda *a, **k: "report")
    monkeypatch.setenv("JULI_API_TOKEN", "t")
    args = live.argparse.Namespace(
        shop=[str(_uuid.uuid4())], window="7d", end="2026-12-01", base_url="http://x",
        baseline=None, write_baseline=None, out=None,
    )  # fmt: skip
    run(live.amain(args))
    assert events.index("rollback") < events.index("http")


def test_collect_passes_the_shortened_window_to_sql_api_and_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wiring: for a shop built through end-1, collect() hands the SAME shortened window to the
    SQL read, the API call and the reference (a global window anywhere would fail this)."""
    import uuid as _uuid
    from datetime import timedelta

    seen: dict[str, Any] = {}

    class Sess:
        async def __aenter__(self) -> Sess:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def execute(self, *a: Any, **k: Any) -> Any:
            class R:
                def scalar_one(self) -> str:
                    return "shopee"

            return R()

        async def rollback(self) -> None:
            return None

    async def fake_ro(_s: Any) -> None:
        return None

    async def fake_built(_s: Any, _sid: Any, win: Any) -> list[date]:
        return [win.start + timedelta(days=i) for i in range(win.days - 1)]  # through end-1

    async def fake_sql(_s: Any, _sid: Any, _plat: str, win: Any) -> tuple[dict, dict]:
        seen["sql"] = win
        return {}, {}

    async def fake_api(_s: Any, _sid: Any, _plat: str, win: Any) -> dict:
        seen["api"] = win
        return {}

    def fake_ref(_p: Any, _d: Any, win: Any, *a: Any, **k: Any) -> dict:
        seen["ref"] = win
        return {}

    async def _dispose() -> None:
        return None

    class FakeEngine:
        dispose = staticmethod(_dispose)

    monkeypatch.setattr(live.smoke, "ro_engine", lambda: FakeEngine())
    monkeypatch.setattr(live.smoke, "assert_read_only", fake_ro)
    monkeypatch.setattr("sqlalchemy.ext.asyncio.async_sessionmaker", lambda *a, **k: Sess)
    monkeypatch.setattr(live, "built_days", fake_built)
    monkeypatch.setattr(live, "sql_rows", fake_sql)
    monkeypatch.setattr(live, "in_process_api", fake_api)
    monkeypatch.setattr(live, "reference_from_rows", fake_ref)
    monkeypatch.setattr(live, "compare", lambda *a, **k: [])
    args = live.argparse.Namespace(shop=[str(_uuid.uuid4())], all_shops=False)
    win = live.window_of("7d", date(2026, 12, 1))
    results = run(live.collect(args, win, False, ""))
    want = live.Window(win.start, date(2026, 11, 30))
    assert seen == {"sql": want, "api": want, "ref": want}
    assert results[0].unverifiable_days == [date(2026, 12, 1)] and results[0].stale is False


def test_built_day_is_the_dashboards_complete_day_not_any_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G-ONE-CALC: built_days asks facts.anchor.last_complete_day (complete=True rows only), up
    to the window end; a confirmed row with complete=False is not built. Pins the two together."""
    import uuid as _uuid

    from juli_backend.facts import anchor

    calls: list[Any] = []

    async def fake_last_complete(_s: Any, shop: Any, as_of: Any = None) -> date | None:
        calls.append(as_of)
        return date(2026, 11, 28)  # the complete day; 11-29 has a row with complete=False

    monkeypatch.setattr(anchor, "last_complete_day", fake_last_complete)
    got = run(live.built_days(object(), _uuid.uuid4(), WIN))
    assert got == [date(2026, 11, 28)] and calls == [WIN.end]
    shop_win, unbuilt, stale = live.shop_window(WIN, got)
    assert shop_win.end == date(2026, 11, 28) and unbuilt == [WIN.end] and stale is False

    async def none_built(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(anchor, "last_complete_day", none_built)
    assert run(live.built_days(object(), _uuid.uuid4(), WIN)) == []


# ------------------------------------------------------------------ B6-F: the three margins
#: a window whose day rows also store the registry's ladder components on every day
LADDER_DAILY = {
    **DAILY,
    "cogs": 300_000, "packaging": 20_000, "fees": 90_000, "shipping_net": 40_000,
    "cogs_days": 7, "packaging_days": 7, "fees_days": 7, "shipping_net_days": 7,
}  # fmt: skip


def test_registry_margins_all_divide_by_net_revenue_known_stored_as_buyer_paid_known() -> None:
    from juli_backend.services.metrics import COMPONENTS, METRICS
    from juli_backend.services.metrics.registry import Platform

    for mid in ("margin_gross", "margin_contribution", "margin"):
        assert METRICS[mid].formula[0] == "div"
        assert METRICS[mid].formula[-1] == "net_revenue_known"  # one base for all three
    assert (
        COMPONENTS["net_revenue_known"].sources[Platform.shopee].field
        == "buyer_paid_known"  # the column live_check falls back to
    )
    assert set(live.LADDER_COMPONENTS["margin_gross"]) == {"cogs", "packaging"}
    assert set(live.LADDER_COMPONENTS["margin_contribution"]) == {
        "cogs", "packaging", "fees", "shipping_net",
    }  # fmt: skip


def test_three_margins_from_stored_ladder_components() -> None:
    ref = live.reference_from_rows(PLAT, LADDER_DAILY, WIN)
    base = Decimal(900_000)
    assert ref["margin_base"] == "buyer_paid_known"
    assert ref["margin_gross"] == (base - 320_000) / base * 100
    assert ref["margin_contribution"] == (base - 450_000) / base * 100
    assert ref["margin"] == Decimal(400_000) / base * 100
    assert ref["ladder_missing"] == {}
    api = {k: ref[k] for k, _, _ in live.METRICS}
    c = by(live.compare(api, ref))
    for mid in ("margin_gross", "margin_contribution", "margin"):
        assert c[mid].status == live.OK and c[mid].cause == "÷ buyer_paid_known"
    api["margin_contribution"] = ref["margin_contribution"] + Decimal("0.5")
    assert by(live.compare(api, ref))["margin_contribution"].status == live.MISMATCH


def test_stored_net_revenue_known_column_wins_as_the_base() -> None:
    daily = {**LADDER_DAILY, "net_revenue_known": 1_000_000, "net_revenue_known_days": 7}
    ref = live.reference_from_rows(PLAT, daily, WIN)
    assert ref["margin_base"] == "net_revenue_known"
    assert ref["margin"] == Decimal(40)
    assert ref["margin_gross"] == Decimal(68)


def test_a_component_missing_on_one_day_keeps_its_margin_unverifiable() -> None:
    daily = {**LADDER_DAILY, "cogs_days": 6}  # one day without a stored cogs
    ref = live.reference_from_rows(PLAT, daily, WIN)
    assert ref["margin_gross"] is None and ref["margin_contribution"] is None
    assert ref["ladder_missing"]["margin_gross"] == ["cogs"]
    c = cmp(good_api(), daily=daily)
    assert c["margin_gross"].status == live.UNVERIFIABLE
    assert c["margin_gross"].cause == "no stored writer for cogs"
    assert c["margin"].status == live.OK  # profit / base needs no ladder component


def test_gross_verified_while_contribution_names_its_missing_components() -> None:
    daily = {**LADDER_DAILY, "fees_days": 0, "shipping_net_days": 0}
    ref = live.reference_from_rows(PLAT, daily, WIN)
    assert ref["margin_gross"] is not None and ref["margin_contribution"] is None
    c = by(live.compare({k: ref[k] for k, _, _ in live.METRICS}, ref))
    assert c["margin_gross"].status == live.OK
    assert c["margin_contribution"].status == live.UNVERIFIABLE
    assert c["margin_contribution"].cause == "no stored writer for fees, shipping_net"


def test_today_unwritten_ladder_names_every_missing_component() -> None:
    c = cmp(good_api())  # DAILY: no ladder column stored (prod 2026-12-07: 100 % NULL)
    assert c["margin_gross"].cause == "no stored writer for cogs, packaging"
    assert c["margin_contribution"].cause == (
        "no stored writer for cogs, packaging, fees, shipping_net"
    )


def test_m185_the_oracle_gmv_is_the_one_rule_when_the_per_day_read_is_there() -> None:
    """M185: with the per-day read (``gmv_rule_rows``), the reference GMV / đơn is the dashboard's
    own ``gmv_window`` figure, not the platform sum or a whole-window line swap."""
    plat = {"gmv": 686_400, "orders": 5, "days": 7}
    daily = {**DAILY, "rule_gmv": 900_000, "rule_orders": 8, "rule_basis": "mixed"}
    ref = live.reference_from_rows(plat, daily, WIN)
    assert (ref["gmv"], ref["orders"]) == (Decimal(900_000), Decimal(8))
    assert ref["fallback"] is True and ref["gmv_rule_basis"] == "mixed"
    unknown = {**DAILY, "rule_gmv": None, "rule_orders": None, "rule_basis": "unknown"}
    assert live.reference_from_rows(plat, unknown, WIN)["gmv"] is None


# ------------------------------------------------------------------ t13: the unbuilt last day
def _built(*offsets_from_end: int) -> list[date]:
    from datetime import timedelta

    return [WIN.end - timedelta(days=o) for o in offsets_from_end]


def test_unbuilt_last_day_is_not_a_mismatch() -> None:
    """A1: just after VN midnight the end day has no rows; the window ends at the last built day
    and the API is compared over that window, so nothing is a new mismatch."""
    shop_win, unbuilt, stale = live.shop_window(WIN, _built(6, 5, 4, 3, 2, 1))
    assert shop_win.end == date(2026, 11, 28) and shop_win.start == WIN.start
    assert unbuilt == [WIN.end] and stale is False
    plat, daily = {**PLAT, "days": 6}, {**DAILY, "line_days": 6, "days": 6}
    ref = live.reference_from_rows(plat, daily, shop_win)
    api = {k: ref[k] for k, _, _ in live.METRICS}
    result = live.ShopResult("shop 1", live.compare(api, ref), unverifiable_days=unbuilt)
    assert not result.mismatches and live.exit_code([result]) == 0


def test_real_gap_on_a_built_day_still_fails() -> None:
    """A2: a shortened window still catches a real difference on a built day."""
    shop_win, unbuilt, _ = live.shop_window(WIN, _built(6, 5, 4, 3, 2, 1))
    ref = live.reference_from_rows(PLAT, DAILY, shop_win)
    api = {k: ref[k] for k, _, _ in live.METRICS}
    api["gmv"] = ref["gmv"] + Decimal(500_000)
    result = live.ShopResult("shop 1", live.compare(api, ref), unverifiable_days=unbuilt)
    assert len(result.mismatches) >= 1 and live.exit_code([result]) == 1


def test_fully_built_window_is_unchanged() -> None:
    shop_win, unbuilt, stale = live.shop_window(WIN, _built(6, 5, 4, 3, 2, 1, 0))
    assert shop_win == WIN and unbuilt == [] and stale is False
    assert live.shop_window(WIN, [])[0] is None  # nothing built in the window: no comparison


def test_report_lists_unverifiable_days_per_shop() -> None:
    """A3: the full report names the shop and each day that was not compared."""
    _, unbuilt, stale = live.shop_window(WIN, _built(6, 5, 4, 3, 2))
    res = live.ShopResult(
        "shop 1 (shopee)",
        live.compare(good_api(), live.reference_from_rows(PLAT, DAILY, WIN)),
        unverifiable_days=unbuilt,
        stale=stale,
    )
    out = live.render(WIN, [res], "in-process")
    assert "unverifiable days 2026-11-28, 2026-11-29" in out and "shop 1 (shopee)" in out
    assert "stale" in out  # two days behind: marked stale, not just unverifiable


def test_shop_two_days_behind_is_counted_stale() -> None:
    _, _, stale_two = live.shop_window(WIN, _built(6, 5, 4, 3, 2))
    _, _, stale_one = live.shop_window(WIN, _built(6, 5, 4, 3, 2, 1))
    assert stale_two is True and stale_one is False
    ref = live.reference_from_rows(PLAT, DAILY, WIN)
    api = {k: ref[k] for k, _, _ in live.METRICS}
    behind = live.ShopResult("a", live.compare(api, ref), unverifiable_days=[WIN.end], stale=True)
    fresh = live.ShopResult("b", live.compare(api, ref))
    line = live.summary_line("t1", [behind, fresh])
    assert line.endswith(" stale=1")
    assert live.counts([behind, fresh])["stale"] == 1
    assert live.exit_code([behind, fresh]) == 0  # freshness never fails the run
    assert "2026" not in line  # a count only: no dates, no ids
