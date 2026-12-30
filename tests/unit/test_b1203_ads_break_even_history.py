"""Ads-card history (b1203b): each stored per-version result also leaves one history row (engine
version + break-even ROAS), so an ENGINE_VERSION flip can be counted after the per-version result
is overwritten. Data only: no figure shown changes."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from types import SimpleNamespace
from typing import Any

from juli_backend.services.shopee_recommendations import result_store as rs


def _ads_block(engine: str, roas: float | None, at: str = "2026-12-03T13:40:00") -> dict:
    return {
        "engine_version": engine,
        "computed_at": at,
        "inputs_hash": "h",
        "option": {"ads": {"break_even_roas": roas}},
    }


def test_a_changed_engine_or_value_adds_one_row_and_a_repeat_adds_none():
    meta: dict = {}
    rs.note_history(meta, {1: _ads_block("e1", 2.9944)})
    rs.note_history(meta, {1: _ads_block("e1", 2.9944, at="2026-12-04T01:00:00")})
    assert len(rs.history_of(meta)) == 1
    rs.note_history(meta, {1: _ads_block("e2", 2.9944)})
    rs.note_history(meta, {1: _ads_block("e2", 2.3321)})
    got = rs.history_of(meta, 1)
    assert [(g["engine_version"], g["break_even_roas"]) for g in got] == [
        ("e1", 2.9944),
        ("e2", 2.9944),
        ("e2", 2.3321),
    ]
    assert got[0]["version"] == 1 and got[0]["computed_at"] == "2026-12-03T13:40:00"


def test_versions_are_kept_apart_and_a_missing_break_even_is_recorded_as_none():
    meta: dict = {}
    rs.note_history(meta, {1: _ads_block("e1", 2.5), 2: _ads_block("e1", None)})
    assert [(g["version"], g["break_even_roas"]) for g in rs.history_of(meta)] == [
        (1, 2.5),
        (2, None),
    ]
    assert rs.history_of(meta, 2)[0]["break_even_roas"] is None


def test_a_non_ads_result_leaves_no_history_and_the_cap_holds():
    meta: dict = {}
    rs.note_history(
        meta, {1: {"engine_version": "e1", "option": {"ads": None}}, 2: {"option": None}}
    )
    assert rs.META_HISTORY not in meta and rs.history_of(meta) == []
    for i in range(rs.HISTORY_KEEP + 5):
        rs.note_history(meta, {1: _ads_block(f"e{i}", 2.0)})
    rows = rs.history_of(meta, 1)
    assert len(rows) == rs.HISTORY_KEEP and rows[-1]["engine_version"] == f"e{rs.HISTORY_KEEP + 4}"


async def test_save_keeps_the_history_when_the_result_is_overwritten(monkeypatch):
    shop_id, card_id = uuid.uuid4(), uuid.uuid4()
    # the ``action_cards`` row's shape: ``save`` hands its shop and id to the decisions mirror
    row = SimpleNamespace(metadata_json="{}", shop_id=shop_id, id=card_id)
    state = {"row": row}
    mirrored: list[tuple[Any, Any, dict]] = []

    async def fake_row(_s: Any, _shop: Any, _card: Any) -> Any:
        return state["row"]

    async def follow_meta(_s: Any, shop: Any, card: Any, meta: Any) -> None:
        mirrored.append((shop, card, json.loads(json.dumps(meta, default=str))))

    monkeypatch.setattr(rs, "_row", fake_row)
    monkeypatch.setattr(rs.decisions.writer, "follow_meta", follow_meta)
    first, second = _ads_block("e1", 2.9944), _ads_block("e2", 3.1)
    await rs.save(None, shop_id, card_id, {}, {1: first}, status=None)
    await rs.save(None, shop_id, card_id, {}, {1: second}, status=None)
    meta = json.loads(row.metadata_json)
    assert meta[rs.META_RESULTS]["1"]["engine_version"] == "e2"  # overwritten, as before
    assert [(h["engine_version"], h["break_even_roas"]) for h in rs.history_of(meta, 1)] == [
        ("e1", 2.9944),
        ("e2", 3.1),
    ]
    assert datetime.fromisoformat(rs.history_of(meta, 1)[0]["computed_at"]).year == 2026
    assert [h["engine_version"] for h in await rs.card_history(None, shop_id, card_id)] == [
        "e1",
        "e2",
    ]
    # each save mirrors the whole stored metadata, history included (ETL-R5 follow_meta)
    assert [(s, c) for s, c, _ in mirrored] == [(shop_id, card_id)] * 2
    assert mirrored[-1][2] == meta


def test_a_junk_break_even_is_none_and_adds_no_row():
    import math

    for junk in ("n/a", True, False, math.nan, math.inf, -math.inf, [1], {"a": 1}, None):
        assert rs.break_even_roas_of(_ads_block("e1", junk)) is None
        meta: dict = {}
        rs.note_history(meta, {1: _ads_block("e1", junk)})  # never raises
        rs.note_history(meta, {1: _ads_block("e1", junk)})
        assert len(rs.history_of(meta)) <= 1
    assert rs.break_even_roas_of({"option": {}}) is None
    assert rs.break_even_roas_of(None) is None
    assert rs.break_even_roas_of(_ads_block("e1", 3)) == 3.0
    assert rs.break_even_roas_of(_ads_block("e1", 2.5)) == 2.5


def test_a_nan_repeated_never_grows_the_history():
    import math

    meta: dict = {}
    for _ in range(5):
        rs.note_history(meta, {1: _ads_block("e1", math.nan)})
    assert len(rs.history_of(meta)) == 1
