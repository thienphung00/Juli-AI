# Executor brief — template (copy per slice; fill every section; delete nothing)

Every subagent description starts with the ledger track it works on: `[<track>]`, or `[<arm>:<track>]` during an A/B trial, e.g. `[t1] Combo estimate`, `[B:t1] Combo estimate` (enforced from W4 dispatch; pipeline-eval charges the subagent's spend to that track's items, batch-1221-ledger-cost).

## 1. Slice
- Batch branch / worktree: `…` (absolute path). Start with `cd "<path>" || exit 1` and confirm `git rev-parse --show-toplevel`.
- Base: the batch branch at `<sha>`, which contains deploy tip `<sha>` (`state.py check` was OK at `<time>`).
- Owned paths (edit only these): `…`. Anything else is a routing error: stop and report it.
- Migration: none | `NNN_name`, claimed in state by the batch (`state.py claim-migration N --batch <batch>`).

## 2. Goal
One paragraph, in the owner's words where possible.

## 2b. Restate before building (required first output, before any edit)
In 3–5 bullets: what each domain term in this brief means (check `fasttrack/GLOSSARY.md`) and what is in and out of scope. Then **stop**. The coordinator checks the bullets against the glossary and the acceptance table. A term that isn't in the glossary, or a scope doubt, goes to the owner through the ledger: `state.py ask "<q>" --batch <batch> --rec "<recommendation>" --goals "G-SPEED:0 …"` (a duplicate of an answered question prints the answer and exits 3). Don't start until the coordinator confirms.

## 2c. Goals (answered in the restatement)
Score this slice against every repo goal in `fasttrack/GOALS.md`: one line per goal, `+`, `0` or `-`, and for `+` or `-` the number you will measure (the goal's check). A `-` needs the reason and the owner's OK before building. The coordinator fills the expected marks here:
| goal | expected mark | what to measure in this slice |
|---|---|---|
| G-SPEED | | queries per write, cache bumps per post, read p50 on the sample shop |
| G-AUTO | | manual steps added (must be 0) |
| G-NOBLOCK | | seller-facing refusals or waits on partial data (must be 0) |
| G-REAL | | user-visible dates dd/mm/yyyy VN; real values, never planned ones |
| G-LINKED | | every consumer of a changed field or metric, updated or tested |
| G-ONE-CALC | | write-side value = read-side value per touched metric; formulas outside the registry (must be 0) |

## 3. Acceptance table (approved by the owner at grill close; the verifier checks every row)
| id | requirement | source (grill Q# / canvas board / standing rule / prompt) | verification (test id / Chrome walk on sample shop / SQL-API check) | evidence (executor fills) |
|---|---|---|---|---|
| A1 | | | | |
| R1… | apply each standing rule `fasttrack/bin/brief_rules.py <this brief>` prints (memory notes + `state.py decide` decisions) | standing rule (W47 M9) | verifier checks the diff against each note | |
| PLATFORM | (when brief_rules.py prints it) real page capture or sandbox probe + the doc it was checked against, **before the first edit** | standing rule (W47 M10) | the evidence cell is the capture/probe path (a `capture_cache.py get <key>` hit counts) or `waived: <reason>`; `state.py ready` refuses a path that is missing or newer than the slice's first commit | |
| DATAJOB | (when brief_rules.py prints it) read-only dry run of each backfill / job / migration with `fasttrack/bin/dryrun_job.py` | standing rule (W49 G2) | dry-run output path in the evidence cell | |
| LIB | (when brief_rules.py prints it) Context7 lookup for each library API touched | standing rule (W47 M8a) | lookup cited in `## Sources` | |
| DATA | (when brief_rules.py prints it; data slices: metrics, loaders, jobs, backfills, migrations) `shape_probe.py` output before any code, fixtures from its edge cases, and `metric_diff.py` old vs new with a reason for every difference | standing rule (W50 G4) | evidence cell starts with the probe file path (older than the slice's first commit); the diff output path and reasons follow | |
| REGISTRY | (when brief_rules.py prints it) the slice edits a file with allowlisted ratio rows: convert them to registry reads in the same slice | standing rule (W50 G6) | the shrunk allowlist in the diff | |
| GOALS | the §2c marks hold: numbers for each goal's check (`contracts/VERIFIER.md`) | repo goals (`fasttrack/GOALS.md`, owner 2026-12-10) | verifier measures each goal's check on the diff and tests; a `-` not approved in §2c fails the row | |
| LIVE | after deploy, the live numbers this slice touches are right | standing rule (deploy ≠ correct) | sample shop + 1 real shop (read-only): dashboard GMV, đơn, AOV, ads, profit, both margins vs a direct read-only SQL/API query, same window; every mismatch listed with its cause | |

Standing rules that always apply (from `fasttrack/UI-PRINCIPLES.md`, when the slice touches UI):
no explanatory captions or "ước tính" badges; Shop = all products (the default); the north-star tab flow; the traffic hierarchy.

## 4. Retrieval: required BEFORE the first edit, recorded in `## Sources` of the report
- Repo: the `MODULE.md` of every module you touch; the existing implementation of the same concept (grep for it first and reuse; never add a second formula); `fasttrack/DECISIONS.md` entries named here: `…`.
- Memory notes for the touched areas: the `§4` list `fasttrack/bin/brief_rules.py <brief>` prints (the coordinator runs it and pastes the R/D/PLATFORM/LIB rows into §3). Read each note and apply it. The script's output is local only: it can name clients, so it never goes into a committed file.
- Platform docs when the slice touches vendor behaviour (the PLATFORM row; a capture of the real page or a sandbox probe comes first, then the code): Shopee (Seller Centre / Shopee Uni via Chrome, `platform-docs` skill), TikTok Shop (the `tts-*` skills, Partner Center OpenAPI). Cite the page; never guess a field or a lag.
- Library docs: `npx ctx7@latest docs <library> <topic>` for every library API the slice touches (the LIB row), not only when unsure.

## 5. Rules
- TDD: write the failing test from the acceptance row, then make it pass. Never weaken, skip or xfail a test.
- **Before every push (CF-1):** run `fasttrack/bin/prepush.sh --serial` bare, never wrapped in `lockf` (it takes the shared test lock per pytest step through `testlock.sh` and fails a step that hangs: HUNG after `PREPUSH_IDLE_S`, default 600 s, with no output, or `PREPUSH_STEP_MAX_S`, default 1800 s; the tree-wide guard list, generated pins, ratchet baseline, components map, ruff and mypy on the changed files; about 8 min on a loaded machine, no full suite) and push only on exit 0. It prints the exact regenerate command for each stale pin. Paste its summary line (`prepush.sh: OK in <n>s`) in the report's `## Tests`.
- **prepush exit 75 is not a pass:** `prepush.sh: INCOMPLETE (lock wait)` with exit 75 means a step gave up waiting for the shared test lock (`PREPUSH_WAIT_S`, default 3600 s) and ran no test. Do not push; re-run prepush when the lock is free.
- **Guard lists:** a new tree-wide guard test goes in `fasttrack/guard_tests.txt` (no database; the unconditional `guards` job of `fasttrack-pr.yml` runs it on every PR) or, if it needs Postgres, in `fasttrack/guard_db_tests.txt` (the python job's shard 1), never both. `prepush.sh` reads the same two files.
- **Stop rule after a red fast check (CF-5):** reproduce the failure locally first (`prepush.sh`, or the failing test by name) and see it fail, fix it, see it pass, then push. Never push-and-see: a second push on the same cause without a local reproduction is a pipeline defect.
- Local test runs: every local pytest and vitest run goes through `fasttrack/bin/testlock.sh -- <command>` (it takes `lockf -k` on `$JULI_WORK_DIR/_tools/pytest.lock`, names the holder while waiting, refuses a whole-suite run unless `--full`, and kills the command's process group after `--max-s`, default 900 s, or after `--idle-s` seconds without output, off by default); one test process per session, touched tests only; whole sets run on GitHub.
- Run targeted tests and `fasttrack/predeploy.sh --fast`. Never run whole suites (only the coordinator's `predeploy.sh` does, and it takes the `state.py suite-lock`; whole suites normally run on GitHub).
- Postgres tests: `fasttrack/bin/pg-test.sh <path>`. Any command for the owner goes through `fasttrack/bin/cmdlint.py` first.
- Wait for background jobs with Monitor; don't end your turn on a running job.
- **Never guess, never ask mid-task.** An unanswered question: `state.py ask "<q>" --batch <batch> --rec "<recommendation>" --goals "G-SPEED:0 …"`, set the item `waiting` (`state.py item set <id> --status waiting`), and continue with your other items. Scope growth past this brief is `state.py ask "<q>" --batch <batch> --rec "<recommendation>" --goals "…" --scope` (only `--scope` logs the `scope-ask` event that M15m counts) and stops that item. An `ask` that exits 3 is a duplicate: an answered one prints the answer, an open one prints `already open as Q<n>`. After a re-brief, resume with `state.py item set <id> --status todo|doing`. If a decision is superseded (`re-brief`), pause only the items linked to it.
- Parallel by default: other tracks run at the same time. Edit only your owned paths.
- No client data in fixtures, commits or PR text (the repo is public).

## 6. Report (your caller can't see your transcript)
```
## Sources        files / notes / doc URLs actually read
## Acceptance     the table, one row per acceptance id AND per ledger item id, evidence column filled; any row not met = NOT DONE, say why
## Tests          commands run + pass/fail counts (paste the summary line, and the `prepush.sh: OK in <n>s` line)
## Not done       anything cut, deferred or uncertain
## Owner asks     the questions you put in the ledger (`state.py ask --batch --rec … --goals …`), with Q ids and your recommendation
```
"Done" with an empty evidence cell is a failed slice.

**Ready and done are recorded, not claimed (W49).** Save the report to a file, then the coordinator runs `state.py ready <slice> --report <file> --pr <N>` (or `--sha <MERGE sha>`: the gate is keyed by the PR merge commit's tree); after the deploy, `state.py done <slice> --report <file> --tag <tag>`. The report's `## Acceptance` table needs: every evidence cell non-empty (LIVE is filled after the deploy and checked by `done`), a PLATFORM cell that is an existing capture path older than your first commit (or `waived: <reason>`). Only the `ready:` / `done:` line those commands print may be reported as ready / done; until then the slice is "in progress".
