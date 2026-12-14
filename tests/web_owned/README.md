# tests/web_owned

Tests that assert on the web apps, their packaging and their deploy layout (`next.config.ts`,
workspace manifests, release trees, e2e specs). They are not backend tests: they move out with the
web in split Phase 3 and this folder then disappears.

They stay under `tests/` so every gate that runs `pytest tests/` still collects them.
`tests/unit/test_backend_no_web_reads.py` scans `backend/src` and `tests/` for web paths and
exempts only this folder (split Phase 2, a3).
