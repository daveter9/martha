#!/usr/bin/env bash
# Installs Tailscale on martha and logs it in, so the user's own devices (the Home Assistant app
# on the iPhone) reach Home Assistant from the internet (user's choice, 2026-11-14).
# Exception to C1: this needs internet. It is not part of install.sh or the offline bundle; the
# package comes from Tailscale's signed apt repository.
#   sudo bash host/tailscale.sh
# Idempotent. Logging in prints a URL to open once, with the user's Tailscale account.
set -euo pipefail

BASE=https://pkgs.tailscale.com/stable/ubuntu
KEYRING=/usr/share/keyrings/tailscale-archive-keyring.gpg
LIST=/etc/apt/sources.list.d/tailscale.list

step() { printf '\033[36m==> %s\033[0m\n' "$*"; }
die() { echo "ERROR: $*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run with sudo"
. /etc/os-release

if ! command -v tailscale >/dev/null; then
    step "Tailscale package source ($VERSION_CODENAME)"
    curl -fsSL "$BASE/$VERSION_CODENAME.noarmor.gpg" -o "$KEYRING"
    curl -fsSL "$BASE/$VERSION_CODENAME.tailscale-keyring.list" -o "$LIST"
    step 'Install tailscale'
    # Refresh only Tailscale's list; the other package sources stay as they are.
    apt-get update -o Dir::Etc::sourcelist="$LIST" -o Dir::Etc::sourceparts=- \
        -o APT::Get::List-Cleanup=0
    # No debconf dialogs, and needrestart only lists services instead of restarting them.
    DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l \
        apt-get install -y --no-install-recommends tailscale
fi
systemctl enable --now tailscaled

step 'Log in (open the URL below once)'
# --accept-dns=false: martha keeps its own DNS; it only has to be reachable from the tailnet.
tailscale up --accept-dns=false
tailscale status
