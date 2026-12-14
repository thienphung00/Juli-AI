#!/usr/bin/env bash
# The single deploy command (#843, #844). Deploys every production deployable —
# API, Demo, Landing — rebuilding and restarting only what actually changed.
#
# Change detection: each lane compares its LIVE release commit against the target
# commit over its own path filters. A landing-only copy edit never disturbs the API
# or Demo; a no-op change deploys nothing.
#
# Ordering: api -> demo -> landing, SEQUENTIALLY. The API releases before a dependent
# Demo change so the frontend never calls a backend missing its capabilities; lanes
# never run concurrently, so on a 2-core/4GB box at most ONE transient duplicate
# instance exists at a time, and concurrent lanes can never corrupt the shared
# release pool (one pool, one lane — the prior corruption class).
#
# Paired slots (#843): every deployable has two fixed, known-in-advance loopback
# ports; the nginx include under /etc/nginx/juli/ is the single source of truth for
# which is live, and the deploy never has to discover state:
#     api      8000 / 8020     /etc/nginx/juli/api-upstream.conf
#     demo     3001 / 3021     /etc/nginx/juli/demo-upstream.conf
#     landing  3007 / 3027     /etc/nginx/juli/landing-upstream.conf
# Each lane gets candidate verification before traffic moves, a graceful cutover,
# and automatic rollback (#840 pattern). The Demo lane delegates to the proven
# deploy-demo-release.sh; API and Landing implement the same pattern here.
#
# API verification asserts RESPONSE SHAPE, not only status (#843 AC): /health must
# be JSON with status=="ok". (/v1/demo/analytics, the other probe, was retired by
# fast track P61-D / D72.5 and answers 410 Gone.)
#
# Release record (#844): every run appends step results AS THEY HAPPEN to
# ~/releases/records/deploy-<utc>-<short>.json. Only observed outcomes are written —
# there is no default and no assumed success; a step that never ran is absent.
#
# Migrations are applied ONCE, before any candidate starts (US-24), and only after
# the additive-only gate (#834) accepts them. They are never reverted by rollback.
set -euo pipefail

CANONICAL_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RELEASES_ROOT="${RELEASES_ROOT:-$HOME/releases}"
RECORDS_DIR="${RECORDS_DIR:-${RELEASES_ROOT}/records}"
NGINX_UPSTREAM_DIR="${NGINX_UPSTREAM_DIR:-/etc/nginx/juli}"
# B10 (TD-05): live + previous. A rollback returns to the previous release; older ones only fill
# the disk (~1.5 GB each).
KEEP_RELEASES="${KEEP_RELEASES:-2}"
# The tarballs fasttrack-deploy.yml copies here and deploy-demo-release.sh's unpack cache.
ARTIFACT_TARBALL_DIR="${ARTIFACT_TARBALL_DIR:-$HOME/fasttrack-artifacts}"
ARTIFACT_CACHE_ROOT="${ARTIFACT_CACHE_ROOT:-$HOME/.cache/juli-release-artifacts}"
KEEP_ARTIFACTS="${KEEP_ARTIFACTS:-2}"
CANDIDATE_TIMEOUT_SECS="${CANDIDATE_TIMEOUT_SECS:-120}"
PUBLIC_CHECK_TIMEOUT_SECS="${PUBLIC_CHECK_TIMEOUT_SECS:-45}"
# E10 (P68): seconds to let in-flight requests finish on the drained API slot after the
# nginx reload, before that slot is stopped. Tests set 0.
STALE_SLOT_DRAIN_SECS="${STALE_SLOT_DRAIN_SECS:-25}"
# #1250: how long to poll the Celery worker's own journal for its startup banner to
# report the routed queues before failing the deploy. Overridable so tests can force a
# single, immediate check instead of a real wait.
CELERY_VERIFY_TIMEOUT_SECS="${CELERY_VERIFY_TIMEOUT_SECS:-20}"
CELERY_VERIFY_POLL_SECS="${CELERY_VERIFY_POLL_SECS:-2}"
# Stamped immediately before each `systemctl restart` below, and used only as the
# fallback journal window when systemd reports no InvocationID for the unit.
CELERY_VERIFY_SINCE="${CELERY_VERIFY_SINCE:-}"
API_ENV_FILE="${API_ENV_FILE:-/etc/juli/api.env}"
VERIFY_HARNESS="${CANONICAL_ROOT}/infra/scripts/verify-release-assets.sh"

# shellcheck source=infra/scripts/lib/prune-releases.sh
source "${CANONICAL_ROOT}/infra/scripts/lib/prune-releases.sh"
# shellcheck source=infra/scripts/lib/prune-artifacts.sh
source "${CANONICAL_ROOT}/infra/scripts/lib/prune-artifacts.sh"

log()  { printf '\n== %s ==\n' "$*"; }
note() { printf '   %s\n' "$*"; }
die()  { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

http_code() {
    local code
    code="$(curl -s -o /dev/null -m 10 -w '%{http_code}' "$1" 2>/dev/null)"
    echo "${code:-000}"
}

# --------------------------------------------------------------------------------------
# Lane configuration — fixed and known in advance; the deploy discovers nothing.
# --------------------------------------------------------------------------------------

LANE_ORDER="api demo landing"

lane_ports()    { case "$1" in api) echo "8000 8020" ;; demo) echo "3001 3021" ;; landing) echo "3007 3027" ;; *) return 1 ;; esac; }
lane_upstream() { echo "${NGINX_UPSTREAM_DIR}/$1-upstream.conf"; }
lane_upstream_name() { case "$1" in api) echo juli_api ;; demo) echo juli_demo ;; landing) echo juli_landing ;; *) return 1 ;; esac; }
lane_current()  { case "$1" in api) echo "${RELEASES_ROOT}/current" ;; demo) echo "${RELEASES_ROOT}/demo-current" ;; landing) echo "${RELEASES_ROOT}/landing-current" ;; *) return 1 ;; esac; }
lane_public_url() { case "$1" in api) echo "https://api.app-juli.com/health" ;; demo) echo "https://demo.app-juli.com/decisions" ;; landing) echo "https://app-juli.com/" ;; *) return 1 ;; esac; }

# Path filters. packages/ feeds both Next apps; backend + migrations + requirements
# feed the API. Filters are prefixes matched against `git diff --name-only`.
lane_path_filters() {
    case "$1" in
        api)     printf '%s\n' backend/ requirements.txt infra/systemd/juli-api.service \
                     infra/systemd/juli-celery-worker.service infra/systemd/juli-celery-beat.service ;;
        demo)    printf '%s\n' apps/demo/ packages/ pnpm-lock.yaml ;;
        landing) printf '%s\n' apps/landing/ packages/ pnpm-lock.yaml ;;
        *) return 1 ;;
    esac
}

# The commit a lane is LIVE on, read from its *current symlink's worktree. A lane with
# no deployment yet reports nothing and is treated as changed (first deploy).
lane_live_commit() {
    local link target
    link="$(lane_current "$1")"
    target="$(readlink -f "${link}" 2>/dev/null || true)"
    [ -n "${target}" ] && [ -d "${target}" ] || return 1
    git -C "${target}" rev-parse HEAD 2>/dev/null
}

# Whether a lane changed between its live commit and the target. Errors are treated
# as changed, never as "nothing to do" — a vacuous skip is how a stale release hides.
lane_changed() {
    local lane="$1" target_sha="$2" live diff filter matched
    live="$(lane_live_commit "${lane}" || true)"
    if [ -z "${live}" ]; then
        note "${lane}: no live release found — treating as changed (first deploy)" >&2
        return 0
    fi
    if [ "${live}" = "${target_sha}" ]; then
        return 1
    fi
    if ! diff="$(git -C "${CANONICAL_ROOT}" diff --name-only "${live}" "${target_sha}" 2>/dev/null)"; then
        note "${lane}: cannot diff ${live}..${target_sha} — treating as changed" >&2
        return 0
    fi
    # Pure-bash prefix match. Piping the diff into `grep -q` under pipefail returns 141
    # (SIGPIPE) once the file list outgrows the pipe buffer (~64 KB): grep -q exits on
    # the first hit, printf dies, the pipeline "fails", and a changed lane was skipped
    # as unchanged (2026-12-07, a 1557-file diff).
    matched=1
    while IFS= read -r filter; do
        while IFS= read -r path; do
            if [[ "${path}" == "${filter}"* ]]; then
                matched=0
                break 2
            fi
        done <<< "${diff}"
    done < <(lane_path_filters "${lane}")
    return "${matched}"
}

# --------------------------------------------------------------------------------------
# The release record (#844): only observed outcomes, appended as they happen.
# --------------------------------------------------------------------------------------

RECORD_FILE=""

record_open() {
    local sha="$1" short="$2"
    mkdir -p "${RECORDS_DIR}"
    RECORD_FILE="${RECORDS_DIR}/deploy-$(date -u +%Y%m%dT%H%M%SZ)-${short}.json"
    printf '{"commit": "%s", "started_at": "%s", "steps": [\n' \
        "${sha}" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "${RECORD_FILE}"
}

# record_step <lane> <step> <result> [detail] — result is what the check RETURNED,
# passed in by the caller at the moment it observed it. There is no default arg on
# purpose: an unobserved outcome cannot be recorded.
record_step() {
    local lane="$1" step="$2" result="$3" detail="${4:-}"
    [ -n "${RECORD_FILE}" ] || return 0
    python3 - "$RECORD_FILE" "$lane" "$step" "$result" "$detail" <<'PY'
import json, sys
path, lane, step, result, detail = sys.argv[1:6]
entry = {"lane": lane, "step": step, "result": result, "at": __import__("datetime").datetime.now(__import__("datetime").UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
if detail:
    entry["detail"] = detail
with open(path, "a") as fh:
    fh.write(json.dumps(entry) + ",\n")
PY
}

record_close() {
    local outcome="$1"
    [ -n "${RECORD_FILE}" ] || return 0
    printf '{"lane": "-", "step": "deploy", "result": "%s", "at": "%s"}\n]}\n' \
        "${outcome}" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "${RECORD_FILE}"
    note "release record: ${RECORD_FILE}"
}

# --------------------------------------------------------------------------------------
# Shared slot mechanics (#843) — the #839/#840 pattern, parameterized by lane.
# --------------------------------------------------------------------------------------

live_port_of() {
    local conf
    conf="$(lane_upstream "$1")"
    [ -f "${conf}" ] || { echo "FAIL: ${conf} missing — run provision-nginx.sh first" >&2; return 1; }
    awk 'match($0, /server[[:space:]]+127\.0\.0\.1:[0-9]+;/) {
        s = substr($0, RSTART, RLENGTH); sub(/.*:/, "", s); sub(/;/, "", s); print s; exit }' "${conf}"
}

peer_port_of() {
    local lane="$1" live="$2" a b
    read -r a b <<<"$(lane_ports "${lane}")"
    case "${live}" in
        "${a}") echo "${b}" ;;
        "${b}") echo "${a}" ;;
        *) echo "FAIL: live port ${live} is not in ${lane}'s pair (${a}/${b})" >&2; return 1 ;;
    esac
}

render_upstream() {
    local lane="$1" port="$2"
    case "${port}" in ''|*[!0-9]*) echo "FAIL: non-numeric port '${port}'" >&2; return 1 ;; esac
    cat <<EOF
# Generated by infra/scripts/deploy.sh on $(date -u +%Y-%m-%dT%H:%M:%SZ). Do not edit.
# Single source of truth for which ${lane} instance is serving. The previous
# definition is retained beside it as .prev — restoring it and reloading is the undo.
upstream $(lane_upstream_name "${lane}") {
    server 127.0.0.1:${port};
    keepalive 16;
}
EOF
}

switch_upstream() {
    local lane="$1" port="$2" conf prev tmp
    conf="$(lane_upstream "${lane}")"
    prev="${conf}.prev"
    tmp="${conf}.tmp.$$"
    render_upstream "${lane}" "${port}" >"${tmp}" || { rm -f "${tmp}"; return 1; }
    cp -p "${conf}" "${prev}" || { rm -f "${tmp}"; return 1; }
    mv -f "${tmp}" "${conf}"
    if ! nginx -t >&2; then
        echo "FAIL: nginx rejected the new ${lane} upstream; restoring .prev" >&2
        cp -p "${prev}" "${conf}"
        nginx -t >&2 || echo "FAIL: restored config also rejected — fault is elsewhere" >&2
        return 1
    fi
    systemctl reload nginx
}


# Reboot durability: transient candidates do not survive a reboot; the durable unit
# must come back on the port nginx is pointed at, not its baked default.
write_runtime_env() {
    local lane="$1" port="$2" var file tmp
    case "${lane}" in
        api)     var=API_LIVE_PORT;     file=/etc/juli/api-runtime.env ;;
        landing) var=LANDING_LIVE_PORT; file=/etc/juli/landing-runtime.env ;;
        *) return 0 ;;
    esac
    mkdir -p "$(dirname "${file}")"
    tmp="${file}.tmp.$$"
    printf '# Written by deploy.sh (#843). Do not edit.\n%s=%s\n' "${var}" "${port}" > "${tmp}"
    mv -f "${tmp}" "${file}"
    install -m 0644 "${CANONICAL_ROOT}/infra/systemd/juli-${lane}.service" \
        "/etc/systemd/system/juli-${lane}.service"
    systemctl daemon-reload

    # #1069: the durable juli-api unit exists only so a REBOOT brings the API back on
    # the last-known-good port (transient candidates do not survive one) — it is never
    # the process serving traffic after a deploy. If it is ever running outside a fresh
    # boot, leaving it up here orphans it: invisible to nginx (already pointed at the
    # candidate above) but still holding a port that a later deploy's candidate can
    # collide with, since live/candidate ports alternate 8000<->8020 every deploy.
    #
    # This MUST run after the two writes above, never before: the runtime env and unit
    # file are already correct by this point, so stopping costs nothing (the next reboot
    # still starts on the live port) — but stopping first would widen the window in
    # which a reboot racing this deploy starts the API on the stale, pre-cutover port.
    if [ "${lane}" = "api" ]; then
        systemctl stop juli-api >/dev/null 2>&1 || true
        systemctl reset-failed juli-api >/dev/null 2>&1 || true
    fi
}

# E10 (P68): the drained API slot keeps its own DB pool; with the new slot, workers and
# Supavisor's session pool of 15, two live API processes cause EMAXCONNSESSION. Called
# only after the new slot is healthy and nginx points at it. Never fails the deploy
# (traffic has already moved; a stuck old slot is a loud warning, not a rollback).
# Only ever touches juli-api-candidate-<port>; the legacy juli-api unit is never
# restarted here. Candidates are transient (--collect, Restart=no): stop removes them,
# nothing to disable.
stop_drained_api_slot() {
    local old_port="$1" new_port="$2" unit
    case "${old_port}" in ''|*[!0-9]*) note "E10: no previous API slot (first deploy) — nothing to stop"; return 0 ;; esac
    if [ "${old_port}" = "${new_port}" ]; then
        note "E10: previous slot == new slot (:${new_port}) — nothing to stop"
        return 0
    fi
    unit="juli-api-candidate-${old_port}"
    note "E10: draining ${unit} for ${STALE_SLOT_DRAIN_SECS}s before stopping it"
    sleep "${STALE_SLOT_DRAIN_SECS}"
    if ! systemctl is-active --quiet "${unit}" 2>/dev/null; then
        note "E10: ${unit} is not active — nothing to stop"
        record_step api stale_slot "not_active" "${unit}"
        return 0
    fi
    if systemctl stop "${unit}"; then
        systemctl reset-failed "${unit}" >/dev/null 2>&1 || true
        note "E10: stopped drained API slot ${unit}"
        record_step api stale_slot "stopped" "${unit}"
    else
        printf 'WARNING: E10: could not stop drained API slot %s — stop it by hand (systemctl stop %s); two API processes risk EMAXCONNSESSION\n' "${unit}" "${unit}" >&2
        record_step api stale_slot "stop_failed" "${unit}"
    fi
    return 0
}

# E10 (P68): post-deploy sanity check — exactly one juli-api-candidate-* unit active.
verify_single_api_slot() {
    local active count
    active="$(systemctl list-units 'juli-api-candidate-*' --state=active --no-legend --plain 2>/dev/null | awk '{print $1}' || true)"
    count="$(printf '%s' "${active}" | grep -c . || true)"
    if [ "${count}" = "1" ]; then
        note "E10: exactly one API slot active (${active})"
        record_step api single_slot "ok" "${active}"
    else
        printf 'WARNING: E10: expected exactly 1 active juli-api-candidate-* unit, found %s: %s\n' "${count}" "$(printf '%s' "${active}" | tr '\n' ' ')" >&2
        record_step api single_slot "warn" "active=${count}"
    fi
    return 0
}

rollback_lane() {
    local lane="$1" prev_port="$2"
    log "automatic rollback (${lane}) — returning traffic to :${prev_port}"
    switch_upstream "${lane}" "${prev_port}" || return 1
    write_runtime_env "${lane}" "${prev_port}"
    record_step "${lane}" "rollback" "restored_to_${prev_port}"
}

wait_2xx() {
    local url="$1" deadline=$((SECONDS + CANDIDATE_TIMEOUT_SECS)) code="000"
    while [ "${SECONDS}" -lt "${deadline}" ]; do
        code="$(http_code "${url}")"
        [ "${#code}" -eq 3 ] && [ "${code#2}" != "${code}" ] && { echo "${code}"; return 0; }
        sleep 3
    done
    echo "${code}"
    return 1
}

public_check() {
    local url="$1" deadline=$((SECONDS + PUBLIC_CHECK_TIMEOUT_SECS)) code="000"
    while [ "${SECONDS}" -lt "${deadline}" ]; do
        code="$(http_code "${url}")"
        [ "${#code}" -eq 3 ] && [ "${code#2}" != "${code}" ] && return 0
        sleep 3
    done
    echo "FAIL: public check ${url} did not pass (last HTTP ${code})" >&2
    return 1
}

# API core-route response SHAPE (#843 AC): a healthy process with a broken route — or a
# route returning HTML, or an envelope missing its keys — must fail verification.
verify_api_shape() {
    local base="$1"
    python3 - "$base" <<'PY'
import json, sys, urllib.request
base = sys.argv[1]
def get(path):
    req = urllib.request.Request(base + path, headers={"User-Agent": "juli-deploy-verify/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode())
health = get("/health")
assert isinstance(health, dict) and health.get("status") == "ok", f"/health shape wrong (missing status ok): {health!r}"
print("PASS: API /health carries the expected response shape")
PY
}

# --------------------------------------------------------------------------------------
# Celery unit sync (#1250): deploy.sh installed unit files only for the api/demo/landing
# lanes; the Celery worker and beat were restarted from whatever unit was already on the
# host. `systemctl cat` (below) only proves a unit is LOADED, never that it matches the
# release, so a stale `-Q` flag deployed clean while beat enqueued into an unconsumed
# queue (#1205, #1248). These three functions install the release's unit, prove it took,
# and prove the worker process itself subscribed to what that unit says it should.
# --------------------------------------------------------------------------------------

# Install the release's copy of a Celery unit file, reload systemd, and confirm the
# installed unit now matches the release byte-for-byte. Mirrors write_runtime_env's
# lane install. daemon-reload MUST run before any later `systemctl restart`, or the
# restart launches the process from the unit systemd already had loaded, not this one.
sync_celery_unit() {
    local unit="$1" src dest
    src="${CANONICAL_ROOT}/infra/systemd/${unit}.service"
    dest="/etc/systemd/system/${unit}.service"
    [ -f "${src}" ] || { echo "FAIL: ${src} not found in this release" >&2; return 1; }
    if ! install -m 0644 "${src}" "${dest}"; then
        echo "FAIL: could not install ${dest} from the release — refusing to restart a unit that may not match" >&2
        return 1
    fi
    systemctl daemon-reload
    if ! cmp -s "${src}" "${dest}"; then
        echo "FAIL: ${dest} still differs from ${src} after install — unresolvable drift" >&2
        return 1
    fi
}

# The routed queues a Celery unit expects, derived from its OWN `-Q` flag rather than a
# hardcoded list here — a hardcoded list becomes the next stale thing (that is exactly
# how #1248 happened: the routing list and the deploy's idea of it fell out of step).
#
# Comment lines are skipped (P57): juli-celery-worker.service's comments quote an older
# `-Q celery,agent_runs,credentials`, and reading the first match took that instead of
# the ExecStart flag, so ingest_priority, ingest_backfill and content_analysis were
# never verified.
celery_unit_queues() {
    local unit_file="$1" flag
    flag="$(grep -v '^[[:space:]]*#' "${unit_file}" 2>/dev/null |
        grep -oE -- '-Q[[:space:]]+[A-Za-z0-9_,]+' | head -n 1 || true)"
    if [ -z "${flag}" ]; then
        echo "FAIL: no -Q flag found in ${unit_file} — cannot derive routed queues" >&2
        return 1
    fi
    printf '%s\n' "${flag#-Q}" | tr -d '[:space:]' | tr ',' '\n'
}

# The `-Q` flag on the unit proves only what systemd loaded; the worker's own startup
# banner (`.> <queue>   exchange=...`) proves what the process actually subscribed to.
# Those differed on the host for ~25 minutes after #1248. Polls journalctl for the unit
# rather than reading api.env or any secret — this never touches credentials.
verify_celery_worker_queues() {
    local unit="$1" unit_file="$2" expected banner q missing deadline invocation
    expected="$(celery_unit_queues "${unit_file}")" || return 1
    deadline=$((SECONDS + CELERY_VERIFY_TIMEOUT_SECS))
    while :; do
        # Scope the banner to the unit's CURRENT systemd invocation. `journalctl -u
        # <unit> -n 200` returns the last 200 lines across *every* invocation, so a
        # worker that restarts cleanly and then crash-loops could be "verified" from
        # a previous healthy start's banner still sitting inside that window — the
        # exact failure mode this whole function exists to catch. Re-read the id on
        # every poll: a crash-loop mints a new invocation, which discards the stale
        # evidence instead of letting it accumulate.
        invocation="$(systemctl show -p InvocationID --value "${unit}" 2>/dev/null || true)"
        if [ -n "${invocation}" ]; then
            banner="$(journalctl "_SYSTEMD_INVOCATION_ID=${invocation}" --no-pager -n 200 2>/dev/null || true)"
        elif [ -n "${CELERY_VERIFY_SINCE}" ]; then
            # No invocation id (systemd < 232, or the unit is not currently active).
            # Fall back to the restart-scoped window — never to an unbounded journal.
            banner="$(journalctl -u "${unit}" --no-pager -n 200 --since "${CELERY_VERIFY_SINCE}" 2>/dev/null || true)"
        else
            echo "FAIL: ${unit} has no systemd InvocationID and no restart timestamp to scope the journal — refusing to verify against an unscoped journal window" >&2
            return 1
        fi
        missing=""
        while IFS= read -r q; do
            [ -n "${q}" ] || continue
            grep -qE '\.>[[:space:]]+'"${q}"'([[:space:]]|$)' <<< "${banner}" \
                || missing="${missing} ${q}"
        done <<< "${expected}"
        [ -z "${missing}" ] && { echo "PASS: ${unit} subscribed to:${expected//$'\n'/ }"; return 0; }
        [ "${SECONDS}" -ge "${deadline}" ] && break
        sleep "${CELERY_VERIFY_POLL_SECS}"
    done
    echo "FAIL: ${unit} did not subscribe to routed queue(s):${missing} (checked startup banner via journalctl -u ${unit})" >&2
    return 1
}

# --------------------------------------------------------------------------------------
# Lanes
# --------------------------------------------------------------------------------------

# --------------------------------------------------------------------------------------
# Juli Ops preconditions (fast track P19). Both run inside the API lane, before the
# candidate starts, and fail the lane rather than ship an Ops console that is dead on
# arrival. Neither prints a value from api.env or the database URL.
# --------------------------------------------------------------------------------------

# Owner decision 2A. /v1/ops/* refuses every request (403, "Cloudflare Access is not
# configured") while CF_ACCESS_TEAM_DOMAIN or CF_ACCESS_AUD is missing — and api.env is
# REGENERATED from the AWS secret juli/api/production by fetch-secrets.sh, so a key
# hand-added to api.env silently disappears on the next regeneration. The fix is always
# the secret, never api.env.
#
# Prints the NAMES of the required keys that are absent, empty, or still the
# api.env.example placeholder (REPLACE_*), one per line. Reads only those two keys'
# lines; the last assignment wins, as with `source`.
cf_access_missing_keys() {
    env_missing_keys "$1" CF_ACCESS_TEAM_DOMAIN CF_ACCESS_AUD
}

# Prints the NAMES of the given keys that are absent, empty, or still the api.env.example
# placeholder (REPLACE_*) in <file>, one per line: env_missing_keys <file> <key>...
# Reads only those keys' lines; the last assignment wins, as with `source`. Never a value.
env_missing_keys() {
    local file="$1" key
    shift
    for key in "$@"; do
        if ! awk -v k="${key}" -v q="'" '
            {
                line = $0
                sub(/^[[:space:]]*(export[[:space:]]+)?/, "", line)
                if (index(line, k "=") != 1) next
                v = substr(line, length(k) + 2)
                gsub(/^[[:space:]]+|[[:space:]]+$/, "", v)
                gsub("^[\"" q "]|[\"" q "]$", "", v)
                ok = (v != "" && v !~ /^REPLACE_/)
            }
            END { exit(ok ? 0 : 1) }' "${file}" 2>/dev/null; then
            echo "${key}"
        fi
    done
}

require_cf_access_env() {
    local file="$1" missing
    missing="$(cf_access_missing_keys "${file}" | tr '\n' ' ')"
    missing="${missing% }"
    if [ -n "${missing}" ]; then
        log "FAIL: ${file} has no usable ${missing// / or } — Juli Ops would refuse every request (403 \"Cloudflare Access is not configured\"). Fix: add CF_ACCESS_TEAM_DOMAIN and CF_ACCESS_AUD to the AWS secret juli/api/production (api.env is regenerated from it; never hand-edit api.env), run fetch-secrets.sh, then re-run the deploy."
        return 1
    fi
    note "Cloudflare Access config present (CF_ACCESS_TEAM_DOMAIN, CF_ACCESS_AUD)"
}

# TBA-secrets (batch-1211, wave 1): the TikTok Business OAuth callbacks answer "TikTok Business
# OAuth is not configured yet" while TIKTOK_BUSINESS_APP_ID or TIKTOK_BUSINESS_APP_SECRET is
# missing. A WARNING for now, never a refusal: the owner types the values into the AWS secret
# (fasttrack-notes/.../owner-cmds/business-secret.sh). TBA-secrets-fail-x turns it into a FAIL once
# the Business ingest reads them (wave 2). Names only, never a value.
TIKTOK_BUSINESS_KEYS=(TIKTOK_BUSINESS_APP_ID TIKTOK_BUSINESS_APP_SECRET)
warn_tiktok_business_env() {
    local file="$1" missing
    missing="$(env_missing_keys "${file}" "${TIKTOK_BUSINESS_KEYS[@]}" | tr '\n' ' ')"
    missing="${missing% }"
    if [ -n "${missing}" ]; then
        note "WARN: ${file} has no usable ${missing// / or } — TikTok Business connect answers \"not configured\". Fix: add the key(s) to the AWS secret juli/api/production (never hand-edit api.env), then re-run the deploy."
        record_step api tiktok_business_env "warn" "missing: ${missing}"
        return 0
    fi
    note "TikTok Business app config present (${TIKTOK_BUSINESS_KEYS[*]})"
}

# Decision 4A. Every Ops request does SET LOCAL ROLE juli_ops as the RUNTIME role (the
# user in DATABASE_URL); without membership each one fails (the API answers 503). Runs
# after migrations, since 083_ops_console creates juli_ops. The helper connects as the
# runtime role and, on failure, ends its message with the exact GRANT line.
require_ops_role_grant() {
    local release_dir="$1" out
    if ! out="$("${release_dir}/.venv/bin/python" \
        "${CANONICAL_ROOT}/infra/scripts/safe_alembic_helpers.py" verify-ops-role-grant 2>&1 >/dev/null)"; then
        log "FAIL: juli_ops grant check refused the release"
        # The helper's own message; its last line is the exact GRANT to run.
        printf '%s\n' "${out}" >&2
        return 1
    fi
    note "runtime database role is a member of juli_ops"
}

ensure_release_worktree() {
    local sha="$1" release_dir="$2"
    if [ -d "${release_dir}" ]; then
        git -C "${release_dir}" fetch --depth 1 origin "${sha}" >&2 || true
        git -C "${release_dir}" checkout --force "${sha}" >&2
    else
        git -C "${CANONICAL_ROOT}" worktree add --force "${release_dir}" "${sha}" >&2
    fi
}

deploy_lane_api() {
    local sha="$1" release_dir="$2" live_port peer_port code
    live_port="$(live_port_of api)" || return 1
    peer_port="$(peer_port_of api "${live_port}")" || return 1
    log "api lane: live :${live_port}, candidate :${peer_port}"

    # Build the venv in the release dir (API artifacts stay server-built for now).
    python3 -m venv "${release_dir}/.venv"
    "${release_dir}/.venv/bin/pip" install -q --upgrade pip
    # -c pins to the exact versions CI tested (#921) — release_dir is a git
    # worktree checkout of this commit's sha, so backend/constraints.txt is
    # already present here; no separate artifact download needed for the API
    # lane (unlike demo/landing's prebuilt tarballs).
    "${release_dir}/.venv/bin/pip" install -q -r "${release_dir}/requirements.txt" -c "${release_dir}/backend/constraints.txt"
    "${release_dir}/.venv/bin/pip" install -q -e "${release_dir}/backend" -c "${release_dir}/backend/constraints.txt"
    record_step api build "completed"

    # Migrations: additive-gate + apply BEFORE the candidate starts. Never reverted.
    set -a; # shellcheck disable=SC1090
    source "${API_ENV_FILE}"; set +a

    # P19 / 2A: refuse an api.env without Cloudflare Access before touching the DB.
    if ! require_cf_access_env "${API_ENV_FILE}"; then
        record_step api ops_preflight "cf_access_missing"
        return 1
    fi
    # TBA-secrets: a warning in wave 1 (TBA-secrets-fail-x makes it a refusal).
    warn_tiktok_business_env "${API_ENV_FILE}"

    # Run the additive migration gate: refuse non-additive schema changes before
    # the candidate starts. This gate must run BEFORE safe-alembic-upgrade.sh.
    # Exit codes: 0 accepted, 3 refused, 1 usage/IO error. All non-zero exits
    # abort the deploy.
    log "checking pending migrations for additive-only changes"
    # An unresolvable current revision must ABORT, not pass an empty
    # --from-revision. Empty means "walk the entire history", and the gate then
    # refuses on migrations 022/024/025 — data-moving and destructive steps that
    # were applied long ago and are not pending. That refusal names the wrong
    # cause and would read as "this release is unsafe" when the real fault is a
    # database the deploy could not query. Measured: empty -> exit 3; from the
    # real revision -> exit 0, inspecting only what is actually pending.
    if ! FROM_REV="$("${release_dir}/.venv/bin/python" \
        "${CANONICAL_ROOT}/infra/scripts/safe_alembic_helpers.py" current-revision)"; then
        record_step api migrations "gate_revision_unresolved"
        log "FAIL: could not read the database's current alembic revision, so the additive gate cannot know which migrations are pending. Check DATABASE_DIRECT_URL points at a role that can read public.alembic_version."
        return 1
    fi
    if [ -z "${FROM_REV}" ]; then
        record_step api migrations "gate_revision_empty"
        log "FAIL: the database reported an empty alembic revision. Refusing to run the additive gate against the entire migration history, which would refuse for the wrong reason."
        return 1
    fi
    # The RELEASE interpreter, not system python3. The gate lazily imports
    # alembic.config and safe_alembic_helpers (migration_additive_gate.py:727-731),
    # and the VPS's system python3 has neither — so this exited "ADDITIVE-ONLY:
    # ERROR / No module named 'alembic'" on every deploy from the moment #1555
    # added it, which is why production sat 15 commits behind main. The
    # current-revision call directly above already had this right.
    if ! "${release_dir}/.venv/bin/python" \
        "${CANONICAL_ROOT}/infra/scripts/migration_additive_gate.py" \
        --alembic-ini "${release_dir}/alembic.ini" \
        --from-revision "${FROM_REV}"; then
        record_step api migrations "gate_refused"
        return 1
    fi

    RELEASE_DIR="${release_dir}" API_ENV_FILE="${API_ENV_FILE}" \
        "${CANONICAL_ROOT}/infra/scripts/safe-alembic-upgrade.sh"
    record_step api migrations "applied"

    # P19 / 4A: after migrations (they create juli_ops), before the candidate starts.
    if ! require_ops_role_grant "${release_dir}"; then
        record_step api ops_preflight "juli_ops_grant_missing"
        return 1
    fi
    record_step api ops_preflight "passed"

    systemctl stop "juli-api-candidate-${peer_port}" >/dev/null 2>&1 || true
    systemctl reset-failed "juli-api-candidate-${peer_port}" >/dev/null 2>&1 || true
    # These flags MUST match infra/systemd/juli-api.service's ExecStart. The candidate is
    # a transient systemd-run unit, not juli-api.service, so the unit file's ExecStart is
    # only used at boot — every deploy replaces the serving process with this command line.
    #
    # #905 added --proxy-headers to the unit file only, and the divergence went unnoticed
    # because uvicorn 0.52's proxy_headers already defaults to True with
    # forwarded_allow_ips=127.0.0.1 — the behaviour happened to be correct anyway. That is
    # luck, not design: the flags are here to state a security-relevant setting explicitly
    # rather than inherit it from a library default that a version bump can change.
    # tests/unit/test_deploy_uvicorn_flag_parity.py fails if the two lists drift again.
    systemd-run --unit="juli-api-candidate-${peer_port}" --collect \
        --property=Type=simple \
        --property=WorkingDirectory="${release_dir}" \
        --property=EnvironmentFile="${API_ENV_FILE}" \
        --property=Restart=no \
        "${release_dir}/.venv/bin/uvicorn" juli_backend.api.main:app \
        --host 127.0.0.1 --port "${peer_port}" --workers 1 \
        --proxy-headers --forwarded-allow-ips=127.0.0.1 >&2
    if ! code="$(wait_2xx "http://127.0.0.1:${peer_port}/health")"; then
        record_step api candidate "failed" "never ready (HTTP ${code})"
        systemctl stop "juli-api-candidate-${peer_port}" >/dev/null 2>&1 || true
        return 1
    fi
    record_step api candidate "ready" "HTTP ${code}"

    if ! verify_api_shape "http://127.0.0.1:${peer_port}"; then
        record_step api verify_shape "failed"
        systemctl stop "juli-api-candidate-${peer_port}" >/dev/null 2>&1 || true
        return 1
    fi
    record_step api verify_shape "passed"

    switch_upstream api "${peer_port}" || { record_step api cutover "refused"; return 1; }
    record_step api cutover "switched_to_${peer_port}"
    write_runtime_env api "${peer_port}"
    ln -sfn "${release_dir}" "${RELEASES_ROOT}/current.tmp"
    mv -Tf "${RELEASES_ROOT}/current.tmp" "$(lane_current api)"

    if ! public_check "$(lane_public_url api)"; then
        record_step api public_check "failed"
        rollback_lane api "${live_port}"
        return 1
    fi
    record_step api public_check "passed"
    stop_drained_api_slot "${live_port}" "${peer_port}"
    verify_single_api_slot
    # Celery workers follow the API release (they import the same tree). #1250:
    # `systemctl cat` only proves the unit already exists on this host — absent is not
    # the same as stale, so a host that legitimately never had Celery units still SKIPs
    # cleanly (unchanged below). A host that HAS them gets synced from the release
    # before the restart, and the worker's own startup banner is checked afterward.
    for unit in juli-celery-worker juli-celery-beat; do
        if systemctl cat "${unit}" >/dev/null 2>&1; then
            if ! sync_celery_unit "${unit}"; then
                record_step api celery "failed" "${unit} drift unresolved"
                return 1
            fi
            CELERY_VERIFY_SINCE="$(date '+%Y-%m-%d %H:%M:%S')"
            if ! systemctl restart "${unit}"; then
                record_step api celery "failed" "${unit} restart refused"
                return 1
            fi
            if [ "${unit}" = "juli-celery-worker" ]; then
                if ! verify_celery_worker_queues "${unit}" "/etc/systemd/system/${unit}.service"; then
                    record_step api celery "failed" "${unit} missing routed queue(s)"
                    return 1
                fi
            fi
        else
            echo "SKIP: ${unit} not installed on this host"
        fi
    done
    record_step api celery "verified"
}

deploy_lane_demo() {
    local sha="$1"
    log "demo lane: delegating to deploy-demo-release.sh (the proven #838/#839/#840 lane)"
    if "${CANONICAL_ROOT}/infra/scripts/deploy-demo-release.sh" "${sha}"; then
        record_step demo deploy "completed"
    else
        record_step demo deploy "failed"
        return 1
    fi
}

# #841's artifact helpers, inlined when the per-app script retired (#844).
fetch_landing_artifact() {
    local sha="$1" short7="$2" dest_dir="$3"
    local name="juli-landing-${short7}" run_id="" tarball=""
    if [ -n "${LANDING_ARTIFACT_TARBALL:-}" ]; then
        echo "Using the operator-supplied artifact ${LANDING_ARTIFACT_TARBALL}" >&2
        printf '%s\n' "${LANDING_ARTIFACT_TARBALL}"
        return 0
    fi
    command -v gh >/dev/null 2>&1 || {
        echo "FAIL: gh is not installed; supply LANDING_ARTIFACT_TARBALL instead." >&2
        return 1
    }
    mkdir -p "${dest_dir}"
    echo "Locating the release.yml run for ${sha}" >&2
    run_id="$(gh run list --commit "${sha}" --workflow release.yml --limit 20 \
        --json databaseId --jq '.[0].databaseId' 2>/dev/null || true)"
    [ -n "${run_id}" ] || {
        echo "FAIL: no release.yml run found for ${sha}; CI has not published ${name}." >&2
        return 1
    }
    echo "Downloading artifact ${name} from run ${run_id}" >&2
    gh run download "${run_id}" --name "${name}" --dir "${dest_dir}" >&2 || {
        echo "FAIL: artifact ${name} is not attached to run ${run_id}." >&2
        echo "      Deploy a commit whose release.yml run is green, or supply" >&2
        echo "      LANDING_ARTIFACT_TARBALL=/path/to/${name}.tar.gz" >&2
        return 1
    }
    tarball="$(find "${dest_dir}" -maxdepth 2 -name '*.tar.gz' -type f 2>/dev/null | head -n 1)"
    [ -n "${tarball}" ] || {
        echo "FAIL: downloaded ${name} but found no tarball under ${dest_dir}." >&2
        return 1
    }
    printf '%s\n' "${tarball}"
}

place_landing_artifact() {
    local tarball="$1" release_dir="$2" expected_sha="$3"
    local stage_root stage recorded dest
    [ -f "${tarball}" ] || {
        echo "FAIL: release artifact tarball not found: ${tarball}" >&2
        return 1
    }
    stage_root="$(mktemp -d)" || return 1
    tar -xzf "${tarball}" -C "${stage_root}" || {
        echo "FAIL: could not extract ${tarball}" >&2
        rm -rf "${stage_root}"
        return 1
    }
    stage="$(find "${stage_root}" -maxdepth 1 -mindepth 1 -type d | head -n 1)"
    [ -n "${stage}" ] && [ -d "${stage}" ] || {
        echo "FAIL: ${tarball} contained no artifact directory" >&2
        rm -rf "${stage_root}"
        return 1
    }
    [ -f "${stage}/release-artifact.json" ] || {
        echo "FAIL: ${tarball} carries no release-artifact.json — not an ADR-058 artifact" >&2
        rm -rf "${stage_root}"
        return 1
    }
    recorded="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["commit"])' \
        "${stage}/release-artifact.json" 2>/dev/null || true)"
    if [ "${recorded}" != "${expected_sha}" ]; then
        echo "FAIL: artifact records commit ${recorded}, not ${expected_sha} being deployed." >&2
        rm -rf "${stage_root}"
        return 1
    fi
    dest="${release_dir}/apps/landing"
    rm -rf "${dest:?}"
    mkdir -p "$(dirname "${dest}")"
    mv "${stage}" "${dest}" || {
        rm -rf "${stage_root}"
        return 1
    }
    rm -rf "${stage_root}"
    [ -x "${dest}/node_modules/.bin/next" ] || {
        echo "FAIL: placed artifact has no runnable next binary at ${dest}" >&2
        return 1
    }
}

deploy_lane_landing() {
    local sha="$1" release_dir="$2" live_port peer_port code short7="${sha:0:7}"
    live_port="$(live_port_of landing)" || return 1
    peer_port="$(peer_port_of landing "${live_port}")" || return 1
    log "landing lane: live :${live_port}, candidate :${peer_port}"

    local artifact_dir="${HOME}/.cache/juli-release-artifacts/landing-${short7}" tarball
    rm -rf "${artifact_dir:?}"
    tarball="$(fetch_landing_artifact "${sha}" "${short7}" "${artifact_dir}")" || {
        record_step landing artifact "failed" "not published for ${short7}"
        return 1
    }
    place_landing_artifact "${tarball}" "${release_dir}" "${sha}" || {
        record_step landing artifact "failed" "placement refused"
        return 1
    }
    record_step landing artifact "placed"

    systemctl stop "juli-landing-candidate-${peer_port}" >/dev/null 2>&1 || true
    systemctl reset-failed "juli-landing-candidate-${peer_port}" >/dev/null 2>&1 || true
    # The candidate is what gets promoted, so it needs the same environment the
    # durable unit has. Before this, no EnvironmentFile was passed here at all
    # (only the api lane passed one), so every promoted Landing instance ran
    # with no TIKTOK_EVENTS_API_ACCESS_TOKEN and the server channel silently
    # stopped after each deploy. `-` so a host without the secret still starts.
    systemd-run --unit="juli-landing-candidate-${peer_port}" --collect \
        --property=Type=simple \
        --property=WorkingDirectory="${release_dir}/apps/landing" \
        --property=EnvironmentFile=-/etc/juli/frontend.env \
        --property=Restart=no \
        "${release_dir}/apps/landing/node_modules/.bin/next" start \
        --port "${peer_port}" --hostname 127.0.0.1 >&2
    if ! code="$(wait_2xx "http://127.0.0.1:${peer_port}/")"; then
        record_step landing candidate "failed" "never ready (HTTP ${code})"
        systemctl stop "juli-landing-candidate-${peer_port}" >/dev/null 2>&1 || true
        return 1
    fi
    record_step landing candidate "ready" "HTTP ${code}"

    if ! "${VERIFY_HARNESS}" --base-url "http://127.0.0.1:${peer_port}" --route /; then
        record_step landing verify_assets "failed"
        systemctl stop "juli-landing-candidate-${peer_port}" >/dev/null 2>&1 || true
        return 1
    fi
    record_step landing verify_assets "passed"

    switch_upstream landing "${peer_port}" || { record_step landing cutover "refused"; return 1; }
    record_step landing cutover "switched_to_${peer_port}"
    write_runtime_env landing "${peer_port}"
    ln -sfn "${release_dir}" "${RELEASES_ROOT}/landing-current.tmp"
    mv -Tf "${RELEASES_ROOT}/landing-current.tmp" "$(lane_current landing)"

    if ! public_check "$(lane_public_url landing)"; then
        record_step landing public_check "failed"
        rollback_lane landing "${live_port}"
        return 1
    fi
    record_step landing public_check "passed"
}

# --------------------------------------------------------------------------------------

main() {
    local sha="${1:-}" short_sha release_dir lanes="" lane failed=""
    if [ -z "${sha}" ]; then
        git -C "${CANONICAL_ROOT}" fetch origin main
        sha="$(git -C "${CANONICAL_ROOT}" rev-parse origin/main)"
    fi
    short_sha="$(git -C "${CANONICAL_ROOT}" rev-parse --short "${sha}")"
    release_dir="${RELEASES_ROOT}/${short_sha}"

    log "Juli deploy (#844): ${sha} (${short_sha})"
    for lane in ${LANE_ORDER}; do
        if lane_changed "${lane}" "${sha}"; then
            lanes="${lanes} ${lane}"
        else
            note "${lane}: unchanged — skipped"
        fi
    done
    if [ -z "${lanes// /}" ]; then
        note "no deployable changed — nothing to deploy"
        exit 0
    fi
    note "lanes to run (in order):${lanes}"

    record_open "${sha}" "${short_sha}"
    ensure_release_worktree "${sha}" "${release_dir}"

    for lane in ${lanes}; do
        case "${lane}" in
            api)     deploy_lane_api "${sha}" "${release_dir}" || failed="${failed} api" ;;
            demo)    deploy_lane_demo "${sha}" || failed="${failed} demo" ;;
            landing) deploy_lane_landing "${sha}" "${release_dir}" || failed="${failed} landing" ;;
        esac
        if [ -n "${failed}" ]; then
            # A failed lane stops the run: a Demo depending on new API capabilities
            # must not ship over a failed API lane.
            break
        fi
    done

    if [ -n "${failed}" ]; then
        record_close "failed:${failed// /}"
        die "deploy failed in lane(s):${failed} — see the release record"
    fi
    printf '%s %s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${sha}" "${release_dir}" \
        >> "${RELEASES_ROOT}/deploy-history.log"
    prune_release_worktrees "${CANONICAL_ROOT}" "${RELEASES_ROOT}" "${KEEP_RELEASES}" "${release_dir}"
    log "pruning release artifacts (keeping live + newest ${KEEP_ARTIFACTS} per app)"
    prune_release_artifacts "${RELEASES_ROOT}" "${KEEP_ARTIFACTS}" "${ARTIFACT_TARBALL_DIR}" \
        "${ARTIFACT_CACHE_ROOT}" "${sha}"
    note "disk: $(disk_used_pct "${RELEASES_ROOT}")% used"
    record_close "completed"
    log "deploy complete: ${sha}"
}

if [ "${DEPLOY_SOURCE_ONLY:-0}" != "1" ]; then
    main "$@"
fi
