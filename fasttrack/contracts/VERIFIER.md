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

## Test quality (the train's detector): run it, do not only read the tests

"Every new test has an assert" is not the gate. The full gate runs `eval/quality_detectors.py`
(`zero_assertion`, `trivial_assertion` such as a self-comparison, weak asserts) and fails when a count
rises against the merge base; PR #2462 passed two verifiers on that reading and failed the full gate.
From the repo root, with the diff's added or changed test files (Python, `tests/**`):

```bash
export PYTHONPATH=backend/src:.
python3 - $(git diff --name-only --diff-filter=AM origin/<base>...HEAD -- 'tests/**/*.py') <<'PY'
import pathlib, sys
import eval.quality_detectors as qd
root = pathlib.Path(".").resolve()
n = 0
for p in sys.argv[1:]:
    for f in qd.scan_file(root, pathlib.Path(p).resolve()):
        n += 1
        print(f.rule_code, f.path, f.symbol, f.detail)
print("findings:", n)
sys.exit(1 if n else 0)
PY
python3 -m pytest tests/unit/test_test_quality.py -k merge_base -q -p no:cacheprovider
```

The second command is `test_no_bad_pattern_count_rises_against_the_merge_base`; it needs the base ref
fetched (`origin/<base>`). A skip means it did not run: fetch the base and rerun, never record it as a pass.

| id | requirement | measured | verdict |
|---|---|---|---|
| TEST-QUALITY | `qd.scan_file` findings on added tests: N (must be 0); merge_base test: passed / failed / skipped (only passed counts) | | |

## Database rules the unit tests cannot see: run them on Postgres as juli_app

The unit-test `session` fixture (`tests/unit/conftest.py`) is SQLite: no RLS, no roles, no grants. A read that is correct there can return nothing in production. On PR #2571 a join to `users` under `with_shop_scope` passed 29 SQLite tests, but would have returned no row as `juli_app`. `users` is keyed to `app.current_user_id`, which a shop scope leaves unset, so the check would have been off for every shop. When the diff reads a tenant-scoped table, a `non_tenant` table keyed to a user, or a cross-tenant fact:

- list every table the new reads touch and its policy predicate (migrations; `backend/src/juli_backend/database/tenant_scoped_tables.py`);
- for a cross-scope fact, expect the SECURITY DEFINER function the owning job already calls, not a new direct read;
- run the new read on local Postgres as the runtime role: synthetic rows in one transaction, `SET LOCAL ROLE juli_app`, inside `with_shop_scope`, rolled back; or a `tests/support/postgres` `requires_postgres` test. "Read the migrations" is not a run.

| id | requirement | measured | verdict |
|---|---|---|---|
| RLS-RUN | new reads of RLS tables: N; each run as juli_app in its scope on PG (command or test id), or `n/a: no DB read added` | | |
