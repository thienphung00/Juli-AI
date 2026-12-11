"""Frames are step 5 only (owner #128, F1): a frame given a recorded step-4 result makes no
database, engine or chain call, and picks no window; the model's block pick is checked by code;
"ROAS x (Shopee: y)" when the two differ (F5); the engine emits the frame after the answer."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, cast

import pytest

from juli_backend.services.analytics_agent.frames import blocks as B
from juli_backend.services.analytics_agent.frames import writer as fw
from juli_backend.services.analytics_agent.frames.contract import Step4
from tests.unit.analytics_agent.bank import test_frame_bank as bank
from tests.unit.analytics_agent.fakes import FakeEntityData, FakeLLM

FRAMES_DIR = Path(fw.__file__).parent
#: what a frame may never reach: sessions, the services, the engine, the chains, a window
FORBIDDEN_IMPORTS = (
    "sqlalchemy",
    "juli_backend.services.analytics_agent.data_service",
    "juli_backend.services.analytics_agent.cards_service",
    "juli_backend.services.analytics_agent.chains",
    "juli_backend.services.analytics_agent.engine",
    "juli_backend.services.analytics_agent.windows",
    "juli_backend.services.analytics_agent.advisor",
    "juli_backend.services.shopee_",
    "juli_backend.db",
)


def test_frame_modules_import_no_session_engine_or_window() -> None:
    bad = []
    for path in FRAMES_DIR.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else []
            )
            bad += [f"{path.name}: {n}" for n in names if n.startswith(FORBIDDEN_IMPORTS)]
    assert not bad


class _Touched(AssertionError):
    pass


def _boom(*_a: Any, **_k: Any) -> Any:
    raise _Touched("a frame touched a session / the engine / a chain")


@pytest.fixture
def no_io(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every door to data: a session, the real adapters, the card engine, the chains."""
    from sqlalchemy.ext.asyncio import AsyncSession

    from juli_backend.services.analytics_agent import chains, data_service
    from juli_backend.services.analytics_agent.cards_service import ServiceCardEngine

    for name in ("execute", "scalar", "scalars", "get", "begin"):
        monkeypatch.setattr(AsyncSession, name, _boom)
    monkeypatch.setattr(AsyncSession, "__init__", _boom)
    monkeypatch.setattr(data_service.ServiceData, "__init__", _boom)
    monkeypatch.setattr(ServiceCardEngine, "__init__", _boom)
    monkeypatch.setattr(ServiceCardEngine, "engine_card", _boom)
    monkeypatch.setattr(ServiceCardEngine, "build_custom", _boom)
    monkeypatch.setattr(chains, "run_chain", _boom)


def test_the_guard_itself_fires(no_io: None) -> None:
    from juli_backend.services.analytics_agent import data_service

    with pytest.raises(_Touched) as excinfo:
        data_service.ServiceData(cast(Any, None), cast(Any, None))
    assert excinfo.type is _Touched


@pytest.mark.parametrize("case", bank.CASES, ids=[c["id"] for c in bank.CASES])
async def test_a_frame_given_a_recorded_result_makes_no_db_or_engine_call(
    case: dict[str, Any], no_io: None
) -> None:
    s5, _ = await bank.run_case(case)
    assert (s5.event is None) == (case["expect"].get("frame", "?") is None)


def test_roas_shows_shopee_in_brackets_only_when_different() -> None:
    assert B.roas_cell(3.99, 5.81) == f"{B.show('roas', 3.99)} (Shopee: {B.show('roas', 5.81)})"
    assert B.roas_cell(3.99, 3.99) == B.show("roas", 3.99)
    assert B.roas_cell(3.99, None) == B.show("roas", 3.99)
    assert B.roas_cell(None, 5.81) == B.NODATA


def test_a_missing_figure_is_a_dash_never_zero() -> None:
    assert B.show("gmv", None) == B.NODATA and B.signed(None) == B.NODATA
    assert B.signed(0) == B.show("profit", 0)


GENERIC = Step4(
    events=[
        {"type": "meta", "window_vi": "24/10–30/10", "fresh_vi": "Số liệu đến hết 30/10"},
        {"type": "data_answer", "title_vi": "GMV", "value": "4.000.000đ", "value_raw": 4e6},
        {
            "type": "card",
            "kind": "title",
            "kind_vi": "Tên sản phẩm",
            "title_vi": "Tên sản phẩm — Bình nước",
            "versions": [],
        },
    ],
    question="GMV tuần này thế nào?",
)


def test_generic_pick_is_checked_by_code() -> None:
    cands = ["data", "cards"]
    assert fw.checked_order('{"khối": ["cards", "data"]}', cands) == ["cards", "data"]
    assert fw.checked_order('{"khối": ["cards", "bịa", "cards"]}', cands) is None  # no data
    assert fw.checked_order('{"khối": ["bịa", "data"]}', cands) == ["data"]
    assert fw.checked_order("không phải JSON", cands) is None


async def test_the_model_orders_the_generic_blocks() -> None:
    llm = FakeLLM(None, text='{"khối": ["cards", "data"]}')
    s5 = await fw.step5(GENERIC, llm, text="", text_by_model=True)
    assert s5.event is not None and s5.event["frame"] == "generic"
    assert [b["name"] for b in s5.event["blocks"]] == ["cards", "data"]


async def test_a_bad_pick_falls_back_to_the_default_order() -> None:
    llm = FakeLLM(None, text='{"khối": ["cards"]}')
    s5 = await fw.step5(GENERIC, llm, text="", text_by_model=True)
    assert s5.event is not None
    assert [b["name"] for b in s5.event["blocks"]] == ["data", "cards"]


async def test_a_code_lead_replaces_the_text_and_no_slot_is_asked() -> None:
    """#137 (6): the ads frame's lead is code's (verdict + one action); no model slot call."""
    case = next(c for c in bank.CASES if c["id"] == "fair-a-q6")
    llm = FakeLLM(None, text="Câu do model viết.")
    s5 = await fw.step5(bank.record_of(case), llm, text="Lead do code viết.", text_by_model=False)
    assert s5.replace is not None and s5.replace.startswith("NHOM/02 dưới hoà vốn")
    assert s5.event is not None and "slot" not in [b["name"] for b in s5.event["blocks"]]
    assert not llm.text_calls


async def test_engine_emits_the_frame_after_a_campaign_answer() -> None:
    from juli_backend.services.analytics_agent import followup
    from tests.unit.analytics_agent.test_engine import go
    from tests.unit.analytics_agent.test_j_windows_entities import CAMPS, _lookup_jev, _shop
    from tests.unit.analytics_agent.test_routing import intent
    from tests.unit.analytics_agent.test_summary_break_even import _REQ

    data = FakeEntityData(_shop(), entity={"campaigns": CAMPS})
    it = intent(question_type="status", entity_phrase="ad campaign", metric_phrase="roas")
    llm = FakeLLM({"restated_vi": "câu hỏi", "intents": [it]}, text="Doanh thu 0đ.")
    sink, res = await go(_REQ, llm=llm, jev=_lookup_jev("roas"), data=data)
    frames = sink.of("frame")
    assert len(frames) == 1 and frames[0]["frame"] == "ads"
    assert frames[0]["blocks"][0]["name"] == "ads_main"
    # owner #136/#138: the answer's step-4 result is kept with it, after the frame
    # (D435: and, before it, one carry record: the product and period the answer ran on)
    kept = sink.of("kept")
    assert len(kept) == 2 and kept[0]["kept"]["v"] == followup.CARRY_VERSION
    assert kept[1]["kept"]["topic"] == "ads" and kept[1]["kept"]["entities"]
    step = next(r for r in res.routing if r.get("step") == "frame")
    assert step["frame"] == "ads"
    types = [e["type"] for e in sink.events]
    assert types.index("frame") > types.index("data_answer")


async def test_engine_renders_a_refusal_as_today() -> None:
    from tests.unit.analytics_agent.test_engine import go
    from tests.unit.analytics_agent.test_summary_break_even import _REQ

    llm = FakeLLM(None)  # the parse fails: template buttons, no frame
    sink, _ = await go(_REQ, llm=llm, jev=None, data=FakeEntityData({}))
    assert not sink.of("frame")


DEMO_FIXTURES = (
    Path(__file__).parents[4] / "apps/demo/src/components/juli/__tests__/frame-fixtures.json"
)


async def test_the_chat_page_fixtures_are_the_backend_frames() -> None:
    """The Chat page's frame tests render exactly what step 5 emits (contract in sync)."""
    import json

    want = json.loads(DEMO_FIXTURES.read_text(encoding="utf-8"))
    for cid, event in want.items():
        case = next(c for c in bank.CASES if c["id"] == cid)
        s5, _ = await bank.run_case(case)
        assert s5.event == event, f"{cid}: regenerate {DEMO_FIXTURES.name} from the frame bank"


async def test_card_rows_carry_their_card() -> None:
    case = next(c for c in bank.CASES if c["id"] == "frame-next-steps")
    s5, _ = await bank.run_case(case)
    assert s5.event is not None
    steps = next(b for b in s5.event["blocks"] if b["name"] == "next_cards")
    assert steps["refs"] == ["d_x", "JC-0001-0002"]
