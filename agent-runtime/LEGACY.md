# LEGACY — the PRD → issue → slice agent loop

**Status (fast track P53, DECISIONS D62, owner-approved 2026-10-18):** marker only. Nothing
here was moved, deleted or changed in behaviour.

The Meta Agent optimisation loop this directory drives (PRD → GitHub issue → slice →
Executor/Review agents → validate gates → release evidence JSON, ADR-003) is no longer how
work ships. Since DECISIONS **D4** the fast track (`fasttrack/`: SPEC, DECISIONS, LOG, DEBT,
`fasttrack/check.sh`, `.github/workflows/fasttrack-deploy.yml`) replaced it on
`fasttrack/optimize-product`. New work should not add issues, slices, `artifacts/` evidence or
`status/` records here.

## Keep everything: what still reads this directory

| Reader | What it uses |
|---|---|
| `fasttrack/check.sh` (the fast-track deploy gate) | `scripts/ci/ensure_postgrest_client_roles.py`, `scripts/ci/check_public_schema_privileges.py` (migration step) |
| `.github/workflows/pr.yml` (PRs to `main`) | ~13 `scripts/ci/*.py` gates, among them `check_import_boundaries.py`, `check_ownership_registry.py`, `check_public_schema_privileges.py`, `generate_validation_artifact.py`, `wave_manifest.py`, and the blocking `scripts/validate/check_*` set (`check_module_boundaries`, `check_module_drift`, `check_adr`, `check_done_md`) |
| `.github/workflows/release.yml` | `scripts/ci/generate_release_artifact.py` → `artifacts/releases/` |
| `.github/workflows/architecture-audit.yml` (daily) | `scripts/ci/audit_module_drift.py`, `audit_cycles.py`, `audit_module_size.py`, `audit_pipeline_coverage.py` |
| `.github/workflows/release-shape.yml` | path trigger on `scripts/**` |
| ~84 test files under `tests/` | the CI scripts above, `scripts/validate/*`, `config/`, `artifacts/` (e.g. `test_import_boundaries`, `test_status_record_gate`, `test_three_tier_ci_contract`, `tests/harness/test_module_md_sync_parser.py`) |
| `.claude/hooks/_gate_rules.py`, `.claude/settings.json` | `config/agent-runtime.config.yml`, `artifacts/workflow-cache`, `scripts/meta_prepare_executor.py` |
| `CLAUDE.md` authority chain | `docs/agent-runtime.md` |
| backend CI thresholds | `scripts/ci/ml_thresholds.py` (gates `backend/.../ai/`), `scripts/ci/medallion_one_writer.py` |

Retiring any of it means changing those readers first (Phase 2 of the 2026-10-18 audit, owner
decision per item).

## Artifact retention guard (moved from CLAUDE.md, W50b / D340)

**Artifact retention guard (#1064, widened #1977).** Beside the Meta gate above: an
issue-tier PR whose head branch resolves to issue `<N>` fails CI when
`agent-runtime/artifacts/status/issue-<N>.json` is absent, or present but not a `PASS`
record — the one artifact CI can actually see, since it is the only one of the six
directories under `agent-runtime/artifacts/` that stays tracked. Job
`artifact-retention-guard` in `pr.yml` (existence + status check only, via
[`check_artifact_retention_guard.py`](agent-runtime/scripts/ci/check_artifact_retention_guard.py))
is fail-closed (missing/malformed/unreadable/wrong-schema all fail, never a silent pass)
and red until the status record lands — the earliest point a Wave-2-style silent artifact
loss (ADR-079) becomes visible. `classify-tier` still derives tier from the **base ref**
alone (`feature/*-wave` ⇒ `issue`, `main` ⇒ `main`), but this guard, `validate-gates` and
`merge-status` run at `tier == 'issue'` *or* `tier == 'main'` whenever `resolve-issue`
resolves an issue number — so a direct-to-main issue PR (the W6 topology; previously
SKIPPED on #1945, #1954, #1956, #1965, #1975) runs them like a wave-based one. A
wave→main merge PR still skips all three: its head is the wave branch itself, which
resolves no issue number. Tests are unaffected — `full-regression` is the main-tier
counterpart to issue-tier's split `test`/`integration-tests`.
Not wired into required branch-protection checks — that is a repository-settings change
