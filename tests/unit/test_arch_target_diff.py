"""ETL-V5 (V5-b, V5-d): target_diff in the extractor and its page section, on small fixtures."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


EX = _load("arch_extract_td", "scripts/arch/extract.py")
RD = _load("arch_render_td", "scripts/arch/render.py")

TARGET = {
    "levels": ["X", "L0", "L2", "L3"],
    "module": {
        "kernel": {"level": "X"},
        "ingest": {"level": "L0"},
        "warehouse": {"level": "L2"},
        "metrics": {"level": "L3"},
    },
    "map": {"core": ["kernel"], "data": ["ingest", "warehouse"], "calc": ["metrics"]},
    "table": {
        "orders": {"level": "L2", "writer": "warehouse"},
        "windows": {"level": "L3", "writer": "metrics"},
    },
    "retire": {"old_raw": {}, "bronze.*": {}},
    "pending": {"stock": {"spec": "s6.4 L1"}},
}


def _mods(**levels: str) -> list[dict]:
    return [{"module": m, "level": lv} for m, lv in levels.items()]


def _tables(*names: str) -> list[dict]:
    out = []
    for n in names:
        schema, _, t = n.rpartition(".")
        out.append({"schema": schema or "public", "table": t})
    return out


def _access(**writes: list[tuple[str, str]]) -> dict:
    return {
        t: {
            "write_sites": [
                {"file": f, "function": "f", "module": m, "op": "insert"} for m, f in sites
            ]
        }
        for t, sites in writes.items()
    }


def _diff(target, mods, tables, access):
    return EX.target_diff(target, mods, tables, access)


def test_absent_target_gives_an_empty_marked_diff():
    d = _diff(None, _mods(core="X"), _tables("orders"), {})
    assert d["present"] is False
    assert d["counts"] == dict(missing=0, extra=0, wrong_level=0, extra_writers=0, pending=0)


def test_no_diff_case():
    d = _diff(
        TARGET,
        _mods(core="X", data="L2", calc="L3"),
        _tables("orders", "windows"),
        _access(orders=[("data", "a.py")], windows=[("calc", "b.py")]),
    )
    assert d["present"] is True
    assert d["missing"] == dict(modules=[], tables=[])
    assert d["extra"] == dict(modules=[], tables=[], retired_still_exist=[])
    assert d["wrong_level"] == []
    assert d["extra_writers"] == []
    assert d["counts"]["pending"] == 1


def test_missing_module_and_table():
    d = _diff(TARGET, _mods(core="X", data="L2"), _tables("orders"), _access())
    assert d["missing"]["modules"] == ["metrics"]
    assert d["missing"]["tables"] == ["windows"]
    assert d["counts"]["missing"] == 2


def test_extra_module_table_and_retired_table_still_present():
    d = _diff(
        TARGET,
        _mods(core="X", data="L2", calc="L3", stray="L6"),
        _tables("orders", "windows", "mystery", "old_raw", "bronze.payloads"),
        _access(),
    )
    assert d["extra"]["modules"] == ["stray"]
    assert d["extra"]["tables"] == ["mystery"]
    assert d["extra"]["retired_still_exist"] == ["bronze.payloads", "old_raw"]
    assert d["counts"]["extra"] == 4


def test_wrong_level_only_when_no_target_level_matches():
    d = _diff(
        TARGET,
        _mods(core="L6", data="L0", calc="L3"),
        _tables(),
        _access(),
    )
    assert d["wrong_level"] == [
        {"module": "core", "level": "L6", "target_levels": {"kernel": "X"}}
    ]  # data L0 matches ingest L0 even though warehouse is L2


BE = "backend/src/juli_backend"


def test_two_packages_in_one_module_are_extra_writers():
    d = _diff(
        TARGET,
        _mods(core="X", data="L2", calc="L3"),
        _tables("orders"),
        _access(
            orders=[
                ("data", f"{BE}/services/alpha/w.py"),
                ("data", f"{BE}/services/beta/w.py"),
                ("data", f"{BE}/services/beta/v.py"),
            ]
        ),
    )
    assert d["extra_writers"] == [
        {
            "table": "orders",
            "target_writer": "warehouse",
            "signal": "packages",
            "packages": [
                {
                    "package": "services/alpha",
                    "module": "data",
                    "files": [f"{BE}/services/alpha/w.py"],
                },
                {
                    "package": "services/beta",
                    "module": "data",
                    "files": [f"{BE}/services/beta/v.py", f"{BE}/services/beta/w.py"],
                },
            ],
        }
    ]
    assert d["counts"]["extra_writers"] == 1


def test_one_package_with_two_files_is_not_an_extra_writer():
    d = _diff(
        TARGET,
        _mods(core="X", data="L2", calc="L3"),
        _tables("orders"),
        _access(
            orders=[("data", f"{BE}/services/alpha/w.py"), ("data", f"{BE}/services/alpha/v.py")]
        ),
    )
    assert d["extra_writers"] == []


def test_single_package_in_an_unmapped_module_is_the_second_signal():
    d = _diff(
        TARGET,
        _mods(core="X", data="L2", calc="L3"),
        _tables("orders"),
        _access(orders=[("core", f"{BE}/services/alpha/w.py")]),
    )
    assert [(e["signal"], e["packages"][0]["module"]) for e in d["extra_writers"]] == [
        ("module-map", "core")
    ]


def test_writer_package_groups_services_domains_and_repositories():
    assert EX.writer_package(f"{BE}/services/run_changes/recorder.py") == "services/run_changes"
    assert EX.writer_package(f"{BE}/services/sample_shop/reset.py") == "services/sample_shop"
    assert EX.writer_package(f"{BE}/services/ingest_dispatch.py") == "services/ingest_dispatch"
    assert EX.writer_package(f"{BE}/domains/stock_alert/services/s.py") == "domains/stock_alert"
    assert EX.writer_package(f"{BE}/repositories/commerce.py") == "repositories/commerce"
    assert EX.writer_package(f"{BE}/workers/tasks/kpi.py") == "workers/tasks/kpi"


def test_diff_is_deterministic():
    mods = _mods(core="L6", data="L0", calc="L3", stray="X")
    forward = _diff(
        TARGET,
        mods,
        _tables("orders", "mystery"),
        _access(orders=[("core", "z.py"), ("data", "a.py")]),
    )
    reverse = _diff(
        TARGET,
        mods,
        _tables("mystery", "orders"),
        _access(orders=[("data", "a.py"), ("core", "z.py")]),
    )
    assert json.dumps(forward) == json.dumps(reverse)


def _page(diff: dict) -> str:
    data = {
        "meta": {"alembic_head": "001", "repos": ["r"], "levels": ["X"]},
        "counts": dict(
            routes=0,
            tables=0,
            services=0,
            pages=0,
            tasks=0,
            beat=0,
            migrations=0,
            connector_routes=0,
        ),  # fmt: skip
        "modules": [],
        "services": [],
        "service_edges": [],
        "routes": [],
        "tables": [],
        "pages": [],
        "tasks": [],
        "beat": [],
        "stack": {"workspace": {}},
        "checks": {},
        "target_diff": diff,
    }
    return RD.render(data)


def test_page_shows_the_diff_section_with_counts_and_lists():
    d = _diff(TARGET, _mods(core="L6", stray="X"), _tables("mystery"), _access())
    page = _page(d)
    assert 'id="target-diff"' in page
    assert 'href="#target-diff"' in page
    assert f'id="td-missing-count">{d["counts"]["missing"]}<' in page
    assert f'id="td-extra-count">{d["counts"]["extra"]}<' in page
    assert "stray" in page and "mystery" in page


def test_page_has_no_section_without_a_target():
    page = _page(_diff(None, [], [], {}))
    assert 'id="target-diff"' not in page


@pytest.mark.timeout(180)
def test_extractor_adds_target_diff_from_the_snapshot():
    data = EX.extract(REPO)
    assert data["target_diff"]["present"] is True
    assert set(data["target_diff"]["counts"]) == {
        "missing",
        "extra",
        "wrong_level",
        "extra_writers",
        "pending",
    }
    assert data["target_diff"]["missing"][
        "modules"
    ]  # facts, inputs, measurement: no current module
