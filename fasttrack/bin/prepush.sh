#!/usr/bin/env bash
# fasttrack/bin/prepush.sh — run what the PR fast check will run, locally, BEFORE a push
# (CF-1, batch-1228-egress). 83% of CI failures in 14 days were a stale pin or a skipped local
# check (evidence/ci-failure-causes.md). Every step prints the exact command that fixes it.
#
# Steps (any failure -> non-zero exit, after every step ran and the summary printed):
#   guards      the tests in fasttrack/guard_tests.txt (the list is read, never copied); a skip
#               is a failure except "DATABASE_URL is not set" (same rule as fasttrack-pr.yml)
#   arch        docs/architecture/generated/{architecture.json,index.html} equal a fresh extract+render
#   contracts   scripts/contracts/generate.py --check
#   ratchets    python -m eval.ratchets check (committed debt baseline vs the tree)
#   components  every tracked file belongs to exactly one component (fasttrack/components.toml)
#   lint        ruff check + format --check, and mypy, on the files changed against the merge base
# ratchets is opt-in (--only ratchets): the CI pin is test_ratchets.py (a guard), and `eval.ratchets check`
# against the whole tree is red on the deploy tip itself (apps/connector is not in the baseline).
# Never runs a full suite. Target: about 5 minutes. A tree-scan guard that takes ~40 s on a busy machine
# would hit the 30 s per-test timeout, so guards run with a 300 s timeout (not a weaker check).
#
# Usage:
#   fasttrack/bin/prepush.sh [--since <ref>] [--only guards,arch,contracts,ratchets,components,lint]
#   --since <ref>   base for "changed" (default: origin/fasttrack/optimize-product)
#   --only <list>   run just those steps (default: guards,arch,contracts,components,lint) (used by the test of this script)
#   --jobs <n>      xdist worker count (same as GUARD_JOBS)
#   --serial        run the guard step in one process (default: pytest-xdist, --dist loadfile)
#   --guards <file> read the guard list from <file> (default: fasttrack/guard_tests.txt; env GUARD_LIST)
#   --serial-tail <file>  tests listed there run serially after the parallel pass (env GUARD_SERIAL_LIST;
#                   default fasttrack/guard_serial_tests.txt when it exists); for a guard that is not xdist-safe
# Env: GUARD_JOBS = xdist worker count (default: min(cpu count, 8)); GUARD_JOBS=1 or --serial = no xdist.
# Env: GUARD_TIMEOUT = per-test thread timeout, seconds (default 900; a timed-out xdist worker is killed and hangs the run, so stay generous on a loaded machine).
# Env: PYTHON (default: ./.venv, the main checkout's .venv, else python3).
# A Postgres guard (alembic autogenerate) needs DATABASE_URL + JULI_TEST_DATABASE_DISPOSABLE=1
# on a throwaway database; without it that guard skips and is reported, the fast check runs it.
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "${REPO_ROOT}" || exit 2

SINCE="origin/fasttrack/optimize-product"
ONLY="guards,arch,contracts,components,lint"
GUARD_LIST="${GUARD_LIST:-fasttrack/guard_tests.txt}"
GUARD_SERIAL_LIST="${GUARD_SERIAL_LIST:-fasttrack/guard_serial_tests.txt}"
GUARD_DB_LIST="${GUARD_DB_LIST:-fasttrack/guard_db_tests.txt}"
GUARD_JOBS="${GUARD_JOBS:-}"
while [ $# -gt 0 ]; do
    case "$1" in
        --since) [ $# -ge 2 ] || { echo "--since needs a ref" >&2; exit 2; }; SINCE="$2"; shift 2 ;;
        --only) [ $# -ge 2 ] || { echo "--only needs a list" >&2; exit 2; }; ONLY="$2"; shift 2 ;;
        --serial) GUARD_JOBS=1; shift ;;
        --jobs) [ $# -ge 2 ] || { echo "--jobs needs a number" >&2; exit 2; }; GUARD_JOBS="$2"; shift 2 ;;
        --guards) [ $# -ge 2 ] || { echo "--guards needs a file" >&2; exit 2; }; GUARD_LIST="$2"; shift 2 ;;
        --serial-tail) [ $# -ge 2 ] || { echo "--serial-tail needs a file" >&2; exit 2; }; GUARD_SERIAL_LIST="$2"; shift 2 ;;
        --db-guards) [ $# -ge 2 ] || { echo "--db-guards needs a file" >&2; exit 2; }; GUARD_DB_LIST="$2"; shift 2 ;;
        -h|--help) sed -n '2,33p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown argument: $1 (see --help)" >&2; exit 2 ;;
    esac
done

if [ -z "${PYTHON:-}" ]; then
    common="$(git rev-parse --git-common-dir 2>/dev/null || true)"
    if [ -x "${REPO_ROOT}/.venv/bin/python" ]; then PYTHON="${REPO_ROOT}/.venv/bin/python"
    elif [ -n "${common}" ] && [ -x "${common}/../.venv/bin/python" ]; then PYTHON="$(cd "${common}/.." && pwd)/.venv/bin/python"
    else PYTHON="$(command -v python3 || command -v python || true)"; fi
fi
[ -n "${PYTHON}" ] || { echo "FAIL: no python found; set PYTHON=/path/to/python" >&2; exit 2; }
export PYTHONPATH="${REPO_ROOT}/backend/src:${REPO_ROOT}${PYTHONPATH:+:${PYTHONPATH}}"

TMP="$(mktemp -d "${TMPDIR:-/tmp}/prepush.XXXXXX")"
trap 'rm -rf "${TMP}"' EXIT
declare -a SUMMARY=()
FAILED=0
T0=$SECONDS

wants() { case ",${ONLY}," in (*",$1,"*) return 0 ;; (*) return 1 ;; esac; }
section() { printf '\n==================== %s ====================\n' "$*"; STEP_T0=$SECONDS; }
record() {  # record <step> <PASS|FAIL> <detail> [hint command]
    SUMMARY+=("$(printf '%-11s %-5s %s [%ss]' "$1" "$2" "$3" "$((SECONDS - ${STEP_T0:-$T0}))")")
    printf '>>> %s: %s - %s\n' "$1" "$2" "$3"
    if [ "$2" = "FAIL" ]; then
        FAILED=1
        if [ -n "${4:-}" ]; then printf 'HINT: fix with: %s\n' "$4"; fi
    fi
}

if [ ! -d packages/contracts/node_modules ] || [ ! -d apps/demo/node_modules ]; then
    echo "WARN: node_modules is missing in this worktree; the contract tests and the ratchet's unused_ts_exports" >&2
    echo "      reading fail without it. Run: pnpm install --frozen-lockfile" >&2
fi
echo "prepush.sh: python ${PYTHON} ($("${PYTHON}" --version 2>&1)); base ${SINCE}"

# ---- guards: fasttrack/guard_tests.txt -------------------------------------------------
if wants guards; then
    section "guards (fasttrack/guard_tests.txt)"
    read_list() {  # read_list <file>: non-comment, non-blank lines
        if [ -f "$1" ]; then grep -v '^[[:space:]]*#' "$1" | grep -v '^[[:space:]]*$' || true; fi
    }
    declare -a GUARDS=() SERIAL_TAIL=() DB_GUARDS=()
    while IFS= read -r g; do if [ -n "${g}" ]; then GUARDS+=("${g}"); fi; done < <(read_list "${GUARD_LIST}")
    while IFS= read -r g; do if [ -n "${g}" ]; then SERIAL_TAIL+=("${g}"); fi; done < <(read_list "${GUARD_SERIAL_LIST}")
    while IFS= read -r g; do if [ -n "${g}" ]; then DB_GUARDS+=("${g}"); fi; done < <(read_list "${GUARD_DB_LIST}")
    if [ "${#GUARDS[@]}" -eq 0 ]; then
        record guards FAIL "no guard tests listed in ${GUARD_LIST} (0 tests is a failure)" "restore fasttrack/guard_tests.txt"
    else
        if [ -z "${GUARD_JOBS}" ]; then
            GUARD_JOBS="$("${PYTHON}" -c 'import os; print(min(os.cpu_count() or 1, 8))')"
        fi
        base_ref="${SINCE#origin/}"
        # xdist: --dist loadfile keeps one file on one worker (module state, tmp files). The summary and
        # the -rs SKIPPED lines have the same shape as a serial run, so the parsing below is unchanged.
        declare -a XD=()
        if [ "${GUARD_JOBS}" -gt 1 ] && "${PYTHON}" -c 'import xdist' 2>/dev/null; then
            XD=(-n "${GUARD_JOBS}" --dist loadfile)
            echo "guards: pytest-xdist, ${GUARD_JOBS} workers (--serial disables)"
        else
            echo "guards: serial (one process)"
        fi
        # Database guards (GUARD_DB_LIST). DATABASE_URL set: they join the serial tail, so xdist never has
        # two workers on one database. Not set: they are not run here (CI runs every guard); one NOTE line.
        # The parallel pass runs WITHOUT the database variables (a fixture that resets the schema would race
        # across workers). Any test that does run keeps the strict skip rule below.
        DB_NOTE=""
        if [ "${#DB_GUARDS[@]}" -gt 0 ]; then
            if [ -n "${DATABASE_URL:-}" ]; then
                SERIAL_TAIL+=("${DB_GUARDS[@]}")
            else
                n_db="$("${PYTHON}" -m pytest --collect-only -q -p no:cacheprovider "${DB_GUARDS[@]}" 2>/dev/null | grep -c '::' || true)"
                DB_NOTE="NOTE: ${n_db:-0} database guards not run locally (no DATABASE_URL); the fast check runs them"
            fi
        fi
        # A serial-tail test is excluded from the parallel pass and run alone afterwards.
        declare -a DESELECT=()
        for t in ${DB_GUARDS[@]+"${DB_GUARDS[@]}"}; do DESELECT+=(--deselect "${t}"); done
        for t in ${SERIAL_TAIL[@]+"${SERIAL_TAIL[@]}"}; do DESELECT+=(--deselect "${t}"); done
        GITHUB_BASE_REF="${base_ref}" env -u DATABASE_URL -u DATABASE_DIRECT_URL -u JULI_TEST_DATABASE_DISPOSABLE \
            "${PYTHON}" -m pytest "${GUARDS[@]}" ${XD[@]+"${XD[@]}"} ${DESELECT[@]+"${DESELECT[@]}"} \
            ${GUARD_PYTEST_ARGS:-} -q -p no:cacheprovider -rs --tb=short -o timeout=${GUARD_TIMEOUT:-900} -o timeout_method=thread \
            >"${TMP}/guards.txt" 2>&1 &
        gpid=$!
        # GUARD_LOG=<file>: follow the pytest output live (survives a hung or killed run; use with GUARD_PYTEST_ARGS=-v)
        if [ -n "${GUARD_LOG:-}" ]; then tail -f "${TMP}/guards.txt" >"${GUARD_LOG}" 2>&1 & tpid=$!; fi
        wait "${gpid}"; rc=$?
        if [ -n "${tpid:-}" ]; then sleep 1; kill "${tpid}" 2>/dev/null || true; fi
        if [ "${#SERIAL_TAIL[@]}" -gt 0 ]; then
            echo "guards: serial tail (${#SERIAL_TAIL[@]} test(s) from ${GUARD_SERIAL_LIST})"
            GITHUB_BASE_REF="${base_ref}" "${PYTHON}" -m pytest "${SERIAL_TAIL[@]}" \
                -q -p no:cacheprovider -rs --tb=short -o timeout=${GUARD_TIMEOUT:-900} -o timeout_method=thread >"${TMP}/guards_tail.txt" 2>&1
            rc_tail=$?
            [ "${rc_tail}" -eq 0 ] || rc="${rc_tail}"
            cat "${TMP}/guards_tail.txt" >>"${TMP}/guards.txt"
        fi
        tail -n 40 "${TMP}/guards.txt"
        # A guard that skipped did not run. Tolerated, exactly as in fasttrack-pr.yml: only a
        # "DATABASE_URL is not set" skip (no database).
        skipped="$(grep '^SKIPPED' "${TMP}/guards.txt" | grep -v 'DATABASE_URL is not set' || true)"
        if ! grep -qE '[0-9]+ passed' "${TMP}/guards.txt"; then
            record guards FAIL "pytest ran no passing test (exit ${rc})" "re-run the failing guard test by name"
        elif [ "${rc}" -ne 0 ]; then
            grep -iE 'regenerate|add a glob|narrow a glob|tighten' "${TMP}/guards.txt" | sort -u | head -8 || true
            record guards FAIL "$(grep -E '[0-9]+ (passed|failed)' "${TMP}/guards.txt" | tail -n 1)" \
                "python -m pytest <the failing test above> (the assertion text names the regenerate command)"
        elif [ -n "${skipped}" ]; then
            printf '%s\n' "${skipped}"
            record guards FAIL "a guard test skipped (a skip is not a pass; the base ref ${SINCE} may be unfetched)" \
                "git fetch origin && fasttrack/bin/prepush.sh --since ${SINCE}"
        else
            record guards PASS "${#GUARDS[@]} entr(ies), ${GUARD_JOBS} job(s): $(grep -E '[0-9]+ passed' "${TMP}/guards.txt" | tail -n 1)"
            if [ -n "${DB_NOTE}" ]; then echo "${DB_NOTE}"; fi
        fi
    fi
fi

# ---- arch: committed architecture.json / index.html equal a fresh extract + render -----
if wants arch; then
    section "arch (docs/architecture/generated)"
    GEN=docs/architecture/generated
    REGEN_ARCH="python scripts/arch/extract.py && python scripts/arch/render.py"
    if "${PYTHON}" scripts/arch/extract.py --out "${TMP}/architecture.json" >"${TMP}/extract.log" 2>&1 \
        && "${PYTHON}" scripts/arch/render.py --in "${TMP}/architecture.json" --out "${TMP}/index.html" >>"${TMP}/extract.log" 2>&1; then
        if "${PYTHON}" - "${GEN}/architecture.json" "${TMP}/architecture.json" <<'PY' \
            && cmp -s "${GEN}/index.html" "${TMP}/index.html"; then
import json, sys
a = json.load(open(sys.argv[1], encoding="utf-8"))
b = json.load(open(sys.argv[2], encoding="utf-8"))
sys.exit(0 if a == b else 1)
PY
            record arch PASS "architecture.json and index.html are fresh"
        else
            record arch FAIL "committed architecture output is stale (new tracked file? git add it first, extract reads tracked files)" "${REGEN_ARCH}"
        fi
    else
        tail -n 15 "${TMP}/extract.log"
        record arch FAIL "extract or render crashed" "${REGEN_ARCH}"
    fi
fi

# ---- contracts -------------------------------------------------------------------------
if wants contracts; then
    section "contracts"
    if "${PYTHON}" scripts/contracts/generate.py --check; then
        record contracts PASS "contracts are fresh"
    else
        record contracts FAIL "generated contracts are stale" "python scripts/contracts/generate.py"
    fi
fi

# ---- ratchets baseline -----------------------------------------------------------------
if wants ratchets; then
    section "ratchets"
    if "${PYTHON}" -m eval.ratchets check; then
        record ratchets PASS "baseline equals the tree"
    else
        record ratchets FAIL "ratchet baseline drifted or debt rose" \
            "python -m eval.ratchets tighten --write (never 'measure --write'; it refuses debt that rose) and commit the baseline"
    fi
fi

# ---- components.toml coverage ----------------------------------------------------------
if wants components; then
    section "components"
    if "${PYTHON}" -m pytest "tests/unit/test_components_map.py::test_every_tracked_file_has_exactly_one_component" \
        -q -p no:cacheprovider --tb=short >"${TMP}/components.txt" 2>&1 \
        && grep -qE '[0-9]+ passed' "${TMP}/components.txt"; then
        record components PASS "every tracked file has exactly one component"
    else
        grep -E 'belong to no component|match two components|^[a-zA-Z0-9_./-]+$' "${TMP}/components.txt" | head -30 || true
        record components FAIL "a tracked file has no component (or two)" \
            "add a glob to fasttrack/components.toml (test files: tests/COMPONENTS.toml)"
    fi
fi

# ---- ruff + mypy on files changed against the merge base -------------------------------
if wants lint; then
    section "lint (ruff + mypy on changed files)"
    if ! BASE="$(git merge-base "${SINCE}" HEAD 2>/dev/null)"; then
        record lint FAIL "cannot resolve merge-base of ${SINCE} and HEAD" "git fetch origin"
    else
        CHANGED="$({ git diff --name-only --diff-filter=d "${BASE}"; git ls-files --others --exclude-standard; } \
            | sort -u | while IFS= read -r f; do if [ -f "${f}" ]; then printf '%s\n' "${f}"; fi; done)"
        CHANGED_PY="$(printf '%s\n' "${CHANGED}" | grep -E '\.py$' || true)"
        BACKEND_PY="$(printf '%s\n' "${CHANGED_PY}" | grep -E '^(backend|tests|scripts)/' || true)"
        OTHER_PY="$(printf '%s\n' "${CHANGED_PY}" | grep -vE '^(backend|tests|scripts)/' | grep . || true)"
        MYPY_PY="$(printf '%s\n' "${CHANGED_PY}" | grep -E '^backend/src/juli_backend/.*\.py$' || true)"
        lint_ok=1
        run_ruff() {  # run_ruff <files> [config args]
            local files="$1"; shift
            [ -n "${files}" ] || return 0
            local -a list=()
            while IFS= read -r f; do if [ -n "${f}" ]; then list+=("${f}"); fi; done <<<"${files}"
            "${PYTHON}" -m ruff check "$@" "${list[@]}" || lint_ok=0
            "${PYTHON}" -m ruff format --check "$@" "${list[@]}" || lint_ok=0
        }
        run_ruff "${BACKEND_PY}" --config backend/pyproject.toml
        run_ruff "${OTHER_PY}"
        if [ -n "${MYPY_PY}" ]; then
            declare -a MP=()
            while IFS= read -r f; do if [ -n "${f}" ]; then MP+=("${f}"); fi; done <<<"${MYPY_PY}"
            "${PYTHON}" -m mypy --config-file backend/pyproject.toml "${MP[@]}" || lint_ok=0
        fi
        n="$(printf '%s\n' "${CHANGED_PY}" | grep -c . || true)"
        if [ "${lint_ok}" -eq 1 ]; then
            record lint PASS "ruff + mypy clean on ${n} changed Python file(s)"
        else
            record lint FAIL "ruff or mypy failed on the changed files" \
                "ruff check --fix <file> && ruff format <file> (ruff: backend/tests/scripts use --config backend/pyproject.toml); mypy: fix the errors above"
        fi
    fi
fi

section "summary"
for line in "${SUMMARY[@]}"; do printf '%s\n' "${line}"; done
if [ "${#SUMMARY[@]}" -eq 0 ]; then echo "prepush.sh: FAILED (no step selected by --only ${ONLY})"; exit 1; fi
echo "prepush.sh: $([ "${FAILED}" -eq 0 ] && echo OK || echo FAILED) in $((SECONDS - T0))s"
exit "${FAILED}"
