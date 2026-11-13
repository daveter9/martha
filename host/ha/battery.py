#!/usr/bin/env python3
"""The simulated home battery as external statistics in HA, for the page Batterij on
Elektriciteit (DESIGN.md, *Batterij*). Run as root on martha:

    sudo python3 /usr/local/lib/martha/battery.py [--force | --watch]

solar_battery_recompute() (host/db/solar.sql) simulates the battery minute by minute over
solar_1m with the current helpers (capacity, power, efficiency) and stores whole hours in
solar_battery_1h, from solar_battery_start() (2026-11-11). This script puts them in HA (recorder/import_statistics):
  martha:battery_charge     kWh charged (sum)
  martha:battery_discharge  kWh discharged (sum)
  martha:battery_level      charge level in kWh (mean, min, max)
  martha:battery_grid_import  kWh still from the grid with the battery (sum)
  martha:battery_grid_export  kWh still to the grid with the battery (sum)
martha-battery.service runs it with --watch: every 5 seconds it checks whether a setting
changed or a new hour started (state in /var/lib/martha/battery.state), and only then
recomputes (under a second), so a change of a helper shows at once (user's request,
2026-11-13; the trigger solar_capture puts helper changes in solar_setting immediately).
setup_solar.py runs it with --force.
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


def stat_id(key):
    return f"{SOURCE}:battery_{key}"


def key_now():
    """The settings and the current hour: when this changes, the series changes."""
    return m.psql("SELECT concat_ws('|', solar_setting_now('battery_capacity'), "
                  "solar_setting_now('battery_power'), solar_setting_now('battery_efficiency'), "
                  "solar_battery_start(), date_trunc('hour', now()))").strip()


def import_statistics(ws):
    n = m.psql("SELECT solar_battery_recompute()").strip()
    # Hours that are no longer simulated (an earlier start) must not stay in HA.
    ws.call("recorder/clear_statistics", statistic_ids=[stat_id(k) for k in STATS])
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
    sum_c, sum_d = sums["charge"], sums["discharge"]
    m.log(f"battery: {n} hours simulated, {sum_c:.1f} kWh charged, {sum_d:.1f} kWh discharged")


def seen_key():
    try:
        with open(STATE) as f:
            return f.read().strip()
    except FileNotFoundError:
        return None


def run(ws, force=False, key=None):
    key = key or key_now()
    if key == seen_key() and not force:
        return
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
                key = key_now()
                if key != seen_key():
                    ws = m.WebSocket(m.HA_URL, token)
                    try:
                        run(ws, key=key)
                    finally:
                        ws.close()
            except Exception as e:  # noqa: BLE001 (HA restarting, database busy)
                m.log(f"battery: {e}; retrying")
                time.sleep(30)
            time.sleep(WATCH_SECONDS)
    ws = m.WebSocket(m.HA_URL, token)
    try:
        run(ws, a.force)
    finally:
        ws.close()


if __name__ == "__main__":
    try:
        main()
    except m.Error as e:
        m.log(f"ERROR: {e}")
        sys.exit(1)
