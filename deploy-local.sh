#!/usr/bin/env bash
# Deploys the committed state of host/ from a clone on martha itself; the Linux counterpart of
# deploy.ps1 (same choice of setup scripts, same host/deploy.sh). Unlike deploy.ps1 it also
# deploys commits that are not on GitHub yet (user's choice, 2026-11-13), so a deploy does not
# need the internet; martha can push them itself since 2026-12-28.
#   bash deploy-local.sh [setup ...|none]
# Setup steps given replace the ones picked from the diff: setup_p1, setup_solar,
# setup_solar_inverter, setup_heat, setup_thermostat, dashboards, or none.
# sudo asks for its password. Without a terminal (Claude) it reads it from stdin:
#   printf '%s\n' "$password" | bash deploy-local.sh   (sudo's cache is per terminal)
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STEPS="setup_p1 setup_solar setup_solar_inverter setup_heat setup_thermostat dashboards"

step() { printf '\033[36m==> %s\033[0m\n' "$*"; }
die() { echo "ERROR: $*" >&2; exit 1; }
g() { git -C "$REPO" "$@"; }

# --- 1. Only what is committed ------------------------------------------------
step 'Check the repository'
[ -z "$(g status --porcelain)" ] || die 'uncommitted changes; commit and push first'
branch="$(g rev-parse --abbrev-ref HEAD)"
unpushed="$(g rev-list --count "origin/$branch..HEAD")"
[ "$unpushed" = 0 ] || echo "    note: $unpushed commit(s) not on origin/$branch (last fetch); push them"
commit="$(g rev-parse --short=10 HEAD)"
echo "    commit $commit ($(g log -1 --format=%s))"

# --- 2. What changed since the previous deploy -------------------------------------------
previous="$(cat /var/lib/martha/deployed 2>/dev/null || true)"
inverter=0
[ -f /etc/martha/inverter ] && inverter=1
db=1
picked=()
if [ -n "$previous" ] && g cat-file -e "$previous^{commit}" 2>/dev/null; then
    mapfile -t changed < <(g diff --name-only "$previous" HEAD -- host)
    echo "    previous deploy $previous; ${#changed[@]} file(s) changed in host/"
    db=0 p1=0 solar=0 heat=0 thermo=0 dash=0
    for f in "${changed[@]}"; do
        case "$f" in host/db/* | host/ha/setup_*.py) db=1 ;; esac
        case "$f" in host/ha/setup_p1.py) p1=1 ;; esac
        case "$f" in host/ha/setup_solar.py | host/ha/battery.py | host/martha-battery.* | host/db/solar.sql | host/ha/packages/solar* | host/grott/*) solar=1 ;; esac
        case "$f" in host/ha/setup_heat.py | host/ha/boiler.py | host/martha-boiler.* | host/ha/packages/heat.yaml | host/db/heat*) heat=1 ;; esac
        case "$f" in host/ha/setup_thermostat.py | host/ha/packages/radiators.yaml | host/ha/packages/thermostat_schedule.yaml) thermo=1 ;; esac
        case "$f" in host/ha/dashboards.py | host/ha/www/*) dash=1 ;; esac
    done
    [ "$p1" = 1 ] && picked+=(setup_p1)
    if [ "$solar" = 1 ]; then
        if [ "$inverter" = 1 ]; then picked+=(setup_solar_inverter); else picked+=(setup_solar); fi
    fi
    [ "$heat" = 1 ] && picked+=(setup_heat)
    [ "$thermo" = 1 ] && picked+=(setup_thermostat)
    # Every setup script ends with the dashboards; on their own only when nothing else runs.
    [ ${#picked[@]} -eq 0 ] && [ "$dash" = 1 ] && picked+=(dashboards)
else
    echo "    previous deploy unknown (${previous:-none}): database backup too, no setup scripts unless given"
fi
if [ $# -gt 0 ]; then
    picked=()
    for s in "$@"; do
        [ "$s" = none ] && continue
        [[ " $STEPS " == *" $s "* ]] || die "unknown setup step $s (one of: $STEPS, none)"
        picked+=("$s")
    done
fi
echo "    database backup: $([ "$db" = 1 ] && echo yes || echo no); setup: ${picked[*]:-none}"

# --- 3. Export host/ of the commit (not the working tree) --------------------------------
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
step "Export host/ of $commit to $work"
g archive "$commit" host | tar -x -C "$work"

# --- 4. Backup, install, setup -----------------------------------------------------------
step 'Deploy (sudo may ask for your password)'
sudo_cmd=(sudo)
[ -t 0 ] || sudo_cmd=(sudo -S -p '')
"${sudo_cmd[@]}" bash "$work/host/deploy.sh" "$commit" "$db" "${picked[@]}"
step "Done: $commit is on martha"
