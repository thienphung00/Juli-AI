"""Follow-ups in the engine (owner #136 / #138): with the conversation's kept results handed in,
a follow-up answers from the one it refers to -- no data read, no Jev, no frame -- and keeps it
for the next turn; a new question in the same conversation runs fresh."""

from __future__ import annotations

from dataclasses import replace

from juli_backend.services.analytics_agent import followup
from tests.unit.analytics_agent.bank.test_followup_bank import kept_of
from tests.unit.analytics_agent.fakes import FakeEntityData, FakeJev, FakeLLM
from tests.unit.analytics_agent.test_engine import go
from tests.unit.analytics_agent.test_j_windows_entities import CAMPS, _lookup_jev, _shop
from tests.unit.analytics_agent.test_routing import intent
from tests.unit.analytics_agent.test_summary_break_even import _REQ


async def test_a_follow_up_reads_the_kept_result_and_runs_nothing() -> None:
    kept = await kept_of("mock-ads")
    data = FakeEntityData(_shop(), entity={"campaigns": CAMPS})
    jev = FakeJev(lambda s, q: (_ for _ in ()).throw(AssertionError("Jev asked")))
    llm = FakeLLM(
        {
            "restated_vi": "CPA của QC/01",
            "intents": [intent(question_type="status", time_phrase=None)],
        }
    )
    req = replace(_REQ, text="CPA của QC/01 là bao nhiêu?", previous=[kept])
    sink, res = await go(req, llm=llm, jev=jev, data=data)
    assert res.stop_reasons == [followup.STOP]
    # no step-4 recompute: the only read is the ask's freshness day, made before the parse
    assert data.calls == ["last_complete_day"]  # R1: the anchor query (facts.anchor)
    assert not sink.of("frame") and not sink.of("data_answer")
    text = "".join(e["text"] for e in sink.of("text_delta"))
    assert text.startswith("CPA của QC/01 trong 23/11–28/11 là")
    assert sink.of("kept")[0]["kept"] == kept  # kept again: the next follow-up reads it too
    assert any(r.get("step") == "follow_up" for r in res.routing)


async def test_a_new_topic_in_the_same_conversation_runs_fresh() -> None:
    kept = await kept_of("mock-voucher-plan")
    data = FakeEntityData(_shop(), entity={"campaigns": CAMPS})
    it = intent(question_type="status", entity_phrase="ad campaign", metric_phrase="roas")
    llm = FakeLLM({"restated_vi": "câu hỏi", "intents": [it]}, text="Doanh thu 0đ.")
    req = replace(_REQ, text="ROAS chiến dịch quảng cáo thế nào?", previous=[kept])
    sink, res = await go(req, llm=llm, jev=_lookup_jev("roas"), data=data)
    assert followup.STOP not in res.stop_reasons
    assert data.calls  # computed fresh
    frames = sink.of("frame")
    assert frames and frames[0]["frame"] == "ads"
    assert sink.of("kept")[-1]["kept"]["topic"] == "ads"  # its own result, kept for the next
