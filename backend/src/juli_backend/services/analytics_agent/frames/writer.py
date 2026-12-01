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
    orphan_leadins,
    split_sentences,
)
from juli_backend.services.analytics_agent.types import LLMPort

#: #137 (6): lead first (code), ONE headed table, the details folded, the cards, one
#: assumptions line only when there is one; no numbered title, no formula note, no empty block
FRAMES: dict[str, list[str]] = {
    "voucher_plan": ["vp_options", "vp_groups", "vp_cards", "assumption_line"],
    "voucher_analysis": ["va_main", "assumption_line"],
    "ads": ["ads_main", "ads_detail", "ads_cards", "assumption_line"],
    "ads_total": ["ads_total_main"],
    "week": ["week_main", "week_detail", "next_cards"],
    "comparison": ["headline", "drivers"],
    "next_steps": ["next_cards", "assumption_line"],
}
#: the frames whose lead is code's (verdict + one action + its value): the model's text goes
CODE_LEAD = frozenset({"ads", "voucher_plan", "voucher_analysis"})
#: the blocks a non-framed answer may use; the model orders them (#125)
GENERIC = ["data", "headline", "drivers", "cards", "sale_days"]
DATA_BLOCKS = {"data", "headline", "drivers"}
#: frame -> (slot title, what the one model sentence says). #137: the lead is code's (or the
#: advisor's checked lead), so no frame asks the model for a slot sentence any more
SLOTS: dict[str, tuple[str, str]] = {}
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
    #: #137 (6): code's lead (verdict + one action + its value); None = the text stays the lead
    lead: str | None = None

    def event(self) -> dict[str, Any]:
        return {"type": "frame", "frame": self.frame, "blocks": [b.as_dict() for b in self.blocks]}


_F = re.IGNORECASE
_VOUCHER = re.compile(r"voucher|m[aã] gi[aả]m|ma giam", _F)
_PLAN = re.compile(
    r"l[aậ]p|ph[uư][oơ]ng [aá]n|tu[aầ]n (sau|t[oớ]i)|s[aắ]p t[oớ]i|n[eê]n ch[aạ]y|t[aạ]o|"
    r"k[eế] ho[aạ]ch|cho ng[aà]y|th[eế] n[aà]o",
    _F,
)
_PAST = re.compile(r"ph[aâ]n t[ií]ch|hi[eệ]u qu[aả]|[dđ][aã] ch[aạ]y|k[eế]t qu[aả]|qua\b", _F)
_ADS = re.compile(
    r"qu[aả]ng c[aá]o|chi[eế]n d[iị]ch|\broas\b|\bads\b|ng[aâ]n s[aá]ch|\bcpa\b|\bdvht\b|"
    r"d[iị]ch v[uụ] hi[eể]n th[iị]",
    _F,
)
_WEEK = re.compile(
    r"ph[aâ]n t[ií]ch (tu[aầ]n|shop|c[uử]a h[aà]ng|t[iì]nh h[iì]nh)|tu[aầ]n v[uừ]a r[oồ]i|"
    r"t[iì]nh h[iì]nh|t[oổ]ng quan|t[oó]m t[aắ]t",
    _F,
)
_NEXT = re.compile(
    r"n[eê]n l[aà]m g[iì]|l[aà]m g[iì]|[uư]u ti[eê]n|vi[eệ]c n[aà]o|b[aắ]t [dđ][aầ]u", _F
)
_COMPARE = re.compile(r"so s[aá]nh|v[iì] sao|t[aạ]i sao|sao l[aạ]i", _F)


def question_type(rec: Step4) -> str | None:
    """#137 (1): the QUESTION picks the frame (ads / voucher plan / voucher analysis / the shop's
    week / comparison / next steps), never the figures step 4 happened to attach (the advisor
    reads the campaigns for every question). None = the question names no frame."""
    q = " ".join((rec.question or "").split())
    mode = str((rec.decision or {}).get("mode") or "")
    if _VOUCHER.search(q):
        if _PLAN.search(q) and not (
            _PAST.search(q)
            and not re.search(r"tu[aầ]n (sau|t[oớ]i)|l[aậ]p|ph[uư][oơ]ng [aá]n", q, _F)
        ):
            return "voucher_plan"
        if _PAST.search(q):
            return "voucher_analysis"
        return None
    if _ADS.search(q):
        return "ads"
    if _WEEK.search(q) or mode == "analysis":
        return "week"
    if _NEXT.search(q):
        return "next_steps"
    if _COMPARE.search(q) or mode == "why":
        return (
            "comparison"
            if (rec.chains or any(e.get("type") == "path" for e in rec.events))
            else None
        )
    return None


def _week_ready(v: B.View) -> bool:
    return bool(B._week_rows(v)) or any(
        "so với" in str(e.get("title_vi") or "") and e.get("rows") for e in v.answers()
    )


def _has_answer(rec: Step4) -> bool:
    kinds = {e.get("type") for e in rec.events}
    return bool(kinds & {"data_answer", "card", "path"}) or bool(rec.tools) or bool(rec.chains)


def pick_frame(rec: Step4) -> str | None:
    """The frame for this record; None = steps 1-3 stopped (render as today)."""
    if not _has_answer(rec):
        return None
    v = B.View(rec)
    if rec.figures("ads_total"):  # the whole ads: their own table, whatever the words
        return "ads_total"
    levers = v.levers()
    qt = question_type(rec)
    chain = bool(rec.chains or any(e.get("type") == "path" for e in rec.events))
    ready = {
        "voucher_analysis": bool(rec.figures("voucher_analysis")),
        "voucher_plan": bool(rec.figures("voucher_plan"))
        or any(lv in B.VOUCHER_KINDS for lv in levers),
        "ads": bool(rec.figures("ads")) or bool(v.campaign_rows()),
        "week": _week_ready(v),
        "next_steps": bool(v.plan_rows()) or bool(v.card_events()),
        "comparison": chain,
    }
    if qt is not None:
        if ready.get(qt):
            return qt
        # the question's frame has nothing to show: never another topic's frame (an ads table
        # under a voucher question); the plan, the chain, or the data as step 4 produced it
        if qt in ("week", "next_steps") and v.plan_rows():
            return "next_steps"
        return "comparison" if chain and qt == "comparison" else "generic"
    for fr in ("voucher_analysis", "voucher_plan", "ads", "comparison"):
        if rec.figures(fr):
            return fr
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
    lead_of = B.LEADS.get(name)
    if not blocks and not (lead_of and lead_of(v)):
        return None
    _scrub(blocks)
    if name != "generic":  # #137 (5): no numbered section titles; the table speaks for itself
        for b in blocks:
            b.title = ""
            if name == "comparison" and b.name == "drivers":
                b.fold = B.DETAIL_VI
    lead = lead_of(v) if lead_of else None
    if lead:
        lead = _label_internal(lead)
    r = v.rules
    if name == "comparison":
        r.window(v.window_label())
    elif v.current_window():
        r.window(v.current_window())
    if v.meta().get("sale_vi"):  # #137 (12): the sale days on screen are the only ones
        r.sale(str(v.meta()["sale_vi"]))
    if B._budget_days(v) or any(
        (res.get("ngày") if isinstance(res, dict) else None)
        for res in rec.tools.get("idle_budget_days") or []
    ):
        r.evidence.add("under_budget")
    for pat in WINDOW_WORDS:  # the seller's own period words are the frame's
        for m in re.finditer(pat, rec.question.casefold()):
            r.windows.add(m.group(0).strip())
    text = " ".join(s for b in blocks for s in b.strings()).casefold()
    r.metrics |= {k for k, pat in METRIC_WORDS.items() if re.search(pat, text)}
    return Written(name, blocks, r, SLOTS.get(name), built if name == "generic" else [], lead)


def _label_internal(text: str) -> str:
    from juli_backend.services.analytics_agent.writer import _label_internal_keys

    return _label_internal_keys(text)


#: the advisor's lead opens with the window and the freshness line: the header shows them
_HEAD = re.compile(r"^\s*[^.·]*\d{2}/\d{2}[^.·]*·\s*Số liệu đến hết \d{2}/\d{2}\.\s*")


def strip_head(text: str) -> str:
    return _HEAD.sub("", text, count=1).strip()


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


#: a line's list marker ("- ", "• ", "1. "): not a sentence of its own
_MARKER = re.compile(r"^\s*(?:[-•*+]|\d{1,2}[.)])\s+")
LEAD_IN_REASON = "câu dẫn không còn nội dung"


def prune(text: str, rules: SlotRules) -> tuple[str, list[dict[str, Any]]]:
    """A model text checked sentence by sentence: a rejected sentence is dropped, and with it a
    lead-in ("…:") whose content was dropped."""
    rejected: list[dict[str, Any]] = []
    lines = text.splitlines()
    units: list[tuple[int, str, bool, bool]] = []  # (line, sentence, kept, list item)
    for i, line in enumerate(lines):
        marker = _MARKER.match(line)
        body = line[marker.end() :] if marker else line
        for s in split_sentences(body):
            v = check(s, rules)
            if not v.ok:
                rejected.append({"sentence": s, "reasons": list(v.reasons)})
            units.append((i, s, v.ok, bool(marker)))
    orphans = orphan_leadins([(s, ok, item) for _, s, ok, item in units])
    rejected += [{"sentence": units[j][1], "reasons": [LEAD_IN_REASON]} for j in sorted(orphans)]
    out: list[str] = []
    for i, line in enumerate(lines):
        if not line.strip():
            out.append("")  # the text's own blank lines stay; a dropped line leaves none
            continue
        kept_here = [
            s for j, (n, s, ok, _) in enumerate(units) if n == i and ok and j not in orphans
        ]
        if kept_here:
            marker = _MARKER.match(line)
            head = marker.group(0).strip() + " " if marker else ""
            out.append(head + " ".join(" ".join(s.split()) for s in kept_here))
    kept = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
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
    if w.lead and (w.frame in CODE_LEAD or not text.strip()):
        # #137 (6): code's lead first; the model's text (or the advisor's) does not repeat it
        meta["lead"] = "code"
        out.replace = w.lead
        if text.strip() and text_by_model:  # what the model got wrong stays in the log
            meta["rejected"] = prune(text, w.rules)[1]
    elif text.strip() and not text_by_model and w.frame != "generic":
        head = strip_head(text)  # the advisor's checked lead stays the lead, its header goes
        if head != text.strip():
            out.replace = head
    elif text.strip() and text_by_model:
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
    "CODE_LEAD",
    "FRAMES",
    "question_type",
    "strip_head",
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
