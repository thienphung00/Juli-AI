---
name: validate
description: >-
  Deterministically validates an issue's implementation before ship (legacy loop gates
  retired by D340; archived at tag archive/agent-runtime-2026-12). Use when the review
  handoff is complete and the next step would be ship, when CI fails on artifact gates, or
  when an agent needs a machine-verifiable PASS before merging.
---

# validate

**Phase:** Review

**Authoritative body:** [`.cursor/skills/standalone/validate/SKILL.md`](../../../.cursor/skills/standalone/validate/SKILL.md)

Read that file now and follow it. This pointer exists so Claude Code can discover
and route the skill — the procedure itself is deliberately not restated here. The
`.cursor/` file is the single source of truth for both harnesses; edit it there, and
never fork a copy into `.claude/`.

**Bundled resources** in the same directory (load only when the body says to):

- [`checks.md`](../../../.cursor/skills/standalone/validate/checks.md)

## Contract

The legacy gate scripts were retired (D340, tag `archive/agent-runtime-2026-12`). Deterministic — do not summarise gate output, run the gates.
