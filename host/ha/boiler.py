#!/usr/bin/env python3
"""The simulated hot water tank (boilervat) as external statistics in HA, for the page Boilervat
on Tapwater (DESIGN.md, *Boilervat*). Run as root on martha:

    sudo python3 /usr/local/lib/martha/boiler.py [--force | --watch]

heat_boiler_recompute() (host/db/heat.sql) simulates the tank minute by minute over heat_1m
with the saved settings (heat_boiler_saved: volume, element power, temperature, standing
loss) and stores whole hours in heat_boiler_1h, from heat_boiler_start() (the first
measurement, 2026-10-08) with an empty tank. This
script puts them in HA (recorder/import_statistics):
  martha:boiler_charge       kWh from the solar surplus into the tank (sum)
  martha:boiler_grid_export  kWh of the surplus still to the grid (sum)
  martha:boiler_from_boiler  kWh heat for hot water from the tank (sum)
  martha:boiler_from_gas     kWh heat for hot water still from the gas boiler (sum)
  martha:boiler_delivered    L hot water from the tank as tap water, at the set temperature (sum)
  martha:boiler_tapwater     L of all hot water in the same measure, for the page Tapwater (sum)
  martha:boiler_level        L hot water at the set temperature in the tank (mean, min, max)
It also writes martha:gas_cost (EUR, sum): the gas of every whole hour times the gas price of
its minutes (heat_1m), for the graph Kosten on the page Gas (user's request, 2026-11-17).
martha-boiler.service runs it with --watch: every 5 seconds it checks whether the button
input_button.boiler_apply (Opslaan en herberekenen) was pressed or a new hour started (state
in /var/lib/martha/boiler.state). A press copies the helpers to heat_boiler_saved; only then
do changed settings count, as on the page Batterij (battery.py). setup_heat.py runs it with
--force.
"""

import argparse
import datetime
import os
import sys
import time

sys.path.insert(0, "/usr/local/lib/martha")
import martha_ha as m  # noqa: E402

STATE = "/var/lib/martha/boiler.state"
WATCH_SECONDS = 5
SOURCE = "martha"
STATS = {   # key: name, unit, unit class
    "charge": ("Boilervat opgewarmd", "kWh", "energy"),
    "grid_export": ("Met boilervat naar het net", "kWh", "energy"),
    "from_boiler": ("Tapwater uit boilervat", "kWh", "energy"),
    "from_gas": ("Tapwater met boilervat uit gas", "kWh", "energy"),
    "delivered": ("Boilervat geleverd als tapwater", "L", "volume"),
    "tapwater": ("Tapwater in liters", "L", "volume"),
    "level": ("Boilervat warm water", "L", "volume"),
}
SUMS = ("charge", "grid_export", "from_boiler", "from_gas", "delivered", "tapwater")
# The helpers input_number.<key> (setup_heat.py creates them): label, unit, min, max, step,
# initial. Saved by the button.
HELPERS = {
    "boiler_volume": ("Boilervat: inhoud", "L", 0, 2000, 10, 100),
    "boiler_power": ("Boilervat: vermogen element", "kW", 0, 20, 0.1, 2),
    "boiler_temp": ("Boilervat: maximale temperatuur", "°C", 20, 95, 1, 60),
    "boiler_loss": ("Boilervat: warmteverlies vol vat per dag", "kWh", 0, 20, 0.1, 1),
}
SETTINGS = tuple(HELPERS)
GAS_COST = f"{SOURCE}:gas_cost"
GAS_SPACE = f"{SOURCE}:gas_space"
GAS_DHW = f"{SOURCE}:gas_dhw"
GAS_SPACE_COST = f"{SOURCE}:gas_space_cost"
GAS_DHW_COST = f"{SOURCE}:gas_dhw_cost"
# Gas statistics per whole hour from heat_1m: id, expression, name, unit, unit class. The split
# into heating and hot water is for the totals next to the titles on Gas and Tapwater (user's
# request, 2026-11-17).
GAS_STATS = ((GAS_COST, "gas * coalesce(p_gas, 0)", "Gaskosten", "EUR", None),
             (GAS_SPACE, "gas_space", "Gas verwarming", "m³", "volume"),
             (GAS_DHW, "gas_dhw", "Gas tapwater", "m³", "volume"),
             (GAS_SPACE_COST, "gas_space * coalesce(p_gas, 0)", "Gaskosten verwarming", "EUR", None),
             (GAS_DHW_COST, "gas_dhw * coalesce(p_gas, 0)", "Gaskosten tapwater", "EUR", None))
BUTTON_ID = "boiler_apply"
BUTTON = f"input_button.{BUTTON_ID}"


def stat_id(key):
    return f"{SOURCE}:boiler_{key}"


def key_now(token):
    """The last press of the button, the saved settings and the current hour: when this
    changes, the series changes."""
    pressed = m.ha_api("GET", f"/api/states/{BUTTON}", token)["state"]
    return pressed + "|" + m.psql(
        "SELECT concat_ws('|', (SELECT string_agg(key || '=' || value, ',' ORDER BY key) "
        "FROM heat_boiler_saved), heat_boiler_start(), date_trunc('hour', now()))").strip()


def save(token, only_if_empty=False):
    """Copy the boiler helpers to heat_boiler_saved."""
    if only_if_empty and m.psql("SELECT count(*) FROM heat_boiler_saved") != "0":
        return
    values = []
    for key in SETTINGS:
        v = m.ha_api("GET", f"/api/states/input_number.{key}", token)["state"]
        values.append(f"('{key}', {float(v)})")
    m.psql("INSERT INTO heat_boiler_saved (key, value) VALUES " + ", ".join(values) +
           " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, saved = now()")
    m.log("boiler: settings saved: " + ", ".join(values))


def import_statistics(ws):
    n = m.psql("SELECT heat_boiler_recompute()").strip()
    # Hours that are no longer simulated must not stay in HA.
    ws.call("recorder/clear_statistics", statistic_ids=[stat_id(k) for k in STATS])
    rows = m.psql("SELECT extract(epoch FROM hour)::bigint, charged, export_after, from_boiler, "
                  "demand - from_boiler, coalesce(delivered_l, 0), coalesce(demand_l, 0), level_mean, "
                  "level_min, level_max "
                  "FROM heat_boiler_1h ORDER BY hour")
    series = {k: [] for k in STATS}
    sums = dict.fromkeys(SUMS, 0.0)
    for line in rows.splitlines():
        t, *vals = line.split("|")
        start = datetime.datetime.fromtimestamp(int(t), datetime.timezone.utc).isoformat()
        for k, v in zip(SUMS, vals[:len(SUMS)]):
            sums[k] += float(v)
            series[k].append({"start": start, "state": round(sums[k], 4), "sum": round(sums[k], 4)})
        mean, lo, hi = (float(v) for v in vals[len(SUMS):])
        series["level"].append({"start": start, "mean": round(mean, 2), "min": round(lo, 2),
                                "max": round(hi, 2)})
    for key, stats in series.items():
        if not stats:
            continue
        name, unit, unit_class = STATS[key]
        is_sum = key in SUMS
        ws.call("recorder/import_statistics", stats=stats, metadata={
            "statistic_id": stat_id(key), "source": SOURCE, "name": name,
            "has_mean": not is_sum, "mean_type": 0 if is_sum else 1, "has_sum": is_sum,
            "unit_of_measurement": unit, "unit_class": unit_class})
    m.log(f"boiler: {n} hours simulated, {sums['charge']:.1f} kWh heated, "
          f"{sums['from_boiler']:.1f} kWh to hot water")
    import_gas_cost(ws)


def import_gas_cost(ws):
    """The gas costs, and the gas and its costs split into heating and hot water, per whole
    hour as statistics (GAS_STATS)."""
    rows = m.psql("SELECT extract(epoch FROM date_trunc('hour', minute))::bigint, "
                  + ", ".join(f"sum({expr})" for _, expr, *_ in GAS_STATS)
                  + " FROM heat_1m WHERE minute < date_trunc('hour', now()) GROUP BY 1 ORDER BY 1")
    series = [[] for _ in GAS_STATS]
    totals = [0.0] * len(GAS_STATS)
    for line in rows.splitlines():
        t, *vals = line.split("|")
        start = datetime.datetime.fromtimestamp(int(t), datetime.timezone.utc).isoformat()
        for i, v in enumerate(vals):
            totals[i] += float(v or 0)
            series[i].append({"start": start, "state": round(totals[i], 4),
                              "sum": round(totals[i], 4)})
    for (stat, _, name, unit, unit_class), stats, total in zip(GAS_STATS, series, totals):
        if stats:
            ws.call("recorder/import_statistics", stats=stats, metadata={
                "statistic_id": stat, "source": SOURCE, "name": name,
                "has_mean": False, "mean_type": 0, "has_sum": True,
                "unit_of_measurement": unit, "unit_class": unit_class})
            m.log(f"{stat}: {len(stats)} hours, {total:.2f} {unit}")


def seen_key():
    try:
        with open(STATE) as f:
            return f.read().strip()
    except FileNotFoundError:
        return None


def run(ws, token, force=False, key=None):
    key = key or key_now(token)
    seen = seen_key()
    if key == seen and not force:
        return
    # A new press of the button (the first field of the key) saves the helpers. Without a
    # saved state (first run) nothing is overwritten; only an empty table is filled.
    pressed = seen is not None and key.split("|", 1)[0] != seen.split("|", 1)[0]
    save(token, only_if_empty=not pressed)
    key = key_now(token)
    import_statistics(ws)
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w") as f:
        f.write(key + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--force", action="store_true", help="recompute even when nothing changed")
    p.add_argument("--watch", action="store_true",
                   help=f"keep running, checking every {WATCH_SECONDS} s (martha-boiler.service)")
    a = p.parse_args()
    if os.geteuid() != 0:
        raise m.Error("run as root (sudo)")
    token = m.read_env(m.ROOT_ENV).get("HA_TOKEN")
    if not token:
        raise m.Error(f"no HA_TOKEN in {m.ROOT_ENV}; run 'sudo martha-ha token' first")
    if a.watch:
        # Only connect to HA when something changed; errors are logged and retried.
        while True:
            try:
                key = key_now(token)
                if key != seen_key():
                    ws = m.WebSocket(m.HA_URL, token)
                    try:
                        run(ws, token, key=key)
                    finally:
                        ws.close()
            except Exception as e:  # noqa: BLE001 (HA restarting, database busy, no helpers yet)
                m.log(f"boiler: {e}; retrying")
                time.sleep(30)
            time.sleep(WATCH_SECONDS)
    ws = m.WebSocket(m.HA_URL, token)
    try:
        run(ws, token, a.force)
    finally:
        ws.close()


if __name__ == "__main__":
    try:
        main()
    except m.Error as e:
        m.log(f"ERROR: {e}")
        sys.exit(1)
