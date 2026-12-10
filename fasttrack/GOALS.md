# Juli repo goals (owner 2026-12-10)

Every decision, recommendation, brief and verification is scored against these goals. They keep the product
fast, automatic and trustworthy, and they keep its data in one consistent shape across components, which is what
lets the agent (Chat, cards, measurement) answer faster and reason better: one figure, computed once, read
everywhere.

How they are used:
- `state.py decide` and `state.py ask --rec` require `--goals "G-SPEED:+ G-AUTO:0 …"` naming **every** goal
  below with `+` (helps), `0` (neutral) or `-` (hurts). A `-` needs a reason: `G-SPEED:- (one extra read per post)`.
  Missing or unknown ids are refused. `ledger` shows the marks after each decision and open question.
- An executor's §2b restatement answers the Goals section of the brief (`contracts/EXECUTOR-BRIEF.md` §2c).
- The verifier fills the GOALS row with numbers (`contracts/VERIFIER.md`).

The table below is parsed by `fasttrack/state.py` (first column = the id). Add a goal by adding a row; the owner
words it.

| id | goal | measurable check |
|---|---|---|
| G-SPEED | Reads and writes stay fast: fewer queries per write, cache bumps only when data changed, nothing blocking. | queries per write and cache bumps per post do not rise (count them in a test); read p50 on the sample shop does not rise; a page or list read does no per-row computation at request time (it returns stored values: per-row calls per request = 0, counted in a test; owner 2026-12-10). |
| G-AUTO | Everything is automatic: backfills, recomputes and re-reads are triggered jobs, never a manual step. | manual steps added by the change = 0 (no "run this once", no owner command needed after deploy). |
| G-NOBLOCK | Never block the seller: the server stores and handles incomplete data and moves on (D416). | new refusals or waits a seller can hit because data is partial = 0; partial input is stored, not rejected. |
| G-REAL | Dates and figures are real and Vietnam-local: execution uses the real time, screens show dd/mm/yyyy (D414, D415). | new user-visible ISO or dashed dates = 0; no planned or estimated value stands in for a real one. |
| G-LINKED | Components stay integrated: a change in one (Connector, ingest, registry, cache, cards, measurement, Chat, screens) reaches every consumer through one shared contract. | every consumer of a changed field or metric is listed and updated or tested in the same batch; orphan fields = 0. |
| G-ONE-CALC | One calculation for read and write: every figure comes from the metrics registry, so dashboards, cards, measurement and Chat show the same number for the same window. | for each touched metric, the write-side (stored/cached) and read-side (dashboard, card, Chat) values are equal in a test; new formulas outside the registry = 0. |
