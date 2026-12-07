#!/usr/bin/env python3
"""Read the temperature of every radiator valve (ZHA thermostat) once, over HA's websocket.

Run every minute by martha-valves.timer (user's request, 2026-12-07: the temperature of
everything every minute, also when a thermostat is off). A valve itself only reports its
temperature when it changed enough, and HA has no action to read a Zigbee attribute from an
automation; ZHA's websocket command zha/devices/clusters/attributes/value reads it from the
valve, and ZHA takes a new value over in the climate entity at once.

When a valve was read last is in the attributes of sensor.radiator_valves_polled
({climate entity: time}), for Verwarming (setup_thermostat.last_update()). That entity is
set through the REST API: gone after a restart of HA until the next run, a minute later.
Logs only what goes wrong.
"""

import datetime
import sys

sys.path.insert(0, "/usr/local/lib/martha")
import martha_ha as m  # noqa: E402

STATE = "sensor.radiator_valves_polled"
THERMOSTAT = 0x0201            # Zigbee cluster Thermostat
LOCAL_TEMPERATURE = 0x0000     # its attribute local_temperature (0.01 °C)


def read_all(ws):
    """Read every available ZHA thermostat; {climate entity: time} of those read."""
    read = {}
    for device in ws.call("zha/devices"):
        climates = [e["entity_id"] for e in device.get("entities", [])
                    if e["entity_id"].startswith("climate.")]
        if not climates:
            continue
        if not device.get("available"):
            m.log(f"{climates[0]}: unavailable, not read")
            continue
        endpoints = [c["endpoint_id"] for c in ws.call("zha/devices/clusters", ieee=device["ieee"])
                     if c["id"] == THERMOSTAT and c["type"] == "in"]
        if not endpoints:
            continue
        try:
            ws.call("zha/devices/clusters/attributes/value", ieee=device["ieee"],
                    endpoint_id=endpoints[0], cluster_id=THERMOSTAT, cluster_type="in",
                    attribute=LOCAL_TEMPERATURE)
        except m.Error as e:
            m.log(f"{climates[0]}: not read ({e})")
            continue
        now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        for climate in climates:
            read[climate] = now
    return read


def main():
    token = m.read_env(m.ROOT_ENV).get("HA_TOKEN")
    if not token:
        raise m.Error(f"no HA_TOKEN in {m.ROOT_ENV}; run 'sudo martha-ha token' first")
    ws = m.WebSocket(m.HA_URL, token)
    try:
        read = read_all(ws)
    finally:
        ws.close()
    if not read:
        return
    # Keep the time of a valve that could not be read this time.
    try:
        old = m.ha_api("GET", f"/api/states/{STATE}", token).get("attributes", {})
    except Exception:
        old = {}
    times = {k: v for k, v in old.items() if k.startswith("climate.")}
    times.update(read)
    m.ha_api("POST", f"/api/states/{STATE}", token, {
        "state": max(read.values()),
        "attributes": {**times, "friendly_name": "Radiatorkranen uitgelezen",
                       "device_class": "timestamp", "icon": "mdi:radiator"}})


if __name__ == "__main__":
    try:
        main()
    except (m.Error, OSError) as e:
        sys.exit(f"poll_valves: {e}")
