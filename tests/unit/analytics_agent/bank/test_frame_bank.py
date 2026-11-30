"""The frame bank (owner #128, rows F1-F5): one case = a RECORDED step-4 result (events, advisor
tool results, drafts, chains) laid out by the frame writer (step 5), with the sentence a model
wrote for it. No database, no engine, no paid call: the record is the frame's only input.

`frame_cases.json`: synthetic cases for every frame (with the step-4 figures of
`frames/contract.py`) and the 10 questions of the 28/11 fair comparison (their recorded step-4
results, names / ids / money / ROAS changed; the repo is public). Per case `expect`:

- `frame`: the frame picked (None = steps 1-3 stopped, rendered as today),
- `blocks`: the block names in order (the slot included),
- `require` / `forbid`: strings the frame's text must / must not hold,
- `slot`: "kept" / "dropped" (the model's slot sentence `slot` checked by the validator),
- `kept` / `dropped`: sentences of the model text `writer` kept / dropped,
- `rejected_has`: words a rejection reason holds.

Every case is also checked for: no internal key (snake_case, "lever"), no campaign called
"sản phẩm", "—" never "0" for a missing figure (`require`), "ước tính" only as
"Chưa ước tính được"."""

from __future__ import annotations

import re
from typing import Any

import pytest

from juli_backend.services.analytics_agent import shopee_labels
from juli_backend.services.analytics_agent.frames import writer as fw
from juli_backend.services.analytics_agent.frames.contract import Step4
from tests.unit.analytics_agent.bank import runner
from tests.unit.analytics_agent.fakes import FakeLLM

FRAME_FILE = runner.BANK_DIR / "frame_cases.json"
CASES = runner.load_cases(FRAME_FILE)
TEXT = ("text_delta", "text_replace")  # today's writer text: the case's `writer`, not step 4
EXPECT_KEYS = {
    "frame", "blocks", "require", "forbid", "slot", "kept", "dropped", "rejected_has",
    "lead_has", "columns", "folded",
}  # fmt: skip


def record_of(case: dict[str, Any]) -> Step4:
    s = case["step4"]
    return Step4(
        events=[e for e in s.get("events") or [] if e.get("type") not in TEXT],
        cards=list(s.get("cards") or []),
        tools=dict(s.get("tools") or {}),
        drafts=list(s.get("drafts") or []),
        chains=list(s.get("chains") or []),
        labels=shopee_labels(),
        question=case["question"],
    )


async def run_case(case: dict[str, Any]) -> tuple[fw.Step5, str]:
    llm = FakeLLM(None, text=case.get("slot", ""))
    if case.get("advisor_text"):  # the advisor's checked lead (code-held), from the events
        text = "".join(
            str(e.get("text") or "")
            for e in case["step4"].get("events") or []
            if e.get("type") == "text_delta"
        )
        s5 = await fw.step5(record_of(case), llm, text=text, text_by_model=False)
        return s5, text
    text = case.get("writer", "")
    s5 = await fw.step5(record_of(case), llm, text=text, text_by_model=bool(text))
    return s5, text


def _texts(text: str) -> list[dict[str, Any]]:
    return [{"type": "text_replace", "text": text}]


def _strings(event: dict[str, Any] | None) -> list[str]:
    return runner.frame_strings(event) if event else []


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
async def test_frame_case(case: dict[str, Any]) -> None:
    exp = case["expect"]
    assert not set(exp) - EXPECT_KEYS, f"unknown expect keys {set(exp) - EXPECT_KEYS}"
    s5, text = await run_case(case)
    if exp.get("frame", "?") is None:
        assert s5.event is None
        return
    assert s5.event is not None, "no frame"
    assert s5.event["frame"] == exp["frame"]
    names = [b["name"] for b in s5.event["blocks"]]
    if "blocks" in exp:
        assert names == exp["blocks"]
    seller = _strings(s5.event)
    kept_text = s5.replace if s5.replace is not None else text
    blob = "\n".join([*seller, kept_text])
    for w in exp.get("require") or []:
        assert w in blob, f"lacks {w!r}"
    for w in exp.get("forbid") or []:
        assert w not in blob, f"holds {w!r}"
    # F3: no internal key, no campaign called "sản phẩm"; "ước tính" only as #124 Q7's phrase
    assert not runner.SNAKE.findall("\n".join(seller))
    assert not runner.INTERNAL_WORDS.findall("\n".join(seller))
    assert "ước tính" not in "\n".join(seller).replace(runner.NOT_ESTIMABLE_VI, "")
    assert not runner.campaign_called_product([*record_of(case).events, *_texts(kept_text)])
    if "slot" in exp:
        assert ("slot" in names) == (exp["slot"] == "kept"), s5.meta["rejected"]
    for s in exp.get("kept") or []:
        assert s in kept_text, f"dropped {s!r}: {s5.meta['rejected']}"
    for s in exp.get("dropped") or []:
        assert s not in kept_text, f"kept {s!r}"
    # #137: the lead first, the headed tables, the folded details
    for w in exp.get("lead_has") or []:
        assert w in kept_text, f"lead lacks {w!r}: {kept_text!r}"
    by_name = {b["name"]: b for b in s5.event["blocks"]}
    for name, cols in (exp.get("columns") or {}).items():
        assert by_name[name].get("columns") == cols, by_name[name].get("columns")
    for name in exp.get("folded") or []:
        assert by_name[name].get("fold"), f"{name} not folded"
    for b in s5.event["blocks"]:
        if b["name"] not in (exp.get("folded") or []):
            assert not b.get("fold") or "folded" not in exp, f"{b['name']} folded"
        assert not re.match(r"^\d+\. ", b.get("title") or ""), "numbered title"
        assert not b.get("note"), "a formula footnote"
        if b.get("kind") == "assumptions":
            assert b.get("lines"), "an empty assumptions block"
    reasons = " | ".join(r for x in s5.meta["rejected"] for r in x["reasons"])
    for w in exp.get("rejected_has") or []:
        assert w in reasons, f"no rejection with {w!r}: {reasons}"


def test_every_frame_has_a_case() -> None:
    frames = {c["expect"].get("frame") for c in CASES}
    assert set(fw.FRAMES) | {"generic", None} <= frames


def test_the_fair_questions_are_all_replayed() -> None:
    fair = {c["id"] for c in CASES if c["area"] == "fair"}
    assert len(fair) == 10
