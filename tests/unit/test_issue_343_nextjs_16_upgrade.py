"""Contract tests for issue #343 — coordinated Next.js 16 + React 19 upgrade.

The dashboard-package assertions went with the web dashboard app (deleted in fast-track
P53, C1); the CI-merge-gate (fasttrack-gate.yml) and handoff records remain.
"""

from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
HANDOFF = REPO_ROOT / "docs/handoffs/nextjs-16-coordinated-upgrade.md"
GATE_WORKFLOW = REPO_ROOT / ".github/workflows/fasttrack-gate.yml"


def test_issue_343_gate_includes_frontend_job_and_aggregate_gate_job():
    """The full gate runs the demo + landing frontend checks and aggregates them in `gate`."""
    jobs = yaml.safe_load(GATE_WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    assert "frontend" in jobs
    assert "gate" in jobs
    assert "frontend" in jobs["gate"]["needs"]
    frontend_runs = "\n".join(str(step.get("run", "")) for step in jobs["frontend"]["steps"])
    assert "pnpm lint:demo && pnpm type-check:demo && pnpm test:demo" in frontend_runs
    assert "pnpm lint:landing && pnpm type-check:landing && pnpm test:landing" in frontend_runs


def test_issue_343_handoff_documents_superseded_dependabot_prs():
    """Handoff lists Dependabot PRs superseded by the coordinated upgrade."""
    text = HANDOFF.read_text(encoding="utf-8")
    for pr in (322, 325, 327, 332, 338, 339):
        assert f"#{pr}" in text or f"PR #{pr}" in text
