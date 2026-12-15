"""Every ``[forbidden.*]`` block of ``.importlinter.toml`` holds (split Phase 2, domain moves).

The checker is ``tests/support/forbidden_imports.py``. A domain move adds one block; nothing else
here changes. The synthetic tree proves each violation kind is caught; the planted file proves
it for every real block.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.forbidden_imports import ContractConfigError, Violation, check, load_contracts

REPO = Path(__file__).resolve().parents[2]
CONFIG = REPO / ".importlinter.toml"

_SYNTHETIC_CONFIG = """
[contract]
scan_root = "src/juli_backend"

[forbidden.demo]
domain = "juli_backend.domains.demo"
internals = ["juli_backend.domains.demo.services", "juli_backend.services.demo"]
ignore_importers = ["src/juli_backend/services/demo.py", "src/juli_backend/gone.py"]
allowed = ["juli_backend.core"]
outbound_baseline = ["juli_backend.services.legacy", "juli_backend.services.unused"]
"""

_SYNTHETIC_FILES = {
    "src/juli_backend/core/__init__.py": "",
    "src/juli_backend/domains/demo/__init__.py": "",
    "src/juli_backend/domains/demo/facade.py": "from juli_backend.domains.demo.services import x\n",
    "src/juli_backend/domains/demo/services/x.py": (
        "from juli_backend.core import settings\n"
        "from juli_backend.services.legacy import thing\n"
        "def f():\n    from juli_backend.services.other import y\n"
    ),
    # the shim (ignored), a facade user (fine), a deep importer (inbound violation)
    "src/juli_backend/services/demo.py": "from juli_backend.domains.demo.services import x\n",
    "src/juli_backend/services/good.py": "from juli_backend.domains.demo import facade\n",
    "src/juli_backend/services/bad.py": "from juli_backend.services import demo\n",
}


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def test_synthetic_contract_catches_inbound_outbound_and_stale(tmp_path: Path) -> None:
    config = tmp_path / ".importlinter.toml"
    config.write_text(_SYNTHETIC_CONFIG, encoding="utf-8")
    _write(tmp_path, _SYNTHETIC_FILES)

    assert check(config, tmp_path) == [
        Violation(
            "demo",
            "outbound",
            "src/juli_backend/domains/demo/services/x.py",
            "juli_backend.services.other",
        ),
        Violation(
            "demo", "inbound", "src/juli_backend/services/bad.py", "juli_backend.services.demo"
        ),
        Violation("demo", "stale", "ignore_importers", "src/juli_backend/gone.py"),
        Violation("demo", "stale", "outbound_baseline", "juli_backend.services.unused"),
    ]


def test_relative_imports_resolve_against_the_importing_package(tmp_path: Path) -> None:
    config = tmp_path / ".importlinter.toml"
    config.write_text(_SYNTHETIC_CONFIG, encoding="utf-8")
    _write(tmp_path, _SYNTHETIC_FILES)

    planted = {"src/juli_backend/services/rel.py": "from .demo import x\n"}

    assert Violation(
        "demo", "inbound", "src/juli_backend/services/rel.py", "juli_backend.services.demo"
    ) in check(config, tmp_path, planted=planted)


def test_every_forbidden_contract_holds() -> None:
    assert check(CONFIG, REPO) == []


def test_a_planted_deep_import_is_caught_for_every_contract() -> None:
    for name, block in load_contracts(CONFIG).items():
        target = block["internals"][0]
        rel = f"backend/src/juli_backend/services/_planted_{name}.py"
        found = check(CONFIG, REPO, planted={rel: f"import {target}\n"})

        assert Violation(name, "inbound", rel, target) in found, name


def test_a_config_with_no_forbidden_block_is_refused(tmp_path: Path) -> None:
    config = tmp_path / ".importlinter.toml"
    config.write_text('[contract]\nscan_root = "src/juli_backend"\n', encoding="utf-8")
    _write(tmp_path, _SYNTHETIC_FILES)

    with pytest.raises(ContractConfigError) as excinfo:
        check(config, tmp_path)

    assert "no [forbidden.*] block" in str(excinfo.value)


@pytest.mark.parametrize(
    ("key", "missing"),
    [
        ("domain", "juli_backend.domains.nowhere"),
        ("internals", "juli_backend.services.nowhere"),
        ("allowed", "juli_backend.nowhere"),
    ],
)
def test_a_block_naming_a_module_that_does_not_exist_is_refused(
    tmp_path: Path, key: str, missing: str
) -> None:
    value = f'"{missing}"' if key == "domain" else f'["{missing}"]'
    lines = [
        f"{key} = {value}" if line.startswith(f"{key} =") else line
        for line in _SYNTHETIC_CONFIG.splitlines()
    ]
    config = tmp_path / ".importlinter.toml"
    config.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _write(tmp_path, _SYNTHETIC_FILES)

    with pytest.raises(ContractConfigError) as excinfo:
        check(config, tmp_path)

    assert f"[forbidden.demo] {key} names no module in the tree: {missing}" in str(excinfo.value)
