"""Frame writer = step 5 (owner #128). It lays out what steps 1-4 produced for one intent
(`contract.Step4`) in the frame's fixed blocks, and checks every sentence a model wrote for it.
It makes no query, no engine call and picks no window: a figure step 4 did not hand over renders
"—" or its block is left out. A refusal / unsupported / question of steps 1-3 renders as today
(no frame).

Frames (#124 Q2 order): voucher plan, voucher analysis (past runs), ads optimisation, comparison,
next steps. Any other answer: the model picks blocks + their order from the library (#125) and
code checks the pick (known names, built blocks, at least one data block; else the default order).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from juli_backend.services.analytics_agent.frames import blocks as B
from juli_backend.services.analytics_agent.frames.contract import Step4
from juli_backend.services.analytics_agent.frames.validator import (
    METRIC_WORDS,
    WINDOW_WORDS,
    SlotRules,
    check,
    split_sentences,
)
from juli_backend.services.analytics_agent.types import LLMPort

FRAMES: dict[str, list[str]] = {
    "voucher_plan": [
        "voucher_facts",
        "voucher_cost",
        "voucher_per_order",
        "voucher_groups",
        "voucher_options",
        "recommendation",
        "assumptions",
    ],
    "voucher_analysis": ["voucher_runs", "recommendation", "assumptions"],
    "ads": [
        "ads_roas",
        "ads_profit",
        "ads_changes",
        "under_budget",
        "recommendation",
        "assumptions",
    ],
    "comparison": ["headline", "drivers", "sale_days"],
    "next_steps": ["next_steps", "assumptions"],
}
#: the blocks a non-framed answer may use; the model orders them (#125)
GENERIC = ["data", "headline", "drivers", "cards", "sale_days"]
DATA_BLOCKS = {"data", "headline", "drivers"}
#: frame -> (slot title, what the one model sentence says); placed after the recommendation
SLOTS: dict[str, tuple[str, str]] = {
    "ads": ("Vấn đề chính", "vấn đề chính của quảng cáo (một câu)"),
    "voucher_plan": ("Vì sao", "vì sao Juli gợi ý như vậy (một câu)"),
    "voucher_analysis": ("Kết luận", "voucher đã chạy có lợi hay không (một câu)"),
    "next_steps": ("Vì sao", "vì sao việc đầu tiên nên làm trước (một câu)"),
}
MAX_SLOT_SENTENCES = 2

SLOT_SYSTEM = (
    "Bạn là Juli, trợ lý bán hàng Shopee. Viết tối đa hai câu tiếng Việt, mỗi câu tối đa 30 từ, "
    "cho người bán. Chỉ dùng các con số có trong dữ liệu, viết y nguyên. Không thêm số mới, không "
    "tính toán, không nhắc chỉ số hay khoảng thời gian không có trong dữ liệu. Chiến dịch gọi là "
    "chiến dịch. ROAS hoà vốn là ngưỡng, không phải kết quả. Không chào hỏi."
)
PICK_SYSTEM = (
    "Chọn các khối cần cho câu trả lời và thứ tự của chúng. Trả về JSON: "
    '{"khối": ["tên", ...]} chỉ với các tên được đưa.'
)


@dataclass
class Written:
    frame: str
    blocks: list[B.Block]
    rules: SlotRules
    slot: tuple[str, str] | None = None
    candidates: list[str] = field(default_factory=list)

    def event(self) -> dict[str, Any]:
        return {"type": "frame", "frame": self.frame, "blocks": [b.as_dict() for b in self.blocks]}


def _has_answer(rec: Step4) -> bool:
    kinds = {e.get("type") for e in rec.events}
    return bool(kinds & {"data_answer", "card", "path"}) or bool(rec.tools) or bool(rec.chains)


def pick_frame(rec: Step4) -> str | None:
    """The frame for this record; None = steps 1-3 stopped (render as today)."""
    if not _has_answer(rec):
        return None
    for fr in ("voucher_analysis", "voucher_plan", "ads", "comparison"):
        if rec.figures(fr):
            return fr
    v = B.View(rec)
    levers = v.levers()
    first = levers[0] if levers else ""
    if first in B.VOUCHER_KINDS:
        return "voucher_plan"
    if first.startswith("ads_"):
        return "ads"
    if v.plan_rows():
        return "next_steps"
    if v.campaign_rows():
        return "ads"
    if any(lv in B.VOUCHER_KINDS for lv in levers):
        return "voucher_plan"
    if rec.chains or any(e.get("type") == "path" for e in rec.events):
        return "comparison"
    return "generic"


def _scrub(blocks: list[B.Block]) -> None:
    """No internal key reaches a block (F3): a copied key becomes the seller's word."""
    from juli_backend.services.analytics_agent.writer import _label_internal_keys

    for b in blocks:
        b.title = _label_internal_keys(b.title)
        b.rows = [[_label_internal_keys(c) for c in r] for r in b.rows]
        b.lines = [_label_internal_keys(x) for x in b.lines]
        if b.note:
            b.note = _label_internal_keys(b.note)


def build(rec: Step4, order: list[str] | None = None) -> Written | None:
    """Pure: the frame's blocks + its rules. `order` = a checked generic pick."""
    name = pick_frame(rec)
    if name is None:
        return None
    v = B.View(rec)
    names = FRAMES.get(name) or order or GENERIC
    blocks: list[B.Block] = []
    built: list[str] = []
    for n in names:
        b = B.LIBRARY[n](v)
        if b is not None:
            b.name = n
            blocks.append(b)
            built.append(n)
    if not blocks:
        return None
    _scrub(blocks)
    for i, b in enumerate(blocks, 1):
        if name != "generic":
            b.title = f"{i}. {b.title}"
    r = v.rules
    if name == "comparison":
        r.window(v.window_label())
    elif v.current_window():
        r.window(v.current_window())
    for pat in WINDOW_WORDS:  # the seller's own period words are the frame's
        for m in re.finditer(pat, rec.question.casefold()):
            r.windows.add(m.group(0).strip())
    text = " ".join(s for b in blocks for s in b.strings()).casefold()
    r.metrics |= {k for k, pat in METRIC_WORDS.items() if re.search(pat, text)}
    return Written(name, blocks, r, SLOTS.get(name), built if name == "generic" else [])


async def pick_order(llm: LLMPort, rec: Step4, question: str) -> tuple[list[str] | None, float]:
    """#125: the model orders the generic blocks; code checks the answer."""
    w = build(rec)
    if w is None or w.frame != "generic" or len(w.candidates) < 2:
        return None, 0.0
    offer = [{"tên": b.name, "tiêu_đề": b.title} for b in w.blocks]
    try:
        raw, usage = await llm.text(
            PICK_SYSTEM, json.dumps({"câu_hỏi": question, "khối": offer}, ensure_ascii=False)
        )
    except Exception:
        return None, 0.0
    return checked_order(raw, w.candidates), usage.cost_usd


def checked_order(raw: str, candidates: list[str]) -> list[str] | None:
    """Known, built, unique names with at least one data block; else None (default order)."""
    try:
        m = re.search(r"\{.*\}", raw or "", re.S)
        picked = json.loads(m.group(0)).get("khối") if m else None
    except (ValueError, AttributeError):
        return None
    if not isinstance(picked, list):
        return None
    out: list[str] = []
    for n in picked:
        if isinstance(n, str) and n in candidates and n not in out:
            out.append(n)
    return out if any(n in DATA_BLOCKS for n in out) else None


def prune(text: str, rules: SlotRules) -> tuple[str, list[dict[str, Any]]]:
    """A model text checked sentence by sentence: a rejected sentence is dropped."""
    rejected: list[dict[str, Any]] = []
    kept = text
    for s in split_sentences(text):
        v = check(s, rules)
        if not v.ok:
            rejected.append({"sentence": s, "reasons": list(v.reasons)})
            kept = kept.replace(s, "")
    kept = "\n".join(" ".join(line.split()) for line in kept.splitlines())
    kept = re.sub(r"\n{3,}", "\n\n", kept).strip()
    return kept, rejected


async def fill_slot(
    llm: LLMPort, w: Written, question: str
) -> tuple[B.Block | None, dict[str, Any]]:
    """One model call for the frame's slot; each sentence checked; rejected ones dropped."""
    meta: dict[str, Any] = {"rejected": [], "cost_usd": 0.0, "kept": 0}
    if w.slot is None:
        return None, meta
    title, purpose = w.slot
    facts = [" | ".join(r) for b in w.blocks for r in b.rows] + [
        x for b in w.blocks for x in b.lines
    ]
    user = json.dumps(
        {"câu hỏi": question, "câu cần viết": purpose, "dữ liệu": facts}, ensure_ascii=False
    )
    try:
        text, usage = await llm.text(SLOT_SYSTEM, user)
    except Exception:
        return None, meta
    meta["cost_usd"] = usage.cost_usd
    ok: list[str] = []
    for s in split_sentences(" ".join((text or "").split())):
        v = check(s, w.rules)
        if v.ok and len(ok) < MAX_SLOT_SENTENCES:
            ok.append(s)
        elif not v.ok:
            meta["rejected"].append({"sentence": s, "reasons": list(v.reasons)})
    meta["kept"] = len(ok)
    if not ok:
        return None, meta
    return B.Block("slot", title, lines=[" ".join(ok)], name="slot"), meta


def place_slot(w: Written, slot: B.Block) -> None:
    """After the recommendation (else at the end, before the assumptions)."""
    at = next(
        (i + 1 for i, b in enumerate(w.blocks) if b.name == "recommendation"),
        next((i for i, b in enumerate(w.blocks) if b.name == "assumptions"), len(w.blocks)),
    )
    w.blocks.insert(at, slot)


@dataclass
class Step5:
    event: dict[str, Any] | None = None  # the frame event; None = render as today
    replace: str | None = None  # the model text with its rejected sentences dropped
    meta: dict[str, Any] = field(default_factory=dict)


async def step5(rec: Step4, llm: LLMPort, *, text: str, text_by_model: bool) -> Step5:
    """Step 5 for one intent: the frame + the checked text. `text` = what today's writer wrote
    for it; a model text is checked sentence by sentence, a code text (the advisor's lead, a
    template) stays and the frame's slot sentence is asked for instead."""
    order, cost = await pick_order(llm, rec, rec.question)
    w = build(rec, order)
    meta: dict[str, Any] = {"cost_usd": cost, "rejected": []}
    if w is None:
        return Step5(meta=meta)
    meta["frame"] = w.frame
    meta["blocks"] = [b.name for b in w.blocks]
    out = Step5(meta=meta)
    if text.strip() and text_by_model:
        kept, rejected = prune(text, w.rules)
        meta["rejected"] = rejected
        if kept != text.strip():
            out.replace = kept
    elif w.slot is not None:
        slot, sm = await fill_slot(llm, w, rec.question)
        meta["cost_usd"] += sm["cost_usd"]
        meta["rejected"] = sm["rejected"]
        if slot is not None:
            place_slot(w, slot)
    out.event = w.event()
    return out


__all__ = [
    "FRAMES",
    "Step5",
    "step5",
    "GENERIC",
    "SLOTS",
    "Written",
    "build",
    "checked_order",
    "fill_slot",
    "pick_frame",
    "pick_order",
    "place_slot",
    "prune",
]
