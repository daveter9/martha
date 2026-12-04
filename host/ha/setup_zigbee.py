#!/usr/bin/env python3
"""Connect the Zigbee stick (SONOFF Dongle Lite MG21: EFR32MG21, EmberZNet firmware) to Home
Assistant through the built-in integration ZHA (Zigbee Home Automation), with a new network.

Run as root on martha, after 'martha-ha token':

    sudo python3 /usr/local/lib/martha/setup_zigbee.py [--port /dev/serial/by-id/...]

Idempotent; each run:
  1. makes a backup (martha-ha backup before-zigbee);
  2. adds ZHA on the stick's fixed /dev/serial/by-id path if there is no ZHA entry yet. ZHA
     detects the radio type (EZSP) and forms a new network: it picks the channel, the PAN ID
     and the network key itself. They live in the stick and in zigbee.db in the config dir,
     which every config backup copies;
  3. drops what the USB discovery of ZHA's dependency 'usb' found (the same stick).
Nothing else: no devices, dashboards or automations (DESIGN.md, C24). Devices are paired in
HA under Instellingen > Apparaten en diensten > Zigbee Home Automation > Apparaat toevoegen.
"""

import argparse
import glob
import os
import sys
import time
import urllib.error

sys.path.insert(0, "/usr/local/lib/martha")
import martha_ha as m  # noqa: E402

DOMAIN = "zha"
BY_ID = "/dev/serial/by-id"
# How Zigbee sticks name themselves in /dev/serial/by-id; setup_p1 skips these for the P1 cable.
ZIGBEE = ("zigbee", "sonoff", "dongle", "conbee", "skyconnect", "zbt")
# For when ZHA's probe does not recognise the stick: the SONOFF Dongle Lite MG21 runs
# EmberZNet (EZSP) at 115200 baud with software flow control.
MANUAL = {"baudrate": 115200, "flow_control": "software"}


def find_port():
    """The fixed path of the only Zigbee stick; HA's container has /dev/serial from the host
    (docker-compose.yml)."""
    ports = [p for p in sorted(glob.glob(BY_ID + "/*"))
             if any(n in os.path.basename(p).lower() for n in ZIGBEE)]
    if len(ports) != 1:
        raise m.Error(f"expected one Zigbee stick in {BY_ID}, found {len(ports)}; pass --port")
    return ports[0]


def entries(token):
    return m.ha_api("GET", f"/api/config/config_entries/entry?domain={DOMAIN}", token) or []


def add(token, port):
    """Run the config flow: the serial port, ZHA's probe of the radio type, then the
    recommended setup (a new network)."""
    m.log(f"adding ZHA on {port} (loads ZHA and its dependency usb)")
    step = m.ha_api("POST", "/api/config/config_entries/flow", token, {"handler": DOMAIN}, timeout=120)
    flow_id = step["flow_id"]
    url = f"/api/config/config_entries/flow/{flow_id}"

    def post(body, timeout=60):
        return m.ha_api("POST", url, token, body, timeout=timeout)

    for _ in range(20):
        kind, name = step.get("type"), step.get("step_id")
        if kind == "create_entry":
            m.log(f"added: {(step.get('result') or {}).get('title') or 'Zigbee Home Automation'}")
            return
        if kind == "abort":
            raise m.Error(f"ZHA config flow aborted: {step.get('reason')} "
                          f"{step.get('description_placeholders') or ''}".strip())
        if kind == "form" and step.get("errors"):
            m.ha_api("DELETE", url, token)
            raise m.Error(f"ZHA config flow failed at {name}: {step['errors']}")
        if kind == "progress":
            # Forming the network (an energy scan for the quietest channel) takes a while;
            # HA finishes the flow itself when it is done, after which it no longer exists.
            time.sleep(5)
            try:
                step = m.ha_api("GET", url, token, timeout=60)
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                if not entries(token):
                    raise m.Error("the ZHA config flow ended without an entry; see docker logs "
                                  "homeassistant") from None
                m.log("added: Zigbee Home Automation")
                return
        elif name == "choose_serial_port":
            m.log("probing the radio type")
            step = post({"path": port}, timeout=180)
        elif name == "manual_pick_radio_type":
            m.log("ZHA did not recognise the stick; trying EZSP by hand")
            options = next(f for f in step["data_schema"] if f["name"] == "radio_type")["options"]
            if isinstance(options, dict):
                options = list(options)
            options = [o[0] if isinstance(o, (list, tuple)) else o for o in options]
            ezsp = [o for o in options if str(o).startswith("EZSP")]
            if not ezsp:
                raise m.Error(f"no EZSP among the radio types {options}")
            step = post({"radio_type": ezsp[0]})
        elif name == "manual_port_config":
            step = post({"path": port, **MANUAL}, timeout=120)
        elif name == "verify_radio":
            step = post({})
        elif kind == "menu" and name == "choose_setup_strategy":
            m.log("forming a new Zigbee network")
            step = post({"next_step_id": "setup_strategy_recommended"}, timeout=120)
        else:
            m.ha_api("DELETE", url, token)
            raise m.Error(f"unexpected step in the ZHA config flow: {kind} {name}")
    raise m.Error("the ZHA config flow did not finish")


def drop_discovery(ws, token):
    """The 'usb' integration (a dependency of ZHA) reports the stick as discovered while ZHA
    was not set up yet; that leftover flow would stay under Ontdekt until a restart. Only the
    websocket lists the flows in progress (not started by a user)."""
    for f in ws.call("config_entries/flow/progress"):
        if f.get("handler") == DOMAIN:
            m.ha_api("DELETE", f"/api/config/config_entries/flow/{f['flow_id']}", token)
            m.log(f"dropped the {f.get('context', {}).get('source')} discovery of the stick")


def wait_loaded(token, wait=120):
    deadline = time.monotonic() + wait
    while True:
        found = entries(token)
        state = found[0].get("state") if found else None
        if state == "loaded" or time.monotonic() > deadline:
            return state
        time.sleep(3)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--port", help=f"path of the stick (default: the only Zigbee stick in {BY_ID})")
    a = p.parse_args()
    if os.geteuid() != 0:
        raise m.Error("run as root (sudo)")
    token = m.read_env(m.ROOT_ENV).get("HA_TOKEN")
    if not token:
        raise m.Error(f"no HA_TOKEN in {m.ROOT_ENV}; run 'sudo martha-ha token' first")

    m.backup("before-zigbee")
    if entries(token):
        m.log("ZHA already set up")
    else:
        add(token, a.port or find_port())
    state = wait_loaded(token)
    if state != "loaded":
        raise m.Error(f"ZHA is {state}; see docker logs homeassistant")
    ws = m.WebSocket(m.HA_URL, token)
    try:
        drop_discovery(ws, token)
        net = ws.call("zha/network/settings")
    finally:
        ws.close()
    info = net["settings"]["network_info"]
    # Not the network key: that stays out of logs.
    m.log(f"ZHA loaded: {net['radio_type']} on {net['device']['path']}, channel "
          f"{info['channel']}, PAN ID {info['pan_id']}")


if __name__ == "__main__":
    try:
        main()
    except m.Error as e:
        sys.exit(f"setup_zigbee: {e}")
