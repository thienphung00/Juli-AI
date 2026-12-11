#!/usr/bin/env bash
# B10 (TD-05): retention for the release ARTIFACTS a deploy leaves on the VPS.
#
# Two places grew without bound (measured 2026-12-11: 75 GB disk, 44 % used):
#   ~/fasttrack-artifacts/juli-<app>-<short7>.tar.gz   scp'd by fasttrack-deploy.yml, 1 pair per
#                                                     deploy, never removed (2.7 GB, 11 pairs)
#   ~/.cache/juli-release-artifacts/<short7>/          deploy-demo-release.sh's unpack cache, 1 per
#                                                     demo deploy, never removed (5.6 GB, 64 dirs)
#
# Retention model, per app for tarballs and for the cache as a whole -- keep an entry if ANY hold:
#   1. its short sha is one a service is live on (a ~/releases/*current symlink's target), or the
#      sha being deployed now;
#   2. it is among the newest <keep> entries by modification time (live + previous = 2).
# Everything else is deleted. Only names of the exact shapes above are ever touched: any other
# file in those folders (backup-database.sh, a hand-placed tarball) is left alone.
#
# Portability: sourced on the VPS (bash 5) and run by tests on macOS (bash 3.2): no mapfile, no
# associative arrays.
#
# shellcheck shell=bash

# The 7-char short shas services are live on, one per line (from the *current symlinks).
_artifact_live_shorts() {
    local releases_root="$1" link target
    for link in "${releases_root}"/*current; do
        [ -L "${link}" ] || continue
        target="$(cd "${link}" 2>/dev/null && pwd -P)" || continue
        [ -n "${target}" ] || continue
        basename "${target}" | cut -c1-7
    done
}

# _artifact_keep_or_remove <protected shorts> <keep> <short> <rank> <path>
_artifact_decide() {
    local protected="$1" keep="$2" short="$3" rank="$4" path="$5"
    if printf '%s\n' "${protected}" | grep -Fxq "${short}" || [ "${rank}" -le "${keep}" ]; then
        echo "KEEP:   ${path}"
        return 0
    fi
    echo "REMOVE: ${path}"
    rm -rf -- "${path}"
}

# prune_release_artifacts <releases_root> <keep> <tarball_dir> <cache_dir> [sha]
prune_release_artifacts() {
    local releases_root="$1" keep="$2" tarball_dir="$3" cache_dir="$4" sha="${5:-}"
    case "${keep}" in '' | *[!0-9]* | 0)
        echo "SKIP: keep must be a positive integer (got '${keep}'); nothing deleted."
        return 0 ;;
    esac
    local protected
    protected="$(_artifact_live_shorts "${releases_root}"; [ -n "${sha}" ] && printf '%s\n' "${sha}" | cut -c1-7)"

    local app name short rank path
    if [ -d "${tarball_dir}" ]; then
        for app in $(ls -1 "${tarball_dir}" 2>/dev/null \
            | sed -nE 's/^juli-([a-z]+)-[0-9a-f]{7,40}\.tar\.gz$/\1/p' | sort -u); do
            rank=0
            # newest first (ls -t); only [a-z0-9.-] names pass the pattern, so word splitting is safe
            # shellcheck disable=SC2010
            for name in $(ls -1t "${tarball_dir}" 2>/dev/null \
                | grep -E "^juli-${app}-[0-9a-f]{7,40}\.tar\.gz$"); do
                rank=$((rank + 1))
                short="$(printf '%s' "${name}" | sed -E "s/^juli-${app}-([0-9a-f]{7}).*/\1/")"
                path="${tarball_dir}/${name}"
                [ -f "${path}" ] && [ ! -L "${path}" ] || continue
                _artifact_decide "${protected}" "${keep}" "${short}" "${rank}" "${path}"
            done
        done
    fi
    if [ -d "${cache_dir}" ]; then
        rank=0
        # shellcheck disable=SC2010  # newest first; hex names only
        for name in $(ls -1t "${cache_dir}" 2>/dev/null | grep -E '^[0-9a-f]{7,40}$'); do
            path="${cache_dir}/${name}"
            [ -d "${path}" ] && [ ! -L "${path}" ] || continue
            rank=$((rank + 1))
            _artifact_decide "${protected}" "${keep}" "$(printf '%s' "${name}" | cut -c1-7)" \
                "${rank}" "${path}"
        done
    fi
}

# disk_used_pct <path>: the used percentage of the filesystem holding <path>, digits only.
disk_used_pct() {
    df -P "${1:-/}" 2>/dev/null | awk 'NR == 2 { sub(/%/, "", $5); print $5 }'
}
