#!/usr/bin/env bash
# fasttrack/bin/tag-deploy.sh <full-sha> --session <name> [--push]
# fasttrack/bin/tag-deploy.sh <full-sha> --session <name> --auto --batch <B>   (W50b B2)
#
# The ONLY way a fast-track deploy tag gets made. Owner-run (auto mode blocks agents
# from pushing tags, and the deploy is a human-in-the-loop step):
#   ! /path/to/worktree/fasttrack/bin/tag-deploy.sh <sha> --session <name> --push
# Without --push it runs every check and prints what it would do (agents may run that).
#
# Refuses unless:
#   - <sha> is a full 40-char sha and is the current tip of origin/fasttrack/optimize-product
#     (or an ancestor of it, with a warning);
#   - the deploy gate is complete for the sha's TREE (fasttrack/gate_status.py): the FULL gate
#     (fasttrack-gate.yml) passed in a deploy-train run or a dispatch on the deploy branch (W52),
#     an old full fasttrack-pr.yml run (transition), or a passing local fasttrack/predeploy.sh.
#     The fast PR check alone is NOT enough for a tag. Normally the train tags by itself;
#     this script is the owner's manual path;
#   - no earlier deploy tag is still running (fasttrack/state.py);
#   - the last deployed tag has a clean live result or an owner waiver (state.py live-gate, W52 T4);
# --auto (implies --push) additionally needs, and names the failed condition otherwise:
#   - the owner approved auto-tag for batch <B> (fact autotag:<B>, written only by
#     `state.py autotag approve <B> --approved-by "owner <date>" --quote "<words>"`);
#   - every slice of <B> has a recorded ready line;
#   - `state.py check --batch <B>` prints OK (no holds, claims or blockers);
#   - <sha> contains the batch: the batch head recorded in state is an ancestor of <sha>.
# It pushes a tag over the network: when called from a sandboxed session it must be an excluded
# command (owner-install/sandbox-snippet.json lists `fasttrack/bin/tag-deploy.sh *`); call it standalone.
# Without --auto the behaviour is unchanged.
# then makes ONE tag (never --tags), pushes it, and records it in the shared state.
set -uo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "${REPO_ROOT}" || exit 2
DEPLOY_BRANCH="fasttrack/optimize-product"
MAIN_ROOT="$(cd "$(git -C "${REPO_ROOT}" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)/.." 2>/dev/null && pwd)"
PY="${PYTHON:-}"; for c in "${REPO_ROOT}/.venv/bin/python" "${MAIN_ROOT}/.venv/bin/python" python3; do
  [ -n "${PY}" ] && break; command -v "$c" >/dev/null 2>&1 && PY="$c"; done

SHA=""; SESSION=""; PUSH=0; AUTO=0; BATCH=""
while [ $# -gt 0 ]; do
  case "$1" in
    --session) SESSION="${2:-}"; shift 2 ;;
    --push) PUSH=1; shift ;;
    --auto) AUTO=1; PUSH=1; shift ;;
    --batch) BATCH="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,29p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) SHA="$1"; shift ;;
  esac
done
fail() { echo "REFUSED: $*" >&2; exit 1; }
[[ "${SHA}" =~ ^[0-9a-f]{40}$ ]] || fail "need a full 40-character lowercase sha (got '${SHA}')"
[ -n "${SESSION}" ] || fail "--session <name> is required (it is recorded in the shared state)"

if [ "${AUTO}" = 1 ]; then
  [ -n "${BATCH}" ] || fail "--auto needs --batch <B>"
  echo "== auto-tag conditions (batch ${BATCH})"
  "${PY}" fasttrack/state.py autotag check "${BATCH}" || fail "auto-tag: the owner approval or a slice ready line is missing for ${BATCH} (see above)"
fi

git fetch -q origin "${DEPLOY_BRANCH}" || fail "cannot fetch origin/${DEPLOY_BRANCH}"
TIP="$(git rev-parse "origin/${DEPLOY_BRANCH}")"
git cat-file -e "${SHA}^{commit}" 2>/dev/null || fail "${SHA} is not a commit here (fetch first)"
git merge-base --is-ancestor "${SHA}" "${TIP}" || fail "${SHA:0:8} is not on origin/${DEPLOY_BRANCH} (tip ${TIP:0:8}) — merge/push it first"
[ "${SHA}" = "${TIP}" ] || echo "WARN: ${SHA:0:8} is behind the tip ${TIP:0:8}; deploying an older commit"

echo "== deploy gate (full gate on GitHub: train or dispatched fasttrack-gate.yml; or local predeploy.sh)"
"${PY}" fasttrack/gate_status.py "${SHA}" || fail "the full gate is not complete for this tree — let the deploy train ship it (its gate0 is the full gate; no per-PR full gate before ready, D778). Urgent single PR only: gate_status.py <merge-sha> --pr <N> --dispatch-check must say DISPATCH, then gh workflow run fasttrack-gate.yml --ref ${DEPLOY_BRANCH} -f pr=<N>, or run fasttrack/predeploy.sh"

echo "== shared state"
"${PY}" fasttrack/state.py check --session "${SESSION}" >"${TMPDIR:-/tmp}/tag-deploy-check.$$" 2>&1; RC=$?
cat "${TMPDIR:-/tmp}/tag-deploy-check.$$"; rm -f "${TMPDIR:-/tmp}/tag-deploy-check.$$"
# Only the "tag still running" blocker matters here; branch checks don't apply to a tip sha.
# The newest tag by tag time, not the last one recorded (GAP-train-does-not-record-tags).
[ "${RC}" = 0 ] || "${PY}" -c '
import sys; sys.path.insert(0, "fasttrack"); import state
sys.exit(1 if state.newest_tag_pending(state.read_state()) else 0)' \
  || fail "an earlier deploy tag has no result yet"

# W52 T4: the last deployed tag's LIVE result (fasttrack-deploy.yml live-check job, recorded by
# deploy_watch.py): a NEW mismatch without an owner waiver, or no result 60 min after the tag,
# refuses the next tag. The train uses the same check (state.py live-gate).
echo "== live gate (the last deployed tag's live check)"
"${PY}" fasttrack/state.py live-gate || fail "the last deployed tag's live check is not clean (see above): fix it, or the owner waives it: ${PY} fasttrack/state.py live-waive <tag> --approved-by \"owner <date>\" --reason <why>"

if [ "${AUTO}" = 1 ]; then
  "${PY}" fasttrack/state.py check --session "${SESSION}" --batch "${BATCH}" >/dev/null 2>&1 \
    || fail "auto-tag: state.py check --batch ${BATCH} is not OK (a hold, claim or blocker); run it to see which"
  BATCH_HEAD="$("${PY}" fasttrack/state.py --json show | "${PY}" -c '
import json, sys
print((json.load(sys.stdin)["batches"].get(sys.argv[1]) or {}).get("head") or "")' "${BATCH}")"
  [ -n "${BATCH_HEAD}" ] || fail "auto-tag: no head recorded for batch ${BATCH} (state.py batch ${BATCH} --session <you>)"
  git cat-file -e "${BATCH_HEAD}^{commit}" 2>/dev/null || fail "auto-tag: batch head ${BATCH_HEAD:0:8} is not in this clone (fetch first)"
  git merge-base --is-ancestor "${BATCH_HEAD}" "${SHA}" \
    || fail "auto-tag: ${SHA:0:8} does not contain batch ${BATCH} (head ${BATCH_HEAD:0:8}); merge the batch first"
fi

TAG="fasttrack-deploy-$(date -u +%Y%m%dT%H%MZ)"
git rev-parse -q --verify "refs/tags/${TAG}" >/dev/null && fail "tag ${TAG} already exists locally — wait a minute"
echo "== plan: git tag ${TAG} ${SHA} && git push origin ${TAG}"
if [ "${PUSH}" != 1 ]; then echo "(dry run — the owner adds --push)"; exit 0; fi

git tag "${TAG}" "${SHA}" || fail "git tag failed"
git push origin "${TAG}" || { git tag -d "${TAG}" >/dev/null; fail "push failed; local tag removed"; }
# The tag is pushed: the deploy runs whatever happens here. A busy state lock (state.py stops
# after JULI_STATE_LOCK_WAIT_S) must not leave the tag without its record: try three times, then
# hand over the exact command.
RECORDED=0
for attempt in 1 2 3; do
  if "${PY}" fasttrack/state.py tag-record "${TAG}" "${SHA}" --session "${SESSION}"; then RECORDED=1; break; fi
  echo "tag-record failed (attempt ${attempt}/3)" >&2
done
if [ "${RECORDED}" != 1 ]; then
  echo "pushed ${TAG}, but it is NOT recorded in state. Record it: ${PY} fasttrack/state.py tag-record ${TAG} ${SHA} --session ${SESSION}" >&2
  exit 4
fi
echo "pushed ${TAG}. Watch it: ${PY} fasttrack/bin/deploy_watch.py ${TAG}"
