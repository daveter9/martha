#!/usr/bin/env bash
# Brings up (or repairs) the acceptance environment of martha in this sandbox; idempotent.
#   martha-acc             Ubuntu 26.04 "host": runs the repo's install.sh, deploy.sh and setup
#                          scripts against the sandbox's docker daemon
#   homeassistant,         the same compose project as production (/opt/homeassistant)
#   timescaledb
#   martha-acc-sim         simulated P1 meter (DSMR 5), Growatt inverter (Modbus TCP) and the
#                          house behind them (household.py)
#   martha-acc-thermostat  simulated HomeKit thermostat (setup code 111-22-333)
set -euo pipefail
ACC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$ACC/.." && pwd)"
log() { echo "[acc] $*"; }

. "$REPO/offline/bundle.env"
log "images (from the internet: acc only)"
for img in "$HA_IMAGE" "$TSDB_IMAGE" ubuntu:26.04; do
    docker image inspect "$img" >/dev/null 2>&1 || docker pull -q "$img"
done
docker build -q -t martha-acc "$ACC" >/dev/null
docker build -q -t martha-acc-thermostat "$ACC/thermostat" >/dev/null

# HA mounts /etc/localtime, which this NixOS sandbox does not have.
[ -e /etc/localtime ] || docker run --rm --entrypoint sh -v /etc:/h "$HA_IMAGE" \
    -c 'cp /usr/share/zoneinfo/Europe/Amsterdam /h/localtime'
"$ACC/open-mdns.sh"

run() { # <name> <image> [args...]: (re)create the container when it is not running
    local name="$1"; shift
    [ "$(docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null)" = true ] && return
    docker rm -f "$name" >/dev/null 2>&1 || true
    docker run -d --name "$name" --restart unless-stopped --network host -e TZ=Europe/Amsterdam "$@" >/dev/null
}
run martha-acc-sim -v /var/lib/martha:/var/lib/martha -v "$ACC:/acc:ro" martha-acc python3 -u /acc/simulator.py
run martha-acc-thermostat -v /var/lib/martha:/var/lib/martha -v "$ACC:/acc:ro" martha-acc-thermostat
fresh=; docker exec martha-acc test -x /usr/local/lib/martha/martha_ha.py 2>/dev/null || fresh=1
run martha-acc -v /var/run/docker.sock:/var/run/docker.sock \
    -v /opt/homeassistant:/opt/homeassistant -v /var/lib/martha:/var/lib/martha -v /etc/martha:/etc/martha \
    -v "$REPO:/repo:ro" -v "$ACC:/acc:ro" martha-acc

# A new martha-acc container has no host files yet (/usr/local/lib/martha).
if [ -n "$fresh" ] || [ "$(docker inspect -f '{{.State.Running}}' homeassistant 2>/dev/null)" != true ]; then
    docker exec martha-acc bash /acc/bootstrap.sh
fi
docker exec martha-acc python3 /acc/onboard.py

hx() { docker exec martha-acc "$@"; }
token="$(hx sed -n 's/^HA_TOKEN=//p' /etc/martha/ha-root.env)"
has_entry() {
    curl -fsS -H "Authorization: Bearer $token" "http://127.0.0.1:8123/api/config/config_entries/entry?domain=$1" |
        grep -q entry_id
}
has_entry dsmr || hx python3 /usr/local/lib/martha/setup_p1.py --port socket://127.0.0.1:2001
hx test -f /etc/martha/inverter || hx python3 /usr/local/lib/martha/setup_solar.py --inverter --host 127.0.0.1
has_entry met || hx python3 /usr/local/lib/martha/setup_heat.py
has_entry homekit_controller || hx python3 /usr/local/lib/martha/setup_thermostat.py --code 111-22-333
# History from the start of the solar investment to the first live reading, once.
hx test -f /var/lib/martha/acc-history.json || hx python3 /repo/acc/history.py

log "ready: http://127.0.0.1:8123 (login in /etc/martha/acc-login.json: docker exec martha-acc cat /etc/martha/acc-login.json)"
