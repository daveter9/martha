#!/usr/bin/env python3
"""Set up the P1 meter (DSMR) in production Home Assistant, with a dashboard of graphs.

Run as root on martha, after onboarding and 'martha-ha token' (it uses the admin token
in /etc/martha/ha-root.env):

    sudo python3 /usr/local/lib/martha/setup_p1.py [--port /dev/serial/by-id/...] [--interval 10]

Idempotent; each run:
  1. makes a backup (martha-ha backup before-p1);
  2. adds the DSMR integration (DSMR 5, serial port) if it is not there yet, on the fixed
     /dev/serial/by-id path of the P1 cable; an entry on a ttyUSB path is moved to that path
     (the numbers can swap between boots now that there is a Zigbee stick too);
  3. sets the update interval (seconds between states written to the recorder and LTSS);
  4. enables every sensor of the meter, including those HA disables by default
     (voltage, current, power per phase, power failures, sags and swells);
  5. writes the dashboards per domain (host/ha/dashboards.py): electricity on
     Elektriciteit, gas on Verwarming.

Storage is not configured here: LTSS stores every sensor.* state, and ltss_1m keeps a
row per minute forever (host/db/timescale.sql).
"""

import argparse
import glob
import json
import os
import sys
import time

sys.path.insert(0, "/usr/local/lib/martha")
import martha_ha as m  # noqa: E402
import dashboards  # noqa: E402
import setup_zigbee  # noqa: E402

DSMR_VERSION = "5"   # Landis+Gyr E360: DSMR 5.0 (1-3:0.2.8(50))
BY_ID = setup_zigbee.BY_ID
ENTRIES_FILE = m.CONFIG + "/.storage/core.config_entries"


def find_port():
    """The fixed path of the P1 cable: the only USB serial adapter in /dev/serial/by-id that
    is not a Zigbee stick. HA's container has /dev/serial from the host (docker-compose.yml)."""
    ports = [p for p in sorted(glob.glob(BY_ID + "/*"))
             if not any(n in os.path.basename(p).lower() for n in setup_zigbee.ZIGBEE)]
    if len(ports) != 1:
        raise m.Error(f"expected one USB serial adapter for the P1 cable, found {len(ports)}; "
                      "pass --port")
    return ports[0]


def by_id(port):
    """The /dev/serial/by-id path of a tty path such as /dev/ttyUSB0 (None if there is none)."""
    if port.startswith(BY_ID + "/"):
        return port
    found = [p for p in sorted(glob.glob(BY_ID + "/*")) if os.path.realpath(p) == port]
    return found[0] if found else None


def dsmr_entry(token):
    entries = m.ha_api("GET", "/api/config/config_entries/entry?domain=dsmr", token)
    return entries[0] if entries else None


def add_integration(token, port):
    m.log(f"adding DSMR integration on {port}, DSMR {DSMR_VERSION}")
    flow = m.ha_api("POST", "/api/config/config_entries/flow", token, {"handler": "dsmr"})
    # Validation reads a telegram from the meter; it gives up after 30 seconds.
    result = m.ha_api("POST", f"/api/config/config_entries/flow/{flow['flow_id']}", token,
                      {"port": port, "dsmr_version": DSMR_VERSION}, timeout=90)
    if result.get("type") != "create_entry":
        raise m.Error(f"DSMR config flow failed: {result.get('errors') or result}")
    return dsmr_entry(token)


def entry_port(entry):
    """The serial port in the entry's data; the REST API does not return an entry's data."""
    with open(ENTRIES_FILE) as f:
        entries = json.load(f)["data"]["entries"]
    return next(e for e in entries if e["entry_id"] == entry["entry_id"])["data"]["port"]


def move_port(entry, port):
    """Point the entry at another serial port. DSMR has no reconfigure step, so this edits
    the entry in .storage while HA is stopped (HA writes that file when it stops)."""
    m.log(f"moving DSMR to {port}")
    m.compose("stop")
    try:
        with open(ENTRIES_FILE) as f:
            data = json.load(f)
        e = next(e for e in data["data"]["entries"] if e["entry_id"] == entry["entry_id"])
        e["data"]["port"] = port
        st = os.stat(ENTRIES_FILE)
        with open(ENTRIES_FILE + ".tmp", "w") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.chown(ENTRIES_FILE + ".tmp", st.st_uid, st.st_gid)
        os.chmod(ENTRIES_FILE + ".tmp", st.st_mode & 0o777)
        os.replace(ENTRIES_FILE + ".tmp", ENTRIES_FILE)
    finally:
        since = time.time()
        m.compose("start")
    ok, msg = m.wait_healthy(since)
    if not ok:
        raise m.Error(f"Home Assistant unhealthy after moving DSMR: {msg}")


def pin_port(entry, wanted=None):
    """Keep the entry on a fixed /dev/serial/by-id path ('wanted' if given)."""
    current = entry_port(entry)
    port = wanted or by_id(current)
    if not port:
        raise m.Error(f"DSMR reads {current}, which has no {BY_ID} path; pass --port")
    if port == current:
        m.log(f"DSMR reads {port}")
        return
    move_port(entry, port)


def set_interval(token, entry, seconds):
    """True when the interval changed. The REST API does not return an entry's options,
    so the current value is read from the form's default."""
    flow = m.ha_api("POST", "/api/config/config_entries/options/flow", token,
                    {"handler": entry["entry_id"]})
    current = {f["name"]: f.get("default") for f in flow.get("data_schema", [])}
    if current.get("time_between_update") == seconds:
        m.ha_api("DELETE", f"/api/config/config_entries/options/flow/{flow['flow_id']}", token)
        m.log(f"update interval already {seconds} s")
        return False
    result = m.ha_api("POST", f"/api/config/config_entries/options/flow/{flow['flow_id']}",
                      token, {"time_between_update": seconds})
    if result.get("type") != "create_entry":
        raise m.Error(f"DSMR options flow failed: {result.get('errors') or result}")
    m.log(f"update interval: {seconds} s")
    return True


def entities(ws, entry, wait=60):
    """Registry entries of the meter. DSMR creates them with the first telegram after
    a (re)load, so wait until they exist."""
    deadline = time.monotonic() + wait
    while True:
        found = [e for e in ws.call("config/entity_registry/list")
                 if e.get("config_entry_id") == entry["entry_id"]]
        if found or time.monotonic() > deadline:
            return found
        time.sleep(2)


def enable_all(ws, entry):
    """True when sensors were enabled."""
    disabled = [e for e in entities(ws, entry) if e.get("disabled_by")]
    for e in disabled:
        ws.call("config/entity_registry/update", entity_id=e["entity_id"], disabled_by=None)
    if disabled:
        m.log(f"enabled {len(disabled)} sensors")
    return bool(disabled)


def restart():
    """Restart HA instead of reloading the entry. An options change and enabling entities
    each schedule a reload; overlapping DSMR reloads leave the old entities registered
    ("unique ID ... already exists"), and those sensors stop updating."""
    since = time.time()
    m.compose("restart")
    ok, msg = m.wait_healthy(since)
    if not ok:
        raise m.Error(f"Home Assistant unhealthy after restart: {msg}")


def by_key(ws, entry):
    """Entity ids by DSMR sensor key: the unique_id is '<serial>_<key>', except for the
    gas meter (M-Bus), whose unique_id is its serial; that one has a translation_key."""
    found = {}
    for e in entities(ws, entry):
        serial, _, key = e["unique_id"].partition("_")
        key = key or e.get("translation_key") or serial
        found[key] = e["entity_id"]
    return found


# Short names on the dashboards (DSMR names every sensor "Electricity Meter ...").
NAMES = {
    "current_electricity_usage": "Verbruik nu",
    "current_electricity_delivery": "Teruglevering nu",
    "electricity_used_tariff_1": "Verbruik dal",
    "electricity_used_tariff_2": "Verbruik normaal",
    "electricity_delivered_tariff_1": "Teruglevering dal",
    "electricity_delivered_tariff_2": "Teruglevering normaal",
    "electricity_active_tariff": "Tarief nu",
    "timestamp": "Laatste meting",
    "gas_meter_reading": "Gas",
    **{f"instantaneous_voltage_l{n}": f"Spanning L{n}" for n in (1, 2, 3)},
    **{f"instantaneous_current_l{n}": f"Stroom L{n}" for n in (1, 2, 3)},
}


def views(ids, use_total=None, use_power=None, import_total=None, costs=False):
    """The P1 pages: Gebruik woning for the dashboard Elektriciteit, Gas for Verwarming. Only
    cards for sensors this meter actually has. 'use_total' is the use of the house from the
    grid and from the panels together (solar_total_use); 'import_total' what came from the grid
    (solar_total_import); 'costs': the solar calculations exist, so the costs of the grid."""
    def named(*keys):
        return [(ids[k], NAMES.get(k)) for k in keys if k in ids]

    used = [(ids[k], n) for k, n in (("electricity_used_tariff_1", "Dal"),
                                     ("electricity_used_tariff_2", "Normaal")) if k in ids]
    gas = named("gas_meter_reading")

    def ents(pairs, colors):
        return [{"entity": e, **({"name": n} if n else {}), "color": c}
                for (e, n), c in zip(pairs, colors)]

    # Gebruik woning and Gas (user's request, 2026-11-11): only the use, with a date picker.
    # The use of the house as one series, grid plus panels (user's request, 2026-11-16: no
    # split here; the split PV/Net is on Zonnepanelen); without the panels the tariffs.
    use = ([{"entity": use_total, "name": "Gebruik", "color": dashboards.COLORS["home"]}]
           if use_total else ents(used, dashboards.COLORS["grid_tariffs"]))
    # The button says Gebruik woning (user's request, 2026-11-16; for a moment Gebruik).
    home = {"type": "sections", "max_columns": 4, "title": "Gebruik woning", "path": "gebruik-woning",
            "icon": "mdi:home-lightning-bolt", "sections": [{"type": "grid", "column_span": 4, "cards": [
                {**c, "grid_options": {"columns": "full"}} for c in dashboards.picked("use", {
                    "type": "statistics-graph", "title": "Gebruik", "entities": use,
                    "stat_types": ["change"], "chart_type": "bar-stack"}, toggle=True)] + ([
                # Under it the gross use as a power line (user's request, 2026-11-13), on the
                # same date picker (heat_home_elec_power, W).
                {"type": "statistics-graph", "title": "Vermogen", "chart_type": "line",
                 "entities": [{"entity": use_power, "name": "Gebruik",
                               "color": dashboards.COLORS["home"]}],
                 # Always per 5 minutes, the smallest period of HA's statistics, whatever the
                 # date picker chose (user's request, 2026-11-16).
                 "stat_types": ["mean"], "period": "5minute", "energy_date_selection": True,
                 "collection_key": dashboards.COLLECTIONS["use"],
                 "grid_options": {"columns": "full"}}] if use_power else [])}]}
    gas_page = {"type": "sections", "max_columns": 4, "title": "Gas", "path": "gas",
                "icon": "mdi:meter-gas", "sections": [{"type": "grid", "column_span": 4, "cards": [
                    {**c, "grid_options": {"columns": "full"}} for c in dashboards.picked("gas", {
                        "type": "statistics-graph", "title": "Gasverbruik",
                        "entities": ents(gas, [dashboards.COLORS["gas"]]),
                        "stat_types": ["change"], "chart_type": "bar"})]}]} if gas else None
    # Net (user's request, 2026-11-17): the details of the grid connection, behind a button on
    # Levering ('parent'). Under one date picker what came from the grid, what that cost and
    # the power from and to the grid per 5 minutes; then the meter itself.
    # setup_solar.views() adds the contract settings.
    # Uit het net as one grey series, no Dal and Normaal (user's request, 2026-11-17): the
    # total from the panels' calculations, else both tariffs, both grey. Naar het net is gone
    # (user's request, 2026-11-17).
    C = dashboards.COLORS
    grid = ([{"entity": import_total, "name": "Uit het net", "color": C["grid"]}] if import_total
            else ents(used, [C["grid"]] * len(used)))
    net_cards = dashboards.picked("grid", {
        "type": "statistics-graph", "title": "Uit het net", "chart_type": "bar-stack",
        "entities": grid, "stat_types": ["change"]})
    # Under it what that cost (user's request, 2026-11-17): kWh x the tariff of each minute,
    # per whole hour (battery.py, martha:grid_cost). Grey as well (user's request, 2026-11-17).
    if costs:
        import battery
        net_cards += dashboards.picked("grid", {
            "type": "statistics-graph", "title": "Kosten", "chart_type": "bar",
            "entities": [{"entity": battery.GRID_COST, "name": "Uit het net", "color": C["grid"]}],
            "stat_types": ["change"]}, picker=False)
    power = [{"entity": ids[k], "name": n, "color": c}
             for k, n, c in (("current_electricity_usage", "Uit het net", C["grid"]),
                             ("current_electricity_delivery", "Naar het net", C["pv_export"]))
             if k in ids]
    if power:
        net_cards += dashboards.picked("grid", {
            "type": "statistics-graph", "title": "Vermogen", "chart_type": "line",
            "entities": power, "stat_types": ["mean"], "period": "5minute"}, picker=False)
    meter = named("electricity_active_tariff", "electricity_used_tariff_1",
                  "electricity_used_tariff_2", "electricity_delivered_tariff_1",
                  "electricity_delivered_tariff_2",
                  *(f"instantaneous_voltage_l{n}" for n in (1, 2, 3)),
                  *(f"instantaneous_current_l{n}" for n in (1, 2, 3)), "timestamp")
    if meter:
        net_cards.append({"type": "entities", "title": "Meter", "entities": [
            {"entity": e, "name": n} for e, n in meter]})
    net = {"type": "sections", "max_columns": 4, "title": "Net", "path": "net",
           "icon": "mdi:transmission-tower", "parent": "levering",
           "sections": [{"type": "grid", "column_span": 4, "cards": [
               {**c, "grid_options": {"columns": "full"}} for c in net_cards]}]}
    return {"electricity": [home, net] if used else [],
            "gas": [gas_page] if gas_page and gas else []}


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--port", help="serial port of the P1 cable (default: the only USB serial "
                   "adapter in /dev/serial/by-id that is not a Zigbee stick)")
    p.add_argument("--interval", type=int, default=10,
                   help="seconds between updates (default 10; the meter sends every second)")
    a = p.parse_args()
    if os.geteuid() != 0:
        raise m.Error("run as root (sudo)")
    token = m.read_env(m.ROOT_ENV).get("HA_TOKEN")
    if not token:
        raise m.Error(f"no HA_TOKEN in {m.ROOT_ENV}; run 'sudo martha-ha token' first")

    m.backup("before-p1")
    entry = dsmr_entry(token)
    if entry:
        m.log(f"DSMR integration already present ({entry['title']})")
        pin_port(entry, a.port)
    else:
        entry = add_integration(token, a.port or find_port())
    ws = m.WebSocket(m.HA_URL, token)
    try:
        changed = enable_all(ws, entry)
    finally:
        ws.close()
    if set_interval(token, entry, a.interval) or changed:
        restart()
    ws = m.WebSocket(m.HA_URL, token)
    try:
        ids = by_key(ws, entry)
        m.log(f"{len(ids)} sensors: " + ", ".join(sorted(ids.values())))
        dashboards.write(ws, token)
    finally:
        ws.close()


if __name__ == "__main__":
    try:
        main()
    except m.Error as e:
        sys.exit(f"setup_p1: {e}")
