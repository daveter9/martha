#!/usr/bin/env bash
# Acceptance counterpart of deploy.ps1: puts host/ of this checkout (the branch that is
# checked out, uncommitted changes included) on the acceptance martha, through the repo's own host/deploy.sh (config backup, install.sh
# --host-only, setup scripts, restore on errors).
#   ./deploy.sh                 setup scripts picked from the diff since the previous deploy
#   ./deploy.sh setup_heat ...  these setup scripts instead (or: none)
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
git() { command git -C "$REPO" "$@"; }

commit="$(git rev-parse --short=10 HEAD)"
dirty=; [ -z "$(git status --porcelain -- host)" ] || dirty=1
echo "==> $(git rev-parse --abbrev-ref HEAD) @ $commit${dirty:+ (with uncommitted changes in host/)}"

previous="$(docker exec martha-acc cat /var/lib/martha/deployed 2>/dev/null || true)"
inverter=; docker exec martha-acc test -f /etc/martha/inverter && inverter=1
db=1 picked=()
if [ -n "$previous" ] && git cat-file -e "$previous^{commit}" 2>/dev/null; then
    mapfile -t changed < <({ git diff --name-only "$previous" -- host; git ls-files --others --exclude-standard -- host; } | sort -u)
    echo "    previous deploy $previous; ${#changed[@]} file(s) changed in host/"
    has() { printf '%s\n' "${changed[@]}" | grep -qE "$1"; }
    has '^host/(db/|ha/setup_.*\.py$)' || db=0
    has '^host/ha/setup_p1\.py$' && picked+=(setup_p1)
    has '^host/(ha/setup_solar\.py|db/solar\.sql|ha/packages/solar|grott/)' &&
        picked+=("$([ -n "$inverter" ] && echo setup_solar_inverter || echo setup_solar)")
    has '^host/(ha/setup_heat\.py|ha/packages/heat\.yaml|db/heat)' && picked+=(setup_heat)
    [ ${#picked[@]} -gt 0 ] || ! has '^host/ha/(dashboards\.py|setup_thermostat\.py|www/)' || picked+=(dashboards)
else
    echo "    previous deploy unknown (${previous:-none}): database backup too, no setup scripts unless given"
fi
if [ $# -gt 0 ]; then
    picked=(); for s in "$@"; do [ "$s" = none ] || picked+=("$s"); done
fi
echo "    database backup: $([ $db = 1 ] && echo yes || echo no); setup: ${picked[*]:-none}"

echo "==> copy host/ to the acceptance martha"
docker exec martha-acc rm -rf /root/martha-deploy
docker exec martha-acc mkdir -p /root/martha-deploy
docker cp -q "$REPO/host" martha-acc:/root/martha-deploy/host
echo "==> deploy"
docker exec martha-acc bash /root/martha-deploy/host/deploy.sh "$commit" "$db" "${picked[@]}"
docker exec martha-acc rm -rf /root/martha-deploy
echo "==> done: $commit is on acc"
