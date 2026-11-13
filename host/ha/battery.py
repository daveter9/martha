#!/usr/bin/env python3
"""The simulated home battery as external statistics in HA, for the page Batterij on
Elektriciteit (DESIGN.md, *Batterij*). Run as root on martha:

    sudo python3 /usr/local/lib/martha/battery.py [--force]

solar_battery_recompute() (host/db/solar.sql) simulates the battery minute by minute over
solar_1m with the current helpers (capacity, power, efficiency) and stores whole hours in
solar_battery_1h. This script puts them in HA (recorder/import_statistics):
  martha:battery_charge     kWh charged (sum)
  martha:battery_discharge  kWh discharged (sum)
  martha:battery_level      charge level in kWh (mean, min, max)
martha-battery.timer runs it every 5 minutes; it only recomputes when a setting changed or a
new hour started (state in /var/lib/martha/battery.state). setup_solar.py runs it with --force.
"""

import argparse
import datetime
import os
import sys

sys.path.insert(0, "/usr/local/lib/martha")
import martha_ha as m  # noqa: E402

STATE = "/var/lib/martha/battery.state"
SOURCE = "martha"
STATS = {
    "charge": ("Batterij geladen", "kWh"),
    "discharge": ("Batterij ontladen", "kWh"),
    "level": ("Batterij lading", "kWh"),
}


def stat_id(key):
    return f"{SOURCE}:battery_{key}"


def key_now():
    """The settings and the current hour: when this changes, the series changes."""
    return m.psql("SELECT concat_ws('|', solar_setting_now('battery_capacity'), "
                  "solar_setting_now('battery_power'), solar_setting_now('battery_efficiency'), "
                  "solar_start(), date_trunc('hour', now()))").strip()


def import_statistics(ws):
    n = m.psql("SELECT solar_battery_recompute()").strip()
    rows = m.psql("SELECT extract(epoch FROM hour)::bigint, charged, discharged, level_mean, "
                  "level_min, level_max FROM solar_battery_1h ORDER BY hour")
    charge, discharge, level = [], [], []
    sum_c = sum_d = 0.0
    for line in rows.splitlines():
        t, c, d, mean, lo, hi = line.split("|")
        start = datetime.datetime.fromtimestamp(int(t), datetime.timezone.utc).isoformat()
        sum_c += float(c)
        sum_d += float(d)
        charge.append({"start": start, "state": round(sum_c, 4), "sum": round(sum_c, 4)})
        discharge.append({"start": start, "state": round(sum_d, 4), "sum": round(sum_d, 4)})
        level.append({"start": start, "mean": round(float(mean), 4),
                      "min": round(float(lo), 4), "max": round(float(hi), 4)})
    for key, stats in (("charge", charge), ("discharge", discharge), ("level", level)):
        if not stats:
            continue
        name, unit = STATS[key]
        is_sum = key != "level"
        ws.call("recorder/import_statistics", stats=stats, metadata={
            "statistic_id": stat_id(key), "source": SOURCE, "name": name,
            "has_mean": not is_sum, "mean_type": 0 if is_sum else 1, "has_sum": is_sum,
            "unit_of_measurement": unit, "unit_class": "energy"})
    m.log(f"battery: {n} hours simulated, {sum_c:.1f} kWh charged, {sum_d:.1f} kWh discharged")


def run(ws, force=False):
    key = key_now()
    try:
        with open(STATE) as f:
            seen = f.read().strip()
    except FileNotFoundError:
        seen = None
    if key == seen and not force:
        return
    import_statistics(ws)
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w") as f:
        f.write(key + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--force", action="store_true", help="recompute even when nothing changed")
    a = p.parse_args()
    if os.geteuid() != 0:
        raise m.Error("run as root (sudo)")
    token = m.read_env(m.ROOT_ENV).get("HA_TOKEN")
    if not token:
        raise m.Error(f"no HA_TOKEN in {m.ROOT_ENV}; run 'sudo martha-ha token' first")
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
