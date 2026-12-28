"""Every tracked file belongs to exactly one component (fasttrack/components.toml).

Non-test files match path globs; test files are assigned by rule (core for support code, the
component owning the modules a test imports, a filename keyword, then tests/COMPONENTS.toml).
The map test fails listing the offenders, so a new file without an owner or with two is caught on
the PR. The rest pins the reader API (load_components, component_of, docs_for, load_rules) that the
state tooling imports.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "fasttrack_components", REPO / "fasttrack" / "components.py"
)
comp = importlib.util.module_from_spec(_spec)
sys.modules["fasttrack_components"] = comp
_spec.loader.exec_module(comp)

LAYERS = {"platform", "contract", "feature", "surface", "tooling"}
# G10 component list (separate repos are [repo.*] tables, not components).
EXPECTED = {
    "core", "metrics", "data", "shopee", "tiktok", "cards", "chat", "market", "connector", "jobs",
    "forecast", "dashboard", "demo", "landing", "ui-shared", "ios", "pipeline", "infra",
}  # fmt: skip


@pytest.fixture(scope="module")
def comps():
    return comp.load_components(REPO)


@pytest.fixture(scope="module")
def tracked() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout
    return sorted(p for p in out.split("\0") if p and (REPO / p).exists())


def _with_hint(path: str, comps) -> str:
    near = comp.closest_component(path, comps)
    return f"{path}  (closest component: {near[0]}, via {near[1]})" if near else path


def test_every_tracked_file_has_exactly_one_component(comps, tracked):
    explicit = comp.load_test_assignments(REPO)
    frozen = frozenset(tracked)
    unassigned: list[str] = []
    double: list[str] = []
    for path in tracked:
        if path.startswith("tests/"):
            owner, _how = comp.assign_test(path, comps, REPO, frozen, explicit)
            if owner is None:
                unassigned.append(path)
            continue
        owners = comp.owners_of(path, comps)
        if not owners:
            unassigned.append(path)
        elif len(owners) > 1:
            double.append(f"{path} -> {', '.join(owners)}")
    assert len(tracked) > 1000
    assert unassigned == [], (
        f"{len(unassigned)} tracked files belong to no component. Add a glob (or a `fallback` "
        "directory glob for a new directory) to fasttrack/components.toml "
        "(tests: tests/COMPONENTS.toml):\n"
        + "\n".join(_with_hint(p, comps) for p in unassigned[:80])
    )
    assert double == [], (
        f"{len(double)} tracked files match two components. Narrow a glob or add an exclude:\n"
        + "\n".join(double[:80])
    )


def test_explicit_test_entries_are_needed_and_match_files(comps, tracked):
    explicit = comp.load_test_assignments(REPO)
    frozen = frozenset(tracked)
    unknown = sorted(c for c in explicit.values() if c not in comps)
    stale = []
    redundant = []
    for pattern in explicit:
        rx = comp.glob_to_regex(pattern)
        files = [p for p in tracked if rx.fullmatch(p)]
        if not files:
            stale.append(pattern)
            continue
        hows = {f: comp.assign_test(f, comps, REPO, frozen, {})[1] for f in files}
        if all(how not in ("none", "fallback") for how in hows.values()):
            redundant.append(f"{pattern} (all {len(files)} matched files are assigned by rule)")
    assert unknown == []
    assert stale == [], "tests/COMPONENTS.toml entries that match no tracked file: " + ", ".join(
        stale
    )
    assert redundant == [], "entries the rules already assign, delete them: " + ", ".join(
        redundant[:20]
    )


def test_components_are_the_g10_set_with_known_layers(comps):
    assert set(comps) == EXPECTED
    bad_layer = {n: c.layer for n, c in comps.items() if c.layer not in LAYERS}
    assert bad_layer == {}
    no_text = [n for n, c in comps.items() if not c.description]
    assert no_text == []
    feature = sorted(n for n, c in comps.items() if c.layer == "feature")
    assert feature == ["cards", "chat", "forecast", "jobs", "market"]


def test_eval_tooling_belongs_to_pipeline_not_forecast(comps, tracked):
    """eval/ holds debt ratchets, test-quality detectors, baselines: pipeline tooling (W51 N2)."""
    eval_files = [p for p in tracked if p.startswith("eval/")]
    assert "eval/ratchets.py" in eval_files
    assert "eval/quality_detectors.py" in eval_files
    assert {p: comp.component_of(p, comps) for p in eval_files} == dict.fromkeys(
        eval_files, "pipeline"
    )


def test_component_rules_and_docs_resolve(comps):
    rules = comp.load_rules(REPO)
    ids = [r.id for r in rules]
    assert len(ids) == len(set(ids))
    unknown_rules = {
        n: sorted(set(c.rules) - set(ids)) for n, c in comps.items() if set(c.rules) - set(ids)
    }
    assert unknown_rules == {}
    unknown_comps = {
        r.id: sorted(set(r.components) - set(comps) - {"all"})
        for r in rules
        if set(r.components) - set(comps) - {"all"}
    }
    assert unknown_comps == {}
    missing_docs = [
        f"{n}: {d}"
        for n, c in comps.items()
        for d in c.docs
        if d.endswith(".md") and " " not in d and not (REPO / d).exists()
    ]
    assert missing_docs == []


def test_rules_are_complete():
    rules = comp.load_rules(REPO)
    assert len(rules) == 45
    for r in rules:
        assert r.text.strip() != "", r.id
        assert len(r.terms) >= 3, r.id
        assert all(t == t.lower() for t in r.terms), r.id
        assert r.source.strip() != "", r.id
        assert r.check.strip() != "", r.id
        assert r.components != (), r.id
    r9 = next(r for r in rules if r.id == "R9")
    assert "tests/unit/test_platform_layering.py" in r9.check


# ---- reader API on a synthetic repo ------------------------------------------------------


def _write(root: Path, rel: str, body: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(body), encoding="utf-8")


def test_glob_semantics():
    rx = comp.glob_to_regex
    assert rx("a/*.py").fullmatch("a/x.py") is not None
    assert rx("a/*.py").fullmatch("a/b/x.py") is None
    assert rx("a/**").fullmatch("a/b/c/x.py") is not None
    assert rx("a/**/x.py").fullmatch("a/x.py") is not None
    assert rx("a/{b,c}/x").fullmatch("a/c/x") is not None
    assert rx("a/{b,c}/x").fullmatch("a/d/x") is None
    assert rx("a/{x,y}.py").fullmatch("a/y.py") is not None
    assert rx("a.py").fullmatch("aXpy") is None
    with pytest.raises(ValueError) as excinfo:
        rx("a/{b")
    assert "unbalanced" in str(excinfo.value)


def test_load_components_component_of_docs_for(tmp_path):
    _write(
        tmp_path,
        "fasttrack/components.toml",
        """
        [component.alpha]
        layer = "feature"
        description = "a"
        paths = ["src/a/**", "docs/{x,y}.md"]
        exclude = ["src/a/skip/**"]
        docs = ["docs/x.md", "ADR-001"]
        rules = ["R1"]

        [component.beta]
        layer = "platform"
        description = "b"
        paths = ["src/b/**", "src/a/skip/**"]
        """,
    )
    comps = comp.load_components(tmp_path)
    assert list(comps) == ["alpha", "beta"]
    assert comps["alpha"].paths == ("src/a/**", "docs/{x,y}.md")
    assert comps["alpha"].rules == ("R1",)
    assert comp.component_of("src/a/m.py", comps) == "alpha"
    assert comp.component_of("src/a/skip/m.py", comps) == "beta"
    assert comp.component_of("docs/y.md", comps) == "alpha"
    assert comp.component_of("elsewhere/z.py", comps) is None
    assert comp.docs_for("alpha", comps) == ["docs/x.md", "ADR-001"]
    assert comp.docs_for("beta", comps) == []
    assert comp.docs_for("nope", comps) == []


def test_two_owners_are_reported_and_component_of_refuses(tmp_path):
    _write(
        tmp_path,
        "fasttrack/components.toml",
        """
        [component.one]
        paths = ["src/**"]
        [component.two]
        paths = ["src/shared/**"]
        """,
    )
    comps = comp.load_components(tmp_path)
    assert comp.owners_of("src/shared/m.py", comps) == ["one", "two"]
    assert comp.component_of("src/shared/m.py", comps) is None
    assert comp.owners_of("src/m.py", comps) == ["one"]


def test_load_rules_reads_fields(tmp_path):
    _write(
        tmp_path,
        "fasttrack/RULES.toml",
        """
        [[rule]]
        id = "R1"
        text = "one formula"
        terms = ["metric", "registry"]
        source = "doc.md:1"
        check = "tests/x.py"
        components = ["metrics"]

        [[rule]]
        id = "R2"
        text = "two"
        terms = ["x"]
        source = "memory y.md"
        """,
    )
    rules = comp.load_rules(tmp_path)
    assert [r.id for r in rules] == ["R1", "R2"]
    assert rules[0].terms == ("metric", "registry")
    assert rules[0].check == "tests/x.py"
    assert rules[1].check == "none"
    assert rules[1].components == ()


def test_test_assignment_order(tmp_path):
    _write(
        tmp_path,
        "fasttrack/components.toml",
        """
        [component.core]
        paths = ["backend/src/juli_backend/core/**"]
        [component.cards]
        paths = ["backend/src/juli_backend/services/cards/**"]
        [component.pipeline]
        paths = ["fasttrack/**"]
        """,
    )
    _write(tmp_path, "backend/src/juli_backend/core/a.py", "")
    _write(tmp_path, "backend/src/juli_backend/services/cards/b.py", "")
    _write(tmp_path, "backend/src/juli_backend/services/cards/c.py", "")
    _write(tmp_path, "fasttrack/ci.py", "")
    _write(
        tmp_path,
        "tests/unit/test_votes.py",
        "from juli_backend.services.cards import b, c\nfrom juli_backend.core import a\n",
    )
    _write(tmp_path, "tests/unit/test_cards_words.py", "x = 1\n")
    _write(tmp_path, "tests/unit/test_refs.py", 'P = "fasttrack/ci.py"\n')
    _write(tmp_path, "tests/unit/test_orphan.py", "x = 1\n")
    _write(tmp_path, "tests/support/helper.py", "")
    tracked = frozenset(
        {
            "backend/src/juli_backend/core/a.py",
            "backend/src/juli_backend/services/cards/b.py",
            "backend/src/juli_backend/services/cards/c.py",
            "fasttrack/ci.py",
        }
    )
    comps = comp.load_components(tmp_path)

    def at(path, explicit=None):
        return comp.assign_test(path, comps, tmp_path, tracked, explicit or {})

    assert at("tests/support/helper.py") == ("core", "core-fixed")
    assert at("tests/unit/test_votes.py") == ("cards", "import")
    assert at("tests/unit/test_refs.py") == ("pipeline", "import")
    assert at("tests/unit/test_cards_words.py") == ("cards", "keyword")
    assert at("tests/unit/test_orphan.py") == (None, "none")
    assert at("tests/unit/test_orphan.py", {"tests/unit/test_orph*.py": "core"}) == (
        "core",
        "explicit",
    )


def test_components_toml_keywords_and_ui_flags():
    """W52 T5a/T7: every component has keywords for the decision labeller; `ui = true` marks the
    components whose batches need a SCREEN row."""
    comps = comp.load_components(REPO)
    for name, c in comps.items():
        assert len(c.keywords) >= 1, name
        assert all(isinstance(k, str) and k.strip() == k and k for k in c.keywords), name
    assert sorted(n for n, c in comps.items() if c.ui) == [
        "cards",
        "connector",
        "demo",
        "ui-shared",
    ]
    assert "gmv" in comps["metrics"].keywords and "dvht" in comps["shopee"].keywords


def test_components_keywords_and_ui_default_when_absent(tmp_path):
    _write(
        tmp_path,
        "fasttrack/components.toml",
        """
        [component.alpha]
        layer = "feature"
        description = "a"
        paths = ["src/a/**"]
        keywords = ["thẻ", "GMV"]
        ui = true

        [component.beta]
        layer = "platform"
        description = "b"
        paths = ["src/b/**"]
        """,
    )
    comps = comp.load_components(tmp_path)
    assert comps["alpha"].keywords == ("thẻ", "GMV") and comps["alpha"].ui is True
    assert comps["beta"].keywords == () and comps["beta"].ui is False


# ---- directory fallback (CF-4): a new file in an owned directory is covered ---------------

FALLBACK_TOML = """
    [component.alpha]
    layer = "feature"
    paths = ["src/a/{one,two}.py", "src/a/pkg/**"]
    fallback = ["src/a/*"]
    exclude = ["src/a/skip.py"]

    [component.beta]
    layer = "platform"
    paths = ["src/b/**", "src/a/skip.py"]
    fallback = ["tests/unit/*"]
"""


def test_new_file_in_owned_directory_is_covered_by_fallback(tmp_path):
    _write(tmp_path, "fasttrack/components.toml", FALLBACK_TOML)
    comps = comp.load_components(tmp_path)
    assert comp.owners_of("src/a/brand_new.py", comps) == ["alpha"]
    assert comp.component_of("src/a/brand_new.py", comps) == "alpha"
    # an explicit path still wins and the fallback never adds a second owner
    assert comp.owners_of("src/a/one.py", comps) == ["alpha"]
    assert comp.owners_of("src/a/skip.py", comps) == ["beta"]
    # the fallback is one directory deep: a new subdirectory is not covered
    assert comp.owners_of("src/a/newdir/x.py", comps) == []


def test_new_file_in_unowned_directory_fails_with_closest_component_hint(tmp_path):
    _write(tmp_path, "fasttrack/components.toml", FALLBACK_TOML)
    comps = comp.load_components(tmp_path)
    assert comp.owners_of("src/a/newdir/x.py", comps) == []
    assert comp.owners_of("elsewhere/x.py", comps) == []
    assert comp.closest_component("src/a/newdir/x.py", comps) == ("alpha", "src/a")
    assert comp.closest_component("src/b/deep/new/x.py", comps) == ("beta", "src/b")
    assert comp.closest_component("elsewhere/x.py", comps) is None
    assert "closest component: alpha" in _with_hint("src/a/newdir/x.py", comps)


def test_fallback_in_two_components_is_still_reported_as_double(tmp_path):
    _write(
        tmp_path,
        "fasttrack/components.toml",
        """
        [component.one]
        fallback = ["src/*"]
        [component.two]
        fallback = ["src/*"]
        """,
    )
    comps = comp.load_components(tmp_path)
    assert comp.owners_of("src/m.py", comps) == ["one", "two"]
    assert comp.component_of("src/m.py", comps) is None


def test_test_files_without_a_rule_use_the_directory_fallback(tmp_path):
    _write(tmp_path, "fasttrack/components.toml", FALLBACK_TOML)
    _write(tmp_path, "tests/unit/test_plain.py", "x = 1\n")
    _write(tmp_path, "tests/other/test_plain.py", "x = 1\n")
    comps = comp.load_components(tmp_path)
    got = comp.assign_test("tests/unit/test_plain.py", comps, tmp_path, frozenset(), {})
    assert got == ("beta", "fallback")
    assert comp.assign_test("tests/other/test_plain.py", comps, tmp_path, frozenset(), {}) == (
        None,
        "none",
    )


def test_real_map_fallback_never_changes_an_owned_file(comps, tracked):
    """Existing files resolve exactly as before: every non-test file that a path glob matches
    keeps those owners, and the fallback only ever answers for a file no path glob matches."""
    for path in tracked:
        if path.startswith("tests/"):
            continue
        primary = [n for n, c in comps.items() if c.matches(path)]
        if primary:
            assert comp.owners_of(path, comps) == primary, path


def test_real_map_new_file_in_every_owned_directory_passes(comps, tracked):
    dirs = sorted({p.rsplit("/", 1)[0] for p in tracked if "/" in p and not p.startswith("tests/")})
    uncovered = [d for d in dirs if len(comp.owners_of(f"{d}/zz_new_file.xyz", comps)) != 1]
    assert uncovered == []


def test_real_map_new_test_file_in_every_test_directory_passes(comps, tracked):
    dirs = sorted({p.rsplit("/", 1)[0] for p in tracked if p.startswith("tests/") and "/" in p})
    frozen = frozenset(tracked)
    bad = []
    for d in dirs:
        probe = f"{d}/test_zz_new_probe.py"
        if comp.assign_test(probe, comps, REPO, frozen, {}, source="x = 1\n")[0] is None:
            bad.append(d)
    assert bad == []


def test_real_map_new_top_level_area_still_fails_with_hint(comps, tracked):
    assert comp.owners_of("zz_new_area/x.py", comps) == []
    assert comp.owners_of("backend/src/juli_backend/zz_new_pkg/x.py", comps) == []
    assert comp.owners_of("backend/src/juli_backend/services/zz_new_pkg/x.py", comps) == []
    new_test = comp.assign_test(
        "tests/zz_new/test_x.py", comps, REPO, frozenset(tracked), {}, source="x = 1\n"
    )
    assert new_test == (None, "none")
    near = comp.closest_component("backend/src/juli_backend/services/zz_new_pkg/x.py", comps)
    assert near is not None and near[1].startswith("backend/src/juli_backend/services")
    assert comp.closest_component("zz_new_area/x.py", comps) is None
