"""TP-1 (batch-1228-egress): the train merges at most 3 PRs and at most one migration PR."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


train = _load("tp1_train", REPO / "fasttrack" / "train.py")
MIG = "backend/src/juli_backend/database/migrations/versions/900_x.py"


def _pr(n: int) -> dict[str, Any]:
    return {"number": n, "head": {"ref": f"fasttrack/batch-{n}"}}


def _files(by_pr: dict[int, list[str]]):
    return lambda n: by_pr.get(n, ["docs/x.md"])


def test_five_candidates_select_three_in_order_and_note_the_other_two():
    cands = [_pr(n) for n in (11, 12, 13, 14, 15)]
    got, notes = train.apply_train_limits(cands, 3, _files({}))
    assert [p["number"] for p in got] == [11, 12, 13]
    assert notes == [
        "#14: over the train cap of 3, left for the next train",
        "#15: over the train cap of 3, left for the next train",
    ]


def test_two_migration_prs_take_the_first_and_note_the_second():
    cands = [_pr(1), _pr(2), _pr(3)]
    got, notes = train.apply_train_limits(cands, 3, _files({1: [MIG], 2: ["a.py", MIG]}))
    assert [p["number"] for p in got] == [1, 3]
    assert notes == ["#2: adds or changes a migration, one migration PR per train; next train"]


def test_a_skipped_migration_pr_does_not_use_a_slot():
    cands = [_pr(1), _pr(2), _pr(3), _pr(4)]
    got, _ = train.apply_train_limits(cands, 3, _files({1: [MIG], 2: [MIG]}))
    assert [p["number"] for p in got] == [1, 3, 4]


def test_the_deferred_migration_folder_counts_as_a_migration():
    deferred = "backend/src/juli_backend/database/migrations/deferred/103_x.py"
    assert train.is_migration_path(MIG)
    assert train.is_migration_path(deferred)
    assert not train.is_migration_path("backend/src/juli_backend/database/migrations/env.py")
    assert not train.is_migration_path("docs/migrations/versions/x.md")


def test_the_cap_comes_from_the_argument_and_a_bad_value_is_one():
    cands = [_pr(n) for n in (1, 2, 3, 4)]
    assert len(train.apply_train_limits(cands, 2, _files({}))[0]) == 2
    assert len(train.apply_train_limits(cands, 4, _files({}))[0]) == 4
    assert len(train.apply_train_limits(cands, 0, _files({}))[0]) == 1


def test_files_are_not_read_for_prs_past_the_cap():
    seen: list[int] = []

    def files(n: int) -> list[str]:
        seen.append(n)
        return []

    train.apply_train_limits([_pr(n) for n in (1, 2, 3, 4, 5)], 3, files)
    assert seen == [1, 2, 3]


def test_pr_files_reads_every_page_of_the_pr_files_api():
    pages = {1: [{"filename": f"f{i}"} for i in range(100)], 2: [{"filename": "last"}]}

    def api(method: str, path: str, body: Any = None) -> Any:
        assert method == "GET"
        return pages[int(path.rsplit("page=", 1)[1])]

    got = train.pr_files(api, "o/r", 7)
    assert len(got) == 101 and got[-1] == "last"


def test_workflow_exposes_max_batch_default_three_and_passes_it_to_plan():
    text = (REPO / ".github/workflows/fasttrack-train.yml").read_text()
    wf = yaml.safe_load(text)
    inp = wf[True]["workflow_dispatch"]["inputs"]["max_batch"]
    assert str(inp["default"]) == "3"
    assert '--max-batch "${MAX_BATCH:-3}"' in text
    assert "MAX_BATCH: ${{ inputs.max_batch }}" in text


def test_plan_parses_max_batch_default_three():
    ns = train.build_parser().parse_args(["plan"])
    assert ns.max_batch == 3
    assert train.build_parser().parse_args(["plan", "--max-batch", "2"]).max_batch == 2
