#!/usr/bin/env bash
# infra/scripts/live-check-vps.sh live|screen <tag> <full-sha>
#
# W52 T3/T6 (owner D359/D360): after a fast-track deploy, ON THE VPS, check the live numbers
# (`live`: fasttrack/bin/live_check.py, dashboard figures vs a READ ONLY SQL read, window 7d) and
# walk the seller screens (`screen`: apps/demo/e2e/live, headless Chromium, the sample-shop login).
# Run by the `live-check` / `screen-walk` jobs of .github/workflows/fasttrack-deploy.yml over the
# deploy's SSH action. Their log is PUBLIC: this script prints exactly ONE line per mode,
#   LIVE_CHECK tag=<tag> shops=N metrics=M new=X pre_existing=Y unverifiable=Z
#   SCREEN_WALK tag=<tag> screens=N mismatches=X failed=F
# or `LIVE_CHECK tag=<tag> error=<word>` / `SCREEN_WALK tag=<tag> error=<word>` and nothing else
# (a leftover LIVE_CHECK_SHOPS key in the config appends the one word ` ignored=LIVE_CHECK_SHOPS`).
# D364 (owner 2026-12-08): the live check never names shops: live_check.py --all-shops discovers
# every active sample/real shop over the read-only DSN (at least 2, else error=too-few-shops).
# Everything with shop data stays on the VPS under ~/live-checks/:
#   <tag>.txt          the full live-check table (+ baseline lines for new mismatches)
#   <tag>.err          live_check's stderr
#   <tag>/api.json     the API values per shop (the screen walk's reference)
#   <tag>/*.png        screenshots, <tag>/screen.txt the screen walk's table, <tag>/screen.err
#   baseline.txt       accepted mismatches, one `<shop label> | <metric> | <cause>` per line
#
# Configuration: ~/juli-live-check.env (VPS only, never in the repo; chmod 600), KEY=VALUE lines
# (read, not executed), keys:
#   LIVE_CHECK_DSN_FILE    read-only DSN file (default ~/.juli-prod-ro.dsn; role juli_readonly)
#   LIVE_CHECK_BASE_URL    optional: the API base for HTTP mode (with JULI_API_TOKEN); default
#                          in-process (this release's code over the read-only DSN)
#   JULI_API_TOKEN         optional, HTTP mode only
#   LIVE_SCREEN_BASE_URL   the public seller site (default https://demo.app-juli.com)
#   LIVE_SCREEN_EMAIL      the sample-shop login (partner account), screen walk only
#   LIVE_SCREEN_PASSWORD
#   LIVE_SCREEN_SHOP_INDEX optional: which discovered shop the login is (default 0 = the first
#                          sample shop; set it only when there is more than one sample shop)
# One-time Playwright install on the VPS (B8: an EXACT pin; a caret range drifted past the installed
# Chromium, and the browser binary is tied to the exact package version):
#   mkdir -p ~/live-screen && cd ~/live-screen && npm init -y >/dev/null
#   npm install --save-exact @playwright/test@1.61.1 && npx playwright install chromium
# A later `npm install` must keep 1.61.1 (no ^ or ~); bump both lines together, then re-run the
# install of Chromium. No browser at that version: `SCREEN_WALK tag=<tag> error=no-browser`.
# LIVE_CHECK_SHOPS is no longer read (D364); if still present it is ignored and noted.
#   LIVE_SCREEN_HOME       optional, the Playwright folder (default ~/live-screen)
# Exit: 0 clean; 1 a NEW live mismatch / a screen mismatch (the deploy already happened: the
# failure marks the tag's live result); 2 not configured or the check could not run.
set -uo pipefail

# Percent-encode every byte except the unreserved set of the mode:
#   (none)/lower  [A-Za-z0-9._~-], hex upper / lower case  (Python quote, RFC 3986)
#   js            also keeps ! * ' ( )                     (encodeURIComponent)
#   plus          [A-Za-z0-9._*-], a space is written +    (form encoding)
url_encode() {
  local LC_ALL=C s="$1" mode="${2:-}" out="" c i fmt='%%%02X'
  [ "${mode}" = lower ] && fmt='%%%02x'
  for ((i = 0; i < ${#s}; i++)); do
    c="${s:i:1}"
    case "${c}" in
      [A-Za-z0-9._~-]) out+="${c}" ;;
      [\!\*\'\(\)]) if [ "${mode}" = js ] || { [ "${mode}" = plus ] && [ "${c}" = '*' ]; }; then out+="${c}"; else out+="$(printf "${fmt}" "'${c}")"; fi ;;
      ' ') if [ "${mode}" = plus ]; then out+="+"; else out+="%20"; fi ;;
      *) out+="$(printf "${fmt}" "'${c}")" ;;
    esac
  done
  printf '%s' "${out}"
}
# The text as it appears inside a JSON string: backslash, quote, slash, <>&, and control characters.
json_escape() {
  local s="$1" upper="${2:-}"
  s="${s//\\/\\\\}"; s="${s//\"/\\\"}"; s="${s//\//\\/}"
  s="${s//</\\u003c}"; s="${s//>/\\u003e}"; s="${s//&/\\u0026}"
  s="${s//$'\n'/\\n}"; s="${s//$'\t'/\\t}"
  [ "${upper}" = upper ] && s="${s//\\u003c/\\u003C}" && s="${s//\\u003e/\\u003E}"
  printf '%s' "${s}"
}

MODE="${1:-}"; TAG="${2:-}"; SHA="${3:-}"
NAME="LIVE_CHECK"; [ "${MODE}" = "screen" ] && NAME="SCREEN_WALK"
[[ "${TAG}" =~ ^[A-Za-z0-9._-]{1,80}$ ]] || { echo "${NAME} tag=invalid error=bad-tag"; exit 2; }
NOTE=""
say() { echo "${NAME} tag=${TAG} $*${NOTE}"; }
[[ "${SHA}" =~ ^[0-9a-f]{40}$ ]] || { say "error=bad-sha"; exit 2; }
case "${MODE}" in live|screen) ;; *) say "error=bad-mode"; exit 2 ;; esac

CONF="${LIVE_CHECK_ENV:-${HOME}/juli-live-check.env}"
OUT_DIR="${LIVE_CHECK_DIR:-${HOME}/live-checks}"
CANON="${CANONICAL_ROOT:-${HOME}/Juli-AI-v2}"
RELEASES_ROOT="${RELEASES_ROOT:-${HOME}/releases}"

[ -r "${CONF}" ] || { say "error=no-config"; exit 2; }
# Read KEY=VALUE lines (never executed: no `source`); surrounding quotes are dropped.
while IFS= read -r line || [ -n "${line}" ]; do
  [[ "${line}" =~ ^[[:space:]]*(LIVE_CHECK_[A-Z_]+|LIVE_SCREEN_[A-Z_]+|JULI_API_TOKEN)=(.*)$ ]] || continue
  key="${BASH_REMATCH[1]}"; val="${BASH_REMATCH[2]}"
  val="${val%\"}"; val="${val#\"}"; val="${val%\'}"; val="${val#\'}"
  export "${key}=${val}"
done <"${CONF}"
if [ -n "${LIVE_CHECK_SHOPS+x}" ]; then
  [ "${MODE}" = "live" ] && NOTE=" ignored=LIVE_CHECK_SHOPS"
  unset LIVE_CHECK_SHOPS
fi
mkdir -p "${OUT_DIR}/${TAG}" || { say "error=no-output-dir"; exit 2; }
chmod 700 "${OUT_DIR}" 2>/dev/null || true

# The just-deployed code: the release worktree deploy.sh made for this sha when it exists (it holds
# the sha's fasttrack/ and apps/), else the canonical clone, which the deploy job checked out at the
# sha. The interpreter is the LIVE API release's venv: the code that serves the numbers.
SHORT="$(git -C "${CANON}" rev-parse --short "${SHA}" 2>/dev/null || true)"
SRC="${CANON}"
if [ -n "${SHORT}" ] && [ -f "${RELEASES_ROOT}/${SHORT}/fasttrack/bin/live_check.py" ]; then
  SRC="${RELEASES_ROOT}/${SHORT}"
elif [ "$(git -C "${CANON}" rev-parse HEAD 2>/dev/null)" != "${SHA}" ]; then
  say "error=sha-not-checked-out"; exit 2
fi
LIVE="$(readlink -f "${RELEASES_ROOT}/current" 2>/dev/null || true)"
PY="${LIVE}/.venv/bin/python"

if [ "${MODE}" = "live" ]; then
  DSN="${LIVE_CHECK_DSN_FILE:-${HOME}/.juli-prod-ro.dsn}"
  [ -r "${DSN}" ] || { say "error=no-readonly-dsn"; exit 2; }
  [ -x "${PY}" ] || { say "error=no-release-venv"; exit 2; }
  ARGS=(--all-shops)
  [ -n "${LIVE_CHECK_BASE_URL:-}" ] && ARGS+=(--base-url "${LIVE_CHECK_BASE_URL}")
  OUT="$(cd "${SRC}" && "${PY}" fasttrack/bin/live_check.py "${ARGS[@]}" --window 7d \
    --summary-only --tag "${TAG}" --dsn-file "${DSN}" \
    --baseline "${OUT_DIR}/baseline.txt" --out "${OUT_DIR}/${TAG}.txt" \
    --api-json "${OUT_DIR}/${TAG}/api.json" 2>"${OUT_DIR}/${TAG}.err")"
  RC=$?
  LINE="$(printf '%s\n' "${OUT}" | grep -E "^LIVE_CHECK tag=${TAG} shops=[0-9]+ metrics=[0-9]+ new=[0-9]+ pre_existing=[0-9]+ unverifiable=[0-9]+$" | tail -n 1)"
  if [ -z "${LINE}" ]; then
    ERR="$(printf '%s\n' "${OUT}" | grep -E "^LIVE_CHECK tag=${TAG} error=[a-z-]+$" | tail -n 1)"
    [ -n "${ERR}" ] && { echo "${ERR}${NOTE}"; exit 2; }
    say "error=exit${RC}"; exit 2
  fi
  echo "${LINE}${NOTE}"
  [ "${RC}" = 0 ] && exit 0
  [ "${RC}" = 1 ] && exit 1
  exit 2
fi

# screen
[ -n "${LIVE_SCREEN_EMAIL:-}" ] && [ -n "${LIVE_SCREEN_PASSWORD:-}" ] || { say "error=no-login"; exit 2; }
[ -r "${OUT_DIR}/${TAG}/api.json" ] || { say "error=no-api-values"; exit 2; }
# Playwright lives in its own folder (one-time owner install, see the W52 report):
#   ~/live-screen/node_modules/@playwright/test + its Chromium. The spec and config are copied
# from this sha into ~/live-screen/run/ so `@playwright/test` resolves from there.
PW_HOME="${LIVE_SCREEN_HOME:-${HOME}/live-screen}"
PW="${PW_HOME}/node_modules/.bin/playwright"
[ -x "${PW}" ] || { say "error=no-playwright"; exit 2; }
rm -rf "${PW_HOME}/run" && mkdir -p "${PW_HOME}/run" \
  && cp "${SRC}/apps/demo/e2e/live/"*.ts "${SRC}/apps/demo/e2e/live/screens.json" "${PW_HOME}/run/" \
  || { say "error=no-spec"; exit 2; }
# The spec is an ES module (import.meta.url); ~/live-screen/package.json has no "type": without this
# file Node reads the copy as CommonJS ("exports is not defined in ES module scope").
printf '{"type":"module"}\n' >"${PW_HOME}/run/package.json" || { say "error=no-spec"; exit 2; }
# Dry check: is the Chromium of THIS Playwright version installed? (resolved from ~/live-screen)
if ! (cd "${PW_HOME}" && node -e '
  const p = require("@playwright/test").chromium.executablePath();
  process.exit(p && require("fs").existsSync(p) ? 0 : 1);' >/dev/null 2>&1); then
  say "error=no-browser"; exit 2
fi
export LIVE_SCREEN_TAG="${TAG}"
export LIVE_SCREEN_API_JSON="${OUT_DIR}/${TAG}/api.json"
export LIVE_SCREEN_OUT_DIR="${OUT_DIR}/${TAG}"
export LIVE_SCREEN_BASE_URL="${LIVE_SCREEN_BASE_URL:-https://demo.app-juli.com}"
(cd "${PW_HOME}/run" && "${PW}" test --config playwright.live.config.ts \
  >"${OUT_DIR}/${TAG}/screen.err" 2>&1)
RC=$?
SUMMARY="${OUT_DIR}/${TAG}/screen-summary.txt"
LINE="$(grep -E "^SCREEN_WALK tag=${TAG} screens=[0-9]+ mismatches=[0-9]+ failed=[0-9]+$" "${SUMMARY}" 2>/dev/null | tail -n 1)"
if [ -z "${LINE}" ]; then
  # No summary: say why on the same line. The last error-looking line of screen.err, with the login
  # values cut out, control characters dropped and at most 160 characters (the log is public).
  DETAIL="$(grep -E '[Ee]rror|[Ff]ailed|exports is not|Timeout' "${OUT_DIR}/${TAG}/screen.err" 2>/dev/null \
    | tail -n 1 | LC_ALL=C tr -d '\000-\037\177')"
  # B9: the raw value AND its URL-encoded (upper and lower hex) and JSON-escaped copies: a failing
  # page.goto("...?email=a%40b") or a JSON body echoes the secret in those forms.
  for secret in "${LIVE_SCREEN_PASSWORD}" "${LIVE_SCREEN_EMAIL}"; do
    [ -n "${secret}" ] || continue
    for form in "${secret}" "$(url_encode "${secret}")" "$(url_encode "${secret}" lower)" \
      "$(url_encode "${secret}" js)" "$(url_encode "${secret}" plus)" \
      "$(json_escape "${secret}")" "$(json_escape "${secret}" upper)"; do
      [ -n "${form}" ] && DETAIL="${DETAIL//"${form}"/***}"
    done
  done
  DETAIL="$(printf '%s' "${DETAIL}" | sed -E 's/^[[:space:]]+//' | cut -c1-160)"
  if [ -n "${DETAIL}" ]; then say "error=exit${RC} last-error=\"${DETAIL//\"/\'}\""; else say "error=exit${RC}"; fi
  exit 2
fi
echo "${LINE}"
[ "${RC}" = 0 ] && exit 0
exit 1
