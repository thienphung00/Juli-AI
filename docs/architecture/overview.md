# Architecture overview (generated map)

This page is hand-written and the generator never touches it. The generated part lives in
`docs/architecture/generated/`: `architecture.json` (the structure) and `index.html` (a
self-contained page with a module map, dependency graph and searchable tables).

## What is generated

`scripts/arch/extract.py` reads the repo itself (tracked files only, no network, no database)
and records structure, never data:

- FastAPI routes (decorators, router prefixes), SQLAlchemy tables and the Alembic head
- Celery tasks and beat schedule entries
- Next.js `app/` pages, and the API paths each page reaches through its imports
- the API paths the connector calls, and the stack (`pyproject.toml`, `package.json`)

`scripts/arch/render.py` turns the JSON into the HTML page. Both are deterministic (sorted, no
commit, branch or timestamp, no lines-of-code counts), so a re-run on unchanged code gives no diff.

## Regenerate

```bash
python scripts/arch/extract.py && python scripts/arch/render.py
```

Commit the two files in `generated/` with the code change that caused them.

## What the check enforces

`tests/unit/test_architecture_ownership.py` (also run by `.github/workflows/architecture.yml` on
pull requests that touch code) fails when:

1. a route, table, page or backend source file has no owning module in `architecture.toml`, or a
   backend file has two;
2. the committed `architecture.json` or `index.html` differs from a fresh run (drift).

To fix 1, add or narrow a path glob under `[module.<name>]` in `architecture.toml` (the only
hand-kept input; `**` crosses folders, `{a,b}` alternates, `exclude` subtracts). To fix 2,
regenerate as above. `fasttrack/components.toml` is untouched in this batch; after the repo split
`architecture.toml` replaces it.
