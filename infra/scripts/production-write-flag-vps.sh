#!/usr/bin/env bash
# infra/scripts/production-write-flag-vps.sh
#
# ETL-B15 ruling 2026-12-28 (3): after a fast-track deploy, ON THE VPS, the live API must have
# booted with the production write flag OFF. Reads the boot line
# (`production_write_flag enabled=...`, jobs/agent_runtime_boot.py) from the CURRENT systemd
# invocation of the one active juli-api-candidate-* unit and hands it to
# fasttrack/bin/production_write_flag_check.py. Its log is public: it prints one line,
# `PRODUCTION_WRITE_FLAG enabled=<false|true|unknown>` (or `... error=<word>`).
# Exit: 0 flag off; 1 flag on; 2 the check could not run.
set -uo pipefail

REPO="${JULI_REPO_DIR:-${HOME}/Juli-AI-v2}"
unit="$(systemctl list-units 'juli-api-candidate-*' --state=active --no-legend --plain 2>/dev/null \
  | awk '{print $1}' | head -n 1)"
if [ -z "${unit}" ]; then
  echo "PRODUCTION_WRITE_FLAG error=no-active-api-unit"
  exit 2
fi
invocation="$(systemctl show -p InvocationID --value "${unit}" 2>/dev/null || true)"
if [ -n "${invocation}" ]; then
  journal="$(journalctl "_SYSTEMD_INVOCATION_ID=${invocation}" --no-pager -o cat 2>/dev/null || true)"
else
  journal="$(journalctl -u "${unit}" --no-pager -o cat -n 2000 2>/dev/null || true)"
fi
printf '%s\n' "${journal}" | python3 "${REPO}/fasttrack/bin/production_write_flag_check.py"
