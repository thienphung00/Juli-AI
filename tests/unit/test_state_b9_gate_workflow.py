"""B9 t4 (verifier G1/G2): the gate's "Resolve the gate ref" step runs only for a dispatch that
names a PR or a sha, never for a workflow_call (the train), and validates a sha input."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
GATE = yaml.safe_load((REPO / ".github/workflows/fasttrack-gate.yml").read_text())
STEP = "Resolve the gate ref (merged PR)"


def _resolve_steps() -> list[tuple[str, list[dict[str, Any]], dict[str, Any]]]:
    out = []
    for name, job in GATE["jobs"].items():
        steps = job["steps"]
        idx = [i for i, s in enumerate(steps) if s.get("name") == STEP]
        assert len(idx) == 1, name
        co = next(
            i for i, s in enumerate(steps) if str(s.get("uses", "")).startswith("actions/checkout@")
        )
        assert idx[0] < co, f"{name}: the step must run before the checkout"
        out.append((name, steps, steps[idx[0]]))
    return out


def _runs(cond: str, inputs: dict[str, str]) -> bool:
    """Evaluate the step's `if:` for the given inputs (undefined inputs are empty)."""
    py = cond.replace("&&", " and ").replace("||", " or ")
    py = re.sub(r"inputs\.(\w+)", lambda m: repr(inputs.get(m.group(1), "")), py)
    assert "github." not in py, "the guard must not depend on the caller's event"
    return bool(_literal(ast.parse(py.strip(), mode="eval").body))


def _literal(node: ast.expr) -> Any:
    """Evaluate the guard's small grammar (and/or/not, ==/!=, string literals), nothing else."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.BoolOp):
        values = [_literal(v) for v in node.values]
        return all(values) if isinstance(node.op, ast.And) else any(values)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return not _literal(node.operand)
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        left, right = _literal(node.left), _literal(node.comparators[0])
        if isinstance(node.ops[0], ast.Eq):
            return left == right
        if isinstance(node.ops[0], ast.NotEq):
            return left != right
    raise AssertionError(f"unsupported guard syntax: {ast.dump(node)}")


def test_every_job_has_the_resolve_step_before_checkout() -> None:
    assert len(_resolve_steps()) == len(GATE["jobs"])


@pytest.mark.parametrize(
    ("inputs", "runs"),
    [
        ({"ref": "a" * 40}, False),  # workflow_call from the train (incl. a manual ship_now)
        ({}, False),  # workflow_call: every input undefined
        ({"pr": "12"}, True),  # dispatch with a PR only: merge ref, else merge_commit_sha
        ({"pr": "12", "sha": "b" * 40}, True),  # dispatch with a sha: validated
    ],
)
def test_the_step_is_skipped_for_workflow_call_and_runs_for_a_dispatch(
    inputs: dict[str, str], runs: bool
) -> None:
    for name, _, step in _resolve_steps():
        assert _runs(step["if"], inputs) is runs, name


def test_the_sha_input_is_validated_as_hex_and_an_ancestor_of_the_deploy_branch() -> None:
    for name, _, step in _resolve_steps():
        script = step["with"]["script"]
        assert "[0-9a-f]{40}" in script, name
        assert "fasttrack/optimize-product" in script and "compareCommitsWithBasehead" in script, (
            name
        )
        assert "behind" in script and "identical" in script, name
        assert "setFailed" in script, name
        assert step["env"]["SHA"] == "${{ inputs.sha }}", name
