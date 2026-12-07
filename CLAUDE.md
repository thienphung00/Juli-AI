# Juli AI — Claude Code harness

B2B SaaS analytics & automation copilot for TikTok Shop sellers. Python/FastAPI backend,
Next.js apps, SwiftUI iOS, Postgres.

## Fast-track pipeline (`fasttrack/*`): authoritative, read first

All current work ships on `fasttrack/*` batch branches. [`fasttrack/PIPELINE.md`](fasttrack/PIPELINE.md) is the
operating reference and [ADR-124](docs/adr/124-fasttrack-pipeline.md) records the decision. For any
`fasttrack/*` work, the rules in this section win over everything below.

- **The owner merges** the batch PR and pushes the deploy tag (`fasttrack/bin/tag-deploy.sh`, one
  tag, never `--tags`), unless the owner approved `autotag:<batch>`. Agents never merge, tag or push to `fasttrack/optimize-product`.
- **"Ready" is a recorded state:** a `state.py ready` line with a VALID `gate_status.py` result for the PR's
  merge commit and evidence on every acceptance row. `predeploy.sh` passing is not "ready".
- **State, not chat:** `python fasttrack/state.py check --batch <batch>` before push, "ready" and tag; items,
  questions and decisions live in `state.py ledger` / `ask` / `decide`. No session registration.
- **Whole suites run on GitHub** (`fasttrack-pr.yml`). Locally: targeted tests and `predeploy.sh --fast`;
  one full local suite at a time, under `state.py suite-lock`.
- **Branches and worktrees:** batch and track branches are cut from the deploy tip, never from `main`;
  worktrees via `fasttrack/bin/wt.sh add|remove <name>`, called directly by path. The checkout preflight,
  the Meta hard gate (`meta_prepare_executor.py`), `feature/*`-from-`main`, the two lanes, self-merge and
  the artifact rules apply only to `main`, which has been idle since 2026-10-22.
- **Restate before building:** an executor's first output is the term and scope bullets
  (`fasttrack/contracts/EXECUTOR-BRIEF.md` §2b); terms come from `fasttrack/GLOSSARY.md`.
- **Public repo:** no client names, shop ids, contacts or numbers in committed files.
- Safety and the code standard below always apply.

**Harness split.** Rule and skill bodies of the legacy loop live under `.cursor/` (Cursor and Claude Code share
them); never fork such a body into `.claude/`. The pipeline skills (`deploy`, `orchestrate-batch`,
`batch-goal`, `fasttrack-handoff`, `cutover`) are full bodies in the workspace `.claude/skills`, staged
under `pipeline-eval/staged`, and are the canonical copies.

Authority chain on `fasttrack/*`: [`fasttrack/PIPELINE.md`](fasttrack/PIPELINE.md) > [`EXECUTION.md`](EXECUTION.md) (product scope) > skills and rules.
On `main` (legacy): `EXECUTION.md` > [`agent-runtime/docs/agent-runtime.md`](agent-runtime/docs/agent-runtime.md) > skills and rules.

---

## Tier 1 — always on

Two rules are always in force; both are inlined below.

### Safety (`.cursor/rules/core-safety.mdc`)

- Never commit secrets — env vars or a secrets manager; `.env` stays gitignored.
- Validate at boundaries — HTTP, webhooks, events, file inputs; server-side always.
- Parameterized data access — no string interpolation into SQL or shell.
- AuthZ at the service layer, not only the router. Least privilege for tokens.
- Safe logging — never log passwords, tokens, PII, or full card numbers.

### Git

- Conventional commits: `feat|fix|refactor|docs|test|chore|perf|ci: <description>`. Never `--no-verify`; the `--admin` merge bypass is withdrawn (#1436).
- One writer per tree; sub-agents never `checkout`/`reset`/`stash` in the primary directory. Worktrees are
  created and removed with `fasttrack/bin/wt.sh` (the sandbox blocks `git worktree add/remove`).
- Everything else the old text said here (checkout preflight, `feature/*` from `main`, standard and
  fast-track lanes, self-merge, helper slots, `worktree_gc.py --close`) is the legacy loop for `main`:
  see [`agent-runtime/LEGACY.md`](agent-runtime/LEGACY.md) and `.cursor/rules/git-baseline.mdc`.

---

## Code standard

Backend Python follows one explicit standard, demonstrated by exemplar modules already in
the tree. Before adding a repository, service, route, or test, open the exemplar for that
kind of change and match its shape. Do not invent a second shape.

| Adding a… | Copy |
|-----------|------|
| repository | `backend/src/juli_backend/repositories/_base.py`, then `backend/src/juli_backend/repositories/commerce.py` |
| service behind a route | `backend/src/juli_backend/services/agent_runs/` |
| route | `backend/src/juli_backend/api/routes/agent_runs.py` |
| infrastructure shared by two features | `backend/src/juli_backend/services/kpi_cache/` |
| test | `tests/unit/test_repositories_base.py`, `tests/unit/test_kpi_caches.py`, `tests/unit/test_agent_run_event_stream.py`; fixtures and doubles from `tests/support/` |

Rules: [`.cursor/rules/code-quality.mdc`](.cursor/rules/code-quality.mdc) (read it
for every code change). Long form with before/after excerpts:
[`docs/architecture/code-standard.md`](docs/architecture/code-standard.md). Tests:
[`python-testing.md`](.cursor/skills/domain/testing-patterns/python-testing.md).
`tests/unit/test_code_standard_exemplars.py` fails CI when a path these documents name
stops existing, so the pointers cannot rot silently.

## Agent phase model (legacy loop, `main` only)

The architect → meta → executor → review loop with the Meta hard gate (`meta_prepare_executor.py --issue <N>`)
belongs to the legacy loop in [`agent-runtime/LEGACY.md`](agent-runtime/LEGACY.md). It does not apply to
`fasttrack/*`: there the orchestrator splits a batch into tracks, executors (arm A: `.claude/agents/executor-<domain>.md`,
domains `backend`, `ui-ux`, `data-platform`, `machine-learning`, `integrations`; arm B: general-purpose with the brief)
build them, and a separate verifier checks them. One primary domain per track; executors and reviewers never open
TikTok corpora catalogs (ADR-051).

**Parallel orchestration.** One track, one worktree, one writer; disjoint write paths across concurrent sub-agents
(cap 4 executors); read-only agents get an explicit prohibition on `worktree remove`, `branch -d`, `clean`,
`commit`, `push`, `checkout`. Pin `PYTHONPATH` to the worktree when running pytest or the green is fake. The owner removes
merged worktrees when the sandbox blocks it. Full rules: `fasttrack/PIPELINE.md`.

---

## Tooling policy — CLI first

MCP tool schemas are always-on context cost for every agent on every request. CLIs cost
nothing until invoked, are reproducible in a workflow cache, and are gateable by a single
Bash hook. So: **use the CLI whenever one exists.** MCP is reserved for surfaces with no
CLI equivalent, and is scoped to planning and design work, not to executors.

| Need | Use | Notes |
|------|-----|-------|
| GitHub issues, PRs, checks, merge queue | `gh` | Never an MCP. In the sandbox `gh` fails with TLS errors (`x509 OSStatus -26276`): use `fasttrack/bin/open_pr.py` or `curl` with the `gh auth token` token (api.github.com), do not retry `gh` |
| Supabase schema, RLS, local DB | `npx --yes supabase@latest <cmd>` | See `.cursor/rules/supabase-cli.mdc`. MCP is **not** used |
| Library / framework / SDK docs | `npx ctx7@latest library\|docs` | See `.cursor/rules/context7-cli.mdc`. **Not an MCP here** |
| shadcn registry / components | `npx shadcn@latest` | |
| E2E browser flows | `npx playwright` | |
| Deploy, env vars | `vercel` | |
| Design reference: layout, component extraction | **MCP** `open-design` | Upstream of `ui-ux-design` (ADR-043), reference-only |
| Design reference: screen/flow inspiration | **MCP** `Mobbin` | Reference-only — **layout and flow only, never colour**; palette comes from `packages/theme` tokens and `docs/product/design` |
| Figma read/write | **MCP** `figma` | Load the `figma-use` skill before any `use_figma` call |

Executor subagents have no MCP tools by construction. If an executor believes it needs a
design reference, that is a signal the brief is missing it — stop and report (`state.py ask`), don't
reach for a tool.

Never call an MCP tool speculatively. Prefer `Grep` / `Read` / `Bash` when they suffice.

---

## Commands

```bash
PYTHONPATH=backend/src:. python -m pytest <touched test files> -k <expr>   # targeted tests, one suite at a time
fasttrack/predeploy.sh --fast                                              # local fast gate; full suites run on GitHub
ruff check backend tests scripts && ruff format --check backend tests scripts
pnpm -w turbo run build                                                    # JS workspaces
python agent-runtime/scripts/validate/check_handoff.py --help              # legacy validation gates
```

The legacy `meta_prepare_executor.py --issue <N>` Meta gate applies to `main` only.

## Artifacts (legacy)

Retired for `fasttrack/*` by D340: see [`agent-runtime/LEGACY.md`](agent-runtime/LEGACY.md) (ADR-003 artifacts, status records, retention guard).

## Skills governance

Do **not** create skills under `.cursor/skills/` or `.claude/skills/` unless the user explicitly asks in the
conversation. Repeatable work state lives in `fasttrack/state.py ledger`, not in `docs/handoffs/*.md`; for
always-on behavior use a `.cursor/rules/*.mdc`. Adding a Cursor skill means adding its `.claude/skills/` pointer
in the same change. Pipeline skills are the exception described under "Harness split" above.
