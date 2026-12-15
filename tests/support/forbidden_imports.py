"""Forbidden-import contracts: every ``[forbidden.<name>]`` block of ``.importlinter.toml``.

A stand-in for import-linter's ``forbidden`` contract (split Phase 2; exit item P2-X may swap in
the real tool) that adds no dependency. One block per domain package moved under
``juli_backend/domains/``:

    [forbidden.<name>]
    domain = "juli_backend.domains.<name>"   # the package the contract protects
    internals = [...]          # modules outside code may not import (the domain's internals and
                               # the old paths, now shims of them); the facade is not listed
    ignore_importers = [...]   # files (repo-relative) still allowed to: the shims and today's
                               # consumers. A baseline: it may only shrink
    allowed = [...]            # module prefixes the domain itself may import
    outbound_baseline = [...]  # the domain's other imports today; may only shrink

Violations: ``inbound`` (a file outside the domain, not ignored, imports an internal),
``outbound`` (a domain file imports a ``juli_backend`` module outside the domain, ``allowed`` and
the baseline) and ``stale`` (an ``ignore_importers`` or ``outbound_baseline`` entry nothing uses
any more: delete it, so the lists only shrink).
"""

from __future__ import annotations

import ast
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

ROOT_PACKAGE = "juli_backend"


@dataclass(frozen=True, order=True)
class Violation:
    contract: str
    kind: str  # inbound | outbound | stale
    file: str  # repo-relative importer, or the stale entry's list name
    target: str


class ContractConfigError(ValueError):
    """The contract file cannot prove anything: no block, or a block naming no real module."""


def load_contracts(config: Path) -> dict[str, dict]:
    """``{name: block}`` of every ``[forbidden.*]`` block."""
    data = tomllib.loads(config.read_text(encoding="utf-8"))
    return dict(data.get("forbidden", {}))


def _under(module: str, prefixes: Iterable[str]) -> bool:
    return any(module == p or module.startswith(p + ".") for p in prefixes)


def _module_name(rel_to_src: str) -> str:
    parts = rel_to_src.removesuffix(".py").split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def imported(source: str, module: str, *, is_package: bool) -> tuple[set[str], set[str]]:
    """``(modules, candidates)`` one file imports.

    ``modules`` holds each ``import x`` name and each ``from x import ...`` module; ``candidates``
    adds ``x.name`` for every ``from x import name`` (the name may be a submodule).
    """
    modules: set[str] = set()
    candidates: set[str] = set()
    package = module if is_package else module.rpartition(".")[0]
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                anchor = package.split(".")
                anchor = anchor[: len(anchor) - (node.level - 1)]
                base = ".".join([*anchor, base] if base else anchor)
            modules.add(base)
            candidates.update(f"{base}.{a.name}" for a in node.names)
    return modules, modules | candidates


def check(
    config: Path,
    repo: Path,
    *,
    planted: Mapping[str, str] | None = None,
) -> list[Violation]:
    """Every violation of every ``[forbidden.*]`` contract in ``config``.

    Scans ``[contract].scan_root`` (repo-relative) plus ``planted`` (``{repo-relative path:
    source}``, for tests that prove a violation is caught).
    """
    data = tomllib.loads(config.read_text(encoding="utf-8"))
    contracts = dict(data.get("forbidden", {}))
    if not contracts:
        raise ContractConfigError(f"{config.name} has no [forbidden.*] block: nothing to check")
    scan_root = repo / data["contract"]["scan_root"]
    src = scan_root.parent
    files = {
        p.relative_to(repo).as_posix(): p.read_text(encoding="utf-8")
        for p in scan_root.rglob("*.py")
    }
    files.update(planted or {})

    parsed: dict[str, tuple[str, set[str], set[str]]] = {}
    for rel, source in files.items():
        mod = _module_name((repo / rel).relative_to(src).as_posix())
        modules, candidates = imported(source, mod, is_package=rel.endswith("__init__.py"))
        parsed[rel] = (mod, modules, candidates)

    present = [mod for mod, _, _ in parsed.values()]
    for name, block in sorted(contracts.items()):
        for key in ("domain", "internals", "allowed"):
            value = block.get(key, [])
            for target in [value] if isinstance(value, str) else value:
                if not any(_under(mod, [target]) for mod in present):
                    raise ContractConfigError(
                        f"[forbidden.{name}] {key} names no module in the tree: {target}"
                    )

    out: list[Violation] = []
    for name, block in sorted(contracts.items()):
        domain = block["domain"]
        internals = block.get("internals", [])
        ignore = set(block.get("ignore_importers", []))
        allowed = [domain, *block.get("allowed", [])]
        baseline = block.get("outbound_baseline", [])
        used_ignore: set[str] = set()
        used_baseline: set[str] = set()
        for rel, (mod, modules, candidates) in sorted(parsed.items()):
            if _under(mod, [domain]):
                for target in sorted(modules):
                    if not _under(target, [ROOT_PACKAGE]) or _under(target, allowed):
                        continue
                    hits = [b for b in baseline if _under(target, [b])]
                    used_baseline.update(hits)
                    if not hits:
                        out.append(Violation(name, "outbound", rel, target))
                continue
            bad = sorted(t for t in candidates if _under(t, internals))
            if bad and rel in ignore:
                used_ignore.add(rel)
            elif bad:
                out.extend(Violation(name, "inbound", rel, t) for t in bad)
        out.extend(
            Violation(name, "stale", "ignore_importers", f) for f in sorted(ignore - used_ignore)
        )
        out.extend(
            Violation(name, "stale", "outbound_baseline", b)
            for b in sorted(set(baseline) - used_baseline)
        )
    return out
