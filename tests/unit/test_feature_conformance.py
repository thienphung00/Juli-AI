"""Feature x platform conformance matrix (skeleton, grill G10(5), rule R10).

The matrix is built from code: features come from ``[feature.*]`` in fasttrack/components.toml,
platforms and capabilities from ``services/capabilities/registry.py``. Every cell must be
declared: supported (every capability the feature needs has route api or connector on that
platform) or unsupported/pending with a written reason in components.toml. A new capability or a
new platform row that no feature covers, or a cell with no reason, fails here. Nothing is executed
against a fixture shop yet; this is the skeleton the feature sessions extend.
"""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass
from pathlib import Path

from juli_backend.services.capabilities import registry as cap

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "fasttrack_components", REPO / "fasttrack" / "components.py"
)
comp = sys.modules.get("fasttrack_components") or importlib.util.module_from_spec(_spec)
if "fasttrack_components" not in sys.modules:
    sys.modules["fasttrack_components"] = comp
    _spec.loader.exec_module(comp)

PLATFORMS = sorted(cap._ROWS)  # platforms the capability registry declares
REASON_PREFIXES = ("pending: ", "unsupported: ")


@dataclass(frozen=True)
class Cell:
    feature: str
    platform: str
    status: str  # supported | pending | unsupported
    detail: str


def build_matrix(features, platforms=None, can=cap.can) -> list[Cell]:
    """Every feature x platform cell: status from the registry, reason from components.toml."""
    cells: list[Cell] = []
    for f in features:
        declared = dict(f.declared)
        for p in platforms or PLATFORMS:
            routes = {c: can(p, c).route for c in f.capabilities}
            blocked = sorted(c for c, r in routes.items() if r == cap.Route.none)
            if not blocked:
                via = "+".join(sorted({str(r.value) for r in routes.values()}))
                cells.append(Cell(f.id, p, "supported", via))
                continue
            reason = declared.get(p, "")
            status = reason.split(":", 1)[0] if reason.startswith(REASON_PREFIXES) else "undeclared"
            cells.append(Cell(f.id, p, status, reason or "blocked: " + ", ".join(blocked)))
    return cells


def render(cells: list[Cell]) -> str:
    platforms = sorted({c.platform for c in cells})
    lines = ["feature".ljust(26) + "".join(p.ljust(14) for p in platforms)]
    for fid in dict.fromkeys(c.feature for c in cells):
        row = {c.platform: c for c in cells if c.feature == fid}
        lines.append(fid.ljust(26) + "".join(row[p].status.ljust(14) for p in platforms))
    lines.append("")
    lines.append("cells (feature x platform: status — route or reason):")
    lines += [f"  {c.feature} x {c.platform}: {c.status} — {c.detail}" for c in cells]
    return "\n".join(lines)


def _matrix_rows(text: str) -> list[str]:
    return text.split("\n\n", 1)[0].splitlines()[1:]


def test_every_cell_of_the_matrix_is_declared():
    comps = comp.load_components(REPO)
    features = comp.load_features(REPO)
    cells = build_matrix(features)
    text = render(cells)
    print(text)
    assert len(cells) == len(features) * len(PLATFORMS)
    undeclared = [
        f"{c.feature} x {c.platform}: {c.detail}" for c in cells if c.status == "undeclared"
    ]
    assert undeclared == [], (
        "a feature needs a capability the platform does not offer; add `declared = { <platform> = "
        '"pending: <reason>" }` (or "unsupported: ...") to [feature.<id>] in '
        "fasttrack/components.toml:\n" + "\n".join(undeclared)
    )
    assert [line.split()[0] for line in _matrix_rows(text)] == [f.id for f in features]
    for c in cells:
        assert f"  {c.feature} x {c.platform}: {c.status} — {c.detail}" in text
    assert {c.platform for c in cells} == {"shopee", "tiktok"}
    assert all(comps[f.component].layer == "feature" for f in features)


def test_declarations_match_the_registry():
    features = comp.load_features(REPO)
    cells = {(c.feature, c.platform): c for c in build_matrix(features)}
    stale = []
    unknown = []
    empty = []
    for f in features:
        for platform, reason in f.declared:
            if platform not in PLATFORMS:
                unknown.append(f"{f.id}: {platform}")
                continue
            if cells[(f.id, platform)].status == "supported":
                stale.append(
                    f"{f.id} x {platform}: the registry now supports it, delete the declaration"
                )
            body = reason.split(":", 1)[1].strip() if ":" in reason else ""
            if not reason.startswith(REASON_PREFIXES) or not body:
                empty.append(f"{f.id} x {platform}: {reason!r}")
    assert unknown == []
    assert stale == []
    assert empty == [], "a declaration reads 'pending: <reason>' or 'unsupported: <reason>'"


def test_features_use_known_capabilities_and_cover_all_of_them():
    comps = comp.load_components(REPO)
    features = comp.load_features(REPO)
    assert len({f.id for f in features}) == len(features)
    used = {c for f in features for c in f.capabilities}
    assert sorted(used - set(cap.CAPABILITIES)) == []
    assert sorted(set(cap.CAPABILITIES) - used) == [], (
        "a capability no feature uses: add or extend a feature"
    )
    bad_owner = [f.id for f in features if f.component not in comps]
    assert bad_owner == []
    assert all(f.capabilities for f in features)


def test_every_platform_row_declares_every_capability():
    undeclared = [
        f"{p}/{c}"
        for p in PLATFORMS
        for c in cap.CAPABILITIES
        if cap.can(p, c) is cap.NOT_DECLARED or not cap.can(p, c).reason.strip()
    ]
    assert undeclared == []


def test_platform_components_match_the_registry_platforms():
    comps = comp.load_components(REPO)
    declared = sorted(c.platform for c in comps.values() if c.platform)
    assert declared == PLATFORMS


# ---- matrix logic on a fake registry ---------------------------------------------------


def _fake_can(table):
    def can(platform, capability):
        return table.get((platform, capability), cap.NOT_DECLARED)

    return can


def test_matrix_reports_supported_declared_and_undeclared_cells():
    api = cap.Capability(cap.Route.api, "x")
    conn = cap.Capability(cap.Route.connector, "y")
    table = {("a", "c1"): api, ("b", "c1"): conn, ("a", "c2"): api}
    can = _fake_can(table)
    f_ok = comp.Feature("ok", "cards", ("c1",))
    f_pending = comp.Feature("pend", "cards", ("c1", "c2"), (("b", "pending: later"),))
    f_missing = comp.Feature("miss", "cards", ("c2",))
    cells = {
        (c.feature, c.platform): c
        for c in build_matrix([f_ok, f_pending, f_missing], ["a", "b"], can)
    }
    assert cells[("ok", "a")] == Cell("ok", "a", "supported", "api")
    assert cells[("ok", "b")] == Cell("ok", "b", "supported", "connector")
    assert cells[("pend", "a")].status == "supported"
    assert cells[("pend", "b")] == Cell("pend", "b", "pending", "pending: later")
    assert cells[("miss", "b")] == Cell("miss", "b", "undeclared", "blocked: c2")
    assert "miss" in render(list(cells.values()))


def test_render_prints_each_cells_reason():
    cells = [
        Cell("feat_a", "shopee", "supported", "api"),
        Cell("feat_a", "tiktok", "pending", "pending: adapter lands in batch 9"),
    ]
    text = render(cells)
    assert _matrix_rows(text) == ["feat_a".ljust(26) + "supported".ljust(14) + "pending".ljust(14)]
    assert text.splitlines()[-2:] == [
        "  feat_a x shopee: supported — api",
        "  feat_a x tiktok: pending — pending: adapter lands in batch 9",
    ]
