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
# Lock and caps (GAP-prepush-hang): every pytest step runs through fasttrack/bin/testlock.sh, which
# takes the shared test lock ($JULI_WORK_DIR/_tools/pytest.lock, or PREPUSH_LOCK) for that step and
# kills the step's process group on a cap: PREPUSH_STEP_MAX_S wall seconds (default 1800; a healthy
# serial guards step takes ~460-500 s at load ~25) or PREPUSH_IDLE_S seconds without any output
# (default 600; the step prints one line per test, so the silent stretch is the longest single test,
# seen above 180 s on a loaded machine). A capped step is FAIL with HUNG and the last test seen.
# Lock wait (GAP-pytest-lock-no-timeout): PREPUSH_WAIT_S (default 3600, testlock's --wait-s) bounds the
# wait for the lock. Steps queue as class `prepush` (a targeted run waiting at the same time goes
# first, for at most JULI_TESTLOCK_MAX_YIELD_S) and name themselves prepush:<branch> in the holder note.
# A step whose wait ran out is LOCK, not FAIL: no test ran; the later pytest steps are LOCK too
# without waiting again, and the script exits 75 if nothing else failed.
# Do NOT wrap this script in lockf: it takes the lock itself. The old `lockf -k -t 3600 <lock> bash
# prepush.sh` form is detected (testlock walks its ancestors) and runs under the outer lock.
# Without lockf(1) (Linux), steps run directly with no lock and no caps.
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
        -h|--help) sed -n '2,41p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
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

whole_s() {  # whole_s <name> <value>: print the value as a decimal (08 is 8, not octal), or fail
    case "$2" in ''|*[!0-9]*) echo "$1 needs whole seconds" >&2; return 2 ;; esac
    if [ "${#2}" -gt 9 ]; then echo "$1 needs whole seconds below 10^9 (got $2)" >&2; return 2; fi
    echo "$((10#$2))"
}
STEP_MAX_S="$(whole_s PREPUSH_STEP_MAX_S "${PREPUSH_STEP_MAX_S:-1800}")" || exit 2
IDLE_S="$(whole_s PREPUSH_IDLE_S "${PREPUSH_IDLE_S:-600}")" || exit 2
WAIT_S="$(whole_s PREPUSH_WAIT_S "${PREPUSH_WAIT_S:-3600}")" || exit 2
TESTLOCK="${REPO_ROOT}/fasttrack/bin/testlock.sh"
declare -a TL=()
if command -v lockf >/dev/null 2>&1 && [ -f "${TESTLOCK}" ]; then
    TL=(bash "${TESTLOCK}" --max-s "${STEP_MAX_S}" --idle-s "${IDLE_S}" --wait-s "${WAIT_S}" --class prepush)
    TL+=(--holder "${JULI_TESTLOCK_HOLDER:-prepush}:$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown)")
    if [ -n "${PREPUSH_LOCK:-}" ]; then TL+=(--lock "${PREPUSH_LOCK}"); fi
    TL+=(--)
else
    echo "NOTE: no lockf(1) or ${TESTLOCK}: pytest steps run without the shared lock and caps" >&2
fi
tl() { ${TL[@]+"${TL[@]}"} "$@"; }  # tl <command...>: run a pytest step under the lock and caps
hung_detail() {  # hung_detail <output file>: why a step was capped, and the last test it showed
    local why last
    if grep -q 'testlock: HUNG' "$1"; then why="HUNG: no output for ${IDLE_S}s"; else why="HUNG: wall cap ${STEP_MAX_S}s"; fi
    # testlock's own lines (waiting, outer lockf, the HUNG tail) are not test output: drop them all.
    # Serial -v writes a node id when the test starts; under xdist, when a test ends ("seen").
    last="$(grep -v '^testlock: ' "$1" | grep -oE '[^][ ]+\.py::[^ ]+' | tail -n 1 || true)"
    printf '%s; last test seen: %s' "${why}" "${last:-unknown}"
}

gave_up() {  # gave_up <rc> <output file>: testlock gave up waiting for the lock (no test ran)
    [ "$1" -eq 75 ] && grep -q '^testlock: GAVE UP' "$2"
}
LOCK_WHY=""  # the first GAVE UP line: later pytest steps do not wait again
lock_out() {  # lock_out <step> <output file>: record the step LOCK from its GAVE UP line
    LOCK_WHY="$(grep '^testlock: GAVE UP' "$2" | tail -n 1 | cut -c1-300)"
    record "$1" LOCK "no test ran: ${LOCK_WHY#testlock: }" \
        "the shared lock stayed busy for PREPUSH_WAIT_S=${WAIT_S}s; re-run later, or raise PREPUSH_WAIT_S"
}
lock_skip() {  # lock_skip <step>: an earlier step gave up on the lock; this one is not run
    record "$1" LOCK "no test ran: not started, an earlier step gave up waiting for the shared lock"
}

TMP="$(mktemp -d "${TMPDIR:-/tmp}/prepush.XXXXXX")"
trap 'rm -rf "${TMP}"' EXIT
declare -a SUMMARY=()
FAILED=0
LOCKED=0
T0=$SECONDS

wants() { case ",${ONLY}," in (*",$1,"*) return 0 ;; (*) return 1 ;; esac; }
section() { printf '\n==================== %s ====================\n' "$*"; STEP_T0=$SECONDS; }
record() {  # record <step> <PASS|FAIL|LOCK> <detail> [hint command]
    SUMMARY+=("$(printf '%-11s %-5s %s [%ss]' "$1" "$2" "$3" "$((SECONDS - ${STEP_T0:-$T0}))")")
    printf '>>> %s: %s - %s\n' "$1" "$2" "$3"
    if [ "$2" = "FAIL" ]; then FAILED=1; fi
    if [ "$2" = "LOCK" ]; then LOCKED=$((LOCKED + 1)); fi
    if [ "$2" != "PASS" ] && [ -n "${4:-}" ]; then printf 'HINT: fix with: %s\n' "$4"; fi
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
        LOCK_FILE=""  # set when testlock gave up waiting for the lock: the guards did not run
        if [ "${#DB_GUARDS[@]}" -gt 0 ]; then
            if [ -n "${DATABASE_URL:-}" ]; then
                SERIAL_TAIL+=("${DB_GUARDS[@]}")
            else
                # testlock's own lines go to stderr as they come (a lock wait of up to --wait-s stays
                # visible); the rest is counted. No process substitution: the sandbox refuses /dev/fd.
                n_db="$(tl "${PYTHON}" -m pytest --collect-only -q -p no:cacheprovider "${DB_GUARDS[@]}" 2>&1 \
                    | awk -v g="${TMP}/collect_lock.txt" '/^testlock: GAVE UP/{print > g} /^testlock: /{print > "/dev/stderr"; fflush("/dev/stderr"); next} /::/{n++} END{print n+0}')"
                DB_NOTE="NOTE: ${n_db:-0} database guards not run locally (no DATABASE_URL); the fast check runs them"
                if [ -s "${TMP}/collect_lock.txt" ]; then LOCK_FILE="${TMP}/collect_lock.txt"; fi
            fi
        fi
        # A serial-tail test is excluded from the parallel pass and run alone afterwards.
        declare -a DESELECT=()
        for t in ${DB_GUARDS[@]+"${DB_GUARDS[@]}"}; do DESELECT+=(--deselect "${t}"); done
        for t in ${SERIAL_TAIL[@]+"${SERIAL_TAIL[@]}"}; do DESELECT+=(--deselect "${t}"); done
        # -v: one line per test (serial: the node id is written when the test starts; xdist: when it
        # ends), so the idle cap only sees the longest single test as silence, and a HUNG names the
        # last test seen (with --serial, the test it stopped in).
        rc=0
        if [ -z "${LOCK_FILE}" ]; then
            # shellcheck disable=SC2086  # GUARD_PYTEST_ARGS is a word list
            GITHUB_BASE_REF="${base_ref}" env -u DATABASE_URL -u DATABASE_DIRECT_URL -u JULI_TEST_DATABASE_DISPOSABLE \
                ${TL[@]+"${TL[@]}"} "${PYTHON}" -m pytest "${GUARDS[@]}" ${XD[@]+"${XD[@]}"} ${DESELECT[@]+"${DESELECT[@]}"} \
                ${GUARD_PYTEST_ARGS:-} -v -p no:cacheprovider -rs --tb=short -o timeout="${GUARD_TIMEOUT:-900}" -o timeout_method=thread \
                >"${TMP}/guards.txt" 2>&1 &
            gpid=$!
            # GUARD_LOG=<file>: follow the pytest output live (survives a hung or killed run; use with GUARD_PYTEST_ARGS=-v)
            if [ -n "${GUARD_LOG:-}" ]; then tail -f "${TMP}/guards.txt" >"${GUARD_LOG}" 2>&1 & tpid=$!; fi
            wait "${gpid}"; rc=$?
            if [ -n "${tpid:-}" ]; then sleep 1; kill "${tpid}" 2>/dev/null || true; fi
            gave_up "${rc}" "${TMP}/guards.txt" && LOCK_FILE="${TMP}/guards.txt"
        fi
        TAIL_LOCK=""  # the serial tail gave up on the lock after the parallel pass had run
        if [ "${#SERIAL_TAIL[@]}" -gt 0 ] && [ -z "${LOCK_FILE}" ]; then
            echo "guards: serial tail (${#SERIAL_TAIL[@]} test(s) from ${GUARD_SERIAL_LIST})"
            GITHUB_BASE_REF="${base_ref}" tl "${PYTHON}" -m pytest "${SERIAL_TAIL[@]}" \
                -v -p no:cacheprovider -rs --tb=short -o timeout="${GUARD_TIMEOUT:-900}" -o timeout_method=thread >"${TMP}/guards_tail.txt" 2>&1
            rc_tail=$?
            if gave_up "${rc_tail}" "${TMP}/guards_tail.txt"; then
                # LOCK only if the parallel pass failed nothing (round 2, F3): a real failure stays
                # FAIL with its output; the tail's wait lines are left out so they do not bury it.
                bad_skip="$(grep '^SKIPPED' "${TMP}/guards.txt" 2>/dev/null | grep -v 'DATABASE_URL is not set' || true)"
                if [ "${rc}" -eq 0 ] && [ -z "${bad_skip}" ]; then
                    LOCK_FILE="${TMP}/guards_tail.txt"
                else
                    TAIL_LOCK="$(grep '^testlock: GAVE UP' "${TMP}/guards_tail.txt" | tail -n 1 | cut -c1-300)"
                    LOCK_WHY="${TAIL_LOCK}"  # the later pytest steps do not wait again
                    rc_tail=0
                fi
            else
                [ "${rc_tail}" -eq 0 ] || rc="${rc_tail}"
                cat "${TMP}/guards_tail.txt" >>"${TMP}/guards.txt"
            fi
        fi
        if [ -z "${LOCK_FILE}" ]; then tail -n 40 "${TMP}/guards.txt"; fi
        if [ -n "${TAIL_LOCK}" ]; then echo "NOTE: the serial tail did not run: ${TAIL_LOCK#testlock: }"; fi
        if [ "${rc}" -eq 124 ] || [ "${rc_tail:-0}" -eq 124 ]; then rc=124; fi
        # A guard that skipped did not run. Tolerated, exactly as in fasttrack-pr.yml: only a
        # "DATABASE_URL is not set" skip (no database).
        skipped="$(grep '^SKIPPED' "${TMP}/guards.txt" 2>/dev/null | grep -v 'DATABASE_URL is not set' || true)"
        if [ -n "${LOCK_FILE}" ]; then
            lock_out guards "${LOCK_FILE}"
        elif [ "${rc}" -eq 124 ]; then
            record guards FAIL "$(hung_detail "${TMP}/guards.txt")" \
                "python -m pytest <the last test above> -v (alone, under fasttrack/bin/testlock.sh); --serial if it hung under xdist"
        elif ! grep -qE '[0-9]+ passed' "${TMP}/guards.txt"; then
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
    rc_c=0
    if [ -z "${LOCK_WHY}" ]; then
        tl "${PYTHON}" -m pytest "tests/unit/test_components_map.py::test_every_tracked_file_has_exactly_one_component" \
            -q -p no:cacheprovider --tb=short >"${TMP}/components.txt" 2>&1
        rc_c=$?
    fi
    if [ -n "${LOCK_WHY}" ]; then
        lock_skip components
    elif gave_up "${rc_c}" "${TMP}/components.txt"; then
        lock_out components "${TMP}/components.txt"
    elif [ "${rc_c}" -eq 0 ] && grep -qE '[0-9]+ passed' "${TMP}/components.txt"; then
        record components PASS "every tracked file has exactly one component"
    elif [ "${rc_c}" -eq 124 ]; then
        tail -n 25 "${TMP}/components.txt"
        record components FAIL "$(hung_detail "${TMP}/components.txt")" \
            "python -m pytest tests/unit/test_components_map.py (under fasttrack/bin/testlock.sh)"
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
if [ "${LOCKED}" -gt 0 ]; then
    echo "prepush.sh: ${LOCKED} step(s) ran no test: testlock gave up waiting for the shared lock (PREPUSH_WAIT_S=${WAIT_S}s); this is not a pass"
fi
if [ "${FAILED}" -eq 0 ] && [ "${LOCKED}" -gt 0 ]; then
    echo "prepush.sh: INCOMPLETE (lock wait) in $((SECONDS - T0))s"
    exit 75
fi
echo "prepush.sh: $([ "${FAILED}" -eq 0 ] && echo OK || echo FAILED) in $((SECONDS - T0))s"
exit "${FAILED}"
