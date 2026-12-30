# CI templates for the split repos (E10, D439/D440)

Templates only. Nothing here runs in this repo (they are not under `.github/`). The owner creates
each repo, copies the files in, fills the placeholders and adds the secrets. Secret NAMES only.

Placeholders: `<OWNER>` (GitHub owner/org), `<REPO>` (repo name). Replace with sed or by hand.
`GITHUB_TOKEN` is provided by GitHub and needs no setup.

## juli-connector
Files: `fast-check.yml.tmpl`, `gate.yml.tmpl`. Secrets: none.
- fast-check: from fasttrack-pr.yml `frontend` (Connector tsc, core-boundary test).
- gate `test`: from fasttrack-gate.yml `frontend` (Connector tsc, vitest).
- gate `package-dry-run`: **new, not derived** (no extension-zip job exists today); builds and zips, publishes nothing.

## juli-web
Files: `fast-check.yml.tmpl`, `gate.yml.tmpl`, `deploy.yml.tmpl`.
Secrets: `CONTRACTS_READ_TOKEN` (read access to the GitHub Packages `@juli/contracts` package; the
package.json alias is `"@juli/contracts": "npm:@thienphung00/contracts@^x"`, D829),
`NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, `VPS_SSH_HOST`, `VPS_SSH_PORT`,
`VPS_SSH_USER`, `VPS_SSH_KEY` (the last four only for deploy).
- fast-check: from fasttrack-pr.yml `frontend` (demo, landing eslint + tsc).
- gate `frontend`: from fasttrack-gate.yml `frontend`; gate `build`: from fasttrack-deploy.yml `build`.
- deploy: from fasttrack-deploy.yml `build` + `deploy`; workflow_dispatch only, auto-tag trigger is a TODO.

## juli-platform
Files: `fast-check.yml.tmpl`, `gate.yml.tmpl`. Secrets: none.
- fast-check: from fasttrack-pr.yml `python` (ruff, pytest) and `guards`.
- gate: from fasttrack-gate.yml `static` and `check`, unsharded, no database.

## Copy steps (per repo)
1. Create the empty public repo `<OWNER>/<REPO>`; copy the code in.
2. `mkdir -p .github/workflows`; copy each `*.yml.tmpl` as `*.yml`.
3. `sed -i '' 's/<OWNER>/yourowner/g; s/<REPO>/yourrepo/g' .github/workflows/*.yml` (macOS sed).
4. Add the secrets listed above in Settings > Secrets and variables > Actions.
5. Open a PR; fast-check must go green, then dispatch the gate.
6. Auto-fix, auto-merge and auto-tag (D439) are TODO comments; switch on when approved.
