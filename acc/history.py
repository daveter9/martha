#!/usr/bin/env python3
"""Acceptance environment: fill the weeks before the first live reading with history from
the household model (household.py), the way martha would have recorded it.

Runs inside the martha-acc container as root, after up.sh (setup_p1, setup_solar --inverter
and setup_heat done):

    python3 /repo/acc/history.py [--start 2026-10-23]

Default start: the start of the solar investment (input_datetime.solar_start), so every
calculation has data from its first day. Steps:
  1. simulates every minute from the start to the first live reading (T0, kept in
     /var/lib/martha/acc-history.json), with the real weather of those days (Open-Meteo);
  2. writes the raw states to LTSS as Home Assistant would have: the P1 counters, tariff and
     power, the gas meter every 5 minutes, the inverter (unavailable at night) and the
     outdoor temperature. The counters end exactly at their first live reading;
  3. refreshes ltss_1m and ltss_1h over those weeks;
  4. fills missing day-ahead prices before the 31 days Nord Pool gives (EnergyZero);
  5. imports the hourly statistics of those sensors into Home Assistant (the graphs), and
     rewrites the sums of the live hours so they continue;
  6. runs setup_solar.py --inverter (recalculates solar_1m from the start and backfills its
     statistics) and setup_heat.py (gas prices, weather), recalculates heat_1m since the first
     gas data, and backfills the statistics of the heat totals on the dashboards from heat_1m.
Idempotent: a new run replaces the history of the previous one.
"""
import argparse
import csv
import datetime
import io
import json
import os
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, "/usr/local/lib/martha")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import martha_ha as m
import household as hh

MARKER = "/var/lib/martha/acc-history.json"
UTC = datetime.timezone.utc
HOUR = 3600

# Heat totals on the dashboards, by unique_id: their heat_1m expression.
HEAT_TOTALS = {
    "heat_total_heat": "q_space + q_dhw",
    "heat_total_gas_dhw": "gas_dhw",
    "heat_total_gas_space": "gas_space",
    "heat_total_wp_kwh": "wp_kwh",
}


def iso(ts):
    return datetime.datetime.fromtimestamp(ts, UTC).isoformat()


def roles():
    out = {}
    for table in ("solar_entity", "heat_entity"):
        for line in m.psql(f"SELECT role, entity_id FROM {table}").splitlines():
            role, entity = line.split("|")
            out[role] = entity
    need = ("import_low", "import_normal", "export_low", "export_normal", "tariff",
            "export_power", "pv_power", "pv_total", "gas", "elec_power", "outdoor_temp")
    missing = [r for r in need if r not in out]
    if missing:
        raise m.Error(f"roles missing ({', '.join(missing)}); run up.sh first")
    return out


def first_live(entity, t0):
    """The first numeric state at or after T0."""
    v = m.psql(f"SELECT state FROM ltss WHERE entity_id = '{entity}' AND time >= to_timestamp({t0}) "
               "AND ltss_numeric(state) IS NOT NULL ORDER BY time LIMIT 1")
    if not v:
        raise m.Error(f"no live reading of {entity} yet")
    return float(v)


def attributes(entity):
    return m.psql(f"SELECT attributes FROM ltss WHERE entity_id = '{entity}' "
                  "AND attributes IS NOT NULL ORDER BY time DESC LIMIT 1") or "{}"


def simulate(start, t0, weather):
    """Minute by minute from start to T0."""
    house = hh.Household(weather, room=18.0, seed=start)
    out = []
    for ts in range(start, t0 // 60 * 60, 60):
        out.append((ts, house.step(ts)))
    return out


def build_rows(sim, r, t0):
    """The LTSS rows per role, and the minute series for the statistics."""
    n = len(sim)
    imp_l, imp_n, exp_l, exp_n, gas, pv = ([0.0] * n for _ in range(6))
    for i, (_, s) in enumerate(sim):
        net = s["use_kw"] - s["pv_kw"]
        imp, exp = max(net, 0.0) / 60, max(-net, 0.0) / 60
        (imp_l if s["low"] else imp_n)[i] = imp
        (exp_l if s["low"] else exp_n)[i] = exp
        gas[i] = s["gas_m3h"] / 60
        pv[i] = s["pv_kw"] / 60

    def counter(deltas, end_value):
        """Readings after each minute, ending at the first live reading."""
        total, acc, out = sum(deltas), 0.0, []
        for d in deltas:
            acc += d
            out.append(end_value - (total - acc))
        return out

    series = {
        "import_low": counter(imp_l, first_live(r["import_low"], t0)),
        "import_normal": counter(imp_n, first_live(r["import_normal"], t0)),
        "export_low": counter(exp_l, first_live(r["export_low"], t0)),
        "export_normal": counter(exp_n, first_live(r["export_normal"], t0)),
        "gas": counter(gas, first_live(r["gas"], t0)),
        "pv_total": counter(pv, first_live(r["pv_total"], t0)),
        "elec_power": [max(s["use_kw"] - s["pv_kw"], 0.0) for _, s in sim],
        "export_power": [max(s["pv_kw"] - s["use_kw"], 0.0) for _, s in sim],
        "pv_power": [s["pv_kw"] * 1000 if s["pv_kw"] > 0.005 else None for _, s in sim],
        "outdoor_temp": [s["outdoor"] for _, s in sim],
    }

    rows = {k: [] for k in list(series) + ["tariff"]}
    last = {}

    def put(role, ts, state):
        if last.get(role) != state:
            rows[role].append((ts, state))
            last[role] = state

    for i, (ts, s) in enumerate(sim):
        t = ts + 30 + (i % 7)            # the telegram somewhere in the minute
        for role in ("import_low", "import_normal", "export_low", "export_normal"):
            put(role, t, f"{series[role][i]:.3f}")
        put("tariff", t, "low" if s["low"] else "normal")
        put("elec_power", t, f"{series['elec_power'][i]:.3f}")
        put("export_power", t, f"{series['export_power'][i]:.3f}")
        if ts % 300 == 0:                # the gas meter reports every 5 minutes
            put("gas", ts + 10, f"{series['gas'][i]:.3f}")
        if ts % 1800 == 0:               # the weather entity updates about every half hour
            put("outdoor_temp", ts + 45, f"{series['outdoor_temp'][i]:.1f}")
        w = series["pv_power"][i]
        if w is None:
            put("pv_power", t, "unavailable")
            put("pv_total", t, "unavailable")
        else:
            put("pv_power", t, f"{w:.1f}")
            put("pv_total", t, f"{series['pv_total'][i]:.1f}")
    return rows, series


def write_ltss(rows, r, start, t0):
    entities = {r[k]: k for k in rows}
    buf = io.StringIO()
    w = csv.writer(buf)
    count = 0
    for entity, role in entities.items():
        attrs = attributes(entity)
        for ts, state in rows[role]:
            w.writerow([iso(ts), entity, state, attrs])
            count += 1
    # The previous history out and the new one in, in one transaction.
    delete = ("DELETE FROM ltss WHERE entity_id IN (" + ", ".join(f"'{e}'" for e in entities) +
              f") AND time >= to_timestamp({start}) AND time < to_timestamp({t0})")
    res = m.db_exec(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "--single-transaction", "-c", delete, "-c",
                     "COPY ltss (time, entity_id, state, attributes) FROM STDIN WITH (FORMAT csv)"],
                    input=buf.getvalue(), text=True, capture_output=True)
    if res.returncode != 0:
        raise m.Error(f"COPY into ltss failed: {res.stderr.strip()}")
    m.log(f"ltss: {count} states from {iso(start)} to {iso(t0)}")
    for view in ("ltss_1m", "ltss_1h"):
        res = m.db_exec(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-c",
                         f"CALL refresh_continuous_aggregate('{view}', to_timestamp({start}), "
                         f"to_timestamp({t0}) + INTERVAL '1 hour')"], text=True, capture_output=True)
        if res.returncode != 0:
            raise m.Error(f"refresh {view} failed: {res.stderr.strip()}")
    m.log("ltss_1m and ltss_1h refreshed")


def fill_prices(start):
    """Hourly day-ahead prices (EnergyZero, EUR/kWh excl. VAT) for local days without any."""
    days = m.psql(
        "SELECT d::date FROM generate_series(to_timestamp(%d)::date, now()::date, INTERVAL '1 day') d "
        "WHERE NOT EXISTS (SELECT 1 FROM energy_price p WHERE p.area = 'NL' "
        "AND p.start >= d::date::timestamp AT TIME ZONE 'Europe/Amsterdam' "
        "AND p.start < (d::date + 1)::timestamp AT TIME ZONE 'Europe/Amsterdam')" % start).split()
    if not days:
        return
    lo = datetime.datetime.fromisoformat(days[0]).astimezone(UTC)
    hi = datetime.datetime.fromisoformat(days[-1]).astimezone(UTC) + datetime.timedelta(days=1)
    url = ("https://api.energyzero.nl/v1/energyprices?interval=4&usageType=1&inclBtw=false"
           f"&fromDate={lo:%Y-%m-%dT%H:%M:%S.000Z}&tillDate={hi:%Y-%m-%dT%H:%M:%S.000Z}")
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            prices = json.load(resp)["Prices"]
    except (OSError, ValueError, KeyError) as e:
        m.log(f"WARNING: no day-ahead prices from EnergyZero ({e})")
        return
    want = set(days)
    values = []
    for p in prices:
        t = datetime.datetime.fromisoformat(p["readingDate"].replace("Z", "+00:00"))
        if t.astimezone().date().isoformat() in want:
            values.append(f"('NL', '{t.isoformat()}', '{(t + datetime.timedelta(hours=1)).isoformat()}', "
                          f"{float(p['price']) * 1000})")
    if values:
        m.psql("INSERT INTO energy_price (area, start, end_time, price_eur_mwh) VALUES "
               + ", ".join(values) + " ON CONFLICT DO NOTHING")
    m.log(f"day-ahead prices: {len(values)} hours for {', '.join(days)} (EnergyZero)")


def metadata(ws, entity):
    md = ws.call("recorder/get_statistics_metadata", statistic_ids=[entity])
    return md[0] if md else None


def existing(ws, entity, start):
    rows = ws.call("recorder/statistics_during_period", statistic_ids=[entity],
                   start_time=iso(start), period="hour",
                   types=["state", "sum", "mean", "min", "max"]).get(entity, [])
    return {r["start"] // 1000: r for r in rows}


def import_stats(ws, entity, md, stats, has_sum):
    ws.call("recorder/import_statistics", stats=stats, metadata={
        "statistic_id": entity, "source": md["source"], "name": md.get("name"),
        "has_mean": not has_sum, "mean_type": 0 if has_sum else (md.get("mean_type") or 1),
        "has_sum": has_sum, "unit_of_measurement": md["statistics_unit_of_measurement"],
        "unit_class": md.get("unit_class")})


def statistics(ws, sim, series, r, start, t0):
    """Hourly statistics of the raw sensors: before T0 from the simulation, from T0 on HA's own
    rows with their sums continued."""
    t0_hour = t0 // HOUR * HOUR
    by_hour = {}
    for i, (ts, _) in enumerate(sim):
        by_hour.setdefault(ts // HOUR * HOUR, []).append(i)
    hours = sorted(h for h in by_hour if h < t0_hour)
    for role in ("import_low", "import_normal", "export_low", "export_normal", "gas", "pv_total"):
        entity, values = r[role], series[role]
        md = metadata(ws, entity)
        if not md:
            continue
        base = values[0] - (values[1] - values[0] if len(values) > 1 else 0)
        stats = [{"start": iso(h), "state": round(values[by_hour[h][-1]], 3),
                  "sum": round(values[by_hour[h][-1]] - base, 3)} for h in hours]
        for h, row in sorted(existing(ws, entity, t0_hour).items()):
            if row.get("state") is not None:
                stats.append({"start": iso(h), "state": row["state"], "sum": round(row["state"] - base, 3)})
        import_stats(ws, entity, md, stats, True)
        m.log(f"statistics {entity}: {len(stats)} hours")
    for role in ("elec_power", "export_power", "pv_power", "outdoor_temp"):
        entity = r[role]
        md = metadata(ws, entity)
        if not md:
            continue
        scale = 1.0
        if role in ("elec_power", "export_power") and md["statistics_unit_of_measurement"] == "W":
            scale = 1000.0
        stats = []
        for h in hours:
            v = [series[role][i] * scale for i in by_hour[h] if series[role][i] is not None]
            if v:
                stats.append({"start": iso(h), "mean": round(sum(v) / len(v), 3),
                              "min": round(min(v), 3), "max": round(max(v), 3)})
        if stats:
            import_stats(ws, entity, md, stats, False)
            m.log(f"statistics {entity}: {len(stats)} hours")


def heat_statistics(ws):
    """Like setup_solar's backfill_statistics, for the heat totals on the dashboards."""
    reg = {e["unique_id"]: e["entity_id"] for e in ws.call("config/entity_registry/list")
           if e.get("platform") == "sql"}
    now = time.time()
    for uid, expr in HEAT_TOTALS.items():
        entity = reg.get(uid)
        md = metadata(ws, entity) if entity else None
        if not md:
            continue
        rows = m.psql(f"SELECT extract(epoch FROM date_trunc('hour', minute))::bigint, sum({expr}) "
                      "FROM heat_1m GROUP BY 1 ORDER BY 1")
        hours, total = [], 0.0
        for line in rows.splitlines():
            t, v = line.split("|")
            total += float(v or 0)
            hours.append((int(t), total))
        if not hours:
            continue
        have = existing(ws, entity, hours[0][0])
        stats = [{"start": iso(h), "state": have[h]["state"] if h in have and have[h].get("state") is not None
                  else round(c, 3), "sum": round(c, 3)}
                 for h, c in hours if h + HOUR <= now or h in have]
        import_stats(ws, entity, md, stats, True)
        m.log(f"statistics {entity}: {len(stats)} hours from heat_1m")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--start", help="first day (default: the start of the solar investment)")
    a = p.parse_args()
    token = m.read_env(m.ROOT_ENV).get("HA_TOKEN")
    if not token:
        raise m.Error(f"no HA_TOKEN in {m.ROOT_ENV}; run up.sh first")
    r = roles()

    try:
        with open(MARKER) as f:
            t0 = json.load(f)["t0"]
    except (OSError, ValueError, KeyError):
        t0 = int(float(m.psql(f"SELECT extract(epoch FROM min(time)) FROM ltss WHERE entity_id = '{r['import_normal']}'")))
        with open(MARKER, "w") as f:
            json.dump({"t0": t0}, f)
    if a.start:
        start = int(datetime.datetime.fromisoformat(a.start).timestamp())
    else:
        v = m.psql("SELECT extract(epoch FROM solar_start())::bigint")
        start = int(v) if v else t0 - 31 * 86400
    m.log(f"history from {iso(start)} to the first live reading {iso(t0)}")

    weather = hh.Weather()
    weather.refresh(past_days=min(92, int((time.time() - start) / 86400) + 2))
    sim = simulate(start, t0, weather)
    days = len(sim) / 1440
    tot = lambda k: sum(s[k] for _, s in sim) / 60
    m.log(f"simulated {days:.1f} days: use {tot('use_kw'):.0f} kWh, pv {tot('pv_kw'):.0f} kWh, "
          f"gas {tot('gas_m3h'):.1f} m3 (heating {tot('gas_space_m3h'):.1f}, hot water {tot('gas_dhw_m3h'):.1f})")

    rows, series = build_rows(sim, r, t0)
    write_ltss(rows, r, start, t0)
    fill_prices(start)

    ws = m.WebSocket(m.HA_URL, token)
    try:
        statistics(ws, sim, series, r, start, t0)
    finally:
        ws.close()

    # setup_solar backfills its statistics from solar_1m before it recalculates: calculate first.
    n = m.psql("SELECT solar_recompute(solar_start(), now())")
    m.log(f"solar: recalculated {n} minutes since the start")
    for script in (["setup_solar.py", "--inverter"], ["setup_heat.py"]):
        m.log("running " + " ".join(script))
        subprocess.run([sys.executable, f"/usr/local/lib/martha/{script[0]}", *script[1:]], check=True)

    # heat_job only continues from its previous run: recalculate the whole history.
    n = m.psql("SELECT heat_recompute(heat_first(), now())")
    m.psql("SELECT heat_results()")
    m.log(f"heat: recalculated {n} minutes since the first gas data")

    ws = m.WebSocket(m.HA_URL, token)
    try:
        heat_statistics(ws)
    finally:
        ws.close()
    m.log("history done")


if __name__ == "__main__":
    try:
        main()
    except m.Error as e:
        sys.exit(f"history: {e}")
