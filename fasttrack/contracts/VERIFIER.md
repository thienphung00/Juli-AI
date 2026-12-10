# Verifier template — the GOALS row (both arms; copy into the verdict)

The verdict is the filled acceptance table of the brief (`EXECUTOR-BRIEF.md` §3). Besides each A/R/D row, the
verifier fills the **GOALS** row below with numbers it measured itself on the diff and the tests, never the
executor's claim. Goals and their checks: `fasttrack/GOALS.md`.

| goal | brief §2c mark | measured (numbers + how) | verdict |
|---|---|---|---|
| G-SPEED | | queries per write: before → after (test with a query counter); cache bumps per post: before → after; read p50 on the sample shop: before → after (or `n/a: no read path touched`); per-row computations per page/list request: must be 0 (test with a call counter) | |
| G-AUTO | | manual steps added: N (must be 0): list any "run once", owner command or hand backfill the change needs | |
| G-NOBLOCK | | seller-facing refusals or waits on partial data added: N (must be 0); the partial-input test id | |
| G-REAL | | user-visible dates touched: N, all dd/mm/yyyy VN (test id or screenshot); planned/estimated values shown as real: N (must be 0) | |
| G-LINKED | | consumers of each changed field or metric (Connector, ingest, registry, cache, cards, measurement, Chat, screens): listed; not updated or tested: N (must be 0) | |
| G-ONE-CALC | | per touched metric, write-side value = read-side value (test id); formulas added outside `services/metrics/registry.py`: N (must be 0) | |

Rules:
- A cell without a number or `n/a: <reason>` fails the row.
- A measured `-` that the brief's §2c did not approve fails the row and the verdict, even when every other row passes.
- `must be 0` checks that are not 0 fail the row.
- Write the verdict per goal as `PASS`, `FAIL` or `n/a`, and keep the numbers in the verdict so the
  coordinator can quote them in the report's Acceptance table.
