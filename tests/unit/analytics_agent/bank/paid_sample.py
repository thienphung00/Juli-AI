"""The paid set's stratified sample of the generated combinations (owner, 26/11): every value of
every data dimension at least once, every mode, every `create_card` kind, every advice goal,
1..5 intents, mismatches, each in a rotating seller text variant (`text_variants.json`). The
real parser, router and advisor answer; the oracle and the gap rules judge, as in the free bank.

    PYTHONPATH=backend/src:. python -m tests.unit.analytics_agent.bank.paid_sample   # rewrite
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.unit.analytics_agent.bank import combos, text_variants
from tests.unit.analytics_agent.bank import dimensions as D

SAMPLE_FILE = Path(__file__).parent / "paid_sample.json"


#: create-card slots the paid question below does not state (it gives the product, the dates,
#: the amount, the minimum order and the quantity): a card type that requires one of them asks
#: for it (`create_card.REQUIRED`), which is the right answer, not a failure
CREATE_TEXT_LACKS = frozenset({"name", "start_hour"})


#: a seller's wording for a combination whose free-bank question is a placeholder (the free
#: bank gives the parse; "Câu hỏi chưa rõ" sent to the real parser asks nothing, so the paid
#: run answered unsupported): a vague why with no metric, and a product phrase two listings match
SELLER_QUESTION = {
    "ambiguous.chain.none": "Sao dạo này shop bán kém vậy?",
    "ambiguous.product.7d": "Doanh thu tự hủy 7 ngày qua bao nhiêu?",
}


#: owner #113: a question that names no period asks the period first (the real parse of
#: "Sao dạo này shop bán kém vậy?" names a metric; the free bank's parse names none and asks the
#: analysis): the paid run checks the window question
SELLER_EXPECT = {
    "ambiguous.chain.none": {
        "stop": ["needs_choice"],
        "needs_choice_item": "window",
        "no_events": ["data_answer"],
    },
}


def _strip(expect: dict[str, Any], family: str = "") -> dict[str, Any]:
    """The routes come from the fakes' classify in the free bank; the paid run has none. The
    free bank pins the wording (the scripted advisor's lead, a refusal's label); the real
    parse may name the scope or the metric another way, so the paid run checks the outcome:
    the stop reason of a refusal, the shape of the advice."""
    out = {k: v for k, v in expect.items() if k != "routes"}
    if out.get("stop") == ["not_applicable"]:
        out.pop("require", None)
    if family == "advise":
        out.pop("require", None)
        out["advice"] = True
    return out


def _create_expect(ct: str, expect: dict[str, Any]) -> dict[str, Any]:
    lacks = sorted(set(D.REQUIRED[ct]) & CREATE_TEXT_LACKS)
    if not lacks:
        return expect
    return {
        "stop": ["needs_choice"],
        "no_events": ["unsupported", "error"],
        "reason": f"the question does not say {', '.join(lacks)} (required for {ct})",
    }


def build() -> list[dict[str, Any]]:
    t = text_variants.load_table()
    kinds = text_variants.KINDS
    out: list[dict[str, Any]] = []

    def add(case: dict[str, Any], question: str) -> None:
        out.append(
            {
                "id": f"paid.{case['id']}.{kinds[len(out) % len(kinds)]}",
                "combo_id": case["id"],
                "text_kind": kinds[len(out) % len(kinds)],
                "question": question,
                "expect": _strip(case["expect"], case.get("family", "")),
                "paid": True,
                "area": case["family"],
            }
        )

    periods = [p.id for p in D.PERIODS]
    scopes = [s.id for s in D.SCOPES]
    outputs = list(D.OUTPUTS)
    for n, m in enumerate(D.metric_ids()):  # each metric once; the other dimensions rotate
        dims = {
            "period": periods[n % len(periods)],
            "scope": scopes[n % len(scopes)],
            "metric": m,
            "output": outputs[n % len(outputs)],
        }
        case = combos.data_case(dims["period"], dims["scope"], m, dims["output"])
        add(case, text_variants.question(dims, kinds[len(out) % len(kinds)], t))
    others = {c["id"]: c for c in combos.other_families()}
    for ct in D.CARD_TYPES:  # every card kind, every slot given
        case = others[f"create.{ct}.p1d1a1"]
        q = t["card_type"][ct][kinds[len(out) % len(kinds)]]
        add(
            {**case, "expect": _create_expect(ct, case["expect"])},
            f"{q} cho găng tay từ 10/10 đến 12/10, giảm 10%, đơn tối thiểu 100k, 20 suất",
        )
    for goal in D.GOALS:  # every advice goal
        case = others[f"advise.{goal}.plan.week_summary"]
        add(case, t["goal"][goal][kinds[len(out) % len(kinds)]] + " tuần tới?")
    for cid in (
        "analysis.none",
        "explain.pasted_why",
        "unsupported.gmv",
        "ambiguous.chain.none",
        "ambiguous.product.7d",
    ):
        case = others[cid]
        if cid in SELLER_EXPECT:
            case = {**case, "expect": SELLER_EXPECT[cid]}
        add(case, SELLER_QUESTION.get(cid, case["question"]))
    for n in D.INTENT_COUNTS:  # 1..5 intents in one message
        case = others[f"intents.mixed.{n}"]
        qs = [
            text_variants.question(
                {"period": "last_week", "scope": "shop", "metric": m, "output": "value"},
                "accent",
                t,
            )
            for m in ("gmv", "orders", "aov", "ctr", "roas")[:n]
        ]
        add(case, " và ".join(q.rstrip("?") for q in qs) + "?")
    mism = [c for c in combos.mismatch_family()]
    for c in mism[:: max(1, len(mism) // 12)][:12]:  # a spread of the mismatch cases
        metric_vi = t["metric"][c["dims"]["metric"]][kinds[len(out) % len(kinds)]]
        if c["dims"]["kind"] == "card":
            what = c["dims"]["card_kind"].replace("_", " ")
            add(c, f"Thẻ {what} có làm tăng {metric_vi} không?")
        else:
            add(c, f"{metric_vi} của {' '.join(combos._SCOPE_WORDS[c['dims']['mismatch']])}?")
    return out


def write() -> None:
    body = {
        "note": "Generated by paid_sample.py; not run by default (paid). Estimate first.",
        "cases": build(),
    }
    SAMPLE_FILE.write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def load() -> list[dict[str, Any]]:
    return list(json.loads(SAMPLE_FILE.read_text(encoding="utf-8"))["cases"])


if __name__ == "__main__":
    write()
