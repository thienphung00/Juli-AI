# tests/web_owned

Tests that assert on the web apps, their packaging and their deploy layout (`next.config.ts`,
workspace manifests, release trees, e2e specs). They are not backend tests: they move out with the
web in split Phase 3 and this folder then disappears.

Every gate runs them: the full gate, the deploy and `fasttrack/predeploy.sh` shard
`tests/unit`, `tests/domains` and `tests/web_owned` (one `find`, pinned by
`tests/unit/test_gate_test_dirs.py`), and the PR fast check runs the ones a PR changes.
`tests/unit/test_backend_no_web_reads.py` scans `backend/src` and `tests/` for web paths and
exempts only this folder (split Phase 2, a3).
