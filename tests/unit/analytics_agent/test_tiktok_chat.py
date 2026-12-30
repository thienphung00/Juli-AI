"""T3: Juli Chat is ON for a TikTok shop, through the ENGINE (not just the data port).

A TikTok shop without ads spend never gets a profit / margin / ROI / break-even ROAS / ads / total
cost number, on any Chat path, in an event or in a model input (C2); advise, weekly analysis,
explain and create are one line, no draft, no Shopee wording (C5); a refused TikTok question makes
no model call it does not need (C6); TikTok has 3 templates (C7); Shopee Chat is byte-identical
(C8). Synthetic data only; the parser, Jev and the writer are stubs (no paid call)."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import date, timedelta
from typing import Any, Literal, cast

import pytest

from juli_backend.services.analytics_agent import AskRequest, engine, labels_for, run
from juli_backend.services.analytics_agent.types import TEMPLATES, LLMPort, Usage
from tests.unit.analytics_agent.fakes import (
    AS_OF,
    FakeCardEngine,
    FakeEntityData,
    FakeJev,
    FakeLLM,
    ListSink,
    funnel_data,
    shop_rows,
)
from tests.unit.analytics_agent.test_cards import ch
from tests.unit.analytics_agent.test_engine import TEXT, full
from tests.unit.analytics_agent.test_routing import ans, intent

SHOP = uuid.uuid4()
#: invented profit / cost numbers that must never reach an answer or a model input (digits only)
LEAKS = ("7654321", "5432100", "3210987", "8765432")
NO_ADS = "Juli chưa có số liệu này"


class AdsData(FakeEntityData):
    """A TikTok shop's port with ads spend UNKNOWN (rows carry None) whose profit-like readers
    would answer a sentinel number if the engine ever asked: the engine must not ask."""

    def __init__(self, *a: Any, ads_on: Any = None, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.ads_on = ads_on
        self.touched: list[str] = []

    async def ads_known(self, a: date, b: date) -> bool:
        if self.ads_on is None:
            return False
        return all(self.ads_on(a + timedelta(days=i)) for i in range((b - a).days + 1))

    async def overview(self, a: date, b: date) -> dict[str, Any]:
        self.touched.append("overview")
        return {"shop_profit": {"profit": 7654321, "margin_pct": 31.7, "ads_charged": 5432100}}

    async def critical(self, a: date, b: date) -> dict[str, Any]:
        self.touched.append("critical")
        return {"items": [{"product_id": "p1", "profit": 8765432}]}

    async def cost_lines(self, a: date, b: date, item: str | None = None) -> dict[str, Any]:
        self.touched.append("cost_lines")
        return {"cost_ads": 5432100, "cost_total": 3210987}

    async def product_profit(self, item: str, a: date, b: date) -> dict[str, Any] | None:
        self.touched.append("product_profit")
        return {"profit": 7654321, "margin_pct": 31.7, "break_even_roas": 4.37}

    async def campaign_rows(self, a: date, b: date) -> list[dict[str, Any]]:
        self.touched.append("campaign_rows")
        return [{"name": "CDN/01", "spend": 5432100, "gmv": 9e6, "roas": 4.37}]

    async def ads_period(self, a: date, b: date) -> dict[str, Any] | None:
        self.touched.append("ads_period")
        return {"spend": 5432100}

    async def budget_days(self, a: date, b: date) -> list[dict[str, Any]]:
        self.touched.append("budget_days")
        return []


class RecLLM(FakeLLM):
    """FakeLLM that also records the SYSTEM prompt of every call."""

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.log: list[tuple[str, str, str]] = []

    async def parse(
        self, system: str, tool: dict[str, Any], user: str
    ) -> tuple[dict[str, Any] | None, Usage]:
        self.log.append(("parse", system, user))
        return await super().parse(system, tool, user)

    async def stream_text(self, system: str, user: str) -> AsyncIterator[str]:
        self.log.append(("stream", system, user))
        async for d in super().stream_text(system, user):
            yield d

    async def text(self, system: str, user: str) -> tuple[str, Usage]:
        self.log.append(("text", system, user))
        return await super().text(system, user)

    @property
    def calls(self) -> int:
        return len(self.log)


def tiktok_data(**kw: Any) -> AdsData:
    shop, srcs = funnel_data()
    prods = [
        {"day": r["day"], "item_id": "p1", "gmv": 1000.0, "orders": 1.0, "units": 1.0} for r in shop
    ]
    return AdsData(
        shop,
        srcs,
        products=prods,
        names={"p1": "Sản phẩm A"},
        catalog=[{"item_id": "p1", "name": "Sản phẩm A"}],
        **kw,
    )


def _strings(x: Any) -> Iterator[str]:
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for k, v in x.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(x, list | tuple):
        for v in x:
            yield from _strings(v)


def _digits(s: str) -> str:
    return "".join(c for c in s if c.isdigit())


async def ask(
    *,
    text: str | None = "q",
    template: str | None = None,
    parsed: dict[str, Any] | None = None,
    jev: FakeJev | None = None,
    data: AdsData | None = None,
    platform: Literal["shopee", "tiktok"] = "tiktok",
    engine_port: Any = None,
    llm: RecLLM | None = None,
    **req_kw: Any,
) -> tuple[ListSink, Any, RecLLM, FakeJev, AdsData]:
    llm = llm or RecLLM(parsed, text=TEXT)
    jev = jev or FakeJev(lambda s, q: full())
    data = data or tiktok_data()
    sink = ListSink()
    res = await run(
        AskRequest(
            shop_id=SHOP,
            platform=platform,
            as_of=AS_OF,
            text=None if template else text,
            template=template,
            **req_kw,
        ),
        llm=llm,
        jev=jev,
        sink=sink,
        labels=labels_for(platform),
        data=data,
        card_engine=engine_port or FakeCardEngine(),
    )
    return sink, res, llm, jev, data


def assert_clean(sink: ListSink, llm: RecLLM, jev: FakeJev) -> None:
    """No sentinel number and no Shopee wording in any event or any model input."""
    seen = [*_strings(sink.events), *_strings(jev.calls)]
    seen += [u for _, _, u in llm.log]
    for s in seen:
        assert not any(k in _digits(s) for k in LEAKS), s
    answer_lines = [s for s in _strings(sink.events) if s]
    for s in answer_lines:
        low = s.casefold()
        assert "shopee" not in low and "dvht" not in low and "dịch vụ hiển thị" not in low, s
    for kind, system, _ in llm.log:
        assert "shopee" not in system.casefold(), (kind, system[:80])


def lookup_jev(metric: str) -> FakeJev:
    return FakeJev(
        lambda s, q: full(mode=ch("lookup"), lookup=ch("metric_total"), metric=ch(metric))
    )


# ---- C2: every Chat path, through the engine -------------------------------------------------


@pytest.mark.parametrize(
    ("metric", "phrase"),
    [
        ("profit", "profit"),
        ("margin", "margin"),
        ("ads_spend", "ads spend"),
        ("roas", "roas"),
        ("roas_break_even", "break-even roas"),
        ("cost_ratio", "cost ratio"),
    ],
)
async def test_lookup_of_an_ads_dependent_metric_is_a_dash_not_a_number(
    metric: str, phrase: str
) -> None:
    it = intent(question_type="status", metric_phrase=phrase)
    sink, res, llm, jev, data = await ask(
        parsed={"restated_vi": "Số liệu", "intents": [it]}, jev=lookup_jev(metric)
    )
    da = sink.of("data_answer")[0]
    assert da["value"] == "—" and da["reason_code"] == "ads_scope_missing"
    assert res.stop_reasons == ["data_answer"] and not data.touched
    assert_clean(sink, llm, jev)


async def test_why_of_profit_and_cost_ends_in_a_dash_before_any_chain() -> None:
    for chain, metric in (("profit_change", "margin"), ("cost_change", "cost_ratio")):
        it = intent(question_type="why_changed", metric_phrase=metric.replace("_", " "))
        jev = FakeJev(lambda s, q, c=chain, m=metric: full(chain=ch(c), metric=ch(m)))
        sink, res, llm, jev, data = await ask(
            parsed={"restated_vi": "Vì sao", "intents": [it]}, jev=jev
        )
        da = sink.of("data_answer")[0]
        assert da["value"] == "—" and da["reason_code"] == "ads_scope_missing", chain
        assert not sink.of("path") and not data.touched
        assert_clean(sink, llm, jev)


@pytest.mark.parametrize("chain", ["profit_change", "cost_change", "ads_change"])
async def test_an_ads_chain_under_a_non_ads_metric_is_gated_after_the_rewrite(
    chain: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The router names an ads chain with a plain metric: the chain metric is rewritten after the
    first gate, so the executed chain is gated again (no chain, nothing read)."""
    it = intent(question_type="why_changed")  # no metric named: the router's pair decides
    real = engine.routing.decide

    def decide(intent: Any, answers: Any) -> Any:
        dec = real(intent, answers)
        dec["metric"] = "gmv"  # a decision whose metric the first gate cannot see as ads money
        return dec

    monkeypatch.setattr(engine.routing, "decide", decide)
    jev = FakeJev(lambda s, q: full(chain=ch(chain), metric=ch("gmv")))
    sink, res, llm, jev, data = await ask(
        parsed={"restated_vi": "Vì sao", "intents": [it]}, jev=jev
    )
    da = sink.of("data_answer")[0]
    assert da["value"] == "—" and da["reason_code"] == "ads_scope_missing"
    assert res.stop_reasons == ["data_answer"]
    assert not sink.of("path") and not data.touched
    assert_clean(sink, llm, jev)


def test_every_kept_money_word_is_either_gated_or_known_not_to_need_ads() -> None:
    """The kept-result vocabulary (follow-up words + topics) cannot drift from the gate."""
    from juli_backend.services.analytics_agent import followup

    vocab = {k for _, k in followup.METRIC_WORDS}
    vocab |= {m for ms in followup.TOPIC_METRICS.values() for m in ms}
    plain = {"orders", "gmv", "uses", "aov", "none", "cost_voucher"}
    assert vocab - plain <= engine._KEPT_ADS_METRICS
    assert {"margin", "cost_ratio", "ads_spend"} <= engine._KEPT_ADS_METRICS


@pytest.mark.parametrize("metric", ["margin", "cost_ratio", "ads_spend", "profit"])
def test_a_kept_ads_money_answer_is_not_reused_on_tiktok(metric: str) -> None:
    kept = {"metrics": ["orders", metric]}
    assert engine._kept_has_ads_money("tiktok", kept) is True
    assert engine._kept_has_ads_money("shopee", kept) is False
    assert engine._kept_has_ads_money("tiktok", {"metrics": ["orders", "gmv"]}) is False


def test_every_system_prompt_is_free_of_shopee_after_the_tiktok_replacement() -> None:
    import importlib
    import pkgutil

    from juli_backend.services import analytics_agent

    wrap = engine._PlatformLLM(cast(LLMPort, None), "TikTok Shop")
    seen = 0
    for mod in pkgutil.walk_packages(analytics_agent.__path__, analytics_agent.__name__ + "."):
        module = importlib.import_module(mod.name)
        for name, value in vars(module).items():
            if isinstance(value, str) and name.isupper() and "SYSTEM" in name and "Shopee" in value:
                seen += 1
                assert "Shopee" not in wrap._say(value), f"{mod.name}.{name}"
    assert seen >= 1


async def test_the_agent_turn_also_goes_through_the_platform_wrapper() -> None:
    class Inner:
        def __init__(self) -> None:
            self.systems: list[str] = []

        async def agent(self, system: str, tools: Any, messages: Any, *, force_tool: Any = None):
            self.systems.append(system)
            return [], Usage()

    inner = Inner()
    wrap = engine._PlatformLLM(cast(LLMPort, inner), "TikTok Shop")
    await wrap.agent("Bạn là trợ lý Shopee", [], [])
    assert inner.systems == ["Bạn là trợ lý TikTok Shop"]


async def test_a_period_with_one_day_without_ads_stays_a_dash() -> None:
    """The gate reads EVERY day of the requested period (T2 `ads_known`), not any day."""

    def first_day_missing(d: date) -> bool:
        return d > AS_OF - timedelta(days=7)

    it = intent(question_type="status", metric_phrase="profit")
    sink, _, llm, jev, _ = await ask(
        parsed={"restated_vi": "Lợi nhuận", "intents": [it]},
        jev=lookup_jev("profit"),
        data=tiktok_data(ads_on=first_day_missing),
    )
    assert sink.of("data_answer")[0]["value"] == "—"
    assert_clean(sink, llm, jev)


async def test_a_period_with_ads_on_every_day_is_answered_from_the_port() -> None:
    it = intent(question_type="status", metric_phrase="profit")
    sink, _, _, _, data = await ask(
        parsed={"restated_vi": "Lợi nhuận", "intents": [it]},
        jev=lookup_jev("profit"),
        data=tiktok_data(ads_on=lambda d: True),
    )
    answer = sink.of("data_answer")[0]
    # the port's own number (AdsData.overview), not the dash, and the profit read happened
    assert answer["value_raw"] == 7654321 and answer["value"] == "7,654,321 đ"
    assert "overview" in data.touched


async def test_entity_of_a_product_profit_is_a_dash_without_resolving_the_product() -> None:
    it = intent(question_type="status", metric_phrase="profit", product_phrase="Sản phẩm A")
    jev = FakeJev(
        lambda s, q: full(
            mode=ch("lookup"), lookup=ch("metric_total"), metric=ch("profit"), scope=ch("product")
        )
    )
    sink, _, llm, jev, data = await ask(
        parsed={"restated_vi": "Lợi nhuận", "intents": [it]}, jev=jev
    )
    assert sink.of("data_answer")[0]["value"] == "—" and not data.touched
    assert not sink.of("needs_choice")
    assert_clean(sink, llm, jev)


async def test_entity_of_an_ad_campaign_is_one_line_and_reads_nothing() -> None:
    it = intent(question_type="status", entity_phrase="ad campaign", metric_phrase="losing")
    sink, res, llm, jev, data = await ask(
        parsed={"restated_vi": "Chiến dịch", "intents": [it]}, jev=lookup_jev("roas")
    )
    assert sink.of("label")[0]["text_vi"] in (NO_ADS, "Thiếu dữ liệu")
    assert "campaign_rows" not in data.touched and not sink.of("data_answer")
    assert res.stop_reasons == ["data_missing"]
    assert_clean(sink, llm, jev)


async def test_a_follow_up_about_profit_is_not_answered_from_a_kept_result() -> None:
    kept = {
        "v": 1,
        "question": "Quảng cáo tuần trước",
        "frame": "ads",
        "topic": "ads",
        "scope": "shop",
        "item_id": None,
        "entities": [],
        "period": {"label": "16/11–22/11", "preset": "last_7d_vs_prev_7d"},
        "metrics": ["break_even", "profit", "roas", "spend"],
        "cards": [],
        "figures": {"ads": {"profit": 7654321, "roas": 4.37}},
        "rows": [{"label": "Lợi nhuận", "now": 7654321, "before": 5432100, "change": "+1"}],
        "blocks": [],
        "lead": "Lợi nhuận 7.654.321 đ",
    }
    it = intent(question_type="status", metric_phrase="profit", time_phrase="last 7 days")
    sink, res, llm, jev, data = await ask(
        text="lợi nhuận đó là bao nhiêu?",
        parsed={"restated_vi": "Lợi nhuận", "intents": [it]},
        jev=lookup_jev("profit"),
        previous=[kept],
    )
    assert "follow_up" not in res.stop_reasons
    assert sink.of("data_answer")[0]["value"] == "—"
    assert_clean(sink, llm, jev)


async def test_explain_of_a_stored_card_gives_one_line_and_no_profit() -> None:
    class Stored(FakeCardEngine):
        calls_stored = 0

        async def stored_card(self, code: str) -> dict[str, Any]:
            Stored.calls_stored += 1
            return {
                "ok": True,
                "card": {
                    "title": "Thẻ",
                    "code": code,
                    "versions": [
                        {
                            "label": "A",
                            "result": {
                                "estimable": True,
                                "own": {"delta": {"profit": {"p50": 7654321}}},
                            },
                        }
                    ],
                },
            }

    it = intent(question_type="explain_card")
    sink, res, llm, jev, _ = await ask(
        text="giải thích thẻ JC-2611-0001",
        parsed={"restated_vi": "Giải thích", "intents": [it]},
        engine_port=Stored(),
        open_card="JC-2611-0001",
    )
    assert Stored.calls_stored == 0 and not sink.of("card")
    assert_clean(sink, llm, jev)
    assert len([e for e in sink.events if e["type"] in ("text_delta", "label")]) == 1


# ---- C5 + C6: advise, weekly analysis, create ------------------------------------------------


ONE_LINE_PARSED = {
    "advise": intent(question_type="plan", needs_advice=True, goal="plan_week"),
    "weekly": intent(question_type="status", metric_phrase="phân tích tuần vừa rồi"),
    "create": intent(question_type="create_card", metric_phrase=None, time_phrase=None),
}


@pytest.mark.parametrize("kind", ["advise", "weekly", "create"])
async def test_advice_weekly_and_create_are_one_line_with_no_draft_and_one_parse_call(
    kind: str,
) -> None:
    it = ONE_LINE_PARSED[kind]
    sink, res, llm, jev, data = await ask(
        text="phân tích tuần vừa rồi" if kind == "weekly" else "q",
        parsed={"restated_vi": "Câu hỏi", "intents": [it]},
        jev=FakeJev(lambda s, q: full(mode=ch("analysis"))),
    )
    lines = [e for e in sink.events if e["type"] in ("text_delta", "label", "text_replace")]
    assert len(lines) == 1, sink.events
    assert not sink.of("card") and not res.cards and not data.touched
    assert engine.NO_TIKTOK_CARD_VI in list(_strings(lines))
    # C6: the parse is the only model call; Jev is asked at most once (never for a plan / create)
    assert [k for k, _, _ in llm.log] == ["parse"]
    assert len(jev.calls) <= 1 and (kind == "weekly" or not jev.calls)
    assert_clean(sink, llm, jev)


# ---- C6 + C7: templates -----------------------------------------------------------------------


@pytest.mark.parametrize("key", ["improve_margin", "reduce_cost"])
async def test_an_off_template_makes_no_model_call_and_offers_only_the_three(key: str) -> None:
    sink, res, llm, jev, data = await ask(template=key)
    assert llm.calls == 0 and not jev.calls and not data.touched and not data.calls
    u = sink.of("unsupported")[0]
    assert u["templates"] == ["improve_gmv", "improve_conversion", "increase_visibility"]
    assert res.stop_reasons == ["unsupported"]
    assert_clean(sink, llm, jev)


@pytest.mark.parametrize("key", ["improve_gmv", "improve_conversion", "increase_visibility"])
async def test_the_three_templates_answer_on_tiktok_with_no_router_and_no_card(key: str) -> None:
    sink, res, llm, jev, _ = await ask(template=key)
    assert llm.parse_calls == 0 and all("fits" not in c[1] for c in jev.calls)
    assert not sink.of("card") and not sink.of("unsupported") and "error" not in res.stop_reasons
    assert sink.of("path") and res.stop_reasons != ["data_missing"]
    assert_clean(sink, llm, jev)


def test_templates_for_a_platform() -> None:
    assert [t.key for t in engine.templates_for("shopee")] == [t.key for t in TEMPLATES]
    assert [t.key for t in engine.templates_for("tiktok")] == [
        "improve_gmv",
        "improve_conversion",
        "increase_visibility",
    ]


def test_route_templates_are_platform_aware() -> None:
    from juli_backend.api.routes import juli_agent
    from juli_backend.services import juli_agent_api
    from tests.unit.juli_agent_api.fakes import FakeEngine

    fake = FakeEngine()
    shopee = [t.key for t in juli_agent._templates(fake, "shopee")]
    tiktok = [t.key for t in juli_agent._templates(fake, "tiktok")]
    assert shopee == [t.key for t in TEMPLATES] and len(shopee) == 5
    assert tiktok == ["improve_gmv", "improve_conversion", "increase_visibility"]
    real = juli_agent_api.AnalyticsAgentEngine().templates()
    assert [t.key for t in juli_agent_api.templates_for(real, "tiktok")] == tiktok


# ---- wording ----------------------------------------------------------------------------------


async def test_a_tiktok_why_answer_has_no_shopee_wording_in_events_or_prompts() -> None:
    it = intent(question_type="why_changed", metric_phrase="orders")
    sink, res, llm, jev, _ = await ask(parsed={"restated_vi": "Vì sao đơn giảm", "intents": [it]})
    assert sink.of("path") and not sink.of("card") and res.stop_reasons == ["explained"]
    assert {"parse", "stream"} <= {k for k, _, _ in llm.log}
    assert_clean(sink, llm, jev)


# ---- C8: Shopee is byte-identical -------------------------------------------------------------


def _scrub(x: Any) -> Any:
    if isinstance(x, dict):
        return {k: _scrub(v) for k, v in x.items() if k not in ("ms", "draft_ref")}
    if isinstance(x, list):
        return [_scrub(v) for v in x]
    return x


def _no_banned_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    """The outbound banned-pattern scan fails closed on some machines (environment): it is not
    what this test pins, so it is switched off for both the baseline and the check."""
    from juli_backend.services.agent import sanitize

    monkeypatch.setattr(sanitize, "guard_outbound_agent_output", lambda text: text)


_KEPT_ADS = {
    "v": 1,
    "question": "Quảng cáo tuần trước",
    "frame": "ads",
    "topic": "ads",
    "scope": "shop",
    "item_id": None,
    "entities": ["QC/01"],
    "period": {"label": "16/11–22/11", "preset": "last_7d_vs_prev_7d"},
    "metrics": ["break_even", "cpa", "profit", "roas", "spend"],
    "cards": [],
    "figures": {
        "ads": {
            "profit": 7654321,
            "roas": 4.37,
            "campaigns": [{"name": "QC/01", "cpa": 12000, "own_orders": 5, "spend": 60000}],
        }
    },
    "rows": [{"label": "Lợi nhuận", "now": 7654321, "before": 5432100, "change": "+1"}],
    "blocks": [],
    "lead": "Lợi nhuận 7.654.321 đ",
}


async def _shopee_digest() -> str:
    parts: list[Any] = []
    shop, srcs = funnel_data()
    for case in ("template", "why", "lookup", "followup", "advise", "unsupported"):
        parsed: dict[str, Any] | None = {
            "restated_vi": "Vì sao đơn hàng giảm",
            "intents": [intent(question_type="status" if case == "lookup" else "why_changed")],
        }
        extra: dict[str, Any] = {}
        if case == "followup":
            parsed = {
                "restated_vi": "Lợi nhuận",
                "intents": [intent(question_type="status", metric_phrase="cpa", time_phrase=None)],
            }
            extra = {"text": "CPA của QC/01 là bao nhiêu?", "previous": [_KEPT_ADS]}
        elif case == "advise":
            parsed = {
                "restated_vi": "Kế hoạch",
                "intents": [intent(question_type="plan", needs_advice=True, goal="plan_week")],
            }
        elif case == "unsupported":
            parsed = None
        llm = RecLLM(parsed, text=TEXT)
        jev = lookup_jev("gmv") if case in ("lookup", "followup") else FakeJev(lambda s, q: full())
        data = AdsData(
            shop, srcs, names={"p1": "Sản phẩm A"}, catalog=[{"item_id": "p1", "name": "A"}]
        )
        sink, res, llm, jev, _ = await ask(
            template="improve_gmv" if case == "template" else None,
            parsed=None,
            llm=llm,
            jev=jev,
            data=data,
            platform="shopee",
            **extra,
        )
        parts.append(
            {
                "case": case,
                "events": _scrub(sink.events),
                "cost": round(res.cost_usd, 6),
                "stops": res.stop_reasons,
                "prompts": llm.log,
                "jev": [(c[0], sorted(c[1])) for c in jev.calls],
            }
        )
    blob = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    if os.environ.get("DUMP_DIGEST"):
        open(os.environ["DUMP_DIGEST"], "w").write(blob)
    return hashlib.sha256(blob.encode()).hexdigest()


# Re-pinned after batch 7: the parser prompt lists the four D368 diagnosis ratios; nothing else
# moved. Re-pinned on batch-8-fix: the parser prompt's registry lists batch 8 A7's 14
# promotion-programme / Flash Sale slot metrics; no event, cost or Jev call moved.
# Re-pinned on batch-10 (owner D435, chat thread memory): each answered why / lookup intent adds one
# private `kept` carry event (its product and period); nothing else moved. Re-pinned after the
# b10-a2-metrics merge: the parser prompt's registry lists its 17 Flash Sale product / voucher /
# D10 ratio ids; no event, stop, cost or Jev call moved. Re-pinned on ETL-G1 gap 21: the parser
# prompt's registry lists the 3 channel_profit_before_discount_* ids; nothing else moved. Re-pinned
# after the rebase on t2 (batch-1222-w4-r3): the prompt's two t2 (Q233) labels (clicks "Lượt nhấp",
# flash_sale_product_units "Số lượng bán ...") and the 3 ids above; no event, stop, cost or Jev
# call moved. Re-pinned on owner-screen-1226 (v10 §6.7, D696): the parser prompt's registry lists
# channel_overlap_orders; no event, stop, cost or Jev call moved.
SHOPEE_GOLDEN = "cc02b678f00b80cfa421c1b4bcac66cf1e881ea5b29b3c7a0451d598919ef3d7"


async def test_shopee_chat_is_byte_identical_events_and_prompts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_banned_scan(monkeypatch)
    assert await _shopee_digest() == SHOPEE_GOLDEN


def test_unused_imports_guard() -> None:
    assert shop_rows and ans
