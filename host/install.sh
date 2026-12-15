#!/usr/bin/env bash
# Installs Docker (docker.io), Home Assistant and TimescaleDB on Ubuntu 26.04 from the
# offline bundle.
#
# Runs automatically on first boot after the autoinstall (martha-firstboot.service),
# but can also be run by hand on an existing Ubuntu 26.04 install, e.g. from a USB stick:
#   sudo bash /media/<user>/<usb>/martha/host/install.sh
# Idempotent: re-running with a newer bundle upgrades Docker, Home Assistant and TimescaleDB.
#
# With --host-only (used by host/deploy.sh, i.e. deploy.ps1) only host/ is needed: no apt, no
# images, no LTSS. It installs the host files, applies the database schema and sets up the
# services; Home Assistant keeps running unless docker-compose.yml changed.
set -euo pipefail

HOST_ONLY=
case "${1:-}" in
"") ;;
--host-only) HOST_ONLY=1 ;;
*) echo "usage: install.sh [--host-only]" >&2; exit 2 ;;
esac

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OFFLINE="$ROOT/offline"
HA_DIR=/opt/homeassistant
STATE_DIR=/var/lib/martha
KEYRING=/usr/share/keyrings/ubuntu-archive-keyring.gpg

log() { echo "[martha] $*"; }
die() { echo "[martha] ERROR: $*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run as root (sudo bash $0)"
if [ -n "$HOST_ONLY" ]; then
    # The versions of the last full install (its copy of bundle.env).
    [ -f "$STATE_DIR/installed" ] || die "--host-only needs a full install first"
    # shellcheck source=/dev/null
    . "$STATE_DIR/installed"
    log "host files only; installed: Home Assistant $HA_VERSION, TimescaleDB $TSDB_VERSION"
else
    [ -f "$OFFLINE/bundle.env" ] || die "no offline bundle found at $OFFLINE (run 1. download/download.ps1 first)"
    case "$OFFLINE" in *[[:space:]]*) die "bundle path must not contain spaces: $OFFLINE" ;; esac
    # shellcheck source=/dev/null
    . "$OFFLINE/bundle.env"
    . /etc/os-release
    [ "${VERSION_CODENAME:-}" = "${UBUNTU_SUITES%% *}" ] ||
        die "bundle is for Ubuntu ${UBUNTU_SUITES%% *}, this system is ${VERSION_CODENAME:-unknown}"

    : "${TSDB_IMAGE:?bundle has no TimescaleDB image; run 1. download/download.ps1 again}"

    log "bundle created $BUNDLE_CREATED, Home Assistant $HA_VERSION, TimescaleDB $TSDB_VERSION"
fi

# --- 0. Wired network fallback ------------------------------------------------
# The PC is usually installed without a network. If netplan has no ethernet config
# at all (e.g. a manual install with "Continue without network"), add DHCP on every
# wired port, so a cable plugged in later just works. Existing config is left alone.
NETPLAN_LAN=/etc/netplan/90-martha-lan.yaml
if command -v netplan >/dev/null 2>&1; then
    ethernets="$(netplan get ethernets 2>/dev/null || true)"
    case "$ethernets" in
    "" | null | "{}")
        log "no wired network configured, adding DHCP on all ethernet ports ($NETPLAN_LAN)"
        (
            umask 077
            cat >"$NETPLAN_LAN" <<'EOF'
# Added by Martha install.sh: DHCP on every wired port, also when no cable was
# connected during installation.
network:
  version: 2
  ethernets:
    martha-lan:
      match:
        name: "e*"
      dhcp4: true
      # Don't block boot waiting for a network that may not be there.
      optional: true
EOF
        )
        # Takes effect now if possible, otherwise at the next boot.
        { netplan generate && networkctl reload; } >/dev/null 2>&1 ||
            log "WARNING: could not activate $NETPLAN_LAN now; it is used after a reboot"
        ;;
    esac
fi

# --- 1. Docker from the local (signed) partial mirror ------------------------
if [ -n "$HOST_ONLY" ]; then
    docker info >/dev/null 2>&1 || die "docker is not running"
else
# apt runs with its own sources, lists and cache in a temp dir, so the system's
# apt configuration is left untouched. apt verifies InRelease against the Ubuntu
# archive keyring and every Packages/.deb hash, exactly as with the online archive.
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/sources.d" "$work/lists/partial" "$work/cache/archives/partial"
cat >"$work/sources.d/martha-offline.sources" <<EOF
Types: deb
URIs: file:$OFFLINE/apt
Suites: $UBUNTU_SUITES
Components: $UBUNTU_COMPONENTS
Signed-By: $KEYRING
EOF
apt_opts=(
    -o "Dir::Etc::SourceList=/dev/null"
    -o "Dir::Etc::SourceParts=$work/sources.d"
    -o "Dir::State::Lists=$work/lists"
    -o "Dir::Cache=$work/cache"
    -o "Acquire::Languages=none"
    -o "Acquire::Check-Valid-Until=false"
    # The partial mirror only has Packages indexes; the system config also asks for
    # command-not-found and AppStream metadata, and the missing CNF files fail update.
    -o "Acquire::IndexTargets::deb::CNF::DefaultEnabled=false"
    -o "Acquire::IndexTargets::deb::DEP-11::DefaultEnabled=false"
    -o "APT::Sandbox::User=root"
    -o "DPkg::Lock::Timeout=600"
)
export DEBIAN_FRONTEND=noninteractive
log "installing $APT_PACKAGES from offline mirror"
apt-get "${apt_opts[@]}" update
# shellcheck disable=SC2086
apt-get "${apt_opts[@]}" install -y --no-install-recommends \
    -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold $APT_PACKAGES

systemctl enable --now docker.service
for _ in $(seq 60); do docker info >/dev/null 2>&1 && break; sleep 1; done
docker info >/dev/null 2>&1 || die "docker daemon did not start"

# avahi-daemon announces <hostname>.local. Keep it off the Docker bridge, otherwise
# it also publishes 172.17.0.1 and clients may pick that unreachable address.
AVAHI_CONF=/etc/avahi/avahi-daemon.conf
if [ -f "$AVAHI_CONF" ]; then
    if grep -q '^#\?deny-interfaces=' "$AVAHI_CONF"; then
        sed -i 's/^#\?deny-interfaces=.*/deny-interfaces=docker0/' "$AVAHI_CONF"
    else
        sed -i 's/^\[server\]$/[server]\ndeny-interfaces=docker0/' "$AVAHI_CONF"
    fi
    systemctl enable avahi-daemon.service
    systemctl restart avahi-daemon.service
fi
fi   # HOST_ONLY

# --- 2. Container images -----------------------------------------------------------
load_image() { # <ref> <oci-layout-dir>
    local ref="$1" dir="$2" out loaded
    if docker image inspect "$ref" >/dev/null 2>&1; then
        log "image $ref already present"
        return
    fi
    log "loading $ref (this takes a few minutes)"
    out="$(tar -C "$dir" -cf - . | docker load)"
    echo "$out"
    if ! docker image inspect "$ref" >/dev/null 2>&1; then
        # Older loaders ignore the OCI name annotation; tag whatever was loaded.
        loaded="$(sed -n -e 's/^Loaded image ID: //p' -e 's/^Loaded image: //p' <<<"$out" | head -n1)"
        [ -n "$loaded" ] || die "docker load did not report an image"
        docker tag "$loaded" "$ref"
    fi
}
if [ -z "$HOST_ONLY" ]; then
    load_image "$HA_IMAGE" "$OFFLINE/images/homeassistant"
    load_image "$TSDB_IMAGE" "$OFFLINE/images/timescaledb"
fi

# --- 3. Compose project ---------------------------------------------------------
COMPOSE=(docker compose -f "$HA_DIR/docker-compose.yml")
CONF="$HA_DIR/config"
# Home Assistant is stopped while its config, Python packages and database change.
# Not with --host-only: that changes nothing Home Assistant reads at startup.
if [ -z "$HOST_ONLY" ] && [ -f "$HA_DIR/docker-compose.yml" ] && [ -f "$HA_DIR/.env" ]; then
    "${COMPOSE[@]}" stop homeassistant >/dev/null 2>&1 || true
fi

install -d -m 0755 "$HA_DIR" "$CONF" "$HA_DIR/postgres"
install -m 0644 "$ROOT/host/docker-compose.yml" "$HA_DIR/docker-compose.yml"
if [ -z "$HOST_ONLY" ]; then
    tz="$(timedatectl show -p Timezone --value 2>/dev/null || echo Etc/UTC)"
    printf 'HA_IMAGE=%s\nTSDB_IMAGE=%s\nTZ=%s\n' "$HA_IMAGE" "$TSDB_IMAGE" "$tz" >"$HA_DIR/.env"
fi

# The database password is generated once and kept in db.env (read by the timescaledb
# container) and in secrets.yaml (read by Home Assistant).
DB_ENV="$HA_DIR/db.env"
if [ ! -s "$DB_ENV" ]; then
    [ -z "$(ls -A "$HA_DIR/postgres")" ] ||
        die "$HA_DIR/postgres holds a database, but $DB_ENV with its password is missing"
    (
        umask 077
        printf 'POSTGRES_PASSWORD=%s\n' "$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')" >"$DB_ENV"
    )
fi
db_pw="$(sed -n 's/^POSTGRES_PASSWORD=//p' "$DB_ENV")"
[ -n "$db_pw" ] || die "no POSTGRES_PASSWORD in $DB_ENV"

# --- 4. TimescaleDB ---------------------------------------------------------------
log "starting TimescaleDB"
"${COMPOSE[@]}" up -d timescaledb
for _ in $(seq 120); do
    [ "$(docker inspect -f '{{.State.Health.Status}}' timescaledb 2>/dev/null)" = healthy ] && break
    sleep 2
done
[ "$(docker inspect -f '{{.State.Health.Status}}' timescaledb 2>/dev/null)" = healthy ] ||
    die "TimescaleDB did not become healthy (docker logs timescaledb)"
# Tables, retention and aggregates for LTSS; idempotent, so applied on every run.
log "applying database schema (host/db/timescale.sql)"
docker exec -i -e PGPASSWORD="$db_pw" -e PGOPTIONS='-c client_min_messages=warning' timescaledb \
    psql -X -q -v ON_ERROR_STOP=1 -h 127.0.0.1 -U homeassistant -d homeassistant \
    <"$ROOT/host/db/timescale.sql" >/dev/null
# Solar panels: prices, helper history and the calculation layer (docs/zonnepanelen.md).
log "applying database schema (host/db/solar.sql)"
docker exec -i -e PGPASSWORD="$db_pw" -e PGOPTIONS='-c client_min_messages=warning' timescaledb \
    psql -X -q -v ON_ERROR_STOP=1 -h 127.0.0.1 -U homeassistant -d homeassistant \
    <"$ROOT/host/db/solar.sql" >/dev/null
# Heating: gas boiler versus heat pump, per minute (docs/warmtepomp.md); after solar.sql,
# whose functions it uses. heat_reference.sql holds the hourly temperatures of the reference year.
for f in heat.sql heat_reference.sql; do
    log "applying database schema (host/db/$f)"
    docker exec -i -e PGPASSWORD="$db_pw" -e PGOPTIONS='-c client_min_messages=warning' timescaledb \
        psql -X -q -v ON_ERROR_STOP=1 -h 127.0.0.1 -U homeassistant -d homeassistant \
        <"$ROOT/host/db/$f" >/dev/null
done

# --- 5. Home Assistant configuration ------------------------------------------------
# A fresh install gets a minimal configuration (no default_config, see C24), written here because HA only
# writes it when configuration.yaml is missing, and it must use PostgreSQL from the start.
if [ ! -f "$CONF/configuration.yaml" ]; then
    log "writing default configuration.yaml"
    cat >"$CONF/configuration.yaml" <<'EOF'
# Only the integrations martha uses. No default_config: it also loads discovery (zeroconf,
# ssdp, dhcp, usb, Bluetooth), cloud, voice, media, sun and go2rtc, which add integrations
# and entities nobody asked for (DESIGN.md, C24). Home Assistant itself always loads the
# frontend, helpers, automations, scripts, person and zone.

# Load frontend themes from the themes folder
frontend:
  themes: !include_dir_merge_named themes

# Energy dashboard (solar panels, P1 meter)
energy:
# History and logbook (history graphs on the dashboards)
history:
logbook:
# Companion app (notifications) and Grott's webhook
mobile_app:
webhook:

automation: !include automations.yaml
script: !include scripts.yaml
scene: !include scenes.yaml

homeassistant:
  packages: !include_dir_named packages
EOF
    for f in automations.yaml scenes.yaml; do [ -e "$CONF/$f" ] || echo '[]' >"$CONF/$f"; done
    [ -e "$CONF/scripts.yaml" ] || : >"$CONF/scripts.yaml"
fi
# Existing configuration: make sure packages/ is loaded.
if ! grep -qE '^[[:space:]]+packages:' "$CONF/configuration.yaml"; then
    if grep -qE '^homeassistant:[[:space:]]*$' "$CONF/configuration.yaml"; then
        sed -i '/^homeassistant:[[:space:]]*$/a\  packages: !include_dir_named packages' "$CONF/configuration.yaml"
    elif grep -q '^homeassistant:' "$CONF/configuration.yaml"; then
        die "add 'packages: !include_dir_named packages' under homeassistant: in $CONF/configuration.yaml and run again"
    else
        printf '\nhomeassistant:\n  packages: !include_dir_named packages\n' >>"$CONF/configuration.yaml"
    fi
fi
install -d -m 0755 "$CONF/packages"
[ -e "$CONF/packages/martha_storage.yaml" ] ||
    install -m 0644 "$ROOT/host/ha/packages/martha_storage.yaml" "$CONF/packages/martha_storage.yaml"

# secrets.yaml: set martha_db_url, leave everything else as it is.
SECRETS="$CONF/secrets.yaml"
db_url="postgresql://homeassistant:$db_pw@127.0.0.1:5432/homeassistant"
[ -e "$SECRETS" ] || : >"$SECRETS"
chmod 0600 "$SECRETS"
if grep -q '^martha_db_url:' "$SECRETS"; then
    sed -i "s|^martha_db_url:.*|martha_db_url: \"$db_url\"|" "$SECRETS"
else
    printf 'martha_db_url: "%s"\n' "$db_url" >>"$SECRETS"
fi

# Our own dashboard cards (power flow, graphs; C25), served as /local/martha/; dashboards.py
# registers them as Lovelace resources.
install -d -m 0755 "$CONF/www/martha"
install -m 0644 "$ROOT/host/ha/www/martha-power-flow.js" \
    "$ROOT/host/ha/www/martha-gas-split.js" "$ROOT/host/ha/www/martha-defaults.js" \
    "$ROOT/host/ha/www/martha-period-graph.js" "$ROOT/host/ha/www/martha-gas-flow.js" \
    "$ROOT/host/ha/www/martha-power-graph.js" "$ROOT/host/ha/www/martha-room-square.js" \
    "$ROOT/host/ha/www/martha-graph-link.js" \
    "$CONF/www/martha/"
# Cards that are gone (dashboards.py drops their resource): the thermostat graph, 2026-12-07.
rm -f "$CONF/www/martha/martha-thermostat-graph.js"

if [ -z "$HOST_ONLY" ]; then
    # LTSS from the bundle (not HACS, which needs internet); always the bundled version.
    rm -rf "$CONF/custom_components/ltss"
    install -d -m 0755 "$CONF/custom_components"
    cp -r "$OFFLINE/custom_components/ltss" "$CONF/custom_components/ltss"

    # LTSS's requirements that the HA image lacks, installed from the bundled wheels with the
    # image's own uv and Python, without network. Rebuilt on every run, so it always matches
    # the Python of the current image. The container gets them via PYTHONPATH.
    log "installing LTSS requirements from wheels ($LTSS_WHEELS)"
    rm -rf "$HA_DIR/pydeps"
    install -d -m 0755 "$HA_DIR/pydeps"
    # shellcheck disable=SC2086
    docker run --rm --network none --entrypoint uv \
        -v "$OFFLINE/wheels:/wheels:ro" -v "$HA_DIR/pydeps:/pydeps" "$HA_IMAGE" \
        pip install --quiet --no-index --find-links /wheels --no-deps --target /pydeps $LTSS_WHEELS
fi

# PostgreSQL only: retire the SQLite database of the recorder, so it is not used again.
for f in "$CONF"/home-assistant_v2.db "$CONF"/home-assistant_v2.db-wal "$CONF"/home-assistant_v2.db-shm; do
    if [ -e "$f" ]; then
        log "recorder now uses PostgreSQL; moving ${f##*/} to ${f##*/}.retired"
        mv -f "$f" "$f.retired"
    fi
done

# --- 6. Start Home Assistant ----------------------------------------------------------
log "starting Home Assistant"
"${COMPOSE[@]}" up -d --remove-orphans

# The recorder creates its tables at startup; an SQLite file means the package with the
# PostgreSQL db_url was not loaded.
log "waiting for the recorder to use PostgreSQL"
recorder_ok=
for _ in $(seq 90); do
    if [ -e "$CONF/home-assistant_v2.db" ]; then
        die "Home Assistant created an SQLite database; check that packages/martha_storage.yaml is loaded"
    fi
    if [ "$(docker exec -e PGPASSWORD="$db_pw" timescaledb psql -X -tA -h 127.0.0.1 -U homeassistant -d homeassistant \
        -c "SELECT to_regclass('public.recorder_runs') IS NOT NULL" 2>/dev/null)" = t ]; then
        recorder_ok=1
        break
    fi
    sleep 2
done
[ -n "$recorder_ok" ] ||
    log "WARNING: no recorder tables in PostgreSQL yet; check: docker logs homeassistant"

# cleanup-legacy and the setup scripts of a deploy use HA's API. With existing recorder tables
# the wait above ends at once, while a recreated container (docker-compose.yml changed) is
# still starting, so also wait until HA answers (python3: always there, unlike curl).
log "waiting for Home Assistant to answer"
ha_ok=
for _ in $(seq 150); do
    if python3 -c 'import urllib.request as u; u.urlopen("http://127.0.0.1:8123/manifest.json", timeout=5)' 2>/dev/null; then
        ha_ok=1
        break
    fi
    sleep 2
done
[ -n "$ha_ok" ] ||
    log "WARNING: Home Assistant does not answer after 5 minutes; check: docker logs homeassistant"

install -d -m 0755 "$STATE_DIR"
install -d -m 0700 "$STATE_DIR/backups"

# --- 7. Backups (martha-ha) and the setup scripts ----------------------------------
install -d -m 0755 /usr/local/lib/martha
install -m 0755 "$ROOT/host/martha_ha.py" /usr/local/lib/martha/martha_ha.py
ln -sf /usr/local/lib/martha/martha_ha.py /usr/local/sbin/martha-ha
# Nightly pg_dump of the database; config backups are made before every deploy.
install -m 0644 "$ROOT/host/martha-backup-db.service" "$ROOT/host/martha-backup-db.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now martha-backup-db.timer
# The dashboards per domain (Elektriciteit, Verwarming, Tapwater), used by the setup scripts.
install -m 0755 "$ROOT/host/ha/dashboards.py" /usr/local/lib/martha/dashboards.py
# P1 meter (DSMR) and its dashboard; run by hand after 'martha-ha token' (see readme.md).
install -m 0755 "$ROOT/host/ha/setup_p1.py" /usr/local/lib/martha/setup_p1.py
# Solar panels (prices, calculations, helpers, dashboard); run by hand after setup_p1.
install -m 0755 "$ROOT/host/ha/setup_solar.py" /usr/local/lib/martha/setup_solar.py
# The simulated home battery as statistics in HA (page Batterij): a service that recomputes
# as soon as a setting changes or an hour starts. Until 2026-11-13 a timer (every 5 minutes).
install -m 0755 "$ROOT/host/ha/battery.py" /usr/local/lib/martha/battery.py
# The model year of the forecast (standard profiles, in the repo: offline, C1).
install -m 0644 "$ROOT/host/ha/battery_profile.csv" /usr/local/lib/martha/battery_profile.csv
if [ -e /etc/systemd/system/martha-battery.timer ]; then
    systemctl disable --now martha-battery.timer || true
    rm -f /etc/systemd/system/martha-battery.timer
fi
install -m 0644 "$ROOT/host/martha-battery.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable martha-battery.service
systemctl restart martha-battery.service
# The simulated hot water tank as statistics in HA (page Boilervat on Tapwater), the same way.
install -m 0755 "$ROOT/host/ha/boiler.py" /usr/local/lib/martha/boiler.py
install -m 0644 "$ROOT/host/martha-boiler.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable martha-boiler.service
systemctl restart martha-boiler.service
install -d -m 0755 /usr/local/lib/martha/solar
install -m 0644 "$ROOT/host/ha/packages/solar.yaml" "$ROOT/host/ha/packages/solar_prices.yaml" \
    "$ROOT/host/ha/packages/solar_growatt.yaml" "$ROOT/host/grott/grott.ini.template" \
    /usr/local/lib/martha/solar/
# Gas boiler versus heat pump (helpers, sensors, dashboard); run by hand after setup_solar.
install -m 0755 "$ROOT/host/ha/setup_heat.py" /usr/local/lib/martha/setup_heat.py
install -d -m 0755 /usr/local/lib/martha/heat
install -m 0644 "$ROOT/host/ha/packages/heat.yaml" /usr/local/lib/martha/heat/
# The Honeywell thermostat through HomeKit and its graph on Verwarming; run by hand with --code.
install -m 0755 "$ROOT/host/ha/setup_thermostat.py" /usr/local/lib/martha/setup_thermostat.py
# Every minute the temperature of every radiator valve, read over Zigbee (a valve only reports a
# change); setup_thermostat shows when each was read last.
install -m 0755 "$ROOT/host/ha/poll_valves.py" /usr/local/lib/martha/poll_valves.py
install -m 0644 "$ROOT/host/martha-valves.service" "$ROOT/host/martha-valves.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now martha-valves.timer
# The boiler on for the radiator valves; setup_thermostat.py fills in the thermostat.
install -d -m 0755 /usr/local/lib/martha/thermostat
install -m 0644 "$ROOT/host/ha/packages/radiators.yaml" /usr/local/lib/martha/thermostat/
# The schedule of the Honeywell, in HA instead of in the thermostat; filled in the same way.
install -m 0644 "$ROOT/host/ha/packages/thermostat_schedule.yaml" /usr/local/lib/martha/thermostat/
# The Zigbee stick through ZHA, with a new network; run by hand (setup_p1 uses its list of sticks).
install -m 0755 "$ROOT/host/ha/setup_zigbee.py" /usr/local/lib/martha/setup_zigbee.py
# Grott (Growatt datalogger, phase 5) from the bundle, plus martha's launchers, extension and
# stand-ins. The services only start once 'setup_solar.py --inverter' wrote /etc/martha/grott.ini.
# With --host-only the Grott of the last full install stays.
if [ -z "$HOST_ONLY" ]; then
    rm -rf /usr/local/lib/martha/grott
    if [ -d "$OFFLINE/grott" ]; then
        install -d -m 0755 /usr/local/lib/martha/grott
        install -m 0644 "$OFFLINE"/grott/*.py /usr/local/lib/martha/grott/
    else
        log "WARNING: no Grott in the bundle (offline/grott); run 1. download/download.ps1 again"
    fi
fi
rm -rf /usr/local/lib/martha/grott-martha
cp -r "$ROOT/host/grott" /usr/local/lib/martha/grott-martha
find /usr/local/lib/martha/grott-martha -name __pycache__ -prune -exec rm -rf {} +
chmod -R u=rwX,go=rX /usr/local/lib/martha/grott-martha
install -m 0644 "$ROOT/host/martha-grott.service" /etc/systemd/system/martha-grott.service
install -m 0644 "$ROOT/host/martha-grottserver.service" /etc/systemd/system/martha-grottserver.service
systemctl daemon-reload
systemctl enable martha-grott.service martha-grottserver.service
systemctl try-restart martha-grottserver.service martha-grott.service

# --- 8. Clean-up: the agent layer, martha-gate and staging were removed on 2026-10-30 --
for unit in martha-gate martha-ha martha-staging-proxy; do
    if [ -e "/etc/systemd/system/$unit.service" ]; then
        log "removing $unit.service"
        systemctl disable --now "$unit.service" || true
        rm -f "/etc/systemd/system/$unit.service"
    fi
done
systemctl daemon-reload
if docker container inspect homeassistant-staging >/dev/null 2>&1; then
    log "removing the staging container"
    docker rm -f homeassistant-staging >/dev/null
fi
if docker network inspect martha-staging >/dev/null 2>&1; then
    docker network rm martha-staging >/dev/null
fi
rm -f /usr/local/lib/martha/martha_gate.py /usr/local/lib/martha/staging_proxy.py \
    /usr/local/lib/martha/martha_gate.yaml /etc/martha/gate.env
rm -rf "$STATE_DIR/staging" "$STATE_DIR/proposals"
if id -u martha-gate >/dev/null 2>&1; then
    log "removing the user martha-gate"
    userdel martha-gate
fi
if getent group martha-gate >/dev/null; then
    groupdel martha-gate
fi
[ ! -f /etc/martha/ha-root.env ] || sed -i '/^NOTIFY_SERVICE=/d' /etc/martha/ha-root.env
# The old config repository (archived into the backups), packages/martha_gate.yaml with its
# secret, and the HA user "Martha gate".
martha-ha cleanup-legacy || log "WARNING: martha-ha cleanup-legacy failed; run install.sh again"

[ -n "$HOST_ONLY" ] || cp "$OFFLINE/bundle.env" "$STATE_DIR/installed"

ip="$(hostname -I 2>/dev/null | awk '{print $1}')"
log "done: Home Assistant $HA_VERSION is starting on http://$(hostname).local:8123 (http://${ip:-<ip-of-this-pc>}:8123)"
log "TimescaleDB $TSDB_VERSION listens on 127.0.0.1:5432 (database and user homeassistant, password in $DB_ENV)"
