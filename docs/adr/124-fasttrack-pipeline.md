# ADR-124: Fast-track pipeline — batches, a state ledger, a GitHub gate and owner-only steps

**Status:** Accepted (owner, 2026-12-07; W49 and W50 pipeline grills, W50b cleanup decision D340)
**Date:** 2026-12-07
**Supersedes:** [ADR-003](003-ai-native-cicd-policy.md) (the artifact-gated agent-runtime loop) for every `fasttrack/*` branch. ADR-003 stays in force for `main`, which has been idle since 2026-10-22.
**Related:** `fasttrack/PIPELINE.md` (operating reference), `fasttrack/DECISIONS.md` (D4), `archive/agent-runtime-2026-12:agent-runtime/LEGACY.md`, ADR-027 (migration safety), ADR-052 (wave free-merge).

## Context

ADR-003 describes work as PRD → issue → slice → Meta → Executor → Review → validate gates, with
evidence JSON under `archive/agent-runtime-2026-12:agent-runtime/artifacts/` and a merge to `main` from a `feature/*-wave` branch.
Since DECISIONS D4 (2026-10) work ships on `fasttrack/*` batch branches cut from
`fasttrack/optimize-product`, and the owner tags deploys from there. The old loop stayed
documented as if it were current, so both `CLAUDE.md` files and several Cursor rules still told
sessions to run a git preflight, a Meta gate, `feature/*` branches and self-merge, none of which
apply to a batch. Several sessions at once also coordinated through chat relays, which produced
contradicted decisions (a relayed decision reached a session reversed in W47) and many owner round trips.

## Decision

1. **One pipeline, v2.** A batch is a branch `fasttrack/batch-<id>` split into tracks with disjoint
   write paths. Executors (arm A: repo executor agents; arm B: general-purpose with the brief) work
   one track each, a separate verifier checks the acceptance table, and one orchestrator merges in
   dependency order. The W49 and W50 grills (`pipeline-grill-2026-12-07.md` G1-G11) fixed the rules.
2. **State is the ledger, not messages.** `fasttrack/state.py` holds batches, items, claims, owner
   questions and decisions. Every item is a ledger row with evidence; `ready` and `done` are
   recorded states, not words. Decisions are recorded with `state.py decide`; nobody relays them.
   Sessions are not registered: the batch owns its claims.
3. **The gate runs on GitHub.** The batch PR's `fasttrack-pr.yml` runs the deploy gate jobs;
   `fasttrack/gate_status.py <sha>` must print VALID for the tree being deployed. "Ready" means a
   `state.py ready` line recorded with a VALID gate and evidence on every acceptance row. Locally
   only targeted tests run, one suite at a time.
4. **Owner-only steps are few and named.** The owner merges the batch PR and pushes the deploy tag
   (one tag, never `--tags`) with `fasttrack/bin/tag-deploy.sh`, unless the owner approved
   `autotag:<batch>`; the owner decides in grills and answers `state.py ask`. Agents run every
   read-only check, local command and live-number comparison themselves.
5. **Components.** Each tracked file belongs to one component (`fasttrack/components.toml`), items
   and claims carry the component, and `fasttrack/RULES.toml` holds standing rules that `ask` and
   `decide` check, so a question the repo can answer is not asked.
6. **A batch-goal session** drives one approved batch end to end (G11): ledger, tracks,
   verifiers, merge, PR, gate, tag, deploy watch, live checks, done lines; gaps become follow-up
   ledger items with a severity.
7. **Scope of the old loop.** The preflight, the Meta hard gate, `feature/*` from `main`, the
   self-merge lane and the artifact retention guard apply only to `main`. The loop itself is
   archived under D340 (tag, then deletion; the two deploy-gate scripts stay).

## Consequences

- `CLAUDE.md` at the repo root puts the fast-track rules first and marks the old loop legacy. The
  workspace `CLAUDE.md` states that `fasttrack/*` work follows the batch worktree's `CLAUDE.md` and
  `PIPELINE.md`, and that `main`'s copy is legacy.
- ADR-003 is no longer the policy for `fasttrack/*`. Its artifact-gated gates remain only until the
  archive step removes them.
- Open drift: `.cursor/skills/standalone/focus` and `.cursor/rules/core-orchestration.mdc` still
  tell Cursor sessions to run Focus first. It is recorded as an owner ask, not changed here.
- Open drift: the checkout preflight hook in `.claude/hooks` has no `fasttrack/*` awareness and is
  write-blocked for agents; the owner changes it.
- Cost: more state to keep correct (ledger, components, rules). Benefit: fewer round trips and no
  decision that depends on a relay.
