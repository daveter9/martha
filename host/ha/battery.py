#!/usr/bin/env python3
"""The simulated home battery as external statistics in HA, for the page Batterij on
Elektriciteit (DESIGN.md, *Batterij*). Run as root on martha:

    sudo python3 /usr/local/lib/martha/battery.py [--force | --watch]

solar_battery_recompute() (host/db/solar.sql) simulates the battery minute by minute over
solar_1m with the saved settings (solar_battery_saved: capacity, power, charge and discharge
efficiency) and stores whole hours in
solar_battery_1h, from solar_battery_start() (2026-11-11). This script puts them in HA (recorder/import_statistics):
  martha:battery_charge     kWh charged (sum)
  martha:battery_discharge  kWh discharged (sum)
  martha:battery_level      charge level in kWh (mean, min, max)
  martha:battery_grid_import  kWh still from the grid with the battery (sum)
  martha:battery_grid_export  kWh still to the grid with the battery (sum)
  martha:battery_grid_import_cost  EUR of what still comes from the grid (sum)
  martha:battery_wear  EUR of wear: purchase price / cycles per full cycle charged (sum)
  martha:battery_discharge_value  EUR the discharged kWh would have cost from the grid (sum)
  martha:battery_net_saving  EUR yield: discharge_value - the feed-in given up (sum)
  martha:battery_result  EUR net profit: yield - wear (sum)
  martha:battery_cycle_charge, _discharge  the part of a full cycle per hour (sum, cycli)
Next to the title of Levering met batterij: Net with grid_import_cost, Batterij with
discharge_value (user's request, 2026-11-17); the wear is written but not shown.
It also writes martha:grid_cost (EUR, sum): what the power from the grid cost per whole hour
(cost_import in solar_1m: kWh x the tariff of each minute), for the graph Kosten on the page
Net (user's request, 2026-11-17), and martha:pv_saving (EUR, sum): what the power from the panels
used in the house would have cost from the grid (saving_self), for the totals next to the title
of Levering.
martha-battery.service runs it with --watch: every 5 seconds it checks whether the button
input_button.solar_battery_apply (Opslaan en herberekenen) was pressed or a new hour started
(state in /var/lib/martha/battery.state). A press copies the helpers to solar_battery_saved;
only then do changed settings count (user's request, 2026-11-14; before, every helper change
counted at once). Recomputing takes under a second. setup_solar.py runs it with --force.
"""

import argparse
import datetime
import os
import sys
import time

sys.path.insert(0, "/usr/local/lib/martha")
import martha_ha as m  # noqa: E402

STATE = "/var/lib/martha/battery.state"
WATCH_SECONDS = 5
SOURCE = "martha"
STATS = {
    "charge": ("Batterij geladen", "kWh"),
    "discharge": ("Batterij ontladen", "kWh"),
    "level": ("Batterij lading", "kWh"),
    "grid_import": ("Met batterij uit het net", "kWh"),
    "grid_export": ("Met batterij naar het net", "kWh"),
}
SUMS = ("charge", "discharge", "grid_import", "grid_export")
# Euros per hour from solar_battery_1h: key, column, name.
EUROS = (("grid_import_cost", "import_after_value", "Met batterij kosten uit het net"),
         ("wear", "wear", "Batterij afschrijving"),
         # What the discharged kWh would have cost from the grid: the saving next to Batterij
         # on Levering met batterij (user's request, 2026-11-17; before, the wear).
         ("discharge_value", "discharged_value", "Batterij bespaard"),
         # For the graph Kosten en opbrengst on Investering (user's request, 2026-11-17): the
         # yield = the net saving (what the discharged kWh would have cost from the grid minus
         # the feed-in compensation given up by charging), the result = yield - wear.
         ("net_saving", "discharged_value - charged_value", "Batterij opbrengst"),
         ("result", "discharged_value - charged_value - wear", "Batterij netto winst"))
# Helper keys (input_number.solar_<key>) saved by the button.
SETTINGS = ("battery_capacity", "battery_power", "battery_charge_efficiency",
            "battery_discharge_efficiency", "battery_price", "battery_cycles")
# The financial ones, on the page Investering instead of Instellingen (user's request,
# 2026-11-17).
MONEY = ("battery_price", "battery_cycles")
GRID_COST = "martha:grid_cost"
PV_SAVING = "martha:pv_saving"
PV_REVENUE = "martha:pv_revenue"
# Euro statistics per whole hour from solar_1m: id, column, name.
COSTS = ((GRID_COST, "cost_import", "Kosten stroom uit het net"),
         (PV_SAVING, "saving_self", "Waarde stroom uit pv"),
         # What the feed-in earned (netted at the full price in 2026), for Zonnepanelen.
         (PV_REVENUE, "revenue_export", "Vergoeding teruglevering"))
# The part of a full cycle used per hour, charging and discharging apart, for the graph Cycli
# per uur on Lading (user's request, 2026-11-17): a full cycle is the capacity in and the
# capacity out, so each kWh counts for 1 / (2 x capacity). The kWh in the battery itself, as
# the sensor Batterij cycli: charging after its loss, discharging before its loss; stacked they
# add up to the same number of cycles. key, expression over solar_battery_1h, name.
_CAP2 = "nullif(2 * solar_battery_setting('battery_capacity', 0), 0)"
CYCLES = (("cycle_charge", "charged * solar_battery_setting('battery_charge_efficiency', 95) / 100 / "
           + _CAP2, "Batterij cyclus opladen"),
          ("cycle_discharge", "discharged / greatest(solar_battery_setting("
           "'battery_discharge_efficiency', 95) / 100, 0.01) / " + _CAP2,
           "Batterij cyclus ontladen"))
BUTTON_ID = "solar_battery_apply"
BUTTON = f"input_button.{BUTTON_ID}"


def stat_id(key):
    return f"{SOURCE}:battery_{key}"


def key_now(token):
    """The last press of the button, the saved settings and the current hour: when this
    changes, the series changes."""
    pressed = m.ha_api("GET", f"/api/states/{BUTTON}", token)["state"]
    return pressed + "|" + m.psql(
        "SELECT concat_ws('|', (SELECT string_agg(key || '=' || value, ',' ORDER BY key) "
        "FROM solar_battery_saved), solar_battery_start(), date_trunc('hour', now()))").strip()


def save(token, only_if_empty=False):
    """Copy the battery helpers to solar_battery_saved. only_if_empty: only the settings not
    saved yet (a new setting gets its helper's value without the button)."""
    keys = SETTINGS
    if only_if_empty:
        have = set(m.psql("SELECT key FROM solar_battery_saved").split())
        keys = [k for k in SETTINGS if k not in have]
        if not keys:
            return
    values = []
    for key in keys:
        v = m.ha_api("GET", f"/api/states/input_number.solar_{key}", token)["state"]
        values.append(f"('{key}', {float(v)})")
    m.psql("INSERT INTO solar_battery_saved (key, value) VALUES " + ", ".join(values) +
           " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, saved = now()")
    m.log("battery: settings saved: " + ", ".join(values))


def import_statistics(ws):
    n = m.psql("SELECT solar_battery_recompute()").strip()
    # Hours that are no longer simulated (an earlier start) must not stay in HA.
    ws.call("recorder/clear_statistics",
            statistic_ids=[stat_id(k) for k in STATS] + [stat_id(k) for k, _, _ in EUROS + CYCLES])
    rows = m.psql("SELECT extract(epoch FROM hour)::bigint, charged, discharged, "
                  "coalesce(import_after, 0), coalesce(export_after, 0), level_mean, level_min, "
                  "level_max FROM solar_battery_1h ORDER BY hour")
    series = {k: [] for k in STATS}
    sums = dict.fromkeys(SUMS, 0.0)
    for line in rows.splitlines():
        t, *vals = line.split("|")
        start = datetime.datetime.fromtimestamp(int(t), datetime.timezone.utc).isoformat()
        for k, v in zip(SUMS, vals[:4]):
            sums[k] += float(v)
            series[k].append({"start": start, "state": round(sums[k], 4), "sum": round(sums[k], 4)})
        mean, lo, hi = (float(v) for v in vals[4:])
        series["level"].append({"start": start, "mean": round(mean, 4), "min": round(lo, 4),
                                "max": round(hi, 4)})
    for key, stats in series.items():
        if not stats:
            continue
        name, unit = STATS[key]
        is_sum = key in SUMS
        ws.call("recorder/import_statistics", stats=stats, metadata={
            "statistic_id": stat_id(key), "source": SOURCE, "name": name,
            "has_mean": not is_sum, "mean_type": 0 if is_sum else 1, "has_sum": is_sum,
            "unit_of_measurement": unit, "unit_class": "energy"})
    for key, column, name in EUROS:
        import_euros(ws, stat_id(key), column, name)
    for key, column, name in CYCLES:
        import_euros(ws, stat_id(key), column, name, unit="cycli", digits=6)
    sum_c, sum_d = sums["charge"], sums["discharge"]
    m.log(f"battery: {n} hours simulated, {sum_c:.1f} kWh charged, {sum_d:.1f} kWh discharged")
    for stat, column, name in COSTS:
        import_costs(ws, stat, column, name)


def import_euros(ws, stat, column, name, unit="EUR", digits=4):
    """A column of solar_battery_1h as a statistic, in euros unless 'unit' says otherwise."""
    rows = m.psql(f"SELECT extract(epoch FROM hour)::bigint, coalesce({column}, 0) "
                  "FROM solar_battery_1h ORDER BY hour")  # column: a column or an expression
    stats, total = [], 0.0
    for line in rows.splitlines():
        t, v = line.split("|")
        total += float(v)
        start = datetime.datetime.fromtimestamp(int(t), datetime.timezone.utc).isoformat()
        stats.append({"start": start, "state": round(total, digits), "sum": round(total, digits)})
    if stats:
        ws.call("recorder/import_statistics", stats=stats, metadata={
            "statistic_id": stat, "source": SOURCE, "name": name,
            "has_mean": False, "mean_type": 0, "has_sum": True,
            "unit_of_measurement": unit, "unit_class": None})
        m.log(f"{stat}: {len(stats)} hours, {total:.2f} {unit}")


def import_costs(ws, stat, column, name):
    """A euro column of solar_1m per whole hour as a statistic."""
    rows = m.psql("SELECT extract(epoch FROM date_trunc('hour', minute))::bigint, "
                  f"sum(coalesce({column}, 0)) FROM solar_1m "
                  "WHERE minute < date_trunc('hour', now()) GROUP BY 1 ORDER BY 1")
    stats, total = [], 0.0
    for line in rows.splitlines():
        t, v = line.split("|")
        total += float(v)
        start = datetime.datetime.fromtimestamp(int(t), datetime.timezone.utc).isoformat()
        stats.append({"start": start, "state": round(total, 4), "sum": round(total, 4)})
    if stats:
        ws.call("recorder/import_statistics", stats=stats, metadata={
            "statistic_id": stat, "source": SOURCE, "name": name,
            "has_mean": False, "mean_type": 0, "has_sum": True,
            "unit_of_measurement": "EUR", "unit_class": None})
        m.log(f"{stat}: {len(stats)} hours, {total:.2f} EUR")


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
                   help=f"keep running, checking every {WATCH_SECONDS} s (martha-battery.service)")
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
            except Exception as e:  # noqa: BLE001 (HA restarting, database busy)
                m.log(f"battery: {e}; retrying")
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
