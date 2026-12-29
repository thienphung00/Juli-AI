#!/usr/bin/env bash
# infra/scripts/production-write-flag-vps.sh
#
# ETL-B15 rulings 2026-12-28 (3)/(4): after a fast-track deploy, ON THE VPS, the live API's boot
# line (`production_write_flag enabled=...`, jobs/agent_runtime_boot.py) must equal the expected
# value: EXPECT_PRODUCTION_WRITE_ENABLED, passed in from the GitHub repo VARIABLE of that name
# (unset/empty = false; true/1/yes = true, the runtime.py parse). A mismatch either way fails.
#
# The live unit: blue/green alternates 8000/8020 and two juli-api-candidate-* units can be up
# at once. The live one is the port nginx's api upstream points at, the same source deploy.sh
# uses (live_port_of api, same awk-equivalent match); that port's candidate unit when active,
# else the durable juli-api unit (after a reboot), else exit 2 with a named reason.
# Its log is public: one line, `PRODUCTION_WRITE_FLAG ...`. Exit: 0 match; 1 mismatch; 2 the
# check could not run.
set -uo pipefail

REPO="${JULI_REPO_DIR:-${HOME}/Juli-AI-v2}"
CHECK="${REPO}/fasttrack/bin/production_write_flag_check.py"
UPSTREAM="${JULI_API_UPSTREAM:-/etc/nginx/juli/api-upstream.conf}"

active="$(systemctl list-units 'juli-api-candidate-*' 'juli-api.service' --state=active --no-legend --plain 2>/dev/null \
  | awk '{print $1}' | tr '\n' ' ')"
unit="$(python3 "${CHECK}" select --upstream "${UPSTREAM}" --active "${active}")" || {
  echo "${unit}"
  exit 2
}
invocation="$(systemctl show -p InvocationID --value "${unit}" 2>/dev/null || true)"
if [ -n "${invocation}" ]; then
  journal="$(journalctl "_SYSTEMD_INVOCATION_ID=${invocation}" --no-pager -o cat 2>/dev/null || true)"
else
  journal="$(journalctl -u "${unit}" --no-pager -o cat -n 2000 2>/dev/null || true)"
fi
printf '%s\n' "${journal}" \
  | python3 "${CHECK}" check --expect "${EXPECT_PRODUCTION_WRITE_ENABLED:-}"
