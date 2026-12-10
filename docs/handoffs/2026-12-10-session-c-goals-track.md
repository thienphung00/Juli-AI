# Handoff — Session C, track tc-goals (2026-12-10)

Read this first. The next Session C continues in a local terminal on the Mac.

## 1. Session summary

Cloud session "sessionc-agentpipeline-repoharness" was asked to get its scope for agent
pipeline + repo harness work. It asked Session B (busy with batch-9 tracks, no reply) and
then sessiona-orchestrator, which answered with the scope below. No code was written; the
only artifact is this file.

## 2. Decisions made (by sessiona-orchestrator, on the owner's behalf)

- The Architect → Meta → Executor → Review loop is gone (D340; archived at tag
  `archive/agent-runtime-2026-12`). `main` is idle since 2026-10-22 — **do not work from main**
  and ignore the `agent-runtime/` gates described in CLAUDE.md for this track.
- Current reference: `fasttrack/PIPELINE.md` + ADR-124 on `fasttrack/*` branches.
- Session C owns one narrow track, **tc-goals**: every owner decision, executor brief and
  verifier report must state its effect on the repo goals.
- Branch: `fasttrack/b9-tc-goals`, cut from `origin/fasttrack/batch-9`. Push that branch only.
- Report back to **sessiona-orchestrator**, which verifies, merges into batch 9 and ships.

## 3. Scope (verbatim intent from sessiona-orchestrator)

| Row | Work | Done when |
|---|---|---|
| C1 | Add `fasttrack/GOALS.md`; link it from `PIPELINE.md` and `GLOSSARY.md`. Each goal: id, one line, one measurable check. | file exists, both links present |
| C2 | `fasttrack/state.py decide` and `state.py ask --rec` require `--goals "G-SPEED:+ G-AUTO:0 G-NOBLOCK:+ G-REAL:0"`. Each id gets `+`/`0`/`-`; a `-` needs a reason. **Refuse** (non-zero exit + message naming what's missing) when the option is absent, an id is missing/unknown, or a `-` has no reason. Existing records stay valid; `ledger` prints the goals line. | behaviour + tests (C5) |
| C3 | Add a GOALS row with numbers to the verifier template (queries per write, cache bumps per post, read p50, manual steps added — must be 0). Templates live under `fasttrack/contracts/` and `.cursor/` (never fork bodies into `.claude/`). | row present in template |
| C4 | Add a Goals section to `fasttrack/contracts/EXECUTOR-BRIEF.md` that the executor's §2b restatement must answer. | section present |
| C5 | Tests for each refusal + ledger rendering. Assert on output or `excinfo` — **never raises-only** (the test-quality ratchet fails the deploy). | targeted pytest green, >0 tests |

Proposed goal list (owner must OK it before building):

- **G-SPEED** — fast reads/writes; fewer queries per write; cache bumps only when data changes.
- **G-AUTO** — everything automatic; no manual steps; backfills/recomputes are triggered jobs.
- **G-NOBLOCK** — never block the seller; the server handles incomplete data.
- **G-REAL** — real Vietnam-local dates and figures; screens show dd/mm/yyyy.

### Allowed write paths (nothing else)

- `fasttrack/GOALS.md`
- `fasttrack/state.py` — `decide` / `ask` / `ledger` only
- tests for those (e.g. a new `tests/unit/test_state_b9_goals.py`, mirroring
  `tests/unit/test_state_b9_ready.py`)
- `fasttrack/contracts/*.md`
- the GOALS/glossary links in `fasttrack/PIPELINE.md` and `fasttrack/GLOSSARY.md`

### Out of scope (owned by A or B)

Product code under `backend/` and `apps/`, the deploy train, `fasttrack/train.py`, the gate
workflows, `tag-deploy`, skills under `.claude/skills`, rewriting past decisions.
Session B is in `apps/demo` + `backend`; A is in `backend`, connector and workflows.

## 4. Current state

- `origin/fasttrack/batch-9` tip at handoff: `7b912314` ("merge: fasttrack/b9-t1-lifecycle into fasttrack/batch-9").
- `fasttrack/state.py` (~3.3k lines): `ask` parser ~L2894 (`--rec` ~L2898), `decide` ~L2914,
  `ledger` ~L2973; usage docstring for `ask` at ~L63/L76.
- `fasttrack/b9-tc-goals` **not created yet**. No code changes.
- Verifier template location **not yet found** — search `fasttrack/contracts/` and `.cursor/`
  (e.g. `git grep -il "verifier" -- fasttrack .cursor`).
- Session B was asked for scope twice; its answer is now superseded by A's.

## 5. Next steps (in order)

1. Branch:
   `git fetch origin fasttrack/batch-9 && git worktree add .worktrees/b9-tc-goals -b fasttrack/b9-tc-goals origin/fasttrack/batch-9`
2. **Brief step 4 — before building**, send sessiona-orchestrator 3–5 bullets restating the
   terms, scope and the final goal list above. Wait for the owner's OK on the goal list.
3. C1 → C4 → C3 → C2 (+C5 red→green alongside C2).
4. Run targeted tests only:
   `PYTHONPATH=backend/src:. python -m pytest tests/unit/test_state_b9_goals.py tests/unit/test_state_b9_ready.py`
   (0 tests = fail).
5. Push `fasttrack/b9-tc-goals` only. Never push to `fasttrack/batch-9` or
   `fasttrack/optimize-product`, never open a PR into them, never tag.
6. Hand-back to sessiona-orchestrator: tip sha; C1–C5 acceptance table with evidence;
   test summary lines; what's not done; questions for the owner.

Rules for every commit: public repo — no client names, shop ids or figures. Trailer
`Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## 6. Open questions

- Owner OK on the goal list (G-SPEED / G-AUTO / G-NOBLOCK / G-REAL) — wording and checks.
- Where exactly the verifier template lives (contracts vs `.cursor/` body) — confirm before C3.
- `ask --rec`: should `--goals` be required only when `--rec` is given, or on every `ask`?
  (Scope text says "`ask --rec`" — assume only with `--rec`.)
- How "existing records stay valid" should render in `ledger` for records with no goals
  (suggest: omit the line, or print `goals: —`).

## 7. Files changed

- `docs/handoffs/2026-12-10-session-c-goals-track.md` (this file; on branch
  `claude/hopeful-feynman-1bq2qu`, docs only).
