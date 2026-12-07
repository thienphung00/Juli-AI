#!/usr/bin/env bash
# fasttrack/bin/wt.sh add <name> [--from <ref>] [--branch <branch>]
# fasttrack/bin/wt.sh remove <name> [--into <batch-branch>]
#
# The one sanctioned way for an agent to create or remove a worktree (W50b B1). It is listed in
# `sandbox.excludedCommands`, which matches the TEXT of the command line, so call it directly:
#   fasttrack/bin/wt.sh add b1207-x            (from a worktree root)
#   /Users/macos/Juli-AI-v2/juli/fasttrack/bin/wt.sh remove b1207-x --into fasttrack/batch-1207-y
# never as `bash fasttrack/bin/wt.sh ...` (that does not match, so the call stays sandboxed).
#
# add:    only <main>/.worktrees/b<...>; sparse recipe (no .claude/): `worktree add --no-checkout`,
#         `sparse-checkout set --no-cone '/*' '!/.claude/'`, `checkout`. The new branch (default
#         fasttrack/<name>) starts at origin/fasttrack/optimize-product unless --from <ref>.
# remove: REFUSES a name outside b*, the main checkout, a dirty tree, a branch with unpushed
#         commits, and a branch not merged into the deploy tip (origin/fasttrack/optimize-product)
#         or into --into <batch-branch> (origin/<it> or the local branch).
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMMON="$(git -C "${HERE}" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" || { echo "REFUSED: not inside a git checkout" >&2; exit 2; }
MAIN="${JULI_WT_MAIN:-$(cd "${COMMON}/.." && pwd)}"
WT_ROOT="${JULI_WT_ROOT:-${MAIN}/.worktrees}"
DEPLOY_REF="${JULI_WT_DEPLOY_REF:-origin/fasttrack/optimize-product}"
fail() { echo "REFUSED: $*" >&2; exit 1; }

CMD="${1:-}"; NAME="${2:-}"; [ $# -ge 2 ] && shift 2 || shift $#
FROM=""; BRANCH=""; INTO=""
while [ $# -gt 0 ]; do
  case "$1" in
    --from) FROM="${2:-}"; shift 2 ;;
    --branch) BRANCH="${2:-}"; shift 2 ;;
    --into) INTO="${2:-}"; shift 2 ;;
    *) fail "unknown argument '$1'" ;;
  esac
done
case "${CMD}" in
  add|remove) ;;
  -h|--help|"") sed -n '2,16p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) fail "unknown command '${CMD}' (add|remove)" ;;
esac
[[ "${NAME}" =~ ^b[A-Za-z0-9._-]*$ ]] || fail "worktree name '${NAME}' must match b* (letters, digits, . _ -; no slash)"
case "${NAME}" in *..*) fail "worktree name '${NAME}' must not contain '..'" ;; esac
TARGET="${WT_ROOT}/${NAME}"
[ "${TARGET}" != "${MAIN}" ] || fail "'${NAME}' is the main checkout"

if [ "${CMD}" = add ]; then
  [ ! -e "${TARGET}" ] || fail "${TARGET} already exists"
  BASE="${FROM:-${DEPLOY_REF}}"
  git -C "${MAIN}" rev-parse -q --verify "${BASE}^{commit}" >/dev/null || fail "base ref '${BASE}' not found (git fetch origin first)"
  BRANCH="${BRANCH:-fasttrack/${NAME}}"
  git -C "${MAIN}" worktree add --no-checkout -b "${BRANCH}" "${TARGET}" "${BASE}" || fail "git worktree add failed"
  ( cd "${TARGET}" && git sparse-checkout set --no-cone '/*' '!/.claude/' && git checkout -q "${BRANCH}" ) \
    || fail "sparse checkout failed in ${TARGET}"
  echo "added ${TARGET} on ${BRANCH} (from ${BASE}, sparse: no .claude/)"
  exit 0
fi

# remove
[ -d "${TARGET}" ] || fail "${TARGET} does not exist"
git -C "${MAIN}" worktree list --porcelain | grep -Fxq "worktree ${TARGET}" || fail "${TARGET} is not a worktree of ${MAIN}"
[ -z "$(git -C "${TARGET}" status --porcelain)" ] || fail "${NAME} has uncommitted or untracked changes"
BR="$(git -C "${TARGET}" symbolic-ref -q --short HEAD || true)"
HEAD_SHA="$(git -C "${TARGET}" rev-parse HEAD)"
# `add` sets the upstream to the deploy branch; only the branch's own remote counterpart counts.
if [ -n "${BR}" ] && [ "$(git -C "${TARGET}" rev-parse --abbrev-ref '@{u}' 2>/dev/null)" = "origin/${BR}" ]; then
  [ "$(git -C "${TARGET}" rev-list --count "origin/${BR}..HEAD")" = 0 ] || fail "branch ${BR} has unpushed commits"
fi
MERGED=0
for ref in "${DEPLOY_REF}" ${INTO:+"origin/${INTO}" "${INTO}"}; do
  if git -C "${MAIN}" rev-parse -q --verify "${ref}^{commit}" >/dev/null && git -C "${MAIN}" merge-base --is-ancestor "${HEAD_SHA}" "${ref}"; then MERGED=1; break; fi
done
[ "${MERGED}" = 1 ] || fail "${NAME} (${HEAD_SHA:0:8}) is not merged into ${DEPLOY_REF}${INTO:+ or ${INTO}}"
git -C "${MAIN}" worktree remove "${TARGET}" || fail "git worktree remove failed"
[ -z "${BR}" ] || git -C "${MAIN}" branch -D "${BR}" >/dev/null 2>&1 || true
echo "removed ${TARGET}${BR:+ and branch ${BR}}"
