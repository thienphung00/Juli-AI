"""contracts/ is generated from the backend code and must never be stale (split Phase 2, D453).

`scripts/contracts/generate.py --check` is the one gate: every committed file under
`contracts/` must equal what its producer builds now, and no file may lack a producer.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from tests.support import fresh_compare as fc

REPO_ROOT = Path(__file__).resolve().parents[2]
REGEN = "python scripts/contracts/generate.py"
GENERATE = REPO_ROOT / "scripts" / "contracts" / "generate.py"


def _load_generate():
    assert GENERATE.exists(), "scripts/contracts/generate.py is missing"
    spec = importlib.util.spec_from_file_location("contracts_generate", GENERATE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_contracts_are_fresh() -> None:
    generate = _load_generate()
    problems = generate.check()
    assert problems == [], "contracts/ is stale; run python scripts/contracts/generate.py"


def test_the_four_contracts_exist_and_are_non_empty() -> None:
    generate = _load_generate()
    outputs = {p.OUTPUT for p in generate.load_producers()}
    assert {
        "openapi.json",
        "metric-registry.json",
        "agent-events.json",
        "banned-patterns.json",
    } <= outputs
    for name in (
        "openapi.json",
        "metric-registry.json",
        "agent-events.json",
        "banned-patterns.json",
    ):
        data = json.loads((REPO_ROOT / "contracts" / name).read_text(encoding="utf-8"))
        assert data, name


def test_output_is_deterministic() -> None:
    generate = _load_generate()
    first = {p.OUTPUT: generate.render(p.build()) for p in generate.load_producers()}
    second = {p.OUTPUT: generate.render(p.build()) for p in generate.load_producers()}
    assert {k: fc.digest(v) for k, v in first.items()} == {
        k: fc.digest(v) for k, v in second.items()
    }


# --- generated web client (split Phase 2 Wave B, B1) ---------------------------------------

WEB_CLIENT_OUTPUT = "web-client/openapi.ts"
SYNC_STATUS_OPERATION = "get_current_shop_sync_status_v1_shops_me_sync_status_get"


def _web_client_producer():
    generate = _load_generate()
    by_output = {p.OUTPUT: p for p in generate.load_producers()}
    assert WEB_CLIENT_OUTPUT in by_output, "no producer writes contracts/web-client/openapi.ts"
    return generate, by_output[WEB_CLIENT_OUTPUT]


def test_render_keeps_json_bytes_and_writes_text_verbatim() -> None:
    generate = _load_generate()
    obj = {"b": [1, "đ"], "a": None}
    assert (
        generate.render(obj) == json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    )
    text = "// a\nexport type X = string;\n"
    assert generate.render(text) == text


def test_json_contracts_are_byte_identical_to_the_committed_files() -> None:
    generate = _load_generate()
    for producer in generate.load_producers():
        if not producer.OUTPUT.endswith(".json"):
            continue
        committed = (REPO_ROOT / "contracts" / producer.OUTPUT).read_text(encoding="utf-8")
        rendered = generate.render(producer.build())
        assert fc.digest(rendered) == fc.digest(committed), fc.stale_message(
            f"contracts/{producer.OUTPUT}", committed, rendered, REGEN
        )
    assert generate.main(["--check"]) == 0


def test_web_client_is_generated_typed_and_whitelisted() -> None:
    generate, producer = _web_client_producer()
    text = generate.render(producer.build())
    assert text.startswith("// generated — do not edit.")
    assert "python scripts/contracts/generate.py" in text.splitlines()[1]
    assert producer.OPERATIONS == (SYNC_STATUS_OPERATION,)
    assert '"/v1/shops/me/sync-status": {' in text
    assert "SyncStatusResponse: {" in text
    assert "data_through: string | null;" in text
    assert '"x-shop-id": string;' in text
    # only the whitelisted operation is emitted
    assert text.count("operationId") == 0
    assert "/v1/demo/" not in text
    # deterministic: no timestamp, same bytes twice
    again = generate.render(producer.build())
    assert fc.digest(text) == fc.digest(again), fc.stale_message(
        WEB_CLIENT_OUTPUT, text, again, REGEN
    )
    assert not any(token in text for token in ("2026-", "Generated at", "generatedAt"))


def test_web_client_changes_when_the_sync_status_schema_changes() -> None:
    import copy

    _, producer = _web_client_producer()
    doc = producer.load_openapi()
    before = producer.build_from(doc)
    changed = copy.deepcopy(doc)
    changed["components"]["schemas"]["SyncStatusResponse"]["properties"]["late"] = {
        "type": "string"
    }
    after = producer.build_from(changed)
    assert before != after
    assert "late: string;" in after
    committed = (REPO_ROOT / "contracts" / WEB_CLIENT_OUTPUT).read_text(encoding="utf-8")
    assert fc.digest(committed) == fc.digest(before), fc.stale_message(
        f"contracts/{WEB_CLIENT_OUTPUT}", committed, before, REGEN
    )
