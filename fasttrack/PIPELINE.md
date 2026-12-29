# Fast-track pipeline (v2, from the batch after batch-1116a)

Source of the changes: `pipeline-eval/BASELINE-2026-11-16.md` (week-one baseline, metrics M1–M21).
This page is the single operating reference. Handoffs link to it instead of restating it.

## Flow and who decides

| Step | Who | Done when |
|---|---|---|
| 1. Grill | owner + coordinator | one question at a time, each with a recommendation, in plain chat text. Ends with the **grill exit checklist** (below) and an **acceptance table** (`contracts/EXECUTOR-BRIEF.md` §3) that the owner approves. No executor starts before that. |
| 2. Claim | coordinator | `state.py batch <branch>`, `state.py claim-migration N --batch <branch>` for any migration, `state.py item add …` for every grill, brief and owner item. No session registration: the batch owns its claims, and the start hook records sessions silently. |
| 3. Slice + brief | coordinator | one brief per slice; every track whose dependencies are met is dispatched in ONE message (see "Items, questions, parallel tracks") from `contracts/EXECUTOR-BRIEF.md`; `state.py ab-assign <batch> <slice>` picks arm A or B |
| 4. Build | executor (Sonnet; Opus only for migration/security/integration) | the brief's `## Sources` and acceptance rows are filled in |
| 5. Verify | **separate** verifier (arm A: `review` agent rules; arm B: read-only Sonnet verifier) | every acceptance row has evidence: test id, Chrome screenshot on the sample shop, or a SQL/API result |
| 6. Fast check | GitHub | merge the current tip into the batch branch, push it, open the PR (step 7). `fasttrack-pr.yml` is the **fast** check (~10 min: heads, check.sh on the changed files, mypy on changed modules, eslint/tsc for changed apps). Green = `state.py ready` may be recorded. An unconditional `guards` job (no path filter, no database, 2 shards, required by the verdict) runs the static tree-wide guard tests of `fasttrack/guard_tests.txt` (ratchets, layering, import-linter, architecture freshness, test-quality merge-base mode, cross-PR pins) plus bandit on every PR, expected about 3-5 min in parallel with the other jobs (the old shard-1 guard step took 175-188 s); the guard tests that need Postgres are in `fasttrack/guard_db_tests.txt` and run in the python job's shard 1. A new tree-wide guard test (one that scans the repo, not its own module) is added to `guard_tests.txt`, or to `guard_db_tests.txt` if it needs Postgres, never both; `fasttrack/guard_list.py` reads the two files for CI and `fasttrack/bin/prepush.sh` reads the same two. The full gate runs in the deploy train (see "Deploy train"). |
| 7. PR | coordinator | **Before every push, `fasttrack/bin/prepush.sh` must exit 0** (CF-1, batch-1228-egress: guard list, architecture/contracts/ratchet pins, components map, ruff + mypy on changed files, about 5 min, never a full suite; it prints the regenerate command for each stale pin). **Stop rule (CF-5):** after a red fast check, reproduce it locally (`prepush.sh` or the failing test) before the next push; no push-and-see. Then `fasttrack/bin/open_pr.py` (public-repo scrub). The PR body lists what is **NOT** in this deploy. |
| 8. Merge | **deploy train** for batches the owner approved for auto-tag (`train:ready` label); otherwise the **owner** | |
| 9. Tag | **deploy train** (one tag per train); manual path: **owner** | `! <worktree>/fasttrack/bin/tag-deploy.sh <sha> --session <name> --push` (needs a FULL gate record for the tree: a train run (gate0) or a dispatched `fasttrack-gate.yml`; a fast check never counts; D778) |
| 10. Watch + verify live | coordinator | `fasttrack/bin/deploy_watch.py <tag>` (under Monitor), then the **LIVE** acceptance row: dashboard vs a direct read-only query on the sample shop + 1 real shop. Write `DEPLOY_REPORT.md` (each check pass/fail with evidence). "Live" is said only when every check passes. |

**Who tags (single home; `CLAUDE.md` and the workspace `CLAUDE.md` point here).** The owner pushes the deploy tag (`tag-deploy.sh <sha> --session <name> --push`, one tag, never `--tags`), or the deploy train pushes it for a batch the owner approved with `autotag:<batch>` (`state.py autotag approve`); no agent session tags otherwise. The full gate (`fasttrack-gate.yml`, run by the train or dispatched) must be VALID in `gate_status.py <sha>` before any tag; the PR check `fasttrack-pr.yml` is the fast check only.

The owner is always required for: grill approval, the acceptance table, migrations, auth, security, prod data writes, client data, PR merge, deploy tag, SSH/VPS (merge and tag: except for batches the owner approved for auto-tag, which the deploy train ships). Everything else runs without asking.

## Grill exit checklist (W47: 35 post-grill design changes)

The grill closes only when the owner has answered each line, in the grill log:
1. **Write permissions:** what Juli writes to the shop (Seller Centre, Connector fill) and what it only reads.
2. **Every surface:** each screen, Excel export, client report, agent tool, email and the sample shop that shows the change, by name. A surface left out is out of scope, said explicitly.
3. **Standing rules:** `fasttrack/bin/brief_rules.py <grill log>` output reviewed with the owner; each rule that applies becomes an acceptance row (e.g. fix all staleness together, every card kind, backend registry is the source of truth).
4. **Vendor behaviour:** each Shopee / TikTok assumption has a capture or probe planned as a PLATFORM row.
5. **Acceptance table** approved.

6. **Decisions link to items (G7):** each decision names the ledger items it drives (`state.py decide … --items I1,I2`) and what it rules out (`--rules-out "…"`) before the grill closes.

A change after close is a new decision: `state.py decide "<text>" --batch <batch> --goals "…" --supersedes D<n>` and a new grill-log line, never a silent edit to a brief.

## Skills, hooks and headless runs (active from cutover)
- **`deploy` skill:** steps 6 → 10 as one checklist, ending with `DEPLOY_REPORT.md`.
- **`fasttrack-handoff` skill:** the hand-off for a fresh session, `state.py ledger --batch <batch>` plus what the ledger lacks (worktrees, uncommitted work).
- **`orchestrate-batch` skill:** one coordinator splits a batch into worktree tracks, gates each track and merges them in dependency order.
- **PreToolUse hook** (`pipeline-eval/hooks/git_gate.py`), active only once `<git common dir>/fasttrack-state/V2_ACTIVE` exists:
  - blocks `--tags` pushes;
  - blocks a direct `git push` to `fasttrack/optimize-product` (PRs only);
  - blocks hand-made `fasttrack-deploy-*` tags (use `tag-deploy.sh`);
  - blocks a `git push` while `state.py check` reports BLOCKED.
- **Restate before building:** an executor's first output is the term and scope bullets (`contracts/EXECUTOR-BRIEF.md` §2b) and the goal marks (§2c). Terms live in `GLOSSARY.md`.
- **Repo goals (owner 2026-12-10):** every decision and recommendation is scored against [`GOALS.md`](GOALS.md) (G-SPEED, G-AUTO, G-NOBLOCK, G-REAL, G-LINKED, G-ONE-CALC). `state.py decide` and `state.py ask --rec` refuse without `--goals` marking every goal `+`, `0` or `-` (a `-` needs a reason); `ledger` prints the marks. Briefs carry a Goals section (§2c) and the verifier fills the GOALS row with numbers (`contracts/VERIFIER.md`).
- **Headless:** `claude -p` is for scheduled or batch work (pipeline-eval weekly job, lead-gen batches). Run `fasttrack/bin/session_preflight.sh` first. Never give `-p` runs write access to prod, tags or outreach.

## Rules that replace chat coordination

- **State, not messages.** Run `fasttrack/state.py check --batch <batch>` before rebase, push, "ready" and tag, and after every compaction. Record facts with `state.py fact` (prod migration head, Connector version, DB host) instead of putting them in memory or handoffs. Use a message only for what the state can't hold, and when you do, quote the state line.
- **"Ready" and "done" are recorded states, not words (W49).** `state.py ready <slice> --report <report.md> --pr <N>` records ready only if the fast PR check (`fasttrack-pr.yml`, record `fasttrack-fast-<tree>`) is green for the tree of that PR's **merge commit** (looked up on GitHub; a full-gate VALID for that tree also counts; no `--no-ci`) and every row of the report's `## Acceptance` table has evidence. `state.py done <slice> --report <report.md> --tag <tag>` additionally needs that tag's recorded result = success (`deploy_watch.py` records it) and the LIVE row filled. A refusal prints the failed condition and exits 1. D778: there is no per-PR full gate before ready; the train's gate0 runs the full gate on the merged tree before any tag. If a ready refusal says the fast check is missing, wait for `fasttrack-pr.yml`; do not dispatch `fasttrack-gate.yml`. Report "ready" or "done" to the owner **only by quoting the `ready:` / `done:` line the command printed**; anything else is "in progress". `state.py show` lists every slice's state.
- **Platform evidence predates the code (W49).** A PLATFORM row's evidence is a path to a capture or probe file (or directory), or `waived: <reason>`. `state.py ready` refuses a path that does not exist, or whose newest file is newer than the slice branch's first commit after its merge-base with the batch branch, and refuses when the slice has no commits yet to compare against. Reuse before capturing: `fasttrack/bin/capture_cache.py get <key>` prints the cached entry if it is under 14 days old (valid evidence, no new capture); after a new capture, `capture_cache.py put <key> <files>`. Entries live in `$JULI_WORK_DIR/_tools/captures/<key-slug>/` (default `~/Juli-AI-v2/work/_tools/captures/`, as `capture_cache.py` resolves it; `$JULI_CAPTURE_DIR` overrides), outside the repo. A brief that touches a backfill, job or migration also gets a DATAJOB row: a read-only dry run with `fasttrack/bin/dryrun_job.py` first.
- **Agents run the read-only checks; the owner gets only what an agent cannot do (W49).** Live-number comparisons, causes scripts and read-only SQL run in the agent's own session through the read-only DSN (`~/.juli-prod-ro.dsn`, never printed, never committed, never used to write). Never hand the owner a read-only check. Owner-only steps are tags, VPS or prod writes and paid runs: they arrive as **one** script, piped through `fasttrack/bin/cmdlint.py` first, with the expected output stated (for example `echo "<script text>" | $PY fasttrack/bin/cmdlint.py` printing no finding, then "expect: `tag-deploy.sh` prints `recorded <tag>` and the run URL"). The wrappers (`pg-test.sh`, `tag-deploy.sh`, `open_pr.py`) are used as they are.
- **Owner decisions are state, not relays.** When the owner decides something that another session needs, record it with `state.py decide "<decision>" --batch <batch> --goals "…"`. Every other session's next `check` prints it once, so nobody relays it (W47: a relayed decision reached S2 contradicted).
- **The batch owns its claims.** Migration claims, holds and paths belong to the batch. Any session working on the batch owns them; there is nothing to register or transfer. Never edit `STATE.json` by hand.
- **The state lock never hangs for good.** A `state.py` write that cannot take the lock names the holder (pid, command, age) after 10 s and stops after 120 s (`JULI_STATE_LOCK_WAIT_S`) with nothing written; the caller runs the command again or reports the holder. `tag-deploy.sh` tries the tag record three times and then prints the command; `deploy_watch.py` exits 3 and is run again. A holder frozen by the Mac sleeping is the usual cause: `session_preflight.sh --keep-awake` stops idle sleep for 8 hours (a closed lid still sleeps).
- **Local test runs:** every local pytest and vitest run is prefixed with `lockf -k -t 1800 /Users/macos/Juli-AI-v2/work/_tools/pytest.lock <command>` (-k always); one test process per session, touched tests only; whole sets run on GitHub.
- **One full suite on this Mac:** `predeploy.sh` (full or `--jobs`) takes `state.py suite-lock` and releases it on exit; any other whole-suite run takes it by hand. `check` names the holder.
- **Excluded commands run standalone (W50b).** Commands excluded from the sandbox (`fasttrack/bin/wt.sh`, `fasttrack/bin/pg-test.sh`, `fasttrack/bin/tag-deploy.sh`, `git worktree`, `pnpm install`) match on the text of the call: call each one alone, by its relative or absolute path, never chained with `&&`/`;`/`cd`, never behind a redirect or `$(...)`, never wrapped in `bash` or `bash -c`.
- **Open owner questions** go through the ledger (next section). Never ask the owner the same thing twice.
- **Whole suites run on GitHub.** The PR's `fasttrack-pr.yml` run is the fast check; the deploy gate is the full `fasttrack-gate.yml` run (the train's, or a dispatched one), so sessions no longer queue for this machine. Locally: targeted tests and `predeploy.sh --fast`. A full local `predeploy.sh` is optional; if one runs, it runs alone (two at once took 4 h and both failed on timeouts, 2026-11-17).
- **Sessions run on (W50 G1).** There is no context guard, no 250k warning, no 400k block and no rotation. Sessions auto-compact; `/clear` is the owner's choice. The SessionStart hook injects `state.py ledger --batch <batch>` at start, resume, `/clear` and compaction, so the ledger is the handoff. Long reads (logs, transcripts, big diffs) go to an Explore or executor agent, not the coordinator's own context.

## Items, questions, parallel tracks (W50 G2, G3, G7)

- **Every item is a ledger row.** Each point from the grill, a brief or an owner request: `state.py item add <batch> <id> --track <slice> --text "…" [--decision D<n>]`. Status moves with `state.py item set <id> --status todo|doing|waiting|done --evidence "…"`. `ready` and `done` refuse while an item of the slice is open. An item is dropped only with `state.py drop <id> --approved-by "owner <date>"`. An executor report lists every item id with evidence.
- **Questions are asked once.** `state.py ask "<text>" --batch <batch> --rec "<recommendation>" --goals "G-SPEED:0 …"` prints `Q<n>`. `ask` refuses with exit 3 in two cases: a near-duplicate of an answered question prints `duplicate of Q<n>: <answer>` (use that answer); a duplicate of an open question prints `already open as Q<n>` (wait for it). Answer with `state.py answer Q<n> "<text>"`. The coordinator sends all waiting questions to the owner in one numbered message, each with its recommendation. A term answer also goes to `GLOSSARY.md`.
- **Executors never guess.** Unanswered question: `state.py ask … --batch`, set the item `waiting`, continue with the other items. Scope growth past the brief is `state.py ask "<text>" --batch <batch> --rec "<recommendation>" --goals "…" --scope`: only `--scope` logs the `scope-ask` event that M15m counts. It stops that item.
- **Decisions link to items.** `state.py decide "<text>" --batch <batch> --goals "…" --items I1,I2 --rules-out "…"`. A changed decision uses `--supersedes D<n>`: its linked items become `re-brief`, only those executors pause, and nothing is built on the old decision. When the re-brief is issued, resume the item with `state.py item set <id> --status todo|doing`. M15m (post-grill design churn) is counted from `decision-superseded` and `scope-ask` events.
- **Decisions are labelled by component (W52 T5, owner D359/D360).** `state.py decide … [--component c1,c2|all]` (default: the batch's components). `state.py ledger --batch B` prints every active decision whose components meet the batch's (ids + command when too long); `state.py decisions --component X` prints them in full; `state.py decisions-label [--apply]` labels old ones token-free (batch components, path globs, `keywords` in `components.toml`). `brief_rules.py --batch B` prints a `D<n>` row for each; `state.py ready` refuses a report with no Acceptance row citing each (evidence may be `n/a: <reason>`).
- **SCREEN row (W52 T7).** `brief_rules.py` prints a SCREEN row when the batch has a `ui = true` component. After a successful deploy tag the slice is `screen-due`: the ledger prints `SCREEN WALK DUE` and `state.py done` refuses until the SCREEN evidence is an existing capture path or `waived: owner <date> <reason>`. `slice_needs_screen(slice)` is the API for the live track.
- **Parallel by default.** Dispatch every track whose dependencies are met in ONE message (cap 4 executors). Run tracks one after another only when they share a write path or one depends on another, and record the reason with `state.py batch <batch> --note "sequential: <track> after <track>: <reason>"` (`decide` is for owner decisions). While a batch waits on CI, the owner or a deploy, the coordinator starts the next approved batch's tracks if `state.py check` shows disjoint paths and no migration clash.
- **Data slices (metrics, loaders, jobs, backfills, migrations) (G4).** Before code: `fasttrack/bin/shape_probe.py` via the read-only DSN (output local, ids hashed). Tests use the probe's edge cases as synthetic fixtures. Before ready: `fasttrack/bin/metric_diff.py --base <sha> --head <sha> --shop <id> --reasons <file>` on the sample shop and one real shop; every difference has a stated reason in the report. The DATA row's evidence starts with the probe file path, which must predate the slice's first commit.
- **Registry boy-scout rule (G6).** A slice that edits a file with allowlisted ratio rows converts them to registry reads in the same slice. `brief_rules.py` prints the REGISTRY row; the shrunk allowlist is the evidence.
- **Deploy time (G5).** The deploy workflow skips the test jobs when `gate_status.py` is VALID for the exact tree being deployed; a different tree runs the full gate. Targets: PR gate ≤ 25 min, deploy ≤ 10 min on a VALID tree. The weekly eval reports both medians, total CI hours and merge → live time. The branch-protection setting on `fasttrack/optimize-product` (required check "Deploy gate (all five jobs passed)", not strict) is the owner's.

## Session clearing (owner-approved 2026-12-15)
1. Never clear in the middle of a batch; let compaction run. The ledger carries state across it.
2. Clear after the whole batch is done (done or tag-result recorded, ledger current) when context is 200k or more. Always clear at 400k or more. Skip below 150k.
3. Before an overnight or long idle gap (longer than the 1 h cache), clear if context is over 150k.
4. Prefer one session per batch, or per 1-2 batches, over marathon sessions.

Why: cost per request doubles from 200k to 400k context, and a clear pays back in about 7 requests at 200-400k. The weekly eval tracks it as M21e-g (info).

## Commands

```
PY=/Users/macos/Juli-AI-v2/juli/.venv/bin/python
$PY fasttrack/state.py show | refresh | ledger --batch B | check --batch B
$PY fasttrack/state.py ready <slice> --report R.md --pr <N> [--batch B]   (or --sha <MERGE sha>)   # records "ready" or refuses
$PY fasttrack/state.py done <slice> --report R.md --tag <tag> [--batch B]            # records "done" or refuses
$PY fasttrack/bin/capture_cache.py get|put <key> [files]          # platform captures, 14-day cache
$PY fasttrack/state.py decide "<owner decision>" --batch B --goals "G-SPEED:+ G-AUTO:0 …" [--items I1,I2] [--rules-out "…"] [--supersedes D<n>]
$PY fasttrack/state.py item add B <id> --track T --text "…" | item set <id> --status S --evidence "…" | drop <id> --approved-by "owner <date>"
$PY fasttrack/state.py ask "<q>" --batch B --rec "<rec>" --goals "G-SPEED:0 …" | answer Q<n> "<a>"   # --goals: every id in GOALS.md
$PY fasttrack/bin/shape_probe.py <table> …   |   $PY fasttrack/bin/metric_diff.py --base <sha> --head <sha> --shop <id> --reasons F
# read-only tools (EG-3): default = sample shop + 1 real shop, bounded window/LIMIT, rows-read line; `--shop <id>` (repeatable) picks shops; `--full` = all shops, no LIMIT (dryrun_job.py, metric_diff.py, shape_probe.py)
$PY fasttrack/state.py suite-lock acquire|release --session S --what "<run>"
$PY fasttrack/bin/brief_rules.py <brief.md>                       # standing rules + PLATFORM / LIB rows
fasttrack/predeploy.sh [--fast | --jobs a,b | --dry-run]
$PY fasttrack/gate_status.py <sha>                               # VALID via ci (PR run) or local; --no-ci = local only
$PY fasttrack/bin/open_pr.py --head B --title T --body-file F --session S [--dry-run]
fasttrack/bin/tag-deploy.sh <sha> --session S [--push]          # --push = owner only
fasttrack/bin/tag-deploy.sh <sha> --session S --auto --batch B   # only after `state.py autotag approve B --approved-by "owner <date>" --quote "<owner words>"`; sha must contain the batch head
$PY fasttrack/bin/deploy_watch.py <tag>
fasttrack/bin/pg-test.sh tests/integration/test_x.py
echo "<command>" | $PY fasttrack/bin/cmdlint.py
fasttrack/bin/session_preflight.sh [--no-call]                   # auth / credits / headers before long or headless runs
```

State lives in `<git common dir>/fasttrack-state/` (shared by every worktree, never committed). `events.jsonl` there is the observability log, read by `pipeline-eval/extract.py`.

## Gate speed-ups, phase 1 (owner-approved 2026-11-17; trial ended 2026-11-18)

- **Trial ended (owner, 2026-11-18):** the deploy gate runs on GitHub, so local runs are optional and the 3-batch side-by-side trial would never fill. No trial run was recorded.
- **Local:** `predeploy.sh` runs the unit suite with `pytest -n 4 --dist loadfile` by default (`JULI_GATE_XDIST=1`). It gates, and it fails unless it ran exactly as many test cases as a serial collection finds. `check.sh` stays serial.
- **CI:** no xdist. The GitHub gate runs the unit suite as 4 serial shards; the two record-only trial jobs are removed from `fasttrack-deploy.yml`.
- **A test that fails only under xdist** is a real finding: it shares state across files. Fix it, or mark it to run serially. Never retry it into a pass. `JULI_GATE_XDIST=trial` runs serial + xdist side by side and `xdist_trial.py` diffs them per test case.
- **Rollback:** `JULI_GATE_XDIST=0` (serial only).
- One suite at a time on this machine; `predeploy.sh` needs ≥ 10 GB free.

## Deploy train (W52, owner D359/D360, 2026-12-08)

Why: each session gated and tagged alone, and the gate re-ran on a moving tip (25 PR runs in 1.5 days, 34 min each, queue waits up to 67 min). Now sessions stop at **ready** and one train ships many batches with one full gate.

| Who | Does |
|---|---|
| Session | builds, opens the batch PR, waits for the **fast** PR check (`fasttrack-pr.yml`), records `state.py ready` per slice. When every slice of the batch's CURRENT PR is ready AND the owner approved auto-tag for that PR, `state.py` puts the label `train:ready` on the batch PR (also on `state.py autotag approve`; by hand: `state.py train-label <batch>`). The session stops there. An item closed `done` with evidence starting `moved:` or `moved to` does not count its track toward "every slice ready", but only when the first name after the prefix is an existing batch other than the item's own or a non-dropped item in another batch; a live item or a recorded slice on the track still counts. |
| Owner | approves auto-tag per batch (`state.py autotag approve <batch> --approved-by "owner <date>" --quote "…"`). Batches without approval wait for the owner's manual merge + `tag-deploy.sh`. "Ship now" by hand: `gh workflow run fasttrack-train.yml --ref fasttrack/optimize-product -f ship_now=true` (optional `-f batches="2401 2405"` = those PRs, in that order). A dispatch without `ship_now=true` is a dry run that lists the candidates. |
| Train (`fasttrack-train.yml`) | starts on the `train:ready` label and on "ship now" (no timer; D575/D576): if a `fasttrack-deploy.yml` run is in flight, a ship-now train waits for it (poll every 30 s, up to 40 min, then fails with an `::error::` naming the run; a dry run still refuses and lists); takes the open PRs into `fasttrack/optimize-product` labeled `train:ready` (label applied by an allowed actor: the repository owner); merges them onto the tip as `fasttrack/train-<UTC stamp>` (order: the `batches` input, else PR number; STATE.json is on the owner's Mac, so CI cannot read the ledger order); a PR that conflicts is skipped, commented and unlabeled; runs the FULL gate (`fasttrack-gate.yml`, the five jobs) once on the train commit. |
| Train, green | fast-forwards `fasttrack/optimize-product` to the train commit (the PRs show merged; never a force push), pushes ONE tag `fasttrack-deploy-<UTC stamp>` (the `tag-deploy.sh` format), so `fasttrack-deploy.yml` runs unchanged and skips its test jobs (`gate_status.py` accepts the train's `fasttrack-gate-<tree>` record). |
| Train, red | bisects: each round re-gates good+A and good+B (the halves of the suspects) in parallel, at most 3 extra rounds; ships the largest green set; comments on the culprit PR(s) and removes their label; PRs it could not separate stay labeled for the next train. Public log: PR numbers and job names only. |
| Session, after the train | the moment the deploy run concludes (not later): `deploy_watch.py <tag>`, then the usual step 10: the LIVE row, `state.py tag-record <tag> <sha> --session <you>` if the tag is not yet in state, `tag-result`, `done`. |

- **A batch in two PRs.** The label is judged for the batch record's current PR (`batch <batch> --pr N`; `ready --pr N` is refused when N differs from a set batch PR, and sets it when none is set). A track is satisfied only by a ready/done line recorded for THIS PR: a `ready` line for another PR must be re-recorded for this one, a `done` line for another PR is an earlier PR and is ignored, and a slice record with no PR (old records) counts as before. A batch with no ready slice for this PR refuses. A track that ships in a later PR is recorded with `state.py batch <batch> --later-track <track>` (shown in `ledger`, `autotag check` and the `ready` output; cleared when the track records its own `ready`; it is the session's claim, nothing verifies it); a track with no ready line and no such mark still refuses. The auto-tag approval covers only the PR it was recorded for (`AUTOTAG_APPROVAL_SCOPE = "pr"` in `state.py`): a later PR needs `state.py autotag approve` again. An approval recorded before any PR exists binds to the first PR that records `ready`; an old approval with no PR recorded keeps working only while the batch has had a single PR.
- **The label is the bridge.** STATE.json lives on the owner's Mac, never in CI. `train:ready` means "every slice ready + auto-tag approved, at this head". `fasttrack-train-label.yml` removes it on any new push (`pull_request: synchronize`); re-run `state.py ready` after the fast check is green again. The train trusts only a label whose latest `labeled` event was made by the repository owner (the sessions use the owner's token).
- **Token:** the train pushes with the repository secret `FASTTRACK_TRAIN_TOKEN` (a pushed tag made with the default `GITHUB_TOKEN` would not start the deploy, and only admins may create `fasttrack-deploy-*` tags). Without it the train's plan job fails with a message naming the secret.
- **Trigger (no timers, D575/D576):** `fasttrack-train-label.yml` also runs on `pull_request: labeled`. Job `dispatch` fires only when the label is exactly `train:ready`, the sender is the repository owner and the PR is from this repo; it calls the `workflow_dispatch` API for `fasttrack-train.yml` on `fasttrack/optimize-product` with `ship_now=true` (the default `GITHUB_TOKEN` may do that: `workflow_dispatch` events it creates do start runs). The train's own `label_actor_ok` stays authoritative. `fasttrack-train.yml` has no `schedule` and no `trampoline`. GitHub runs `schedule` only from the default branch, so `main` must carry a `workflow_dispatch`-only copy of `fasttrack-train.yml` (no cron): the owner makes it match (see the batch report, "Owner steps").
- **Why the dispatch job is in the label workflow:** GitHub keeps at most ONE pending run per concurrency group and a newer pending run replaces the older. The label job is outside the `fasttrack-train` group, so it fires at once; its dispatched run is the single pending run behind a running train (`cancel-in-progress: false`, a running train is never cancelled). A PR labelled mid-train joins that pending run, which `plan` serves with ALL labelled PRs, so one pending run is enough.
- **Label-trigger edge cases:** (1) `reset` runs only on `synchronize`, never on `labeled`, or applying the label would delete it. (2) A push right after the label: `reset` removes it, the dispatched `plan` finds no candidate and stops. (3) Label removed before `plan` runs: no candidate, stop. (4) A deploy run in flight at dispatch time: the ship-now `plan` waits for it (up to 40 min, holding the train group, so still one train at a time) instead of refusing; at the bound it fails and the label stays, so the next label or a manual "ship now" retries. (5) Another label, a non-owner actor or a fork PR dispatches nothing. (6) Draft PRs are skipped by `select_candidates`. (7) Many labels in a burst collapse into one pending train run (same outcome: one train with every labelled PR).
- **Cap and migrations (TP-1, owner D769, 2026-12-28):** a train takes at most 3 PRs (workflow input `max_batch`, default 3; `train.py plan --max-batch N`), all `train:ready`, in `batches`/PR-number order, and runs ONE gate0 on the merged tree (red: the bisect above, then the green subset ships). Never two PRs that each add or change a migration (a file under `database/migrations/versions/` or `deferred/`): the first stays, the next waits for the next train. PRs left out are printed as `left out #N: ...` in the plan log, keep their label and are not commented; they ride the next train (the next `train:ready` label or a manual "ship now"). The tag still goes only on the gate0-VALID merged sha.
- **One at a time:** `concurrency: fasttrack-train`; the deploy branch only moves by fast-forward (ruleset `Protect_deploy_branch` also refuses non-fast-forward).
- **Urgent single PR, outside the train** (a tag path, not a ready step; run `gate_status.py <merge-sha> --pr <N> --dispatch-check` first and dispatch only on `DISPATCH`; D778): `gh workflow run fasttrack-gate.yml --ref fasttrack/optimize-product -f pr=<N>` gates the PR's merge commit; then the owner merges and runs `tag-deploy.sh`.
- **Gate validity (`gate_status.py`):** a tag is valid when the FULL gate passed for the commit's tree in a train run or a dispatched `fasttrack-gate.yml` (both only from the deploy branch's own workflow files), or a local `predeploy.sh`. Old full `fasttrack-pr.yml` runs keep counting during the transition. A fast PR check (`fasttrack-fast-<tree>`) is enough for `ready`, never for a tag.
- **Rollback:** revert the W52 PR: `fasttrack-pr.yml` runs the full gate again and the owner tags by hand.

## Deploy gate on GitHub, phase 2 (owner, 2026-11-17; superseded by the deploy train, W52)

Kept for history: from W52 the five jobs below run in `fasttrack-gate.yml` (train + manual dispatch), not on every PR.


- **What runs:** `.github/workflows/fasttrack-pr.yml`, on every PR into `fasttrack/*`, on the PR's merge commit: `heads`, `frontend`, `static`, `backend-unit` (4 shards) and `check` (4 shards, each with its own throwaway Postgres service). These are the same commands as the deploy workflow; a test pins them.
- **The record:** when all five pass, the `gate` job uploads the artifact `fasttrack-gate-<tree>` (kept 30 days). `gate_status.py` accepts it only from a successful `pull_request` run of `fasttrack-pr.yml` in this repository (forks never count), and prints `VALID for tag (via ci)`. `tag-deploy.sh` refuses a tag without it (or a passing local run).
- **Why the tree matches:** the PR run tests the merge of the batch into the current base. If the base has not moved, the merge commit the owner creates has that same tree. If the base moved, `gate_status.py` says MISSING for the new tree: merge the tip into the batch branch and push, and the PR checks run again.
- **Reading the result:** `gate_status.py <sha>` (curl + `gh auth token`), or the PR's checks page. On a red job, the failing step is in the run log (`deploy_watch.py`'s `failing_steps` reads the same API).
- **A PR that edits `fasttrack-pr.yml`** runs its own version of the checks. The owner reviews workflow changes before merging (agents can't push workflow files anyway).
- **Rollback:** go back to the local gate: `predeploy.sh` + `gate_status.py --no-ci`.

## A/B: executor arms (first 2 batches of v2)

| | Arm A | Arm B |
|---|---|---|
| Executor | repo `executor-<domain>` rules + domain skill (`.claude/agents/executor-*.md`, `.claude/skills/*-executor`) | `general-purpose` with `contracts/EXECUTOR-BRIEF.md` only |
| Verifier | `review` agent rules (`.claude/agents/review.md`) + `contracts/VERIFIER.md`, verdict = the filled acceptance table incl. GOALS | read-only Sonnet verifier with `contracts/VERIFIER.md`, verdict = the filled acceptance table incl. GOALS |
| Same in both | the brief, the acceptance table, `predeploy.sh`, owner gates |

- **Assignment:** `state.py ab-assign <batch> <slice> --session S` balances the arms inside each batch. Put the arm and the ledger track in the subagent's `description`, e.g. `[A:t3] Ads edit estimate` (outside an A/B trial just `[t3] …`; every subagent, from W4 dispatch), so pipeline-eval can attribute tokens, tests and spend to the track's items.
- **Arm A spawn:** sessions started from `~/Juli-AI-v2` can't see `juli/.claude/agents`. Either start the coordinator from `~/Juli-AI-v2/juli`, so `subagent_type: executor-backend` resolves, or spawn `general-purpose` with `model: sonnet` and make the first instruction: "Read and follow `.claude/agents/executor-<domain>.md` and the skill it names. This brief is your workflow cache: §1 = `parentScopeBlock`, §4 = `issueLoadProfile`; there is no Meta cache to wait for. Where those rules and the brief disagree, the brief's acceptance table wins." In sparse sandbox worktrees `.claude/` is absent: read the files from the main checkout `/Users/macos/Juli-AI-v2/juli/.claude/`.
- **Known gap (Arm A agents are not visible from the workspace):** `juli/.claude/agents` is invisible to sessions started in `~/Juli-AI-v2`, and the sandbox blocks writes to `.claude`, so the files are not moved now. The fix is deferred to Phase 5 of the split (ledger item `P1-armA-agents-visibility`); until then the spawn rule above applies.
- **Result per slice:** `state.py ab-result <slice> --owner-defects N --done-disproved N --evidence-rows N --evidence-total N --test-runs N --test-failures N --gate pass|fail --wall-minutes N`. The coordinator fills it after the owner's post-deploy check.
- **Decision rule:** after 2 batches (≥ 8 slices), compare M1–M5 and tokens per arm. Keep the arm with fewer owner-found defects. Break ties on cost.
