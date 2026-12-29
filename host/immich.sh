#!/usr/bin/env bash
# Runs Immich on martha, to view the iCloud and camera photos together (user's request,
# 2026-12-29; https://immich.app, AGPL). Runs as the user, without sudo (docker group).
#   bash host/immich.sh
# Idempotent. Immich reads ~/photos/icloud (host/icloudpd.sh) and ~/photos/camera, read-only, as
# external libraries of the first user; it scans them for new photos every night, and whenever this
# script runs. Its own data is in ~/immich.
#
# The first run creates that user, admin@martha.local, with a random password in
# ~/immich/admin-password. After signing in, change the password and the address in Immich. From
# then on the script only updates and starts the containers.
#
# Exception to C1: this needs internet, and it is not part of install.sh or the offline bundle.
set -euo pipefail
umask 077

VERSION=v4.0.1
BASE="$HOME/immich"
PHOTOS="$HOME/photos"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

step() { printf '\033[36m==> %s\033[0m\n' "$*"; }
die() { echo "ERROR: $*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || die "run without sudo"
docker info >/dev/null 2>&1 || die "no access to docker"

mkdir -p "$BASE" "$PHOTOS/icloud" "$PHOTOS/camera"
cp "$HERE/immich/docker-compose.yml" "$BASE/docker-compose.yml"
if [ -s "$BASE/.env" ]; then
    db_pw="$(sed -n 's/^DB_PASSWORD=//p' "$BASE/.env")"
else
    db_pw="$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')"
fi
[ -n "$db_pw" ] || die "no DB_PASSWORD in $BASE/.env"
cat >"$BASE/.env" <<EOF
IMMICH_VERSION=$VERSION
PHOTOS=$PHOTOS
TZ=Europe/Amsterdam
DB_USERNAME=postgres
DB_PASSWORD=$db_pw
DB_DATABASE_NAME=immich
EOF

step "Start Immich $VERSION"
docker compose --project-directory "$BASE" up -d
for _ in $(seq 150); do
    curl -fs -o /dev/null http://127.0.0.1:2283/api/server/ping && break
    sleep 2
done
curl -fs -o /dev/null http://127.0.0.1:2283/api/server/ping || die "Immich does not answer; see: docker logs immich_server"

step 'User and photo folders'
python3 - "$BASE/admin-password" <<'EOF'
import json, os, secrets, sys, urllib.error, urllib.request

EMAIL = "admin@martha.local"
LIBRARIES = {"iCloud": "/photos/icloud", "Camera": "/photos/camera"}
password_file = sys.argv[1]
token = None

def api(method, path, body=None):
    req = urllib.request.Request("http://127.0.0.1:2283/api" + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=60) as resp:
        text = resp.read()
    return json.loads(text) if text else None

if not api("GET", "/server/config")["isInitialized"]:
    with open(password_file, "w") as f:
        f.write(secrets.token_urlsafe(12) + "\n")
    api("POST", "/auth/admin-sign-up",
        {"email": EMAIL, "name": "Admin", "password": open(password_file).read().strip()})
    print("    created", EMAIL)

try:
    login = api("POST", "/auth/login",
                {"email": EMAIL, "password": open(password_file).read().strip()})
except (OSError, urllib.error.HTTPError):
    print("    the first password or address was changed: add or scan folders in Immich itself")
    sys.exit()
token = login["accessToken"]
existing = {lib["name"]: lib["id"] for lib in api("GET", "/libraries")}
for name, path in LIBRARIES.items():
    if name not in existing:
        existing[name] = api("POST", "/libraries", {"name": name, "ownerId": login["userId"],
                                                    "importPaths": [path]})["id"]
        print("    added", name, path)
    api("POST", f"/libraries/{existing[name]}/scan")
api("POST", "/auth/logout")
EOF
