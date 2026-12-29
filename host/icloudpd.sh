#!/usr/bin/env bash
# Downloads iCloud photos to martha with icloudpd (user's request, 2026-12-28;
# https://github.com/icloud-photos-downloader/icloud_photos_downloader, MIT). It copies:
# nothing is deleted or changed in iCloud. Runs as the user, without sudo.
#   bash host/icloudpd.sh APPLE-ID [personal|shared] [icloudpd options]
#   bash host/icloudpd.sh APPLE-ID personal --recent 20    a test: the 20 newest
#   bash host/icloudpd.sh APPLE-ID shared                  the whole shared library
# Any number of accounts: each has its own session, and its own folder in ~/photos/icloud/APPLE-ID:
# personal or shared (Immich shows them, host/immich.sh). Of a shared library, one member is enough.
#
# Signing in (the first time, and when Apple ends the session, about every two months): open the
# page it prints, on a device in the tailnet, and enter the password and the 2FA code. The
# password is not stored; the session is, in ~/icloudpd/cookies. On the iPhone, Settings >
# [name] > iCloud > Access iCloud Data on the Web must be on. An account with Advanced Data
# Protection also needs the option --adp-web-access (not tested); without ADP that option waits
# for an approval that never comes.
#
# Exception to C1: this needs internet, and it is not part of install.sh or the offline bundle.
set -euo pipefail
umask 077

VERSION=1.37.0
SHA256=e8b1b6fca1fe3c61d0ceacfc92c0af078cffce292c3a1f221f59d3eda964d5c6   # linux-amd64
URL=https://github.com/icloud-photos-downloader/icloud_photos_downloader/releases/download
BASE="$HOME/icloudpd"
PHOTOS="$HOME/photos/icloud"
BIN="$BASE/icloudpd-$VERSION"

step() { printf '\033[36m==> %s\033[0m\n' "$*"; }
die() { echo "ERROR: $*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || die "run without sudo"
[[ "${1:-}" == ?*@?* && "$1" != */* ]] || die "usage: icloudpd.sh APPLE-ID [personal|shared] [icloudpd options]"
account="${1,,}"; shift
library=personal
case "${1:-}" in personal | shared) library="$1"; shift ;; esac

mkdir -p "$BASE/cookies"
if [ ! -x "$BIN" ]; then
    step "Download icloudpd $VERSION"
    curl -fsSL "$URL/v$VERSION/icloudpd-$VERSION-linux-amd64" -o "$BIN.part"
    echo "$SHA256  $BIN.part" | sha256sum -c --quiet || die "wrong checksum: $BIN.part"
    chmod 700 "$BIN.part"
    mv "$BIN.part" "$BIN"
fi

# The page for the password and the code has no login of its own: on the Tailscale address only.
host="$(tailscale ip -4)" || die "no Tailscale address (host/tailscale.sh)"
run() {
    "$BIN" --username "$account" --cookie-directory "$BASE/cookies" --no-progress-bar \
        --log-level info --password-provider webui --mfa-provider webui --webui-host "$host" "$@"
}

name=PrimarySync
if [ "$library" = shared ]; then
    step "Look up the shared library; sign in, when asked, on http://$host:8080"
    libraries="$(run --list-libraries)" || die "signing in failed: $libraries"
    name="$(grep -o '^SharedSync-[0-9A-Za-z-]*$' <<<"$libraries" | head -n 1)" \
        || die "$account has no shared library"
fi

step "Download the $library library to $PHOTOS/$account/$library"
echo "    sign in, when asked, on http://$host:8080"
mkdir -p "$PHOTOS/$account/$library"
run --library "$name" --directory "$PHOTOS/$account/$library" "$@"
