"""The Chat tool loop (batch 9, owner G1-G3): the model may call tools until it answers; every
figure in the answer comes from a tool result.

Tools: `read_metric` (registry-driven, `metric_tools`), `read_stock` and `read_market_price`
(B2: the same readers and answers as `now_answers`), `read_search_keywords` (SCA-U2, the same
answer as the keyword route). Behind a switch that is OFF in every environment unless
`JULI_CHAT_TOOL_LOOP` is set (`enabled`); with it OFF `engine.run` is unchanged.

- G2 refusal: a metric / scope / period with no figure is ONE line (`metric_tools.refusal_line`),
  nothing after it, no substitute figure. When every call had no data the answer is exactly that
  line; when only some had none, each missing one is its own such line after the model's answer.
- Figures: a number in the model's text that no tool result carries blocks the text; the answer is
  then built by code from the tool results (`figure_check: blocked` in the run's routing).
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any

from juli_backend.services.analytics_agent import facts, metric_tools, now_answers
from juli_backend.services.analytics_agent.types import AnswerResult, DataPort

ENV = "JULI_CHAT_TOOL_LOOP"
MAX_TURNS = 6
STOCK_TOOL = "read_stock"
MARKET_TOOL = "read_market_price"
KEYWORDS_TOOL = "read_search_keywords"
NO_ANSWER_VI = "Juli chưa trả lời được câu này từ số liệu của shop. Bạn muốn xem chỉ số nào?"
SYSTEM = (
    "Bạn là Juli, trợ lý số liệu của người bán. Trả lời bằng tiếng Việt, ngắn gọn. "
    "Mọi con số trong câu trả lời PHẢI lấy từ kết quả công cụ; không ước tính, không thay số. "
    "Cần số nào thì gọi công cụ cho số đó. Hôm nay là {today}; ngày đầy đủ số liệu gần nhất là "
    "{latest}. Công cụ báo no_data thì không nói gì thêm về số đó."
)
_NUM = re.compile(r"\d[\d.,]*")
#: the result keys that say whose figure it is (D467), not figures the answer may use
SCOPE_KEYS = ("business_id", "platform", "scope_key")


def enabled() -> bool:
    """The switch: OFF unless the env is exactly on (true / 1 / yes). Read on every call."""
    return os.environ.get(ENV, "").strip().lower() in {"true", "1", "yes"}


def tools() -> list[dict[str, Any]]:
    item = {"item_id": {"type": "string", "description": "mã sản phẩm"}}
    return [
        metric_tools.tool_schema(),
        {
            "name": STOCK_TOOL,
            "description": "Tồn kho: sản phẩm sắp hết hàng / cần nhập thêm (hoặc một sản phẩm).",
            "input_schema": {"type": "object", "properties": item},
        },
        {
            "name": MARKET_TOOL,
            "description": "Giá thị trường Shopee của một sản phẩm.",
            "input_schema": {
                "type": "object",
                "properties": item,
                "required": ["item_id"],
            },
        },
        {
            "name": KEYWORDS_TOOL,
            "description": "Từ khoá được tìm kiếm nhiều nhất trong các ngành hàng của shop.",
            "input_schema": {
                "type": "object",
                "properties": {"category": {"type": "string", "description": "tên ngành hàng"}},
            },
        },
    ]


def _canon(m: str) -> str:
    """One number token as a canonical string. With two separator kinds the last one is the
    decimal mark; a single kind that repeats or ends in exactly three digits is a thousands mark;
    otherwise it is a decimal mark. So 1,5 stays 1.5 and never collides with 15."""
    last = max(m.rfind("."), m.rfind(","))
    whole, frac = m, ""
    if last >= 0:
        kinds = {c for c in m if c in ".,"}
        tail = m[last + 1 :]
        thousands = len(kinds) == 1 and (m.count(m[last]) > 1 or len(tail) == 3)
        if not thousands:
            whole, frac = m[:last], tail
    whole = re.sub(r"[.,]", "", whole).lstrip("0") or "0"
    frac = frac.rstrip("0")
    return f"{whole}.{frac}" if frac else whole


def numbers(text: str) -> set[str]:
    """Every number in a text as a canonical string (thousands marks dropped, decimals kept)."""
    return {_canon(m.rstrip(".,")) for m in _NUM.findall(text)}


def _events_text(events: list[dict[str, Any]]) -> tuple[str, bool]:
    """The model-facing text of B2's events (lead, rows) and whether they were a no-data line."""
    parts: list[str] = []
    for ev in events:
        if ev.get("type") == "label":
            return str(ev.get("text_vi") or ""), True
        if ev.get("lead_vi"):
            parts.append(str(ev["lead_vi"]))
        if ev.get("columns"):  # a table with columns (SCA-U2 keywords): its heading and read date
            parts.append(" · ".join(str(x) for x in (ev.get("title_vi"), ev.get("window_vi")) if x))
        for r in ev.get("rows") or []:
            parts.append(
                " · ".join(
                    str(x) for x in (r.get("label_vi"), r.get("value_vi"), r.get("detail_vi")) if x
                )
            )
    return "\n".join(parts), False


async def _call(
    name: str,
    args: dict[str, Any],
    reader: metric_tools.ComponentReader,
    data: DataPort,
    latest: date | None,
    emit: Callable[[dict[str, Any]], Awaitable[None]],
) -> dict[str, Any]:
    if name == metric_tools.TOOL_NAME:
        out = await metric_tools.run_tool(reader, args, latest)
        if "value" in out:  # D467: every figure says whose it is
            out.update(await data.scope_ids())
        return out
    if latest is None:
        return {"no_data": True, "refusal_vi": now_answers.NO_STOCK_VI}
    item = str(args["item_id"]) if args.get("item_id") else None
    if name == KEYWORDS_TOOL:
        events = await now_answers.keywords_answer(
            await data.sc_keywords(), str(args.get("category") or ""), latest
        )
    elif name == STOCK_TOOL:
        events = await now_answers.stock_answer(data, item, latest)
    elif name == MARKET_TOOL:
        events = await now_answers.market_answer(data, item, None, latest)
    else:
        return {"error": f"công cụ {name} không tồn tại"}
    text, no_data = _events_text(events)
    if no_data:
        return {"no_data": True, "refusal_vi": text}
    for ev in events:
        await emit(ev)  # the same data_answer card B2 shows
    return {"text_vi": text}


def _code_answer(results: list[dict[str, Any]]) -> str:
    """The answer built by code from the tool results (used when the model's text is blocked)."""
    lines = []
    for r in results:
        if r.get("no_data") or r.get("error"):
            continue
        if "value_vi" in r:
            lines.append(f"{r['label_vi']} ({r['period_vi']}): {r['value_vi']}")
        elif r.get("text_vi"):
            lines.append(str(r["text_vi"]))
    return "\n".join(lines) or NO_ANSWER_VI


async def run_chat(
    text: str,
    *,
    data: DataPort,
    llm: Any,
    emit: Callable[[dict[str, Any]], Awaitable[None]],
    result: AnswerResult,
    as_of: date,
    latest: date | None,
    reader: metric_tools.ComponentReader | None = None,
) -> str:
    """Run the loop for one question; emits the events and returns the final text."""
    reader = reader or metric_tools.DataPortReader(data)
    system = SYSTEM.format(
        today=f"{as_of:%d/%m/%Y}", latest="chưa có" if latest is None else f"{latest:%d/%m/%Y}"
    )
    messages: list[dict[str, Any]] = [{"role": "user", "content": text}]
    results: list[dict[str, Any]] = []
    final = ""
    for turn in range(MAX_TURNS):
        last = turn == MAX_TURNS - 1
        content, usage = await llm.agent(system, tools() if not last else [], messages)
        result.cost_usd += usage.cost_usd
        blocks = [b for b in content if b.get("type") in ("text", "tool_use")]
        uses = [b for b in blocks if b.get("type") == "tool_use"]
        final = "".join(str(b.get("text") or "") for b in blocks if b.get("type") == "text").strip()
        if not uses or last:
            break
        messages.append({"role": "assistant", "content": blocks})
        done = []
        for u in uses:
            res = await _call(
                str(u.get("name")), dict(u.get("input") or {}), reader, data, latest, emit
            )
            results.append(res)
            done.append(
                {
                    "type": "tool_result",
                    "tool_use_id": u.get("id"),
                    "content": json.dumps(res, ensure_ascii=False),
                }
            )
        messages.append({"role": "user", "content": done})
    return await _finish(final, results, emit, result)


async def _finish(
    final: str,
    results: list[dict[str, Any]],
    emit: Callable[[dict[str, Any]], Awaitable[None]],
    result: AnswerResult,
) -> str:
    refusals = [str(r["refusal_vi"]) for r in results if r.get("no_data")]
    answered = [r for r in results if not r.get("no_data") and not r.get("error")]
    if refusals and not answered:
        text = refusals[0]  # G2: exactly one line, nothing after
        result.stop_reasons.append("data_missing")
    else:
        allowed: set[str] = set()
        for r in answered:
            shown = {k: v for k, v in r.items() if k not in SCOPE_KEYS}
            allowed |= numbers(json.dumps(shown, ensure_ascii=False))
        # every number a tool gave, and on its own metric / period / scope (Q133, D467 p9)
        mismatched = facts.numbers_check("-\n" + final, facts.facts_of_results(answered),
                                         card_figures=[]) if final else []  # fmt: skip
        if not final or not numbers(final) <= allowed or mismatched:
            if final:
                result.routing.append(
                    {"step": "figure_check", "outcome": "blocked", "issues": mismatched}
                )
            final = _code_answer(answered)
        text = "\n".join([final, *refusals]) if refusals else final
        result.stop_reasons.append("data_answer" if answered else "unsupported")
    await emit({"type": "text_replace", "text": text})
    return text
