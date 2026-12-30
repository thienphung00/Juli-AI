"""The analytics agent engine: question (or template) -> intent -> Jev routing -> chain or data
answer
-> gated card -> explanation -> a stream of events. Pure read-only (CONTRACT.md `run`).

LLM and Jev only through the ports; data only through `DataPort`; card values only from the
recommendation engine. Nothing is written, nothing persisted.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from collections.abc import AsyncIterator, Callable
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from juli_backend.facts import calendar as sale_calendar
from juli_backend.services.analytics_agent import (
    advisor,
    applies,
    create_card,
    entities,
    explain,
    followup,
    lookup,
    metric_tools,
    now_answers,
    present,
    readable,
    routing,
    summary,
    tool_loop,
    traffic_table,
    weekly,
    windows,
    writer,
)
from juli_backend.services.analytics_agent import cards as cardstage
from juli_backend.services.analytics_agent.cards_service import ServiceCardEngine
from juli_backend.services.analytics_agent.chains import (
    CHAIN_METRIC,
    LEDGER_METRICS,
    ChainResult,
    run_chain,
)
from juli_backend.services.analytics_agent.data_service import ServiceData, SessionFactory
from juli_backend.services.analytics_agent.frames import contract as frames_contract
from juli_backend.services.analytics_agent.frames import writer as frames_writer
from juli_backend.services.analytics_agent.types import (
    TEMPLATE_BY_KEY,
    TEMPLATES,
    AnswerResult,
    AskRequest,
    CardEnginePort,
    DataPort,
    EventSink,
    JevPort,
    LabelTable,
    LLMPort,
    Template,
    Usage,
)
from juli_backend.services.capabilities import (
    Route,
    can,
    platform_name,
    reads_seller_centre,
)
from juli_backend.services.metrics.registry import REASON_ADS_SCOPE_MISSING

VN = ZoneInfo("Asia/Ho_Chi_Minh")
logger = logging.getLogger(__name__)
CHAIN_TIMEOUT_ENV = "JULI_AGENT_CHAIN_TIMEOUT_S"
DEFAULT_CHAIN_TIMEOUT_S = 90.0
#: a chain must end before the run's own 120 s limit, so the answer is `busy`, not a cut-off stream
MAX_CHAIN_TIMEOUT_S = 110.0


def chain_timeout_s() -> float:
    """The chain's time limit: env, default 90 s, capped under the run limit; bad -> default."""
    try:
        value = float(os.environ.get(CHAIN_TIMEOUT_ENV, "").strip())
    except ValueError:
        return DEFAULT_CHAIN_TIMEOUT_S
    return min(value, MAX_CHAIN_TIMEOUT_S) if value > 0 else DEFAULT_CHAIN_TIMEOUT_S


OFFER_VI = (
    "Juli có thể xem số liệu (đơn, GMV, chi phí quảng cáo…), giải thích vì sao một chỉ số đổi, "
    "phân tích tuần hoặc tạo thẻ nháp. Bạn muốn làm gì?"
)
LABELS_FOR_OFFER = {
    "gmv": "GMV",
    "orders": "số đơn",
    "ads_spend": "chi phí quảng cáo",
    "roas": "ROAS",
    "profit": "lợi nhuận",
    "margin": "biên lợi nhuận",
    "views": "lượt xem",
    "ctr": "CTR",
    "ctor": "tỷ lệ chuyển đổi",
    "aov": "AOV",
    "margin_gross": "biên gộp",
    "margin_contribution": "biên đóng góp",
    "cost_offers": "chi phí ưu đãi",
    "cancelled_orders": "đơn hủy sau xác nhận",
}
NO_TIKTOK_CARD_VI = "Chưa có đề xuất cho TikTok"
#: the window a template widens to when its fixed 7 days hold no data (owner #113)
TEMPLATE_WIDER = "last_30d_vs_prev_30d"
#: owner 06/12: a TikTok shop (read through the open API, not Seller Centre) has 3 templates while
#: its profit is "—"; the margin and cost templates are off (not offered, refused when asked)
API_SHOP_TEMPLATE_KEYS = ("improve_gmv", "improve_conversion", "increase_visibility")
#: the one line such a shop gets for advice / weekly analysis / explain / create (no card engine)
API_SHOP_OFFER_VI = (
    "Juli có thể xem số liệu (đơn, GMV, lượt xem, CTR…) và giải thích vì sao một chỉ số đổi. "
    "Bạn muốn làm gì?"
)


def templates_for(platform: str) -> tuple[Template, ...]:
    """The templates a shop of this platform is offered (Seller Centre shops: all five)."""
    if not reads_seller_centre(platform):
        return tuple(t for t in TEMPLATES if t.key in API_SHOP_TEMPLATE_KEYS)
    return TEMPLATES


class _PlatformLLM:
    """A TikTok shop's model port: the system prompts say "TikTok Shop", never "Shopee" (the
    Vietnamese answers the model writes are built from them). A Shopee ask uses the port as it
    is, so its prompts stay byte-identical."""

    def __init__(self, inner: LLMPort, platform_word: str) -> None:
        self._inner, self._word = inner, platform_word

    def _say(self, system: str) -> str:
        return system.replace("Shopee", self._word)

    async def parse(
        self, system: str, tool: dict[str, Any], user: str
    ) -> tuple[dict[str, Any] | None, Usage]:
        return await self._inner.parse(self._say(system), tool, user)

    def stream_text(self, system: str, user: str) -> AsyncIterator[str]:
        return self._inner.stream_text(self._say(system), user)

    async def text(self, system: str, user: str) -> tuple[str, Usage]:
        return await self._inner.text(self._say(system), user)

    async def agent(
        self,
        system: str,
        tools: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        *,
        force_tool: str | None = None,
    ) -> tuple[list[dict[str, Any]], Usage]:
        return await self._inner.agent(self._say(system), tools, messages, force_tool=force_tool)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _Out:
    """Records every event for AnswerResult and forwards it to the sink."""

    def __init__(self, sink: EventSink, result: AnswerResult) -> None:
        self.sink, self.result = sink, result
        #: the period line on screen (#110 rule 2: once, on top; repeated only when it changes)
        self.meta: dict[str, Any] | None = None
        #: the product the intent ran on (resolved), for the follow-up carry (owner D435)
        self.resolved_item: str | None = None

    async def emit(self, event: dict[str, Any]) -> None:
        event = _seller_words(event)
        self.result.events.append(event)
        await self.sink.emit(event)


#: event keys that are not seller text (state, step-4 data, links)
_NOT_SELLER_TEXT = frozenset({"pending", "figures", "link", "routing", "templates", "kept"})


def _seller_words(v: Any) -> Any:
    """Every seller string of an event without "ước tính" (`writer.no_estimate_word`), at the one
    place every event passes; state the next turn reads (`pending`) is left as it is. The event
    itself is returned when nothing changes (callers may still hold it)."""
    if isinstance(v, str):
        return writer.no_estimate_word(v)
    if isinstance(v, dict):
        new = {k: x if k in _NOT_SELLER_TEXT else _seller_words(x) for k, x in v.items()}
        return v if all(new[k] is v[k] for k in v) else new
    if isinstance(v, list):
        items = [_seller_words(x) for x in v]
        return v if all(a is b for a, b in zip(items, v, strict=True)) else items
    return v


class _Held(_Out):
    """One intent's answer: status and text stream through at once; the structured events wait
    and are shaped by the reading rules (`readable.shape`, #110) when the intent ends."""

    def __init__(self, out: _Out) -> None:
        super().__init__(out.sink, out.result)
        self.base = out
        self.held: list[dict[str, Any]] = []
        #: step-4 outputs the frame writer reads besides the events (#128)
        self.tools: dict[str, list[Any]] = {}
        self.drafts: list[dict[str, Any]] = []
        self.chains: list[dict[str, Any]] = []
        #: who wrote the intent's text: the model (checked by the frame) or code (kept)
        self.text_by_model = True

    async def emit(self, event: dict[str, Any]) -> None:
        if event.get("type") in readable.HELD:
            self.held.append(event)
        else:
            await self.base.emit(event)

    async def release(self) -> None:
        shaped, self.base.meta = readable.shape(self.held, self.base.meta)
        self.held = []
        for ev in shaped:
            await self.base.emit(ev)


def _strip_header(text: str) -> str:
    """#110 rule 1: the writer's first line restates the question ("Đang tìm hiểu: …"); the
    answer starts with its answer, so that line goes."""
    head, sep, rest = text.partition("\n")
    if head.strip().startswith(routing.RESTATE_PREFIX.strip()):
        return rest.lstrip("\n") if sep else ""
    return text


async def _latest(data: DataPort, as_of: date) -> date | None:
    """The newest complete day held (the freshness line); calendar windows do not depend on it."""
    return await data.last_complete_day(as_of)


def _platform_has_analytics(platform: str) -> bool:
    return can(platform, "read_shop_totals").route != Route.none


#: money metrics that need the shop's ads spend (profit, the margins, the break-even ROAS)
ADS_DEPENDENT_METRICS = frozenset(
    {
        "profit",
        "margin",
        "roas_break_even",
        "cost_ratio",
        "ads_spend",
        "roas",
        "product_profit",
        "ads_gmv",
        "ads_unattributed",
        "ads_no_order_days",
        "other_marketing",
        "cost_total",
        "cost_ads",
        "cost_affiliate",
        "cost_offers",
    }
)
#: entities whose figures are the ads' own (no TikTok source: one line, nothing is read)
ADS_ENTITIES = frozenset({"campaign", "ads_total", "ad_line", "product_loss"})
#: kept-result metrics (`followup.keep`) that are ads-dependent money
#: (the registry's ads-dependent keys, plus the kept vocabulary's own words for the same money)
_KEPT_ADS_METRICS = ADS_DEPENDENT_METRICS | frozenset(
    {"break_even", "spend", "profit_per_order", "cpa"}
)
#: metrics no chain explains (Tổng quan's profit ladder + cancelled orders): a "why" about one
#: says so and gives its own figure; the GMV analysis under its name is another metric's answer
#: (D432)
NO_CHAIN_METRICS = LEDGER_METRICS


def no_why_vi(label: str) -> str:
    return f"Juli chưa giải thích được vì sao {label} thay đổi; đây là số của kỳ này."


#: chains whose figures are ads-dependent money whatever metric the router named (the chain's
#: metric can be rewritten after the gate: it is checked again on the executed chain)
ADS_CHAINS = frozenset({"profit_change", "cost_change", "ads_change"})


def _requested_ranges(
    intent: dict[str, Any],
    dec: dict[str, Any],
    as_of: date,
    latest: date | None,
) -> list[tuple[date, date]]:
    """The periods a metric answer reads: the current window and the one it is compared with."""
    preset = str(dec.get("window") or "last_30d_vs_prev_30d")
    w = windows.build_windows(
        preset,
        windows.anchor_for(preset, as_of, latest or as_of),
        sale_aware=True,
        **_window_args(intent, dec),
    )
    if latest is not None and w.cur[0] <= latest:
        w = windows.clip_to_freshness(w, latest)
    return [w.cur, *([w.prev] if w.prev else [])]


async def _tiktok_profit_gated(
    platform: str,
    metric: str,
    data: DataPort,
    ranges: list[tuple[date, date]],
) -> bool:
    """Owner W3-Q5 = a: a TikTok shop's profit, margins, ROI, break-even ROAS, ads and total cost
    are "—" (reason `ads_scope_missing`) unless its ads spend is known on EVERY day of the
    requested periods; never a before-ads number under the profit label."""
    if reads_seller_centre(platform) or metric not in ADS_DEPENDENT_METRICS:
        return False
    for a, b in ranges:
        if not await data.ads_known(a, b):
            return True
    return False


def _ads_dash(labels: Any, metric: str) -> dict[str, Any]:
    """The one answer an ads-dependent metric gets on a TikTok shop without ads spend: a dash."""
    return {
        "type": "data_answer",
        "kind": "metric_total",
        "title_vi": labels.metric(metric),
        "value": "—",
        "value_raw": None,
        "reason_code": REASON_ADS_SCOPE_MISSING,
        "stop": "data_answer",
    }


def _kept_has_ads_money(platform: str, kept: dict[str, Any]) -> bool:
    """A TikTok shop's follow-up never reads profit / ads figures out of a kept result: it is
    asked afresh, where the ads gate decides (C2)."""
    kept_metrics = set(kept.get("metrics") or [])
    return not reads_seller_centre(platform) and bool(_KEPT_ADS_METRICS & kept_metrics)


def _card_only(platform: str, intent: dict[str, Any]) -> bool:
    """A TikTok intent that is advice, a plan, a card request or a card explanation: refused by
    code, so the Jev router is not asked (`routing.decide` ignores its answers for these)."""
    return not reads_seller_centre(platform) and (
        intent.get("question_type") in ("create_card", "explain_card")
        or routing.wants_advice(intent)
    )


def _window_args(intent: dict[str, Any], dec: dict[str, Any]) -> dict[str, Any]:
    kw: dict[str, Any] = {}
    if intent.get("explicit_from") and intent.get("explicit_to"):
        try:
            kw["explicit"] = (
                date.fromisoformat(intent["explicit_from"]),
                date.fromisoformat(intent["explicit_to"]),
            )
        except ValueError:
            pass
    if intent.get("named_month") and dec.get("window") == "named_month_vs_previous":
        kw["named_month"] = intent["named_month"]
    if dec.get("window") == windows.LAST_N and (n := windows.last_n_of(intent.get("time_phrase"))):
        kw["n_days"] = n
    return kw


def _other_platform(intent: dict[str, Any], platform: str) -> str | None:
    s = f"{intent.get('source_phrase') or ''} {intent.get('metric_phrase') or ''}".lower()
    for p in ("tiktok", "shopee"):
        if p != platform and p in s:
            return p
    return None


async def _refresh_sale_calendar(read_session_factory: SessionFactory | None) -> None:
    """R1-S1: the ``sale_calendar`` rows this ask's sale days come from (one read per process and
    refresh window). A failed read leaves the last rows read (or the base rules): an ask never
    fails over the calendar; the error type is logged."""
    if read_session_factory is None:
        return
    await sale_calendar.refresh_or_base_from(read_session_factory)


async def run(
    req: AskRequest,
    *,
    read_session_factory: SessionFactory | None = None,
    llm: LLMPort,
    jev: JevPort,
    sink: EventSink,
    labels: LabelTable,
    data: DataPort | None = None,
    card_engine: CardEnginePort | None = None,
    now: Callable[[], datetime] | None = None,
    max_intents: int | None = None,
) -> AnswerResult:
    """Run one ask. `data` / `card_engine` default to the service-backed adapters over
    `read_session_factory`."""
    t0 = time.monotonic()
    llm = _PlatformLLM(llm, platform_name(req.platform))  # "Shopee" -> "Shopee": unchanged
    result = AnswerResult()
    out = _Out(sink, result)
    clock = now or (lambda: datetime.now(VN))
    # the service-backed data reads the calendar too; an injected port brings its own world
    calendar_factory = read_session_factory if data is None else None
    if data is None:
        assert read_session_factory is not None, "read_session_factory or data is required"
        data = ServiceData(read_session_factory, req.shop_id, platform=req.platform, now=clock)
        # F5 (owner #288): old data is judged on the real clock, as the builder judges it
        card_engine = card_engine or ServiceCardEngine(read_session_factory, req.shop_id, now=clock)
    as_of = req.as_of or (clock().date() - timedelta(days=1))
    try:
        await out.emit(present.status("thinking"))
        await _refresh_sale_calendar(calendar_factory)
        if tool_loop.enabled() and req.text and not (req.template or req.choice):
            # G3: the tool-loop Chat, behind a switch that is OFF by default
            latest = await _latest(data, as_of) if _platform_has_analytics(req.platform) else None
            reader = metric_tools.DataPortReader(data, req.platform)
            await tool_loop.run_chat(
                req.text,
                data=data,
                llm=llm,
                emit=out.emit,
                result=result,
                as_of=as_of,
                latest=latest,
                reader=reader,
            )
        else:
            await _run(req, out, result, data, card_engine, llm, jev, labels, as_of, max_intents)
    except TimeoutError:
        await out.emit({"type": "error", "code": "busy"})
        result.stop_reasons.append("error")
    except Exception:  # the seller sees "Juli đang gặp sự cố"; T3 logs the cause
        await out.emit({"type": "error", "code": "failed"})
        result.stop_reasons.append("error")
        raise
    finally:
        await out.emit(
            {
                "type": "done",
                "stop_reasons": result.stop_reasons,
                "cost_usd": round(result.cost_usd, 6),
                "ms": int((time.monotonic() - t0) * 1000),
                "routing": result.routing,
            }
        )
    return result


async def _unsupported(
    out: _Out,
    result: AnswerResult,
    platform: str,
    switch: str | None = None,
    *,
    text: str | None = None,
    intent: dict[str, Any] | None = None,
    restated: str | None = None,
) -> None:
    """J11: nothing fits -> Juli offers the closest thing it can do, or asks ONE question; never a
    number. The unmet request is logged (hash, restatement, parser output) in the run's routing."""
    metric = routing.metric_from_phrase((intent or {}).get("metric_phrase"))
    if not reads_seller_centre(platform) and metric in ADS_DEPENDENT_METRICS:
        metric = None  # never offer a number the shop cannot have
    offer = (
        f"Juli có thể cho bạn xem {LABELS_FOR_OFFER.get(metric, metric)} theo kỳ bạn chọn. "
        "Bạn muốn xem kỳ nào?"
        if metric
        else (OFFER_VI if reads_seller_centre(platform) else API_SHOP_OFFER_VI)
    )
    ev: dict[str, Any] = {
        "type": "unsupported",
        "text_vi": offer,
        "templates": [t.key for t in templates_for(platform)],
    }
    if switch:
        ev["switch_platform"] = switch
    await out.emit(ev)
    result.stop_reasons.append("unsupported")
    digest = hashlib.sha256((text or "").encode()).hexdigest()[:16]
    parsed = {k: v for k, v in (intent or {}).items() if k not in ("raw_text", "msg_text")}
    result.routing.append(
        {"step": "unmet_request", "text_hash": digest, "restated": restated, "parsed": parsed}
    )
    logger.info("juli_unmet_request", extra={"text_hash": digest, "restated": restated})


async def _run(
    req: AskRequest,
    out: _Out,
    result: AnswerResult,
    data: DataPort,
    engine: CardEnginePort | None,
    llm: LLMPort,
    jev: JevPort,
    labels: LabelTable,
    as_of: date,
    max_intents: int | None,
) -> None:
    template: Template | None = TEMPLATE_BY_KEY.get(req.template) if req.template else None
    # The window the seller sees is the window that runs (B2): one anchor per ask, kept in
    # `pending` across a clarifying choice.
    pinned = (req.pending or {}).get("anchor") if req.choice else None
    if pinned:
        as_of = date.fromisoformat(pinned)
    if template is not None and template.key not in {t.key for t in templates_for(req.platform)}:
        template = None  # a template this platform does not have: refused before any model call
    if req.template and template is None:
        await _unsupported(out, result, req.platform)
        return
    latest = await _latest(data, as_of) if _platform_has_analytics(req.platform) else None
    blocks: list[tuple[dict[str, Any], dict[str, Any]]] = []  # (intent, decision)
    more: list[dict[str, Any]] = []
    if template:
        restated = routing.RESTATE_PREFIX + template.label_vi
        blocks.append(
            (
                {},
                {
                    "outcome": "go",
                    "mode": "why",
                    "chain": template.chain,
                    "metric": template.metric,
                    "window": template.window,
                    "scope": "shop",
                },
            )
        )
    elif req.choice and req.pending:
        restated = req.pending.get("restated") or routing.RESTATE_PREFIX
        if (req.pending.get("dec") or {}).get("mode") == "create":  # J10: a slot answer
            filled = create_card.fill(req.pending["intent"], str(req.choice.get("value") or ""))
            blocks.append((filled, {"outcome": "go", "mode": "create"}))
        else:
            dec = routing.resume(req.pending, req.choice, req.text, as_of)
            intent = req.pending["intent"]
            if req.choice.get("item") == "window" and req.choice.get("value") == "other":
                typed = routing.other_period(req.text, as_of)
                if typed is not None:  # the typed period; the ask and other slots stay
                    # the typed period wins over dates the saved ask carried
                    intent = {**intent, **typed[1], "explicit_from": None, "explicit_to": None}
            blocks.append((intent, dec))
        # the intents queued behind the one that asked: every intent gets its answer (B4)
        blocks.extend((i, d) for i, d in req.pending.get("rest") or [])
        more = req.pending.get("more") or []
    else:
        parsed, usage = await routing.parse_intents(llm, req.text or "", as_of)
        result.cost_usd += usage.cost_usd
        if parsed is None:  # parse failed twice: template buttons (J11)
            await _unsupported(out, result, req.platform, text=req.text)
            return
        restated = parsed["restated"]
        if (
            req.previous
            and (pick := followup.classify(req.text or "", parsed, req.previous))
            and not _kept_has_ads_money(req.platform, pick.kept)
        ):
            got = followup.answer(req.text or "", pick.kept)
            if got is not None:  # #136: 1-3 sentences from the kept result, no re-run, no frame
                await out.emit({"type": "restated", "text_vi": restated})
                for ev in got:
                    await out.emit(ev)
                await out.emit({"type": followup.KEPT_EVENT, "kept": pick.kept})
                result.stop_reasons.append(followup.STOP)
                result.routing.append(
                    {"step": "follow_up", "reason": pick.reason, "of": pick.kept.get("question")}
                )
                return
        if len(parsed["intents"]) == 1 and (
            split := routing.split_asks(parsed["intents"][0], req.text or "")
        ):  # a chain of asks the parser merged: one intent per ask (the cap below holds)
            parsed["intents"] = split
        intents = parsed["intents"][: max_intents or routing.MAX_INTENTS]
        if len(parsed["intents"]) == 1:  # the seller's own words, for entity / decline words
            intents[0]["raw_text"] = req.text or ""
            if applies.scope_of(intents[0]) == "shop" and (
                named := await routing.product_in_text(data, intents[0])
            ):  # a product in the seller's words, in no slot: it scopes the figure
                intents[0]["product_phrase"] = named
        else:  # several intents: the whole message is context only (routing.entity_kind)
            for i in intents:
                i["msg_text"] = req.text or ""
        for i in intents:  # "tháng 10 và tháng 11": both months, kept through the routing
            if not i.get("named_month") and not (i.get("explicit_from") and i.get("explicit_to")):
                said = f"{i.get('time_phrase') or ''} {i.get('raw_text') or ''}"
                if two := windows.named_months_of(said, as_of):
                    i["named_month"] = ",".join(two)
        carried = followup.carry_into(req.text or "", intents, req.previous)
        more = parsed["more"] + parsed["intents"][max_intents or routing.MAX_INTENTS :]
        # owner #115: a pairing the capability table does not have is refused before routing
        refused = {id(i): r for i in intents if (r := applies.refusal(i, labels)) is not None}
        asked = [i for i in intents if id(i) not in refused and not _card_only(req.platform, i)]
        # one Jev routing request per intent, in parallel
        replies = iter(await asyncio.gather(*(routing.route(jev, i) for i in asked)))
        for intent in intents:
            if (no := refused.get(id(intent))) is not None:
                result.routing.append(
                    {"intent": routing.jev_state(intent)["intent"], "outcome": applies.STOP}
                )
                blocks.append((intent, {"outcome": applies.STOP, "refusal": no}))
                continue
            if _card_only(req.platform, intent):
                answers: dict[str, dict[str, Any]] = {}
                u = Usage()
            else:
                answers, u = next(replies)
            result.cost_usd += u.cost_usd
            dec = followup.carry_dec(routing.decide(intent, answers), carried)
            result.routing.append(
                {
                    "intent": routing.jev_state(intent)["intent"],
                    "checks": dec["checks"],
                    "outcome": dec["outcome"],
                    "answers": answers,
                }
            )
            blocks.append((intent, dec))
    await out.emit({"type": "restated", "text_vi": restated})
    total = len(blocks)
    carry: dict[str, Any] = {}  # what one intent hands to the next (the top decliner)
    for idx, (intent, dec) in enumerate(blocks, 1):
        if total > 1:
            await out.emit(
                {
                    "type": "intent_block",
                    "index": idx,
                    "total": total,
                    # Vietnamese always: the parsed intent is English (metric_phrase too)
                    "title_vi": f"Câu {idx}/{total}"
                    + (f" · {labels.metric(str(dec['metric']))}" if dec.get("metric") else ""),
                }
            )
        if dec["outcome"] == applies.STOP:  # one line + what applies (owner #115)
            for ev in applies.events(dec["refusal"]):
                await out.emit(ev)
            result.stop_reasons.append(applies.STOP)
            continue
        if dec["outcome"] == "unsupported":
            await _unsupported(
                out,
                result,
                req.platform,
                _other_platform(intent, req.platform),
                text=req.text,
                intent=intent,
                restated=restated,
            )
            continue
        if (  # owner #113: no period resolved is asked, never the 7-day default
            dec.get("outcome") == "go"
            and dec.get("mode", "why") in ("why", "lookup")
            and dec.get("lookup") not in routing.NOW_LOOKUPS  # stock / market price: a now-figure
            and not dec.get("window")
        ):
            dec = {
                **dec,
                "outcome": "needs_choice",
                "remaining": [("window", list(windows.ASK_PERIODS))],
            }
        if windows.this_period_empty(str(dec.get("window")), as_of) and not (
            intent.get("explicit_from") and intent.get("explicit_to")
        ):  # Monday: no complete day this week; offer last week, never a one-day window
            month = dec.get("window") == "mtd_vs_same_days_last_month"
            dec = {
                **dec,
                "outcome": "needs_choice",
                "remaining": [
                    (
                        "window",
                        [
                            "last_month_vs_month_before"
                            if month
                            else "last_full_week_vs_week_before"
                        ],
                    )
                ],
            }
            no_day = routing.NO_FULL_MONTH_DAY_VI if month else routing.NO_FULL_DAY_VI
        else:
            no_day = ""
        if dec["outcome"] == "needs_choice":
            ev = routing.needs_choice_event(
                dec, intent, labels, as_of, dec.get("turns", 0), latest=latest
            )
            if no_day:
                ev["question_vi"] = no_day
            ev["pending"]["anchor"] = as_of.isoformat()
            ev["pending"]["restated"] = restated
            ev["pending"]["more"] = more
            ev["pending"]["rest"] = [
                [i, {k: v for k, v in d.items() if k != "checks"}] for i, d in blocks[idx:]
            ]
            await out.emit(ev)
            result.stop_reasons.append("needs_choice")
            return  # one unclear item at a time; the tap resumes from pending
        follow_why = (
            dec.get("mode") == "why" and not dec.get("item_id") and not intent.get("product_phrase")
        )
        if follow_why and carry.get("no_decliner"):
            continue  # no product lost orders: there is nothing to explain
        if follow_why and carry.get("top_decliner"):
            # "…and why": explain the product the ranking just found, not the whole shop
            if carry.get("why_done"):
                continue  # the ranking intent already asked why (asks_why): once is enough
            dec = {**dec, "item_id": carry["top_decliner"], "scope": "product"}
            if carry.get("decline_metric") == "orders":  # why its ORDERS fell, never its GMV
                dec |= {"chain": "orders_change", "metric": "orders"}
        await _answer(
            req,
            out,
            result,
            data,
            engine,
            llm,
            jev,
            labels,
            as_of,
            intent,
            dec,
            restated,
            template,
            carry,
            latest=latest,
        )
        if (
            intent.get("asks_why")
            and dec.get("mode") == "lookup"
            and dec.get("lookup") in routing.LIST_LOOKUPS
            and carry.get("top_item")
        ):  # "…and why" in one intent: the why chain on the top item, added by code
            orders = carry.get("decline_metric") == "orders"
            why = {
                "outcome": "go",
                "mode": "why",
                "chain": "orders_change" if orders else "gmv_change",
                "metric": "orders" if orders else "gmv",
                "window": dec.get("window"),
                "scope": "product",
                "item_id": carry["top_item"],
            }
            carry["why_done"] = True
            await _answer(
                req,
                out,
                result,
                data,
                engine,
                llm,
                jev,
                labels,
                as_of,
                {**intent, "question_type": "why_changed", "product_phrase": None},
                why,
                restated,
                template,
                carry,
                latest=latest,
            )
    if more:
        await out.emit(
            {
                "type": "more",
                "items": [_more_item(i, labels) for i in more],
            }
        )
    elif total == 1 and (steps := readable.next_steps(result.events)):
        await out.emit({"type": "more", "items": steps})  # #110 rule 8: next steps as buttons


async def _traffic_answer(
    out: _Out,
    result: AnswerResult,
    data: DataPort,
    jev: JevPort,
    labels: LabelTable,
    intent: dict[str, Any],
    dec: dict[str, Any],
    as_of: date,
    latest: date | None,
    restated: str,
) -> None:
    """B10: the traffic set of the named products over any window (`traffic_table`), by code."""
    await out.emit(present.status("checking_data"))
    got = await traffic_table.run(data, jev, labels, intent, dec, as_of, latest)
    if got.choice is not None:
        opts = got.choice["options"]
        await out.emit(
            {
                "type": "needs_choice",
                "item": "product",
                "question_vi": routing.QUESTION_VI["product"],
                "options": opts,
                "pending": {
                    "intent": intent,
                    "dec": {
                        k: v
                        for k, v in got.choice["dec"].items()
                        if k not in ("remaining", "outcome")
                    },
                    "remaining": [["product", [o["value"] for o in opts]]],
                    "turns": dec.get("turns", 0),
                    "restated": restated,
                    "anchor": as_of.isoformat(),
                },
            }
        )
        result.stop_reasons.append("needs_choice")
        return
    for ev in got.events:
        await out.emit(ev)
    result.stop_reasons.append(got.stop)


def _month_not_started(intent: dict[str, Any], dec: dict[str, Any], as_of: date) -> str | None:
    """ "mm/yyyy" when the seller named a month whose first day is after the newest data day."""
    if dec.get("window") != "named_month_vs_previous" or not intent.get("named_month"):
        return None
    months = windows.split_months(str(intent["named_month"]))
    if not months:
        return None
    y, m = months[-1]
    first = date(y, m, 1)
    return f"{m}/{y}" if first > as_of else None


def _more_item(intent: dict[str, Any], labels: LabelTable) -> dict[str, str]:
    """One "more" button in Vietnamese: the metric's own label and the period the seller named;
    the text is what the tap asks (never the parser's English phrase)."""
    metric = routing.named_metric_of(intent)
    label = labels.metric(metric) if metric else "Câu hỏi tiếp"
    period = windows.PERIOD_VI.get(windows.window_from_phrase(intent.get("time_phrase")) or "")
    period = period.lower() if period else None
    text = f"{label} {period}" if metric and period else (label if metric else "")
    return {"label_vi": label, "text": text}


async def _answer(
    req: AskRequest,
    out: _Out,
    result: AnswerResult,
    data: DataPort,
    engine: CardEnginePort | None,
    llm: LLMPort,
    jev: JevPort,
    labels: LabelTable,
    as_of: date,
    intent: dict[str, Any],
    dec: dict[str, Any],
    restated: str,
    template: Template | None,
    carry: dict[str, Any] | None = None,
    latest: date | None = None,
) -> None:
    """One intent's answer, then (J-H1) a written summary of its structured events. The chain path
    writes its own explanation; a text stream already present means nothing is added."""
    mark, cards_mark = len(result.events), len(result.cards)
    stops = len(result.stop_reasons)
    held = _Held(out)
    try:
        await _answer_inner(
            req, held, result, data, engine, llm, jev, labels, as_of, intent, dec, restated,
            template, carry, latest,
        )  # fmt: skip
    finally:
        await held.release()
    new = result.events[mark:]
    if not any(e.get("type") in ("text_delta", "text_replace") for e in new):
        meta = await summary.write_summary(
            llm,
            lambda t: out.emit({"type": "text_delta", "text": t}),
            lambda t: out.emit({"type": "text_replace", "text": t}),
            new,
            fresh_vi=f"Số liệu đến hết {latest:%d/%m}" if latest else None,
        )
        if meta is not None:
            held.text_by_model = not meta["template"]
            result.routing.append(
                {"step": "summary", "template": meta["template"], "issues": meta["issues"]}
            )
    # owner D435: the product and period this answer ran on, for a "còn …" follow-up (before the
    # frame's own kept result, which stays the intent's last `kept` event)
    carry = followup.carry_of(intent, dec, held.resolved_item, result.stop_reasons[stops:])
    if carry is not None:
        await out.emit({"type": followup.KEPT_EVENT, "kept": carry})
    await _frame(out, result, llm, req, dec, held, mark, cards_mark, labels, restated)


def _intent_text(events: list[dict[str, Any]]) -> str:
    text = ""
    for e in events:
        if e.get("type") == "text_delta":
            text += e.get("text") or ""
        elif e.get("type") == "text_replace":
            text = e.get("text") or ""
    return text


async def _frame(
    out: _Out,
    result: AnswerResult,
    llm: LLMPort,
    req: AskRequest,
    dec: dict[str, Any],
    held: _Held,
    mark: int,
    cards_mark: int,
    labels: LabelTable,
    restated: str,
) -> None:
    """Step 5 (owner #128): the frame reads this intent's step-4 record only, lays it out and
    checks the model's sentences; a rejected sentence is dropped, the frame stays."""
    new = result.events[mark:]
    rec = frames_contract.Step4(
        events=[e for e in new if e.get("type") not in ("text_delta", "text_replace")],
        cards=result.cards[cards_mark:],
        tools=held.tools,
        drafts=held.drafts,
        decision={k: v for k, v in dec.items() if k != "checks"},
        chains=held.chains,
        labels=labels,
        question=req.text or restated,
    )
    text = _intent_text(new)
    try:
        s5 = await frames_writer.step5(rec, llm, text=text, text_by_model=held.text_by_model)
    except Exception:  # the frame never breaks an answer: today's text stays
        logger.exception("juli_frame_failed")
        return
    result.cost_usd += s5.meta.get("cost_usd", 0.0)
    if s5.event is None:
        return
    if s5.replace is not None:
        await out.emit({"type": "text_replace", "text": s5.replace})
    await out.emit(s5.event)
    # owner #136/#138: the result's key + the figures the frame showed, kept with the answer
    kept = followup.keep(rec, s5.event, s5.replace if s5.replace is not None else text)
    if kept is not None:
        await out.emit({"type": followup.KEPT_EVENT, "kept": kept})
    result.routing.append(
        {
            "step": "frame",
            "frame": s5.meta.get("frame"),
            "blocks": s5.meta.get("blocks"),
            "rejected": s5.meta.get("rejected"),
        }
    )


async def _answer_inner(
    req: AskRequest,
    out: _Out,
    result: AnswerResult,
    data: DataPort,
    engine: CardEnginePort | None,
    llm: LLMPort,
    jev: JevPort,
    labels: LabelTable,
    as_of: date,
    intent: dict[str, Any],
    dec: dict[str, Any],
    restated: str,
    template: Template | None,
    carry: dict[str, Any] | None = None,
    latest: date | None = None,
) -> None:
    mode = dec.get("mode", "why")
    card_modes = ("explain", "create", "advise", "analysis")
    if not reads_seller_centre(req.platform) and mode in card_modes:
        # a TikTok shop: no card engine, and advice / the weekly analysis / a stored card all
        # carry profit: one line, no draft, no profit (C2, C5)
        await out.emit(
            {
                "type": "label",
                "stop_reason": "data_missing",
                "text_vi": NO_TIKTOK_CARD_VI,
                "detail_vi": None,
            }
        )
        result.stop_reasons.append("data_missing")
        return
    if dec.get("lookup") == "market_price" and not reads_seller_centre(req.platform):
        # B2: the market read is Shopee's (public search page 1): one line, no number
        await out.emit(
            {
                "type": "label",
                "stop_reason": "data_missing",
                "text_vi": now_answers.NO_MARKET_VI,
                "detail_vi": None,
            }
        )
        result.stop_reasons.append("data_missing")
        return
    if mode == "explain":  # T4: explain one stored card (explain.py)
        await out.emit(present.status("checking_data"))
        text = intent.get("raw_text") or intent.get("msg_text") or req.text
        stop, cost = await explain.run_explain(
            text=text, open_card=req.open_card, engine=engine, llm=llm, emit=out.emit
        )
        result.cost_usd += cost
        result.stop_reasons.append(stop)
        return
    if mode == "create":  # J10: a Juli DRAFT card from a free request (never sent)
        await out.emit(present.status("checking_data"))
        outcome = cardstage.CardOutcome()
        what = await create_card.run_create(
            intent=intent,
            data=data,
            engine=engine if reads_seller_centre(req.platform) else None,
            jev=jev,
            labels=labels,
            as_of=as_of,
            restated=restated,
            emit=out.emit,
            out_cards=outcome,
        )
        result.cost_usd += outcome.cost_usd
        for a in outcome.accepted:
            result.cards.append(
                {
                    "draft_ref": a["ref"],
                    "kind": a["kind"],
                    "item_id": a["item_id"],
                    "recommended": a["recommended"],
                    "engine_card": a["engine_card"],
                }
            )
        result.stop_reasons.append("needs_choice" if what == "asked" else "data_answer")
        return
    if mode == "advise":  # J1-J5: the LLM advises over the shop's data; code checks the answer
        if _platform_has_analytics(req.platform) and engine is not None:
            await out.emit(present.status("checking_data"))
            budget = advisor.Budget(cap=advisor.cost_cap_usd(), cost=result.cost_usd)
            before = result.cost_usd
            try:
                advice = await advisor.run_advice(
                    llm, data, engine, jev, labels, as_of, req.text or restated,
                    str(dec.get("goal") or "none"), budget,
                )  # fmt: skip
            except advisor.AdviceAborted as exc:  # cap / LLM error / no plan: today's sections
                result.cost_usd = max(result.cost_usd, budget.cost)
                result.routing.append(
                    {"step": "advise_fallback", "reason": exc.reason, "detail": exc.detail[:300]}
                )
                logger.info("juli_advise_fallback", extra={"reason": exc.reason})
            else:
                result.cost_usd = max(result.cost_usd, budget.cost)
                result.routing.append(
                    {
                        "step": "advise",
                        "turns": advice.turns,
                        "tools": advice.tools,
                        "dropped": advice.dropped,
                        "drafts": advice.drafts,
                        "cost_usd": round(budget.cost - before, 6),
                    }
                )
                if isinstance(out, _Held):
                    out.tools, out.drafts, out.text_by_model = advice.results, advice.drafts, False
                for ev in advice.events:
                    await out.emit(ev)
                for a in advice.accepted:
                    result.cards.append(
                        {
                            "draft_ref": a["ref"],
                            "kind": a["kind"],
                            "item_id": a["item_id"],
                            "recommended": a["recommended"],
                            "engine_card": a["engine_card"],
                        }
                    )
                await out.emit({"type": "text_delta", "text": advice.lead})
                result.stop_reasons.append("data_answer")
                return
        mode = "analysis"
    if mode == "analysis":  # J8: the weekly analysis, composed by code (no template, no writer)
        no_data = {
            "type": "label",
            "stop_reason": "data_missing",
            "text_vi": "Thiếu dữ liệu",
            "detail_vi": None,
        }
        await out.emit(present.status("checking_data"))
        events, outcome = (
            await weekly.run_weekly(data, engine, jev, labels, as_of)
            if _platform_has_analytics(req.platform)
            else ([], cardstage.CardOutcome())
        )
        result.cost_usd += outcome.cost_usd
        if not events:
            await out.emit(no_data)
            result.stop_reasons.append("data_missing")
            return
        for ev in events:
            await out.emit(ev)
        for a in outcome.accepted:
            result.cards.append(
                {
                    "draft_ref": a["ref"],
                    "kind": a["kind"],
                    "item_id": a["item_id"],
                    "recommended": a["recommended"],
                    "engine_card": a["engine_card"],
                }
            )
        result.stop_reasons.append("data_answer")
        return
    preset = dec.get("window") or "last_30d_vs_prev_30d"  # guarded: asked before this point
    month = _month_not_started(intent, dec, as_of)
    if month:  # "tháng 11" asked in October: never the month before's figure under its name
        fresh = f" (số liệu đến hết {latest or as_of:%d/%m})"
        await out.emit(
            {
                "type": "label",
                "stop_reason": "data_missing",
                "text_vi": f"Tháng {month} chưa bắt đầu{fresh}.",
                "detail_vi": None,
            }
        )
        result.stop_reasons.append("data_missing")
        return
    if not reads_seller_centre(req.platform):
        gate_metric = dec.get("metric") or lookup.default_metric(dec.get("chain"))
        ranges = _requested_ranges(intent, dec, as_of, latest)
        if routing.entity_kind(intent) in ADS_ENTITIES:  # the ads' own rows: no TikTok source
            await out.emit(
                {
                    "type": "label",
                    "stop_reason": "data_missing",
                    "text_vi": entities.NO_DATA_VI,
                    "detail_vi": None,
                }
            )
            result.stop_reasons.append("data_missing")
            return
        if await _tiktok_profit_gated(req.platform, gate_metric, data, ranges):
            # W3-Q5: profit, margins, ROI, ads and total cost are "—" until the ads spend is
            # known on every day of the period; nothing is read, no product is resolved
            await out.emit(_ads_dash(labels, gate_metric))
            result.stop_reasons.append("data_answer")
            return
    if dec.get("lookup") == "traffic_table" and _platform_has_analytics(req.platform):
        await _traffic_answer(out, result, data, jev, labels, intent, dec, as_of, latest, restated)
        return
    item_id: str | None = dec.get("item_id")
    # a named product keeps an affiliate question at product scope (D677), never the shop's
    product_scope = dec.get("scope") == "product" or (
        dec.get("scope") is None
        and routing.entity_kind(intent) == "affiliate"
        and routing.names_product(intent)
    )
    if product_scope and not item_id and intent.get("product_phrase"):
        prod, u = await routing.resolve_product(data, jev, intent)
        result.cost_usd += u.cost_usd
        if prod["status"] == "found":
            item_id = prod["item_id"]
        else:
            opts = [
                {"label_vi": o["name"] or o["item_id"], "value": o["item_id"]}
                for o in prod.get("options", [])
            ]
            await out.emit(
                {
                    "type": "needs_choice",
                    "item": "product",
                    "question_vi": routing.QUESTION_VI["product"],
                    "options": opts,
                    "pending": {
                        "intent": intent,
                        "dec": {k: v for k, v in dec.items() if k not in ("remaining", "outcome")},
                        "remaining": [["product", [o["value"] for o in opts]]],
                        "turns": dec.get("turns", 0),
                        "restated": restated,
                        "anchor": as_of.isoformat(),
                    },
                }
            )
            result.stop_reasons.append("needs_choice")
            return
    out.resolved_item = item_id if product_scope else None
    if dec.get("lookup") in routing.NOW_LOOKUPS:  # B2: stock / market price, by code, no card
        await out.emit(present.status("checking_data"))
        if dec["lookup"] == "stock":
            now_events = await now_answers.stock_answer(data, item_id, latest or as_of)
        elif dec["lookup"] == "freshness":
            now_events = now_answers.freshness_answer(latest)
        elif dec["lookup"] == "open_cards":
            now_events = now_answers.open_cards_answer(
                await data.open_cards(), labels, latest or as_of
            )
        elif dec["lookup"] == "plan_month":
            now_events = now_answers.plan_month_answer(
                await data.plan_month(), routing.forecast_asked(intent), latest or as_of
            )
        elif dec["lookup"] == "rising_keywords":
            now_events = await now_answers.keywords_answer(
                await data.sc_keywords(), routing.keyword_text(intent), latest or as_of
            )
        else:
            now_events = await now_answers.market_answer(data, item_id, None, latest or as_of)
        for ev in now_events:
            await out.emit(ev)
        result.stop_reasons.append(
            "data_answer" if now_events[0]["type"] == "data_answer" else "data_missing"
        )
        return
    if not _platform_has_analytics(req.platform):  # TikTok before P101 W3 (U12)
        await out.emit(
            {
                "type": "label",
                "stop_reason": "data_missing",
                "text_vi": "Thiếu dữ liệu",
                "detail_vi": None,
            }
        )
        await out.emit({"type": "no_card", "reason_vi": NO_TIKTOK_CARD_VI})
        result.stop_reasons.append("data_missing")
        return
    await out.emit(present.status("checking_data"))
    kw = _window_args(intent, dec)
    entity = routing.entity_kind(intent)
    prod_money = bool(
        item_id
        and dec.get("metric") in ("profit", "margin", "ads_spend", "roas", "roas_break_even")
    )
    if entity or prod_money:  # Q17: the entity's own rows, or "Juli chưa có số liệu này"
        names = await data.item_names([item_id]) if item_id else {}
        answers = await entities.run_entity(
            entity,
            data,
            intent,
            dec.get("metric"),
            preset,
            as_of,
            item_id=item_id,
            item_name=names.get(item_id) if item_id else None,
            figure_only=mode == "lookup" and dec.get("lookup") in (None, "metric_total"),
            **kw,
        )
        if not answers:
            await out.emit(
                {
                    "type": "label",
                    "stop_reason": "data_missing",
                    "text_vi": entities.NO_DATA_VI,
                    "detail_vi": None,
                }
            )
            result.stop_reasons.append("data_missing")
            return
        for a in answers:
            await out.emit(a)
        result.stop_reasons.append("data_answer")
        return
    no_why = mode == "why" and dec.get("metric") in NO_CHAIN_METRICS
    if no_why:  # D432: no chain explains it -> say so, give its own figure, never GMV's analysis
        mode, dec = "lookup", {**dec, "lookup": "metric_total"}
    if mode == "lookup":
        metric = dec.get("metric") or lookup.default_metric(dec.get("chain"))
        if dec.get("lookup") == "channel_breakdown" and (
            no := applies.channel_refusal(str(metric), labels, intent)
        ):  # C1: a cost metric "theo kênh" has no channel split: one line, not a crash
            for ev in applies.events(no):
                await out.emit(ev)
            result.stop_reasons.append(applies.STOP)
            return
        ans = await lookup.run_lookup(
            data,
            labels,
            dec.get("lookup", "metric_total"),
            metric,
            preset,
            as_of,
            item_id=item_id,
            **kw,
        )
        if ans.get("stop") == "data_missing":
            await out.emit(
                {
                    "type": "label",
                    "stop_reason": "data_missing",
                    "text_vi": "Thiếu dữ liệu",
                    "detail_vi": None,
                }
            )
            result.stop_reasons.append("data_missing")
            return
        if ans.get("stop") == applies.STOP:  # the split does not carry the metric (guard)
            no = applies.channel_refusal(str(metric), labels, intent) or applies.Refusal(
                f"{labels.metric(str(metric))} không chia theo kênh."
            )
            for ev in applies.events(no):
                await out.emit(ev)
            result.stop_reasons.append(applies.STOP)
            return
        ans.pop("stop", None)
        if carry is not None and dec.get("lookup") in routing.LIST_LOOKUPS:
            declines = dec.get("lookup") == "top_decliners"
            if declines:
                carry["decline_metric"] = metric
                carry["no_decliner"] = metric == "orders" and not ans.get("rows")
                if not ans.get("rows"):
                    carry.pop("top_item", None)
                    carry.pop("top_decliner", None)
            if ans.get("rows"):
                carry["top_item"] = ans["rows"][0].get("item_id")
                if declines:
                    carry["top_decliner"] = carry["top_item"]
        if no_why:
            ans["notes_vi"] = [no_why_vi(labels.metric(str(metric))), *ans.get("notes_vi", [])]
        await out.emit(ans)
        result.stop_reasons.append("data_answer")
        return
    chain_name = dec.get("chain") or "gmv_change"
    metric = dec.get("metric") or CHAIN_METRIC.get(chain_name)
    if (
        metric
        and CHAIN_METRIC.get(chain_name) not in (None, metric)
        and metric not in routing.CHAIN_ALLOWED_METRICS.get(chain_name, set())
    ):
        metric = CHAIN_METRIC[chain_name]
    ads_money = chain_name in ADS_CHAINS or metric in ADS_DEPENDENT_METRICS
    if not reads_seller_centre(req.platform) and ads_money:
        # the chain (or its rewritten metric) is ads money the first gate did not see
        chain_metric = metric if metric in ADS_DEPENDENT_METRICS else CHAIN_METRIC[chain_name]
        if await _tiktok_profit_gated(
            req.platform, chain_metric, data, _requested_ranges(intent, dec, as_of, latest)
        ):
            await out.emit(_ads_dash(labels, chain_metric))
            result.stop_reasons.append("data_answer")
            return
    chain = await asyncio.wait_for(
        run_chain(data, chain_name, metric, preset, as_of, item_id=item_id, **kw), chain_timeout_s()
    )
    if template and chain.stop_reason == "data_missing" and preset != TEMPLATE_WIDER:
        # owner #113: a template keeps its fixed 7 days unless they hold no data; then 30 days
        wider = await asyncio.wait_for(
            run_chain(data, chain_name, metric, TEMPLATE_WIDER, as_of, item_id=item_id),
            chain_timeout_s(),
        )
        if wider.stop_reason != "data_missing":
            chain = wider
            result.routing.append({"step": "template_window", "kept": TEMPLATE_WIDER})
    await out.emit(present.comparing(chain))
    line = readable.meta_of(
        {
            "window_vi": chain.windows.label(),
            "fresh_vi": lookup.fresh_line(latest) if latest else None,
            "sale_vi": windows.sale_days_vi(chain.windows),
            **windows.window_meta(chain.windows, latest),
        }
    )
    if line:  # #110 rule 2: the period of a why-answer is the same one line on top
        await out.emit(line)
    await out.emit(present.status("finding_cause"))
    result.stop_reasons.append(chain.stop_reason)
    chain_json = chain.json(labels)
    path = present.path_steps(chain, labels)
    if path:
        await out.emit({"type": "path", "steps": path})
    lab = present.label_event(chain)
    if lab:
        await out.emit(lab)
    # card stage: chain -> card decision -> answer
    outcome = cardstage.CardOutcome()
    if reads_seller_centre(req.platform) and engine is not None:
        await out.emit(present.status("preparing_card"))
        outcome = await cardstage.card_stage(
            chains=[chain],
            data=data,
            engine=engine,
            jev=None if template else jev,  # a template answers without the router (#112)
            labels=labels,
            as_of=as_of,
            template=template,
            claimed=intent.get("claimed_direction"),
        )
        result.cost_usd += outcome.cost_usd
        result.routing.extend(outcome.routing)
    id_names = await data.item_names(
        sorted(
            {
                f.evidence_ref.split("product:")[1]
                for f in chain.findings
                if "product:" in (f.evidence_ref or "")
            }
        )
    )
    note = [{"loại": a["kind_vi"], "sản_phẩm": a["item_name"]} for a in outcome.accepted]
    expl, meta = await writer.write_explanation(
        llm,
        lambda t: out.emit({"type": "text_delta", "text": t}),
        lambda t: out.emit({"type": "text_replace", "text": t}),
        restated,
        [chain_json],
        outcome.accepted,
        labels,
        id_names,
        note,
        cardstage.card_figures(outcome.accepted),
    )
    body = _strip_header(expl)
    notes = [
        *([f"Số liệu đến hết {latest:%d/%m}."] if latest else []),
        *windows.window_notes_vi(chain.windows, latest, as_of),
        *filter(None, [present.claim_line(chain, intent.get("claimed_direction"), labels)]),
    ]
    if body != expl or notes:  # owner 03/12: the answer's own text names the data, not the footer
        expl = "\n".join([*notes, body] if body else notes)
        await out.emit({"type": "text_replace", "text": expl})
    result.cost_usd += meta["cost_usd"]
    if isinstance(out, _Held):
        out.chains.append(chain_json)
        out.text_by_model = not meta["template"]
    result.routing.append(
        {
            "step": "writer",
            "rewrites": meta["rewrites"],
            "template": meta["template"],
            "issues": meta["issues"],
            "numbers_failed": meta["numbers_failed"],
        }
    )
    if (
        template
        and chain.stop_reason != "explained"
        and outcome.accepted
        and outcome.accepted[0].get("critical")
    ):
        c = outcome.accepted[0]
        await out.emit(
            {
                "type": "text_replace",
                "text": (
                    (f"{expl}\n\n" if expl else "")
                    + f"Không có thay đổi lớn; cơ hội lớn nhất là {c['kind_vi'].lower()}"
                    + (f" cho {c['item_name']}" if c.get("item_name") else "")
                    + "."
                ),
            }
        )
    for ev in outcome.events:
        await out.emit(ev)
    for a in outcome.accepted:
        result.cards.append(
            {
                "draft_ref": a["ref"],
                "kind": a["kind"],
                "item_id": a["item_id"],
                "recommended": a["recommended"],
                "engine_card": a["engine_card"],
            }
        )


__all__ = ["run", "ChainResult"]
