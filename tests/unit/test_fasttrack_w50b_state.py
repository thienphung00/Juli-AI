"""W50b (grill 2026-12-07 G9/G10, rows B4 + B6): `ask` searches the docs first, `decide`
checks the rules, components on batches/items/claims, `check` blocks writes outside the
batch's components, `msg` + unread messages, session-name hint for the SessionStart hook.

The components/rules API (`fasttrack/components.py`, track t3) is replaced by a small
self-contained fallback here, so these tests do not depend on the real map. No network,
no database."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


state = _load("w50b_state", REPO / "fasttrack" / "state.py")

BATCH = "fasttrack/batch-x-pipeline"


# ---------------------------------------------------------------------- fallback API (t3)


@dataclass(frozen=True)
class _Comp:
    name: str
    paths: tuple[str, ...]
    docs: tuple[str, ...]
    rules: tuple[str, ...]


@dataclass(frozen=True)
class _Rule:
    id: str
    text: str
    terms: tuple[str, ...]
    source: str
    components: tuple[str, ...] = ()


_COMPS = {
    "pipeline": _Comp("pipeline", ("fasttrack/",), ("docs/pipeline.md",), ("R5",)),
    "metrics": _Comp("metrics", ("backend/metrics/",), ("docs/metrics.md",), ("R1", "R4")),
    "ui-shared": _Comp("ui-shared", ("packages/ui/",), (), ()),
}
_RULES = [
    _Rule(
        "R1",
        "Every metric formula lives only in the registry.",
        ("metric registry", "formula"),
        "memo",
        ("metrics",),
    ),
    _Rule("R4", "No tax calculation in profit.", ("tax",), "memo", ("metrics",)),
    _Rule(
        "R5",
        "Everything is automatic: no manual backfill.",
        ("manual", "recompute"),
        "memo",
        ("all",),
    ),
    _Rule("R3", "Ưu đãi is a cost.", ("ưu đãi", "can("), "memo", ("metrics",)),
]


def _component_of(path: str, comps: dict) -> str | None:
    hits = [n for n, c in comps.items() if any(path.startswith(p) for p in c.paths)]
    return hits[0] if len(hits) == 1 else None


def _assign_test(path, comps, root, tracked, explicit=None):
    """t3's assign_test stand-in: by filename keyword."""
    for name in comps:
        if f"test_{name}_" in path:
            return name, "keyword"
    return None, "none"


FALLBACK = SimpleNamespace(
    load_components=lambda root: dict(_COMPS),
    component_of=_component_of,
    assign_test=_assign_test,
    load_test_assignments=lambda root: {},
    docs_for=lambda comp, comps: list(comps[comp].docs) if comp in comps else [],
    load_rules=lambda root: list(_RULES),
)


# ---------------------------------------------------------------------- fixtures


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


GLOSSARY = """# Glossary

Shop+ is the same entity as Shop: the Shop tab surface. It is not a separate shop.

DVHT means Dich vu hien thi, part of the main ads builder.
"""

PIPELINE_DOC = """# Pipeline

Intro line.

The deploy tag is pushed only by the owner with tag-deploy.sh, one tag at a time,
never with --tags.
"""


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    r = tmp_path / "r"
    (r / "fasttrack").mkdir(parents=True)
    (r / "docs").mkdir()
    (r / "fasttrack" / "GLOSSARY.md").write_text(GLOSSARY)
    (r / "fasttrack" / "DECISIONS.md").write_text(
        "# Decisions\n\n- **D1** — the deploy branch is frozen; the session hook warns.\n"
    )
    (r / "docs" / "pipeline.md").write_text(PIPELINE_DOC)
    (r / "docs" / "metrics.md").write_text("# Metrics\n\nGMV is the shop total.\n")
    grill = tmp_path / "grill"
    grill.mkdir()
    (grill / "pipeline-grill-2026-01-01.md").write_text(
        "# Grill\n\n- G1: the session start hook injects the batch ledger.\n"
    )
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.com")
    _git(r, "config", "user.name", "t")
    (r / "fasttrack" / "x.py").write_text("x = 1\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    monkeypatch.chdir(r)
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(state, "GRILL_GLOB", str(grill / "pipeline-grill-*.md"))
    monkeypatch.setattr(state, "_components_api", lambda: FALLBACK)
    return r


def _with_goals(args: list[str]) -> list[str]:
    """batch 9 tc-goals: decide and ask --rec need --goals; these tests check other rows,
    so they score every goal neutral (the goals rows are tested in test_fasttrack_b9_goals)."""
    needs = args[:1] == ["decide"] or (args[:1] == ["ask"] and "--rec" in args)
    if needs and "--goals" not in args:
        return [*args, "--goals", " ".join(f"{g.id}:0" for g in state.load_goals())]
    return args


def st_main(*args: str) -> int:
    return state.main(_with_goals(list(args)))


def _state() -> dict:
    return json.loads((state.state_dir() / "STATE.json").read_text())


def _events() -> list[dict]:
    p = state.state_dir() / "events.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def _batch(*components: str) -> None:
    with state.locked_state() as st:
        st["batches"][BATCH] = {"status": "building", "notes": []}
        if components:
            st["batches"][BATCH]["components"] = list(components)


# ---------------------------------------------------------------------- B4: ask


def test_answerable_question_is_refused_with_passage(repo, capsys):
    _batch("pipeline")
    rc = st_main(
        "ask",
        "Is Shop+ the same entity as Shop?",
        "--batch",
        BATCH,
        "--rec",
        "yes",
    )
    out = capsys.readouterr().out
    assert rc == 4
    assert out.startswith("answered by fasttrack/GLOSSARY.md:3: Shop+ is the same entity")
    assert _state()["asks"] == []
    assert [e["kind"] for e in _events()][-1] == "ask-answered-by-docs"


def test_component_doc_is_searched(repo, capsys):
    _batch("pipeline")
    rc = st_main(
        "ask", "Who pushes the deploy tag, only the owner?", "--batch", BATCH, "--rec", "owner"
    )
    out = capsys.readouterr().out
    assert rc == 4
    assert "docs/pipeline.md:5:" in out


def test_unanswerable_question_recorded_with_attachments(repo, capsys):
    _batch("pipeline")
    rc = st_main(
        "ask",
        "Does the session start hook push the deploy tag?",
        "--batch",
        BATCH,
        "--rec",
        "no",
        "--checked",
        "docs/pipeline.md, fasttrack/GLOSSARY.md",
        "--rules",
        "R5,R1",
    )
    assert rc == 0
    assert capsys.readouterr().out.strip() == "Q1"
    ask = _state()["asks"][0]
    assert ask["checked"] == ["docs/pipeline.md", "fasttrack/GLOSSARY.md"]
    assert ask["rules"] == ["R5", "R1"]
    files = [a["file"] for a in ask["attached"]]
    assert len(files) == 3
    assert [Path(f).name for f in files] == [
        "pipeline.md",
        "pipeline-grill-2026-01-01.md",  # ties: component docs, grill pages, then DECISIONS
        "DECISIONS.md",
    ]
    assert all(0.5 <= a["score"] < 0.8 for a in ask["attached"])
    assert all(isinstance(a["line"], int) and a["passage"] for a in ask["attached"])


def test_no_match_records_without_attachments(repo, capsys):
    _batch("pipeline")
    rc = st_main("ask", "Which colour palette for invoices?", "--batch", BATCH, "--rec", "x")
    assert rc == 0
    assert "attached" not in _state()["asks"][0]


def test_not_answered_records_ask_with_matched_passage(repo, capsys):
    _batch("pipeline")
    rc = st_main(
        "ask",
        "Is Shop+ the same entity as Shop?",
        "--batch",
        BATCH,
        "--rec",
        "yes",
        "--not-answered",
        "the glossary predates the Shop+ split",
    )
    assert rc == 0
    ask = _state()["asks"][0]
    assert ask["not_answered"] == "the glossary predates the Shop+ split"
    assert ask["attached"][0]["file"] == "fasttrack/GLOSSARY.md"
    assert ask["attached"][0]["line"] == 3
    ev = [e for e in _events() if e["kind"] == "ask-docs-overridden"]
    assert ev[0]["id"] == 1
    assert ev[0]["file"] == "fasttrack/GLOSSARY.md"


def test_recorded_decision_answers(repo, capsys):
    _batch("pipeline")
    with state.locked_state() as st:
        st["decisions"].append(
            {"id": 7, "text": "Release notes go into the weekly email digest.", "at": "x"}
        )
    rc = st_main(
        "ask", "Do release notes go into the weekly email digest?", "--batch", BATCH, "--rec", "y"
    )
    assert rc == 4
    assert capsys.readouterr().out.startswith("answered by state.py:D7: Release notes")


def test_number_mismatch_is_never_strong(repo, capsys):
    _batch("pipeline")
    with state.locked_state() as st:
        st["decisions"].append(
            {"id": 2, "text": "Stock alert email sends at 07:00 daily.", "at": "x"}
        )
    rc = st_main("ask", "Stock alert email sends at 08:00 daily?", "--batch", BATCH, "--rec", "y")
    assert rc == 0
    assert _state()["asks"][0]["attached"][0]["file"] == "state.py:D2"


def test_legacy_ask_without_batch_skips_search(repo, capsys):
    rc = st_main("ask", "Is Shop+ the same entity as Shop?", "--session", "s1")
    assert rc == 0
    out = capsys.readouterr()
    assert out.out.strip() == "ask #1 recorded (Q1)"
    assert "WARN no --batch: docs not searched" in out.err
    assert "attached" not in _state()["asks"][0]


def test_ask_without_components_api_still_records(repo, monkeypatch, capsys):
    monkeypatch.setattr(state, "_components_api", lambda: None)
    _batch("pipeline")
    rc = st_main("ask", "Is the deploy branch frozen on Fridays?", "--batch", BATCH, "--rec", "n")
    assert rc == 0
    assert _state()["asks"][0]["id"] == 1


def test_duplicate_check_still_runs_first(repo, capsys):
    _batch("pipeline")
    assert st_main("ask", "Which colour palette for invoices?", "--batch", BATCH, "--rec", "x") == 0
    assert st_main("ask", "Which colour palette for invoices?", "--batch", BATCH, "--rec", "x") == 3


# ---------------------------------------------------------------------- B4: decide


def test_conflicting_decide_refused(repo, capsys):
    _batch("metrics")
    rc = st_main("decide", "Add a household tax line to profit", "--batch", BATCH)
    out = capsys.readouterr().out
    assert rc == 5
    assert "R4: No tax calculation in profit." in out
    assert _state()["decisions"] == []


def test_decide_accepted_with_consistent(repo, capsys):
    _batch("metrics")
    rc = st_main("decide", "Keep tax at 0 in profit", "--batch", BATCH, "--consistent")
    assert rc == 0
    d = _state()["decisions"][0]
    assert d["consistent_with"] == ["R4"]


def test_decide_accepted_with_override(repo, capsys):
    _batch("metrics")
    rc = st_main(
        "decide",
        "Add a household tax line to profit",
        "--batch",
        BATCH,
        "--overrides",
        "R4",
        "--reason",
        "owner changed the tax rule",
    )
    assert rc == 0
    d = _state()["decisions"][0]
    assert d["overrides"] == {"rule": "R4", "reason": "owner changed the tax rule"}
    ev = [e for e in _events() if e["kind"] == "rule-override"]
    assert ev[0]["rule"] == "R4"
    assert ev[0]["decision"] == 1


def test_override_needs_reason(repo, capsys):
    _batch("metrics")
    rc = st_main("decide", "Add tax", "--batch", BATCH, "--overrides", "R4")
    assert rc == 1
    assert "--reason" in capsys.readouterr().err


def test_decide_rules_scoped_to_batch_components(repo, capsys):
    _batch("pipeline")  # R4 binds metrics only; R5 binds all
    assert st_main("decide", "Add a household tax line to profit", "--batch", BATCH) == 0
    assert st_main("decide", "A manual backfill step for the owner", "--batch", BATCH) == 5


def test_legacy_decide_warns_only(repo, capsys):
    rc = st_main("decide", "Add a household tax line to profit", "--session", "s1")
    out = capsys.readouterr()
    assert rc == 0
    assert "WARN overlaps R4: No tax calculation in profit." in out.out
    assert _state()["decisions"][0]["text"] == "Add a household tax line to profit"


def test_decide_without_overlap_unchanged(repo, capsys):
    _batch("metrics")
    assert st_main("decide", "Use blue for buttons", "--batch", BATCH) == 0
    assert "consistent_with" not in _state()["decisions"][0]


# ---------------------------------------------------------------------- B6: components


def test_batch_item_claim_carry_components(repo, capsys):
    assert st_main("batch", BATCH, "--component", "pipeline, metrics") == 0
    assert _state()["batches"][BATCH]["components"] == ["pipeline", "metrics"]
    assert st_main("item", "add", BATCH, "I1", "--track", "t1", "--text", "x") == 0
    assert (
        st_main(
            "item", "add", BATCH, "I2", "--track", "t1", "--text", "y", "--component", "metrics"
        )
        == 0
    )
    items = {i["id"]: i for i in _state()["items"]}
    assert items["I1"]["components"] == ["pipeline", "metrics"]
    assert items["I2"]["components"] == ["metrics"]
    assert st_main("claim-migration", "5", "--batch", BATCH, "--name", "n", "--branch", BATCH) == 0
    assert _state()["migrations"]["5"]["components"] == ["pipeline", "metrics"]


def test_batch_unknown_component_refused(repo, capsys):
    assert st_main("batch", BATCH, "--component", "nope") == 1
    assert "unknown component nope" in capsys.readouterr().err


def _branch_touching(repo: Path, rel: str) -> None:
    _git(repo, "checkout", "-qb", BATCH)
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("y = 2\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "touch")


def _set_tip(repo: Path) -> None:
    with state.locked_state() as st:
        st["deploy_branch"]["tip"] = _git(repo, "rev-parse", "main")


def test_outside_component_write_blocked(repo):
    _branch_touching(repo, "backend/metrics/m.py")
    _batch("pipeline")
    _set_tip(repo)
    with state.locked_state() as st:
        block, adv = state.blockers(st, None, None, BATCH)
    assert block == [
        "backend/metrics/m.py is component metrics, not in this batch's components (pipeline)"
        " — add it with `state.py batch <batch> --component ...` or move the change"
    ]


def test_inside_component_and_unmapped_path(repo):
    _branch_touching(repo, "fasttrack/y.py")
    (repo / "loose.txt").write_text("z\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "loose")
    _batch("pipeline")
    _set_tip(repo)
    with state.locked_state() as st:
        block, adv = state.blockers(st, None, None, BATCH)
    assert block == []
    assert adv == ["1 changed path(s) in no component (components map check): loose.txt"]


def test_batch_without_components_not_checked(repo):
    _branch_touching(repo, "backend/metrics/m.py")
    _batch()
    _set_tip(repo)
    with state.locked_state() as st:
        block, _ = state.blockers(st, None, None, BATCH)
    assert block == []


def test_check_cli_exit_on_outside_write(repo, capsys):
    _branch_touching(repo, "backend/metrics/m.py")
    _batch("pipeline")
    _set_tip(repo)
    rc = st_main("check", "--batch", BATCH, "--no-refresh")
    out = capsys.readouterr().out
    assert rc == 1
    assert "BLOCKED backend/metrics/m.py is component metrics" in out


# ---------------------------------------------------------------------- B6: messages


def test_msg_round_trip(repo, capsys):
    _batch("pipeline", "metrics")
    assert st_main("msg", "metrics", "registry id renamed: gmv_total", "--session", "s2") == 0
    assert st_main("msg", "chat", "not for this batch") == 0
    m = _state()["messages"]
    assert [x["to"] for x in m] == ["metrics", "chat"]
    assert m[0]["read_at"] is None
    assert m[0]["from"] == "s2"
    capsys.readouterr()
    assert st_main("ledger", "--batch", BATCH) == 0
    led = capsys.readouterr().out
    assert "UNREAD MESSAGES (state.py msg --read --batch" in led
    assert "  M1 to metrics from s2" in led
    assert "registry id renamed: gmv_total" in led
    assert "not for this batch" not in led
    assert st_main("msg", "--read", "--batch", BATCH) == 0
    assert capsys.readouterr().out.strip() == "1 message(s) marked read"
    m = _state()["messages"]
    assert m[0]["read_at"] is not None
    assert m[1]["read_at"] is None
    assert st_main("ledger", "--batch", BATCH) == 0
    assert "UNREAD MESSAGES" not in capsys.readouterr().out
    assert [e["kind"] for e in _events()].count("msg") == 2


def test_msg_to_session_and_read_by_to(repo, capsys):
    assert st_main("msg", "pipeline-hook-1207", "hold the push") == 0
    assert state.unread_messages(_state(), ["pipeline-hook-1207"])[0]["text"] == "hold the push"
    assert st_main("msg", "--read", "--to", "pipeline-hook-1207") == 0
    assert state.unread_messages(_state(), ["pipeline-hook-1207"]) == []


def test_msg_needs_target_and_text(repo, capsys):
    assert st_main("msg", "metrics") == 1
    assert "msg needs TO and TEXT" in capsys.readouterr().err


def test_old_state_without_messages_key(repo, capsys):
    d = state.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "STATE.json").write_text(json.dumps({"version": 1, "batches": {}}))
    assert st_main("ledger", "--batch", BATCH) == 0
    assert state.read_state()["messages"] == []


# ---------------------------------------------------------------------- B6: session name


@pytest.mark.parametrize(
    ("title", "batch_comps", "ok"),
    [
        ("pipeline-asks-1207", ["pipeline"], True),
        ("ui-shared-buttons-0131", [], True),
        ("pipeline-asks-1207", ["metrics"], False),  # not a batch component
        ("pipeline-asks-1307", [], False),  # month 13
        ("nope-asks-1207", [], False),  # unknown component
        ("pipeline-1207", [], False),  # no task
        ("juli-ai-v2-bd", [], False),
        (None, [], False),
    ],
)
def test_session_name_valid(repo, title, batch_comps, ok):
    assert state.session_name_ok(title, set(_COMPS), batch_comps) is ok


def test_session_name_hint_lines(repo):
    _batch("pipeline")
    st = _state()
    hint = state.session_name_hint(st, BATCH, "bad name", today="1207")
    assert hint == "name this session `pipeline-<task>-1207` (`<component>-<task>-<MMDD>`, /rename)"
    assert state.session_name_hint(st, BATCH, "pipeline-asks-1207", today="1207") is None
    assert state.session_name_hint(st, None, None, today="0101") == (
        "name this session `<component>-<task>-0101` (`<component>-<task>-<MMDD>`, /rename)"
    )


def test_record_session_stores_title_and_event(repo):
    state.record_session("sid-1", BATCH, "startup", title="pipeline-asks-1207")
    assert _state()["sessions"]["sid-1"]["title"] == "pipeline-asks-1207"
    ev = [e for e in _events() if e["kind"] == "session-seen"]
    assert ev[-1]["session_title"] == "pipeline-asks-1207"
    state.record_session("sid-2", None, "startup")
    ev = [e for e in _events() if e["kind"] == "session-seen"]
    assert ev[-1]["session_title"] is None
    assert "title" not in _state()["sessions"]["sid-2"]


def test_paragraph_split_lines(repo):
    paras = state.doc_passages(repo / "docs" / "pipeline.md")
    assert paras[0] == (1, "# Pipeline")
    assert paras[-1][0] == 5
    assert re.search(r"never with --tags\.$", paras[-1][1])
    assert os.path.exists(repo / "docs" / "pipeline.md") is True


# ---------------------------------------------------------------------- verifier fixes


SHOP_ROW = (
    "| **Shop+** / **DVHT Shop+** | the same entity as the Shop (tab) surface. Ads on it land "
    "on the Shop tab. | a separate shop or a separate builder |\n"
)
FILLER = " ".join(f"word{i}" for i in range(70))


def test_d1_long_blob_never_beats_the_glossary_row(repo, capsys):
    """Verifier D1 case 1: a long decision passage with the words far apart answered it."""
    (repo / "fasttrack" / "GLOSSARY.md").write_text("# Glossary\n\n" + SHOP_ROW)
    (repo / "fasttrack" / "DECISIONS.md").write_text(
        "# Decisions\n\n10. **Implementation notes.** The shop view "
        + FILLER
        + " is separate from "
        + FILLER
        + " the builder.\n"
    )
    _batch("pipeline")
    rc = st_main(
        "ask", "Is Shop+ a separate shop or a separate builder?", "--batch", BATCH, "--rec", "no"
    )
    assert rc == 4
    assert capsys.readouterr().out.startswith("answered by fasttrack/GLOSSARY.md:3: | **Shop+**")


def test_d1_scattered_decision_words_are_only_attached(repo, capsys):
    """Verifier D1 case 2: a 200-word decision that mentions every word somewhere."""
    _batch("pipeline")
    blob = (
        "owner answers: (1) one basis per metric "
        + FILLER
        + " (3) ads campaign metrics loader for Shopee "
        + FILLER
        + " product names only from the shop page, time window per day."
    )
    with state.locked_state() as st:
        st["decisions"].append({"id": 9, "text": blob, "at": "x"})
    rc = st_main(
        "ask",
        "Can one product be in only 3 ad campaigns at a time on Shopee",
        "--batch",
        BATCH,
        "--rec",
        "one",
    )
    assert rc == 0
    ask = _state()["asks"][0]
    assert ask["attached"][0]["file"] == "state.py:D9"
    assert state.is_strong(ask["attached"][0], 8) is False


def test_d1_ties_prefer_glossary_over_decisions(repo):
    (repo / "fasttrack" / "GLOSSARY.md").write_text("# G\n\nStock alert email goes out daily.\n")
    (repo / "fasttrack" / "DECISIONS.md").write_text("# D\n\nStock alert email goes out daily.\n")
    hits = state.search_docs(_state_or_empty(), "Does the stock alert email go out daily?", None)
    assert [h["file"] for h in hits[:2]] == ["fasttrack/GLOSSARY.md", "fasttrack/DECISIONS.md"]


def _state_or_empty() -> dict:
    return state.read_state()


def test_d2_override_must_name_a_matched_rule(repo, capsys):
    _batch("metrics")
    args = ["decide", "Add a household tax line to profit", "--batch", BATCH, "--reason", "r"]
    assert st_main(*args, "--overrides", "R1") == 1
    assert "not a rule this decision overlaps (matched: R4)" in capsys.readouterr().err
    assert st_main(*args, "--overrides", "R99") == 1
    assert _state()["decisions"] == []
    assert st_main(*args, "--overrides", "R4") == 0


def test_d2_override_without_any_overlap_refused(repo, capsys):
    _batch("metrics")
    rc = st_main(
        "decide", "Use blue buttons", "--batch", BATCH, "--overrides", "R4", "--reason", "r"
    )
    assert rc == 1
    assert "(matched: none)" in capsys.readouterr().err


def test_d6_rule_terms_match_whole_words_only(repo):
    rules = FALLBACK.load_rules(None)

    def ids(text):
        return [r.id for r in state.rule_overlaps(text, rules, ["metrics"])]

    assert ids("GMV is computed from the shop total") == []
    assert ids("a recompute job runs nightly") == ["R5"]
    assert ids("taxes stay out") == []
    assert ids("no tax line") == ["R4"]
    assert ids("Uu dai counts as a cost") == ["R3"]
    assert ids("Ưu đãi counts as a cost") == ["R3"]
    assert ids("gate with can(platform)") == ["R3"]
    assert ids("we can check it") == []
    assert ids("the metric registry owns it") == ["R1"]
    assert ids("the registry of each metric") == []


def test_d4_test_files_are_scope_checked_and_notes_collapse(repo):
    _git(repo, "checkout", "-qb", BATCH)
    for rel in ("tests/unit/test_metrics_rows.py", "a.txt", "b.txt", "c.txt", "d.txt"):
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "t")
    _batch("pipeline")
    _set_tip(repo)
    with state.locked_state() as st:
        block, adv = state.blockers(st, None, None, BATCH)
    assert block == [
        "tests/unit/test_metrics_rows.py is component metrics, not in this batch's components"
        " (pipeline) — add it with `state.py batch <batch> --component ...` or move the change"
    ]
    assert adv == [
        "4 changed path(s) in no component (components map check): a.txt, b.txt, c.txt, ..."
    ]


def test_state_file_stays_json_one_key_per_line(repo):
    _batch("pipeline")
    raw = (state.state_dir() / "STATE.json").read_text()
    lines = raw.splitlines()
    assert lines[0] == "{" and lines[-1] == "}"
    assert json.loads(raw)["batches"][BATCH]["status"] == "building"
    assert len(lines) == len(state.empty_state()) + 2  # one line per top-level key
