"""The Chat regression bank's runner (owner decision #109): one case = one seller question run
end to end through `analytics_agent.run` on the seeded synthetic Shopee shop, then checked
against what the tabs show for the same metric, period and scope.

Deterministic and free: the parser output and the Jev routing answers are the case's own
(`FakeLLM` / `FakeJev`); every figure comes from the shop's rows through the production readers.
The SCREEN figure is read in the check from the same analytics service the tab reads
(`queries.overview` for Tổng quan, the Phân tích voucher / KOL cells, `metric_view`, the
shared `ProductProfit`), never from a number written in the case.

Shared by the SQLite bank (`test_chat_bank.py`) and its Postgres subset
(`tests/integration/analytics_agent/test_chat_bank_pg.py`).
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.services.analytics_agent import AskRequest, labels_for, routing, run
from juli_backend.services.analytics_agent.cards_service import ServiceCardEngine
from tests.unit.analytics_agent.fakes import FakeJev, FakeLLM, ListSink
from tests.unit.analytics_agent.test_routing import ch, nl

BANK_DIR = Path(__file__).parent
CASES_FILE = BANK_DIR / "cases.json"
ADVISOR_FILE = BANK_DIR / "advisor_cases.json"
DEFAULT_AS_OF = date(2026, 10, 7)  # the seeded shop's last complete day (a Wednesday)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]

#: what the seller may never read, on any answer
FORBIDDEN = ("ước tính", "số minh hoạ", "số minh họa", "None", "null", "NaN", "undefined")
#: an internal key that leaked into seller text (e.g. "coverage_orders")
#: Unicode letters too: "kỳ_này", "tuần_trước" from a tool result are keys (owner F3)
SNAKE = re.compile(r"\b[^\W\d_]+(?:_[^\W\d_]+)+\b")
#: internal words a seller never reads (F3)
INTERNAL_WORDS = re.compile(r"\b(lever|card_ref|draft_ref)\b", re.I)
#: owner #124 Q7 + #151: a card the engine cannot estimate reads "—" + its reason (C4); the
#: seller never reads "ước tính" anywhere
NOT_ESTIMABLE_VI = "—"
SELLER_KEYS = (
    "text",
    "text_vi",
    "title_vi",
    "value",
    "value_vi",
    "detail_vi",
    "label_vi",
    "question_vi",
    "window_vi",
    "fresh_vi",
    "before_vi",
    "reason_vi",
    "note_vi",
    "sale_vi",
)
STATUSES = ("pass", "xfail", "pending")
#: a Vietnamese letter (a label with none is English)
VI_LETTERS = re.compile(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]")

INTENT_DEFAULT: dict[str, Any] = {
    "question_type": "status",
    "metric_phrase": None,
    "claimed_direction": "none",
    "time_phrase": None,
    "explicit_from": None,
    "explicit_to": None,
    "named_month": None,
    "product_phrase": None,
    "source_phrase": None,
    "entity_phrase": None,
    "metric_key": "none",
    "ranking": "none",
    "asks_why": False,
    "needs_advice": False,
    "goal": "none",
    "card": dict(routing.CARD_SLOT_EMPTY),
    "card_kind": "none",
}


def load_cases(path: Path = CASES_FILE) -> list[dict[str, Any]]:
    return list(json.loads(path.read_text(encoding="utf-8"))["cases"])


# ------------------------------------------------------------------ fakes from the case


def intent_of(spec: dict[str, Any]) -> dict[str, Any]:
    it = {**INTENT_DEFAULT, "card": dict(INTENT_DEFAULT["card"])}
    card = spec.get("card") or {}
    it.update({k: v for k, v in spec.items() if k != "card"})
    it["card"].update(card)
    return it


def _choice(v: Any) -> dict[str, Any]:
    """ "pick" = a clear choice (0.95); [[pick, p], ...] = the probabilities as given."""
    if isinstance(v, list):
        probs = {str(k): float(p) for k, p in v}
        top = max(probs, key=lambda k: probs[k])
        return {"type": "choice", "choice": top, "probabilities": probs}
    return ch(str(v))


def jev_answers(spec: dict[str, Any] | None, it: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Every routing question answered: a clear lookup of the parsed metric unless the case says
    otherwise."""
    s = dict(spec or {})
    metric = s.pop("metric", None) or routing.named_metric_of(it) or "gmv"
    top = max(metric, key=lambda kv: kv[1])[0] if isinstance(metric, list) else metric
    chain = s.pop("chain", None) or routing.METRIC_CHAIN.get(top, "gmv_change")
    out = {
        "fits": nl(float(s.pop("fits", 0.95))),
        "mode": _choice(s.pop("mode", "lookup")),
        "lookup": _choice(s.pop("lookup", "metric_total")),
        "chain": _choice(chain),
        "metric": _choice(metric),
        "window": _choice(s.pop("window", "last_7d_vs_prev_7d")),
        "scope": _choice(s.pop("scope", "shop")),
        "product_named": nl(float(s.pop("product_named", 0.05))),
        "metric_named": nl(float(s.pop("metric_named", 0.95))),
    }
    for k, v in s.items():  # e.g. "product": the product Choice of resolve_product
        out[k] = _choice(v)
    return out


def agreeable(questions: dict[str, Any], over: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """A router that answers every other question (the card stage's kind / actionable / version
    ...): a Choice picks its first option clearly, a yes/no is a clear yes, unless the case's
    `jev_card` says otherwise."""
    out: dict[str, dict[str, Any]] = {}
    for k, q in questions.items():
        if k in over:
            v = over[k]
            out[k] = nl(float(v)) if isinstance(v, int | float) else _choice(v)
        elif q.get("type") == "choice" and q.get("criteria"):
            out[k] = ch(next(iter(q["criteria"])))
        else:
            out[k] = nl(0.9)
    return out


class DownJev:
    """The router is down (the gate's `JevUnavailable` after its retries)."""

    def __init__(self) -> None:
        self.calls = 0

    async def ask(self, state: dict[str, Any], questions: dict[str, dict[str, Any]]) -> Any:
        from juli_backend.services.juli_agent_api.ports import JevUnavailable

        self.calls += 1
        raise JevUnavailable("router down (bank case)")


def fakes_of(case: dict[str, Any]) -> tuple[FakeLLM, Any, list[dict[str, Any]]]:
    intents = [intent_of(i) for i in case.get("intents") or []]
    if case.get("parse_fails"):
        llm = FakeLLM(None)
    else:
        llm = FakeLLM(
            {"restated_vi": case.get("restated") or case["question"], "intents": intents},
            text=case.get("writer", ""),
            agent_script=case.get("agent_script"),
        )
    if case.get("jev_down"):
        return llm, DownJev(), intents
    specs = case.get("jev")
    per = specs if isinstance(specs, list) else [specs] * max(1, len(intents))
    keyed = [
        (routing.jev_state(it)["intent"], jev_answers(sp, it))
        for it, sp in zip(intents, per, strict=False)
    ]

    def answer(state: dict[str, Any], questions: dict[str, Any]) -> dict[str, Any]:
        if "product_phrase" in state:  # resolve_product's Choice among catalog candidates
            pick = (case.get("jev_product") or {}).get("pick")
            return {"product": _choice(pick)} if pick else {"product": _choice([["?", 0.5]])}
        found = next((a for st, a in keyed if st == state.get("intent")), None)
        if found is None:
            found = keyed[0][1] if keyed and "intent" in state else {}
        return {**agreeable(questions, case.get("jev_card") or {}), **found}

    return llm, FakeJev(answer), intents


def ungate_if_asked(case: dict[str, Any], monkeypatch: Any) -> None:
    """`"ungated": true`: a case about a KNOWN profit. The seeded shop knows 23-57 % of its GMV,
    so the 70 % gate is lowered for Chat and the tabs alike (`tests/unit/conftest.py`
    `ungated_profit`); the gate itself has its own cases (`profit-*-below-70`)."""
    if case.get("ungated"):
        from juli_backend.services.shopee_profit import shop_profit

        monkeypatch.setattr(shop_profit, "MIN_KNOWN_GMV_SHARE_PCT", Decimal(0))


# ------------------------------------------------------------------ one run


@dataclass
class Outcome:
    events: list[dict[str, Any]]
    stop_reasons: list[str]
    routes: list[dict[str, Any]]
    error: str | None = None
    followup: Outcome | None = None
    jev_calls: int = 0
    llm: Any = None

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e.get("type") == kind]

    def seller_strings(self, restated: bool = True) -> list[str]:
        """Every string the seller reads; `restated=False` leaves out the seller's own words."""
        out: list[str] = []

        def walk(v: Any, key: str | None) -> None:
            if isinstance(v, dict):
                for k, x in v.items():
                    # `figures` is step 4's data for the frames (#128), not seller text: its
                    # figures are checked against the screens by `expect.figures`
                    if k in ("pending", "link", "routing", "templates", "figures"):
                        continue
                    if k == "value" and key == "options":  # an option's value is its id
                        continue
                    walk(x, k)
            elif isinstance(v, list):
                for x in v:
                    walk(x, key)
            elif isinstance(v, str) and key == "options":
                return
            elif isinstance(v, str) and key in SELLER_KEYS:
                out.append(v)

        for e in self.events:
            if e.get("type") in ("done", "status", "kept") or (
                e.get("type") == "restated" and not restated
            ):
                continue
            if e.get("type") == "frame":  # step 5's blocks: every string is seller text
                out += frame_strings(e)
                continue
            walk(e, None)
        return out

    def final_text(self) -> str:
        """The written summary as the seller ends up reading it (deltas, then a replace)."""
        text = ""
        for e in self.events:
            if e.get("type") == "text_delta":
                text += e.get("text") or ""
            elif e.get("type") == "text_replace":
                text = e.get("text") or ""
        return text


class _StoredCards:
    """The case's stored cards (code -> card payload) in front of the real engine port."""

    def __init__(self, inner: Any, cards: dict[str, Any]) -> None:
        self._inner, self._cards = inner, cards

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def stored_card(self, code: str) -> dict[str, Any]:
        c = self._cards.get(code)
        return {"ok": c is not None, "card": c}


async def ask(
    factory: SessionFactory,
    data: Any,
    shop_id: Any,
    case: dict[str, Any],
    engine: Any = None,
) -> Outcome:
    as_of = date.fromisoformat(case["as_of"]) if case.get("as_of") else DEFAULT_AS_OF
    llm, jev, _ = fakes_of(case)
    sink = ListSink()
    req = AskRequest(
        shop_id=shop_id,
        platform=case.get("platform", "shopee"),
        text=None if case.get("template") else case["question"],
        template=case.get("template"),
        as_of=as_of,
        open_card=case.get("open_card"),
    )
    engine = engine if engine is not None else ServiceCardEngine(factory, shop_id)
    if case.get("stored_cards") is not None:  # T4: stored cards of the case, never recomputed
        engine = _StoredCards(engine, case["stored_cards"])
    out = await _run(req, data, engine, llm, jev, sink)
    out.routes = [] if case.get("template") or case.get("parse_fails") else await _classify(case)
    then = case.get("then")
    if then and then.get("ask") and out.error is None:
        # a second question of the same conversation (owner D435): the first turn's kept events,
        # latest first, travel as `previous`; the parse and the router are the second turn's own
        second = {**case, **then["ask"]}
        llm2, jev2, _ = fakes_of(second)
        follow = replace(
            req,
            text=second["question"],
            previous=[e["kept"] for e in reversed(out.of("kept"))],
        )
        out.followup = await _run(follow, data, engine, llm2, jev2, ListSink())
    elif then and out.error is None:
        asked = out.of("needs_choice")
        if asked:
            pending = asked[-1]["pending"]
            choice = then.get("choice") or {}
            value = choice.get("value")
            if value == "$first":
                value = asked[-1]["options"][0]["value"]
            follow = AskRequest(
                shop_id=shop_id,
                platform=case.get("platform", "shopee"),
                choice={"item": asked[-1]["item"], "value": value},
                pending=pending,
                as_of=as_of,
            )
            out.followup = await _run(follow, data, engine, llm, jev, ListSink())
    return out


async def _run(
    req: AskRequest,
    data: Any,
    engine: Any,
    llm: Any,
    jev: Any,
    sink: ListSink,
) -> Outcome:
    error = None
    try:
        res = await run(
            req,
            llm=llm,
            jev=jev,
            sink=sink,
            labels=labels_for(req.platform),
            data=data,
            card_engine=engine,
        )
        stops = list(res.stop_reasons)
    except Exception as exc:  # recorded: a case that raises fails on its expectations
        error = f"{type(exc).__name__}: {exc}"[:300]
        stops = [e["stop_reasons"] for e in sink.events if e.get("type") == "done"][-1:] or [
            ["error"]
        ]
        stops = list(stops[0])
    calls = getattr(jev, "calls", 0)
    return Outcome(
        sink.events, stops, [], error, jev_calls=calls if isinstance(calls, int) else len(calls)
    )


async def _classify(case: dict[str, Any]) -> list[dict[str, Any]]:
    """The routing decision per intent (no data reads), with the same fakes."""
    llm, jev, _ = fakes_of(case)
    as_of = date.fromisoformat(case["as_of"]) if case.get("as_of") else DEFAULT_AS_OF
    try:
        got = await routing.classify(case["question"], as_of, llm, jev)
    except Exception as exc:
        return [{"outcome": f"error: {type(exc).__name__}"}]
    return list(got.get("intents") or [])


# ------------------------------------------------------------------ the screen's figures


_SCREENS: dict[str, Any] = {}


async def screen_value(factory: SessionFactory, shop_id: Any, spec: dict[str, Any]) -> Any:
    """The tab's own figure for `spec["screen"]` over [from, to] (memoised: the shop is
    read-only; the key holds the profit gate)."""
    from juli_backend.services.shopee_profit import shop_profit

    key = f"{shop_id}|{spec['screen']}|{spec['from']}|{spec['to']}|"
    key += str(shop_profit.MIN_KNOWN_GMV_SHARE_PCT)
    if key not in _SCREENS:
        _SCREENS[key] = await _screen_value(factory, shop_id, spec)
    return copy.deepcopy(_SCREENS[key])


async def _screen_value(factory: SessionFactory, shop_id: Any, spec: dict[str, Any]) -> Any:
    from juli_backend.services.shopee_analytics import loaders, metric_view, queries, service
    from juli_backend.services.shopee_analytics.channel_split import channel_split
    from juli_backend.services.shopee_analytics.rankings import _cell_other
    from juli_backend.services.shopee_profit.ladder import components_of
    from juli_backend.services.shopee_profit.shop_profit import (
        product_margin_pct_shown,
        product_profit_shown,
    )

    a, b = date.fromisoformat(spec["from"]), date.fromisoformat(spec["to"])
    src, _, key = spec["screen"].partition(".")
    async with factory() as s:
        try:
            if src == "overview":  # Tổng quan
                body = await queries.overview(s, shop_id, period="custom", start=a, end=b)
                v = (body.get("shop_metrics") or {}).get(key)
                return None if v is None else (float(v) / 100 if key == "margin_pct" else v)
            if src == "overview_prev":  # Tổng quan's KPI strip: the window before
                body = await queries.overview(s, shop_id, period="custom", start=a, end=b)
                return ((body.get("kpi_strip") or {}).get(key) or {}).get("previous")
            if src == "overview_profit":  # Tổng quan's profit block (ROAS hoà vốn)
                body = await queries.overview(s, shop_id, period="custom", start=a, end=b)
                return (body.get("profit") or {}).get(key)
            if src in ("metric_view", "metric_view_channels", "metric_view_total"):
                # Phân tích: a metric's view (products, channels, total), optionally one product
                metric, _, item = key.partition("@")
                try:
                    return await metric_view.metric_view(
                        s,
                        shop_id,
                        metric=metric,
                        period="custom",
                        start=a,
                        end=b,
                        product_id=item or None,
                    )
                except ValueError:
                    return None
            if src == "channel_split":  # Kênh: the channel KPIs
                return (
                    (await channel_split(s, shop_id, period="custom", start=a, end=b)).get("kpis")
                    or {}
                ).get(key)
            window = await service.resolve(s, shop_id, period="custom", start=a, end=b)
            if window is None:
                return None
            ctx = await loaders.load_context(s, shop_id)
            ctx = replace(ctx, rules=ctx.rules.for_month(f"{window.end:%Y-%m}"))
            view = await service.load_view(s, shop_id, ctx, window, funnel=True, rows="soft")
            if src in ("voucher", "kol"):  # Phân tích voucher / KOL cells; Ưu đãi's voucher part
                if key == "cost":
                    return components_of(view.pairs)["offer_voucher"]
                cell = _cell_other("vouchers" if src == "voucher" else "kols", view)
                if key == "aov":
                    return None if not cell.orders else cell.gmv / cell.orders
                return cell.orders if key == "orders" else cell.gmv
            if src == "offer":  # Ưu đãi parts: offer_combo / offer_promo / offer_voucher
                return components_of(view.pairs)[key]
            if src == "product":  # one product's profit / margin, as the cards show it
                item, _, what = key.partition(".")
                p = view.profit.products.get(item)
                if p is None:
                    return None
                if what == "profit":
                    return product_profit_shown(p)
                if what == "break_even":
                    from juli_backend.services.shopee_analytics.fmt import ratio
                    from juli_backend.services.shopee_profit.shop_profit import (
                        product_break_even_roas_shown,
                    )

                    return ratio(product_break_even_roas_shown(p), 2)
                if what == "ads_spend":
                    return p.ad_spend if view.ads.known_spend is not None else None
                v = product_margin_pct_shown(p)
                return None if v is None else float(v) / 100
            raise KeyError(f"unknown screen source {src!r}")
        finally:
            await s.rollback()


def _num(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, Decimal | int | float):
        return float(v)
    raise TypeError(f"not a number: {v!r}")


def _same(chat: Any, screen: Any) -> bool:
    c, s = _num(chat), _num(screen)
    if c is None or s is None:
        return c is None and s is None
    return abs(c - s) <= max(0.5, 1e-6 * abs(s))


# ------------------------------------------------------------------ the checks


@dataclass
class Report:
    problems: list[str] = field(default_factory=list)

    def need(self, ok: bool, msg: str) -> None:
        if not ok:
            self.problems.append(msg)


def _subset(got: dict[str, Any], want: dict[str, Any]) -> list[str]:
    return [f"{k}: got {got.get(k)!r}, want {v!r}" for k, v in want.items() if got.get(k) != v]


def card_problems(out: Outcome, want: dict[str, Any]) -> list[str]:
    """`"cards": {"kinds_in": [...], "max": n, "min": n}` (owner #112, #124 Q5-Q7): every card
    Chat drafts is of a kind asked for, titled by its kind's own rule (the label of another kind
    is never its title), at most 3, the estimable ones first, a card with no estimate reading
    "—" + one line of why (#151)."""
    from juli_backend.services.shopee_recommendations.kinds import KINDS, VOUCHER_NAME

    cards = out.of("card") + (out.followup.of("card") if out.followup else [])
    bad: list[str] = []
    if len(cards) > int(want.get("max", 3)):
        bad.append(f"{len(cards)} cards (max {want.get('max', 3)})")
    if len(cards) < int(want.get("min", 0)):
        bad.append(f"{len(cards)} cards (min {want['min']})")
    allowed = want.get("kinds_in")
    for c in cards:
        kind, title = str(c.get("kind")), str(c.get("title_vi") or "")
        if allowed is not None and kind not in allowed:
            bad.append(f"card of kind {kind} (asked {allowed})")
        spec = KINDS.get(kind)
        head = (
            VOUCHER_NAME
            if kind in ("min_spend_voucher", "review_voucher")
            else (spec.label if spec else "")
        )
        if spec is not None and not title.startswith(head):
            bad.append(f"card {kind} titled {title!r} (its kind's rule: {head!r})")
        if c.get("estimable") is False:
            rec = str(c.get("recommendation_vi") or "")
            if not (rec.startswith(NOT_ESTIMABLE_VI) and c.get("not_estimable_reason_vi")):
                bad.append(f"card {kind} with no estimate lacks the reason line: {rec!r}")
    flags = [c.get("estimable") is not False for c in out.of("card")]
    if flags != sorted(flags, reverse=True):
        bad.append("a card with no estimate ranked above an estimable one")
    return bad


async def creator_handles(factory: SessionFactory, shop_id: Any) -> frozenset[str]:
    """The shop's own creator handles (the affiliate rows' source names): a real handle such as
    "kol_one" is the seller's data, not an internal key, so the snake_case-key rule skips exactly
    these names and still catches every code key ("coverage_orders", "kỳ_này")."""
    from sqlalchemy import select

    from juli_backend.models.platform_data import PlatformPeriodMetric

    q = select(PlatformPeriodMetric.platform_source).where(
        PlatformPeriodMetric.shop_id == shop_id, PlatformPeriodMetric.stream == "affiliate"
    )
    async with factory() as s:
        return frozenset(str(v) for v in (await s.scalars(q.distinct())).all() if v)


async def _traffic_truth(
    factory: SessionFactory, shop_id: Any, item: str | None, a: date, b: date
) -> dict[str, float | None]:
    """B10: the five traffic figures of [a, b] read straight from the tables (an oracle apart from
    the answer's code): views / clicks of the days that have both, the orders of those days."""
    from sqlalchemy import select

    from juli_backend.models.shopee_metrics import (
        ShopeeProductMetricsDaily,
        ShopeeShopMetricsDaily,
        ShopeeSourceMetricsDaily,
    )

    async with factory() as s:
        if item is None:
            q = select(ShopeeShopMetricsDaily).where(
                ShopeeShopMetricsDaily.shop_id == shop_id,
                ShopeeShopMetricsDaily.complete.is_(True),
                ShopeeShopMetricsDaily.day.between(a, b),
            )
            shop_rows = [x for x in (await s.scalars(q)).all() if x.views is not None]
            traffic = {x.day: (x.views, x.product_clicks, x.orders) for x in shop_rows}
        else:
            src = select(ShopeeSourceMetricsDaily).where(
                ShopeeSourceMetricsDaily.shop_id == shop_id,
                ShopeeSourceMetricsDaily.item_id == item,
                ShopeeSourceMetricsDaily.day.between(a, b),
            )
            po = select(ShopeeProductMetricsDaily).where(
                ShopeeProductMetricsDaily.shop_id == shop_id,
                ShopeeProductMetricsDaily.item_id == item,
                ShopeeProductMetricsDaily.day.between(a, b),
            )
            orders = {x.day: x.orders for x in (await s.scalars(po)).all()}
            traffic = {
                x.day: (x.views, x.clicks, orders.get(x.day, 0))
                for x in (await s.scalars(src)).all()
                if x.views is not None
            }
    if not traffic:
        return dict.fromkeys(("views", "clicks", "ctr", "orders", "ctor"))
    v = float(sum(t[0] for t in traffic.values()))
    c = float(sum(t[1] for t in traffic.values()))
    o = float(sum(t[2] for t in traffic.values()))
    return {"views": v, "clicks": c, "ctr": c / v if v else None, "orders": o,
            "ctor": o / c if c else None}  # fmt: skip


async def _traffic_check(
    r: Any, j: int, a: dict[str, Any], want: dict[str, Any], factory: SessionFactory, shop_id: Any
) -> None:
    """`traffic`: per row, the figures of its window (and of the one before) against the tables."""
    rows = {x.get("item_id"): x for x in a.get("rows") or []}
    for spec in want["traffic"]:
        row = rows.get(spec.get("item_id"))
        if row is None:
            r.problems.append(f"answer[{j}] no row for {spec.get('item_id')!r}")
            continue
        cells = {c["metric"]: c for c in row["cells"]}
        windows_ = [("value", spec["from"], spec["to"])]
        if spec.get("prev_from"):
            windows_.append(("before", spec["prev_from"], spec["prev_to"]))
        for key, lo, hi in windows_:
            truth = await _traffic_truth(
                factory,
                shop_id,
                spec.get("item_id"),
                date.fromisoformat(lo),
                date.fromisoformat(hi),
            )
            for metric, want_v in truth.items():
                got = cells[metric].get(key)
                ok = (got is None and want_v is None) or (
                    got is not None
                    and want_v is not None
                    and abs(got - want_v) <= 1e-9 * max(1, abs(want_v))
                )
                r.need(
                    ok, f"answer[{j}] {spec.get('item_id')} {metric} {key} {got!r} != {want_v!r}"
                )
        if spec.get("no_comparison"):
            r.need(all("before" not in c for c in cells.values()), f"answer[{j}] has a comparison")


def _is_ads_dash(answer: dict[str, Any]) -> bool:
    """The TikTok gate's dash ("—", reason `ads_scope_missing`): it reads no data, so it has no
    data day to show (only this reason is exempt from the period / freshness line rule)."""
    return answer.get("value") == "—" and answer.get("reason_code") == "ads_scope_missing"


async def check(
    out: Outcome,
    case: dict[str, Any],
    factory: SessionFactory,
    shop_id: Any,
    expect: dict[str, Any] | None = None,
) -> list[str]:
    exp = case["expect"] if expect is None else expect
    r = Report()
    r.need(out.error is None, f"raised {out.error}")
    if "stop" in exp and not (exp.get("answers_optional") and not out.of("data_answer")):
        r.need(out.stop_reasons == exp["stop"], f"stop {out.stop_reasons} != {exp['stop']}")
    if "stop_in" in exp:
        r.need(
            bool(out.stop_reasons) and set(out.stop_reasons) <= set(exp["stop_in"]),
            f"stop {out.stop_reasons} not in {exp['stop_in']}",
        )
    if "events_any" in exp:
        r.need(any(out.of(k) for k in exp["events_any"]), f"none of {exp['events_any']}")
    for i, want in enumerate(exp.get("routes") or []):
        got = out.routes[i] if i < len(out.routes) else {}
        for p in _subset(got, want):
            r.problems.append(f"route[{i}] {p}")
    if "n_intent_blocks" in exp:
        n = len(out.of("intent_block"))
        r.need(n == exp["n_intent_blocks"], f"{n} intent blocks, want {exp['n_intent_blocks']}")
    for want in exp.get("text_has") or []:
        r.need(want in out.final_text(), f"answer text lacks {want!r}")
    for want in exp.get("text_lacks") or []:
        r.need(want not in out.final_text(), f"answer text has {want!r}")
    for kind in exp.get("events") or []:
        r.need(bool(out.of(kind)), f"no {kind} event")
    for kind in exp.get("no_events") or []:
        r.need(not out.of(kind), f"unexpected {kind} event")
    # every case: the C1-C4 card rules (kind and title by the kind's rule, <= 3, ranked)
    r.problems += card_problems(out, exp.get("cards") or {})
    if "more_items" in exp:
        items = [i for e in out.of("more") for i in e.get("items") or []]
        r.need(len(items) == exp["more_items"], f"{len(items)} more items")
        if exp.get("more_vietnamese"):
            en = [
                i["label_vi"]
                for i in items
                if re.search(r"[a-z]{3,}", i["label_vi"]) and not VI_LETTERS.search(i["label_vi"])
            ]
            r.need(not en, f"'more' labels in English: {en}")
    if "needs_choice_item" in exp:
        asked = out.of("needs_choice")
        got = asked[-1]["item"] if asked else None
        r.need(got == exp["needs_choice_item"], f"needs_choice item {got!r}")
    answers = out.of("data_answer")
    if exp.get("answers_optional") and not answers and exp.get("answers"):
        # "no data" is right only when the tab has no figure either
        want = exp["answers"][0]
        screen = await screen_value(factory, shop_id, want) if "screen" in want else None
        if want.get("screen", "").startswith("metric_view_total."):
            screen = ((screen or {}).get("total") or {}).get("now")
        r.need(screen is None, f"Chat has no figure but the tab shows {screen!r}")
        r.need(set(out.stop_reasons) <= {"data_missing"}, f"stop {out.stop_reasons}")
        exp = {k: v for k, v in exp.items() if k not in ("answers", "stop")}
    for j, want in enumerate(exp.get("answers") or []):
        if j >= len(answers):
            r.problems.append(f"answer[{j}] missing ({len(answers)} data answers)")
            continue
        a = answers[j]
        for k in ("kind", "title_vi"):
            if k in want:
                r.need(a.get(k) == want[k], f"answer[{j}].{k} {a.get(k)!r} != {want[k]!r}")
        if "title_has" in want:
            r.need(
                want["title_has"] in str(a.get("title_vi")),
                f"answer[{j}] title {a.get('title_vi')!r}",
            )
        if "window" in want:
            r.need(
                str(a.get("window_vi") or "").startswith(want["window"]),
                f"answer[{j}] window {a.get('window_vi')!r}, want {want['window']}…",
            )
        if "reason_code" in want:
            r.need(
                a.get("reason_code") == want["reason_code"],
                f"answer[{j}] reason {a.get('reason_code')!r} != {want['reason_code']!r}",
            )
        if want.get("fresh", True) and not _is_ads_dash(a):
            r.need(
                bool(re.fullmatch(r"Số liệu đến hết \d\d/\d\d", str(a.get("fresh_vi") or ""))),
                f"answer[{j}] no freshness line",
            )
        if "rows_have" in want:
            labels = [x.get("label_vi") for x in a.get("rows") or []]
            for name in want["rows_have"]:
                r.need(name in labels, f"answer[{j}] rows {labels} lack {name!r}")
        if "traffic" in want:
            await _traffic_check(r, j, a, want, factory, shop_id)
        if "notes_have" in want:
            notes = " | ".join(a.get("notes_vi") or [])
            for frag in want["notes_have"]:
                r.need(frag in notes, f"answer[{j}] notes {notes!r} lack {frag!r}")
        if "n_rows" in want:
            r.need(
                len(a.get("rows") or []) == want["n_rows"],
                f"answer[{j}] rows {len(a.get('rows') or [])}",
            )
        if "first_row" in want:
            rows = a.get("rows") or []
            first = rows[0].get("item_id") or rows[0].get("label_vi") if rows else None
            r.need(first == want["first_row"], f"answer[{j}] first row {first!r}")
        if "value_has" in want:
            r.need(
                want["value_has"] in str(a.get("value")), f"answer[{j}] value {a.get('value')!r}"
            )
        if "screen" in want and want["screen"].startswith(("daily.", "metric_view_channels.")):
            await _series_check(r, j, a, want, factory, shop_id)
        elif "screen" in want:
            fig = {**want, "from": want["from"], "to": want["to"]}
            screen = await screen_value(factory, shop_id, fig)
            if want["screen"].startswith("metric_view_total."):
                screen = ((screen or {}).get("total") or {}).get("now")
            if want["screen"].startswith("metric_view."):
                prods = sorted(
                    (p for p in screen.get("products") or [] if p.get("now") is not None),
                    key=lambda p: -float(p["now"]),
                )
                rows = a.get("rows") or []
                got_ids = [x.get("item_id") for x in rows]
                want_ids = [p["key"] for p in prods][: len(got_ids)]
                r.need(got_ids == want_ids, f"answer[{j}] order {got_ids} != screen {want_ids}")
                for x, p in zip(rows, prods, strict=False):
                    r.need(
                        _same(x.get("gmv"), p["now"]),
                        f"answer[{j}] {x.get('item_id')} GMV {x.get('gmv')} != screen {p['now']}",
                    )
            else:
                r.need(
                    _same(a.get("value_raw"), screen),
                    f"answer[{j}] {want['screen']}: chat {a.get('value_raw')!r} != screen "
                    f"{screen!r}",
                )
                if screen is None:
                    shown = str(a.get("value"))
                    r.need(not re.search(r"\d", shown), f"answer[{j}] shows {shown!r} for missing")
                    if "missing_as" in want:
                        r.need(
                            shown == want["missing_as"],
                            f"answer[{j}] missing shown {shown!r}, want {want['missing_as']!r}",
                        )
        if "before_screen" in want:  # the comparison figure the tab shows beside it
            prev = await screen_value(
                factory,
                shop_id,
                {
                    "screen": want["before_screen"],
                    "from": want.get("prev_from", want["from"]),
                    "to": want.get("prev_to", want["to"]),
                },
            )
            r.need(
                _same(a.get("before"), prev),
                f"answer[{j}] before: chat {a.get('before')!r} != screen {prev!r}",
            )
    for spec in exp.get("figures") or []:
        r.problems += await _figures_check(out, spec, factory, shop_id)
    if "n_answers" in exp:
        r.need(len(answers) == exp["n_answers"], f"{len(answers)} data answers")
    if "n_answers_min" in exp:
        r.need(len(answers) >= exp["n_answers_min"], f"{len(answers)} data answers")
    seller = out.seller_strings()
    blob = "\n".join(seller)
    for w in FORBIDDEN + tuple(exp.get("forbid") or ()):
        r.need(w not in blob, f"forbidden {w!r} in seller text")
    handles = await creator_handles(factory, shop_id)
    leaks = sorted({m for s in seller for m in SNAKE.findall(s) if m not in handles})
    leaks += sorted({m for s in seller for m in INTERNAL_WORDS.findall(s)})
    r.need(not campaign_called_product(out.events), "a campaign called 'sản phẩm'")
    where = [s[:120] for s in seller if any(m in s for m in leaks)][:2]
    r.need(not leaks, f"internal keys in seller text: {leaks} in {where}")
    said = out.seller_strings(restated=False)
    for w in exp.get("require") or []:
        r.need(w in "\n".join(said), f"seller text lacks {w!r}")
    if exp.get("no_numbers"):  # a refusal / an offer states no figure
        nums = [
            s
            for s in said
            if re.search(r"\d[\d.]*\s*(đ|%)|\b\d{2,}\b", s) and not re.search(r"\d\d/\d\d", s)
        ]
        r.need(not nums, f"a figure in a no-number answer: {nums[:3]}")
    if (
        answers
        and out.stop_reasons
        and set(out.stop_reasons) == {"data_answer"}
        and not all(_is_ads_dash(a) for a in answers)
    ):
        # owner #110 rule 2: the period and the data day once, in the answer's top line
        metas = out.of("meta")
        r.need(
            any(re.fullmatch(r"Số liệu đến hết \d\d/\d\d", str(m.get("fresh_vi"))) for m in metas),
            "no top line (meta) with the freshness day",
        )
        r.need(len(metas) <= len(answers), f"{len(metas)} period lines for {len(answers)} answers")
    if "followup" in exp:
        if out.followup is None:
            r.problems.append("no follow-up ran (no needs_choice to answer)")
        else:
            sub = await check(out.followup, case, factory, shop_id, exp["followup"])
            r.problems += [f"followup: {p}" for p in sub]
    if "max_jev_calls" in exp:
        r.need(out.jev_calls <= exp["max_jev_calls"], f"{out.jev_calls} router calls")
    if exp.get("advice"):  # the real advisor's answer: its shape, never a scripted lead's words
        _advice_shape(r, out)
    return r.problems


def figures_of(out: Outcome, frame: str) -> dict[str, Any]:
    """The merged `figures` of `frame` on the data answers (`frames.contract.Step4.figures`)."""
    got: dict[str, Any] = {}
    for e in out.of("data_answer"):
        f = e.get("figures")
        if isinstance(f, dict) and f.get("frame") == frame:
            got.update(f)
    return got


def _at(v: Any, path: str) -> Any:
    for part in path.split("."):
        if isinstance(v, list):
            v = v[int(part)] if part.isdigit() and int(part) < len(v) else None
        elif isinstance(v, dict):
            v = v.get(part)
        else:
            return None
    return v


#: consistency rules a frame's figures must keep (each written once)
def _ads_rule(f: dict[str, Any]) -> list[str]:
    out = []
    for c in f.get("campaigns") or []:
        own, spend, ppo, cpa = (
            c.get("own_orders"),
            c.get("spend"),
            c.get("profit_per_order"),
            (c.get("cpa")),
        )
        if c.get("break_even_cpa") != ppo:
            out.append(f"{c.get('name')}: break-even CPA {c.get('break_even_cpa')} != {ppo}")
        if own and spend is not None and (cpa is None or abs(cpa - spend / own) > 1e-6):
            out.append(f"{c.get('name')}: CPA {cpa} != spend / own orders")
        if own and ppo is not None and cpa is not None:
            want = own * (ppo - cpa)
            if c.get("ads_profit") is None or abs(c["ads_profit"] - want) > 1e-6:
                out.append(f"{c.get('name')}: ads profit {c.get('ads_profit')} != {want}")
        if c.get("roas_own") is not None and spend and c.get("gmv_own") is not None:
            if abs(c["roas_own"] - c["gmv_own"] / spend) > 1e-6:
                out.append(f"{c.get('name')}: own ROAS != own GMV / spend")
    return out


FIGURE_RULES = {"ads": _ads_rule}


async def _figures_check(
    out: Outcome, spec: dict[str, Any], factory: SessionFactory, shop_id: Any
) -> list[str]:
    """`expect.figures`: the frame's figures exist, the named paths are known (never None), each
    `screens` path equals the tab's own figure, and the frame's rules hold."""
    f = figures_of(out, spec["frame"])
    if not f:
        return [f"no figures for frame {spec['frame']!r}"]
    probs = []
    for path in spec.get("not_null") or []:
        if _at(f, path) is None:
            probs.append(f"figures {spec['frame']}.{path} is None")
    for path, screen in (spec.get("screens") or {}).items():
        want = await screen_value(
            factory, shop_id, {"screen": screen, "from": spec["from"], "to": spec["to"]}
        )
        if not _same(_at(f, path), want):
            probs.append(f"figures {spec['frame']}.{path} {_at(f, path)!r} != screen {want!r}")
    for path, want in (spec.get("equals") or {}).items():
        if _at(f, path) != want:
            probs.append(f"figures {spec['frame']}.{path} {_at(f, path)!r} != {want!r}")
    if spec.get("rules", True) and spec["frame"] in FIGURE_RULES:
        probs += [f"figures rule: {p}" for p in FIGURE_RULES[spec["frame"]](f)]
    return probs


ADVICE_TITLE = "Việc nên làm, theo thứ tự ưu tiên"


def _advice_shape(r: Report, out: Outcome) -> None:
    """A lead (the period + data day line, then the advisor's words) and, when the advisor lists
    actions, numbered rows whose lever is one `emit_plan` accepts."""
    from juli_backend.services.analytics_agent import levers

    lead = "".join(e.get("text") or "" for e in out.of("text_delta")).strip()
    r.need(bool(lead), "advice: no lead")
    r.need("Số liệu đến hết" in lead, f"advice: lead lacks the data day: {lead[:80]!r}")
    ok = set(levers.lever_enum(None))
    for sec in (a for a in out.of("data_answer") if a.get("title_vi") == ADVICE_TITLE):
        rows = sec.get("rows") or []
        r.need(bool(rows), "advice: an action section with no rows")
        for n, row in enumerate(rows, 1):
            r.need(
                str(row.get("label_vi") or "").startswith(f"{n}. "),
                f"advice: row {n} label {row.get('label_vi')!r}",
            )
            r.need(row.get("lever") in ok, f"advice: row {n} lever {row.get('lever')!r}")


async def _series_check(
    r: Report, j: int, a: dict[str, Any], want: dict[str, Any], factory: Any, shop_id: Any
) -> None:
    """A daily trend point by point against Tổng quan of that day; a channel split row by row
    against Phân tích's channel cells."""
    src, _, key = want["screen"].partition(".")
    if src == "daily":
        a0, b0 = date.fromisoformat(want["from"]), date.fromisoformat(want["to"])
        days = [a0.fromordinal(d) for d in range(a0.toordinal(), b0.toordinal() + 1)]
        series = a.get("series") or []
        r.need(len(series) == len(days), f"answer[{j}] {len(series)} points for {len(days)} days")
        for d, pt in zip(days, series, strict=False):
            v = await screen_value(
                factory, shop_id, {"screen": key, "from": d.isoformat(), "to": d.isoformat()}
            )
            r.need(
                _same(pt.get("value"), v),
                f"answer[{j}] {d:%d/%m}: chat {pt.get('value')!r} != screen {v!r}",
            )
        return
    view = await screen_value(factory, shop_id, {**want, "screen": f"metric_view.{key}"})
    cells = {c["key"]: c.get("now") for c in (view or {}).get("channels") or []}
    for row in a.get("rows") or []:
        ch = row.get("channel")
        r.need(
            _same(row.get("value"), cells.get(ch)),
            f"answer[{j}] channel {ch}: chat {row.get('value')!r} != screen {cells.get(ch)!r}",
        )


__all__ = ["Outcome", "ask", "check", "load_cases", "screen_value"]


def frame_strings(e: dict[str, Any]) -> list[str]:
    """Every string of a frame event's blocks (title, columns, cells, lines, note)."""
    out: list[str] = []
    for b in e.get("blocks") or []:
        out.append(str(b.get("title") or ""))
        out += [str(c) for c in b.get("columns") or []]
        out += [str(c) for row in b.get("rows") or [] for c in row]
        out += [str(x) for x in b.get("lines") or []]
        if b.get("note"):
            out.append(str(b["note"]))
    return [x for x in out if x]


def campaign_called_product(events: list[dict[str, Any]]) -> list[str]:
    """F3: a campaign's name written after "sản phẩm" in the answer's text."""
    names = {
        str(r.get("label_vi"))
        for e in events
        if e.get("type") == "data_answer" and "chiến dịch" in str(e.get("title_vi", "")).casefold()
        for r in e.get("rows") or []
        if r.get("label_vi")
    }
    text = "\n".join(
        str(e.get("text") or "") for e in events if e.get("type") in ("text_delta", "text_replace")
    ).casefold()
    return [n for n in names if re.search(r"sản phẩm\W{0,3}" + re.escape(n.casefold()[:20]), text)]
