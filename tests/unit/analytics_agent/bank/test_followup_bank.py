"""The follow-up bank (owner #136 / #138): a question about an answer already given is answered
from THAT answer's kept step-4 result (1-3 sentences, no re-run, no frame; a small table only for
a breakdown); a new topic, scope, metric or period, "phân tích lại", or an unsure question gets a
fresh answer. The kept results are built from the frame bank's recorded step-4 results exactly as
the engine keeps them (`followup.keep` after step 5), so a figure in a follow-up is a figure the
answer showed (`shown`)."""

from __future__ import annotations

import re
from typing import Any

import pytest

from juli_backend.services.analytics_agent import followup
from juli_backend.services.analytics_agent.frames import writer as fw
from tests.unit.analytics_agent.bank import runner
from tests.unit.analytics_agent.bank import test_frame_bank as fb

FILE = runner.BANK_DIR / "followup_cases.json"
CASES = runner.load_cases(FILE)
FRAMES = {c["id"]: c for c in fb.CASES}


async def kept_of(frame_id: str, decision: dict[str, Any] | None = None) -> dict[str, Any]:
    case = FRAMES[frame_id]
    rec = fb.record_of(case)
    rec.decision = dict(decision or {})
    s5, text = await fb.run_case(case)
    s5 = await fw.step5(
        rec, fb.FakeLLM(None), text=text, text_by_model=not case.get("advisor_text")
    )
    kept = followup.keep(rec, s5.event, s5.replace if s5.replace is not None else text)
    assert kept is not None
    return kept


def parsed_of(case: dict[str, Any]) -> dict[str, Any]:
    return {
        "restated": case["question"],
        "intents": [runner.intent_of(case.get("intents") or {})],
        "more": [],
    }


def shown_strings(kept: dict[str, Any]) -> str:
    return "\n".join([*runner.frame_strings({"blocks": kept["blocks"]}), kept.get("lead") or ""])


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
async def test_followup_case(case: dict[str, Any]) -> None:
    exp = case["expect"]
    previous = [await kept_of(f, case.get("decision")) for f in case["previous"]]
    pick = followup.classify(case["question"], parsed_of(case), previous)
    got = followup.answer(case["question"], pick.kept) if pick else None
    if exp["kind"] == "fresh":
        assert got is None, f"answered from a kept result: {got}"
        return
    assert pick is not None and got is not None, "not taken as a follow-up"
    assert pick.kept["question"] == FRAMES[exp["of"]]["question"]
    text = " ".join(e["text"] for e in got if e["type"] == "text_delta")
    frames = [e for e in got if e["type"] == "frame"]
    assert len(re.findall(r"[.!?](?:\s|$)", text)) <= followup.MAX_SENTENCES
    for w in exp.get("require") or []:
        assert w in text, f"lacks {w!r}: {text!r}"
    shown = shown_strings(pick.kept)
    for w in exp.get("shown") or []:  # the figure equals the shown table's
        assert w in text and w in shown, f"{w!r} not the shown figure"
    if "table" in exp:
        assert len(frames) == 1 and frames[0]["blocks"][0]["columns"] == exp["table"]
    else:
        assert not frames, "a follow-up gets no frame"


def test_the_bank_covers_the_owner_cases() -> None:
    ids = {c["id"] for c in CASES}
    follow = [c for c in CASES if c["expect"]["kind"] == "follow_up"]
    fresh = [c for c in CASES if c["expect"]["kind"] == "fresh"]
    assert len(follow) >= 6 and len(fresh) >= 6
    # the mock's three and #138's new-topic / scope / period / ambiguous cases
    assert {"fu-cpa", "fu-why-break-even", "fu-share-at-minimum"} <= ids
    assert {"fresh-ads-then-voucher", "fresh-product-a-then-b", "fresh-other-period",
            "fresh-ambiguous", "fu-named-earlier-answer"} <= ids  # fmt: skip
