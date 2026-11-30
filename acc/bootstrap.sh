#!/usr/bin/env bash
# Runs inside the martha-acc container as root: the acceptance counterpart of a full
# install.sh. Images and LTSS wheels come from the internet here (acc only; production stays
# offline), then the repo's own install.sh --host-only does the rest, as on martha.
set -euo pipefail
REPO=/repo
HA_DIR=/opt/homeassistant
STATE_DIR=/var/lib/martha
log() { echo "[acc] $*"; }

. "$REPO/offline/bundle.env"
install -d -m 0755 "$HA_DIR" "$HA_DIR/config" "$STATE_DIR"
printf 'HA_IMAGE=%s\nTSDB_IMAGE=%s\nTZ=%s\n' "$HA_IMAGE" "$TSDB_IMAGE" "${TZ:-Europe/Amsterdam}" >"$HA_DIR/.env"

log "LTSS $LTSS_VERSION from the repo, its wheels from PyPI"
rm -rf "$HA_DIR/config/custom_components/ltss"
install -d -m 0755 "$HA_DIR/config/custom_components"
cp -r "$REPO/offline/custom_components/ltss" "$HA_DIR/config/custom_components/ltss"
rm -rf "$HA_DIR/pydeps"; install -d -m 0755 "$HA_DIR/pydeps"
# shellcheck disable=SC2086
docker run --rm --entrypoint uv -v "$HA_DIR/pydeps:/pydeps" "$HA_IMAGE" \
    pip install --quiet --no-deps --target /pydeps $LTSS_WHEELS

cp "$REPO/offline/bundle.env" "$STATE_DIR/installed"
log "install.sh --host-only from the repo"
rm -rf /root/martha-deploy && mkdir -p /root/martha-deploy && cp -r "$REPO/host" /root/martha-deploy/
bash /root/martha-deploy/host/install.sh --host-only
