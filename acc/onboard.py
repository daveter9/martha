#!/usr/bin/env python3
"""Acceptance environment: onboard the fresh Home Assistant (owner account, Dutch, NL/EUR) and
write the admin token 'martha-root' to /etc/martha/ha-root.env, as 'martha-ha token' does on
martha. Runs inside the martha-acc container as root; idempotent."""
import json, os, secrets, sys, time, urllib.error
sys.path.insert(0, "/usr/local/lib/martha")
import martha_ha as m

URL = m.HA_URL
LOGIN = "/etc/martha/acc-login.json"

for _ in range(120):
    try:
        status = m.ha_api("GET", "/api/onboarding", url=URL)
        break
    except urllib.error.HTTPError:   # onboarding finished: the view is gone
        status = [{"step": s, "done": True} for s in ("user", "core_config", "analytics", "integration")]
        break
    except (urllib.error.URLError, OSError):
        time.sleep(2)
else:
    sys.exit("Home Assistant did not answer")

done = {s["step"] for s in status if s["done"]}
cred = json.load(open(LOGIN)) if os.path.exists(LOGIN) else None
client_id = URL + "/"
if "user" not in done:
    cred = {"username": "david", "password": secrets.token_urlsafe(12)}
    res = m.ha_api("POST", "/api/onboarding/users", url=URL, body={
        "client_id": client_id, "name": "David", "language": "nl", **cred})
    tokens = m.ha_api("POST", "/auth/token", url=URL, form=True, body={
        "grant_type": "authorization_code", "code": res["auth_code"], "client_id": client_id})
    access = tokens["access_token"]
    os.makedirs("/etc/martha", exist_ok=True)
    fd = os.open(LOGIN, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(cred, f)
    m.log("created owner account")
else:
    access = m.ha_login(URL, cred["username"], cred["password"])

ws = m.WebSocket(URL, access)
try:
    ws.call("config/core/update", country="NL", currency="EUR", language="nl",
            time_zone="Europe/Amsterdam", unit_system="metric",
            latitude=52.09, longitude=5.12, elevation=5)
finally:
    ws.close()
for step, body in (("core_config", {}), ("analytics", {}),
                   ("integration", {"client_id": client_id, "redirect_uri": client_id})):
    if step not in done:
        m.ha_api("POST", f"/api/onboarding/{step}", access, body=body)
m.log("onboarding complete")

root_token = m.long_lived_token(URL, access, "martha-root")
m.write_env(m.ROOT_ENV, {"HA_TOKEN": root_token})
m.log(f"token 'martha-root' in {m.ROOT_ENV}")

# The public preview URL is a tunnel that connects from this host and adds X-Forwarded-For.
# Since 2026.9 the HTTP settings live in .storage/http (no longer YAML): set them as pending,
# which restarts HA, then promote them to stable.
ws = m.WebSocket(URL, root_token)
try:
    cfg = ws.call("http/config")
    stable = {k: v for k, v in cfg["stable"].items()
              if k not in ("created_at", "error", "error_message")}
    if not stable.get("use_x_forwarded_for"):
        stable.update(use_x_forwarded_for=True, trusted_proxies=["127.0.0.1", "::1"])
        ws.call("http/config/configure", config=stable)
        m.log("HTTP: trusting the local reverse proxy; restarting")
        need_promote = True
    else:
        need_promote = False
finally:
    ws.close()
if need_promote:
    time.sleep(10)
    m.wait_healthy(time.time())
    ws = m.WebSocket(URL, root_token)
    try:
        ws.call("http/config/promote")
    finally:
        ws.close()
    m.log("HTTP config promoted")

# As on martha (DESIGN.md, C24): without the integrations of the onboarding, the Map
# dashboard, the default areas and the example blueprints (empty folders with .keep, otherwise
# HA puts them back).
ws = m.WebSocket(URL, root_token)
try:
    for domain in ("shopping_list", "radio_browser", "google_translate"):
        for e in m.ha_api("GET", f"/api/config/config_entries/entry?domain={domain}", root_token) or []:
            m.ha_api("DELETE", f"/api/config/config_entries/entry/{e['entry_id']}", root_token)
            m.log(f"removed integration {domain}")
    for d in ws.call("lovelace/dashboards/list"):
        if d["url_path"] == "map":
            ws.call("lovelace/dashboards/delete", dashboard_id=d["id"])
            m.log("removed the Map dashboard")
    for a in ws.call("config/area_registry/list"):
        if a["area_id"] in ("woonkamer", "keuken", "slaapkamer", "living_room", "kitchen", "bedroom"):
            ws.call("config/area_registry/delete", area_id=a["area_id"])
            m.log(f"removed area {a['name']}")
finally:
    ws.close()
import shutil
for kind in ("automation", "script", "template"):
    d = os.path.join(m.CONFIG, "blueprints", kind, "homeassistant")
    if os.path.isdir(d) and os.listdir(d) != [".keep"]:
        shutil.rmtree(d)
        os.makedirs(d)
        open(os.path.join(d, ".keep"), "w").close()
        m.log(f"removed the example blueprints in blueprints/{kind}")
