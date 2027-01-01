"""packages/contracts semver rule and publish copy (D440, D804, D829). Offline, no publish."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PKG_DIR = REPO_ROOT / "packages" / "contracts"


def _load(name: str):
    path = REPO_ROOT / "scripts" / "contracts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"contracts_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


surface = _load("api_surface")
BASE = ["A", "B", "c"]


def test_committed_baseline_obeys_the_version_rule():
    baseline = json.loads(surface.BASELINE.read_text())
    version, names = surface.current_state()
    assert names, "index.ts exports nothing: the static reader found no names"
    assert surface.check_surface(baseline["version"], baseline["names"], version, names) == []


def test_exported_names_reads_blocks_aliases_and_declarations():
    source = """
    // export { Hidden } from "./x";
    export type { A, B as Bee } from "./a";
    export { type C, d } from "./b";
    export const E = 1;
    """
    assert surface.exported_names(source) == ["A", "Bee", "C", "E", "d"]


@pytest.mark.parametrize(
    "line", ['export * from "./types";', 'export * as ns from "./x";', "export default thing;"]
)
def test_exported_names_refuses_forms_it_cannot_name(line):
    with pytest.raises(ValueError) as excinfo:
        surface.exported_names(f"export const A = 1;\n{line}\n")
    assert "name the exports instead" in str(excinfo.value)


def test_unchanged_surface_needs_no_bump():
    assert surface.check_surface("1.2.3", BASE, "1.2.3", BASE) == []
    assert surface.check_surface("1.2.3", BASE, "1.2.4", BASE) == []


def test_added_name_without_minor_bump_fails():
    assert surface.check_surface("1.2.3", BASE, "1.2.4", [*BASE, "D"])  # patch only: red
    assert surface.check_surface("1.2.3", BASE, "1.3.0", [*BASE, "D"]) == []
    assert surface.check_surface("1.2.3", BASE, "2.0.0", [*BASE, "D"]) == []


def test_removed_name_without_major_bump_fails():
    assert surface.check_surface("1.2.3", BASE, "1.3.0", ["A", "B"])  # minor only: red
    assert surface.check_surface("1.2.3", BASE, "1.2.4", ["A", "B"])  # patch only: red
    assert surface.check_surface("1.2.3", BASE, "2.0.0", ["A", "B"]) == []


def test_renamed_name_is_a_removal_and_an_addition():
    problems = surface.check_surface("1.2.3", BASE, "1.3.0", ["A", "B", "z"])
    assert len(problems) == 1 and "removed" in problems[0]


@pytest.mark.skipif(
    shutil.which("node") is None or not (PKG_DIR / "node_modules" / ".bin" / "tsc").exists(),
    reason="node or the contracts dependency graph is not installed",
)
def test_pack_writes_the_publish_copy():
    subprocess.run(
        ["node", "scripts/contracts/pack.mjs", "--build"], cwd=REPO_ROOT, check=True, timeout=300
    )
    manifest = json.loads((PKG_DIR / "publish" / "package.json").read_text())
    source = json.loads((PKG_DIR / "package.json").read_text())
    assert manifest["name"] == "@thienphung00/contracts"
    assert manifest["version"] == source["version"]
    assert manifest["publishConfig"] == {"registry": "https://npm.pkg.github.com"}
    assert manifest["repository"]["url"] == "git+https://github.com/thienphung00/Juli-AI.git"
    assert "_auth" not in json.dumps(manifest) and "token" not in json.dumps(manifest).lower()
    for key in ("main", "types"):
        assert (PKG_DIR / "publish" / manifest[key]).is_file()
    assert (PKG_DIR / "publish" / manifest["exports"]["."]["default"]).is_file()
    for entry in manifest["files"]:
        assert (PKG_DIR / "publish" / entry).exists()
    web = manifest["exports"]["./web-client"]
    assert web == {"types": "./web-client/openapi.d.ts"}
    shipped = PKG_DIR / "publish" / web["types"]
    assert shipped.is_file()
    assert (
        shipped.read_bytes() == (REPO_ROOT / "contracts" / "web-client" / "openapi.ts").read_bytes()
    )
