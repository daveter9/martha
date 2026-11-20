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
  martha:battery_grid_power_without, _grid_power  W from the grid per minute without and with
      the battery (mean, min, max of the minutes of the hour)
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
The strategy (input_select.solar_battery_strategy: FIFO or Shaving, the buttons on the page
Batterij; user's request, 2026-11-20) counts at once: a change is saved as battery_strategy
(0 or 1) and recomputed without the button.
"""

import argparse
import datetime
import os
import sys
import time
import urllib.error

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
            "battery_discharge_efficiency", "battery_price", "battery_cycles",
            "battery_lifetime", "battery_shaving_power", "battery_shaving_fifo_from",
            "battery_shaving_fifo_to")
# The financial ones, on the page Investering instead of Instellingen (user's request,
# 2026-11-17).
MONEY = ("battery_price", "battery_cycles", "battery_lifetime")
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
# The settings of Shaving, in a card of their own on Instellingen (user's request, 2026-11-20).
SHAVING = ("battery_shaving_power", "battery_shaving_fifo_from", "battery_shaving_fifo_to")
# W from the grid, of the minutes of each hour, without and with the battery, for the graph
# Piekvermogen uit het net on Batterij (user's request, 2026-11-20: how Shaving damps it).
# key, column prefix in solar_battery_1h (_mean, _min, _max), name.
POWER = (("grid_power_without", "grid_w", "Zonder batterij vermogen uit het net"),
         ("grid_power", "grid_after_w", "Met batterij vermogen uit het net"))
BUTTON_ID = "solar_battery_apply"
BUTTON = f"input_button.{BUTTON_ID}"
# The strategy (user's request, 2026-11-20): an option of this select, saved as its index.
STRATEGY_ID = "solar_battery_strategy"
STRATEGY = f"input_select.{STRATEGY_ID}"
STRATEGIES = ("FIFO", "Shaving")


def stat_id(key):
    return f"{SOURCE}:battery_{key}"


def strategy(token):
    """The chosen strategy (FIFO without the helper, before setup_solar.py made it)."""
    try:
        s = m.ha_api("GET", f"/api/states/{STRATEGY}", token)["state"]
    except urllib.error.HTTPError:
        return STRATEGIES[0]
    return s if s in STRATEGIES else STRATEGIES[0]


def key_now(token):
    """The last press of the button, the saved settings, the current hour and the chosen
    strategy: when this changes, the series changes."""
    pressed = m.ha_api("GET", f"/api/states/{BUTTON}", token)["state"]
    return pressed + "|" + m.psql(
        "SELECT concat_ws('|', (SELECT string_agg(key || '=' || value, ',' ORDER BY key) "
        "FROM solar_battery_saved), solar_battery_start(), date_trunc('hour', now()))").strip() + (
        "|" + strategy(token))


def save_strategy(token):
    """The chosen strategy counts at once, without the button."""
    value = STRATEGIES.index(strategy(token))
    m.psql("INSERT INTO solar_battery_saved (key, value) VALUES ('battery_strategy', "
           f"{value}) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, saved = now() "
           "WHERE solar_battery_saved.value IS DISTINCT FROM EXCLUDED.value")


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
            statistic_ids=[stat_id(k) for k in STATS]
            + [stat_id(k) for k, _, _ in EUROS + CYCLES + POWER])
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
    for key, column, name in POWER:
        import_power(ws, stat_id(key), column, name)
    sum_c, sum_d = sums["charge"], sums["discharge"]
    m.log(f"battery: {n} hours simulated, {sum_c:.1f} kWh charged, {sum_d:.1f} kWh discharged")
    try:
        forecast()
    except Exception as e:  # noqa: BLE001 (the forecast must not stop the statistics)
        m.log(f"battery: no forecast: {e}")
    for stat, column, name in COSTS:
        import_costs(ws, stat, column, name)


# --- Forecast over the lifetime (user's request, 2026-11-19) ---------------------------------
# A model year per hour: the standard use profile of a household and the generation of 1 kWp
# in De Bilt (battery_profile.csv, see its header), each scaled to a year with what was
# measured since the battery start: the measured use and generation divided by the share of
# the profile in those same hours. The battery is simulated over that year per hour with the
# saved settings and today's prices. What the simulation on the real minutes discharged since
# the start, divided by what the model year discharged in the same hours, is the factor of
# reality versus the profile; it scales the model year. Over the lifetime: years = the
# lifetime, or fewer when the cycles run out first; prices grow per year (growth_import,
# growth_feed_in). DESIGN.md, *Prognose*.
PROFILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "battery_profile.csv")
FORECAST_KEY = "battery_forecast"
MONTHS = ("jan", "feb", "mrt", "apr", "mei", "jun", "jul", "aug", "sep", "okt", "nov", "dec")


def setting(key, default):
    v = m.psql(f"SELECT solar_setting_now('{key}')").strip()
    return float(v) if v else default


def nl(v, d=2):
    return f"{v:,.{d}f}".replace(",", " ").replace(".", ",").replace(" ", ".")


def forecast():
    rows = []
    with open(PROFILE) as f:
        for line in f:
            if line[0].isdigit():
                mo, da, ho, u, p = line.split(",")
                rows.append(((int(mo), int(da), int(ho)), float(u), float(p)))
    # The measured hours since the battery start (whole hours), keyed as the profile (UTC).
    measured = {}
    for line in m.psql(
            "SELECT extract(month FROM h), extract(day FROM h), extract(hour FROM h), u, p, "
            "coalesce(b.discharged, 0) FROM (SELECT date_trunc('hour', minute) AT TIME ZONE 'UTC' "
            "AS h, date_trunc('hour', minute) AS hour, sum(coalesce(use_total, 0)) AS u, "
            "sum(coalesce(pv, 0)) AS p FROM solar_1m WHERE minute >= solar_battery_start() "
            "AND minute < date_trunc('hour', now()) GROUP BY 1, 2) s "
            "LEFT JOIN solar_battery_1h b ON b.hour = s.hour").splitlines():
        mo, da, ho, u, p, d = line.split("|")
        measured[(int(float(mo)), int(float(da)), int(float(ho)))] = (float(u), float(p), float(d))
    profile = {k: (u, p) for k, u, p in rows}
    keys = [k for k in measured if k in profile]
    share_u = sum(profile[k][0] for k in keys)
    share_p = sum(profile[k][1] for k in keys)
    if not keys or share_u <= 0 or share_p <= 0:
        raise m.Error("not enough measured hours")
    use_year = sum(measured[k][0] for k in keys) / share_u
    pv_year = sum(measured[k][1] for k in keys) / share_p

    cap = float(m.psql("SELECT solar_battery_setting('battery_capacity', 0)"))
    power = float(m.psql("SELECT solar_battery_setting('battery_power', 0)"))
    eta_c = max(min(float(m.psql("SELECT solar_battery_setting('battery_charge_efficiency', 95)"))
                    / 100, 1), 0.01)
    eta_d = max(min(float(m.psql("SELECT solar_battery_setting('battery_discharge_efficiency', 95)"))
                    / 100, 1), 0.01)
    price = float(m.psql("SELECT solar_battery_setting('battery_price', 2500)"))
    n_cycles = max(float(m.psql("SELECT solar_battery_setting('battery_cycles', 6000)")), 1)
    life = max(float(m.psql("SELECT solar_battery_setting('battery_lifetime', 15)")), 1)
    shaving = float(m.psql("SELECT solar_battery_setting('battery_strategy', 0)"))
    p_low, p_normal = setting("import_low", 0), setting("import_normal", 0)
    p_out = setting("feed_in", 0) - setting("feed_in_cost", 0)
    g_in, g_out = setting("growth_import", 0) / 100, setting("growth_feed_in", 0) / 100

    # One model year, twice so the charge level at 1 January is that of 31 December.
    import zoneinfo
    tz = zoneinfo.ZoneInfo("Europe/Amsterdam")
    soc = 0.0
    per_hour = {}
    for run in (0, 1):
        for k, u_frac, p_frac in rows:
            u, p = use_year * u_frac, pv_year * p_frac
            c = min(max(p - u, 0), power, (cap - soc) / eta_c) if cap > 0 else 0
            soc += c * eta_c
            d = min(max(u - p, 0), power, soc * eta_d)
            soc -= d / eta_d
            if run:
                # Dal: weekdays 23-7 and the weekend, on the calendar of the profile (2026).
                t = datetime.datetime(2026, k[0], k[1], k[2], tzinfo=datetime.timezone.utc)
                lt = t.astimezone(tz)
                low = lt.weekday() >= 5 or lt.hour >= 23 or lt.hour < 7
                per_hour[k] = (u, p, c, d, d * (p_low if low else p_normal), c * p_out)
    model_d = sum(per_hour[k][3] for k in keys)
    real_d = sum(measured[k][2] for k in keys)
    factor = real_d / model_d if model_d > 0.01 else 1.0
    year = [sum(v[i] for v in per_hour.values()) for i in range(6)]
    avoided, lost = year[4] * factor, year[5] * factor
    cycles_year = factor * (year[2] * eta_c + year[3] / eta_d) / (2 * cap) if cap > 0 else 0
    years = min(life, n_cycles / cycles_year) if cycles_year > 0 else life
    total, y = 0.0, 0
    while y < years:
        part = min(1, years - y)
        total += part * (avoided * (1 + g_in) ** y - lost * (1 + g_out) ** y)
        y += 1
    first = m.psql("SELECT to_char(solar_battery_start() AT TIME ZONE 'Europe/Amsterdam', "
                   "'FMDD-FMMM-YYYY')").strip()
    days = len(keys) / 24

    md = ["**Gemeten versus het profiel**", "",
          f"Gemeten sinds {first}: {nl(days, 1)} dagen. Gebruik en opwek van het profiel "
          "zijn geschaald naar de meting; de batterij niet.", "",
          "<table><tr><th></th><th align=\"right\">Gemeten</th>"
          "<th align=\"right\">Profiel</th></tr>",
          f"<tr><td>Gebruik</td><td align=\"right\">{nl(sum(measured[k][0] for k in keys), 1)} kWh</td>"
          f"<td align=\"right\">{nl(use_year * share_u, 1)} kWh</td></tr>",
          f"<tr><td>Opwek</td><td align=\"right\">{nl(sum(measured[k][1] for k in keys), 1)} kWh</td>"
          f"<td align=\"right\">{nl(pv_year * share_p, 1)} kWh</td></tr>",
          f"<tr><td>Uit de batterij</td><td align=\"right\">{nl(real_d, 1)} kWh</td>"
          f"<td align=\"right\">{nl(model_d, 1)} kWh</td></tr></table>", "",
          f"De batterij levert nu **{nl(factor, 2)}×** wat het profiel voorspelt"
          + (" (het profiel voorspelt nog niets, dus 1×)." if model_d <= 0.01 else "."), "",
          "**Een jaar**", "",
          "<table><tr><th></th><th align=\"right\">Gebruik</th><th align=\"right\">Opwek</th>"
          "<th align=\"right\">Uit batterij</th><th align=\"right\">Opbrengst</th></tr>"]
    for mo in range(1, 13):
        v = [sum(x[i] for k, x in per_hour.items() if k[0] == mo) for i in range(6)]
        md.append(f"<tr><td>{MONTHS[mo - 1]}</td><td align=\"right\">{nl(v[0], 0)} kWh</td>"
                  f"<td align=\"right\">{nl(v[1], 0)} kWh</td>"
                  f"<td align=\"right\">{nl(v[3] * factor, 0)} kWh</td>"
                  f"<td align=\"right\">{nl((v[4] - v[5]) * factor)} €</td></tr>")
    md.append(f"<tr><td><b>Jaar</b></td><td align=\"right\"><b>{nl(year[0], 0)} kWh</b></td>"
              f"<td align=\"right\"><b>{nl(year[1], 0)} kWh</b></td>"
              f"<td align=\"right\"><b>{nl(year[3] * factor, 0)} kWh</b></td>"
              f"<td align=\"right\"><b>{nl(avoided - lost)} €</b></td></tr></table>")
    md += ["", "**Levensduur**", "",
           "<table>",
           f"<tr><td>Cycli per jaar</td><td align=\"right\">{nl(cycles_year, 0)}</td></tr>",
           f"<tr><td>Jaren</td><td align=\"right\">{nl(years, 1)}"
           + (" (cycli op)" if years < life else "") + "</td></tr>",
           f"<tr><td>Opbrengst</td><td align=\"right\">{nl(total)} €</td></tr>",
           f"<tr><td>Aanschafprijs</td><td align=\"right\">{nl(price)} €</td></tr>",
           f"<tr><td><b>Netto</b></td><td align=\"right\"><b>{nl(total - price)} €</b></td></tr>",
           "</table>", "",
           "Gebruik en opwek per uur uit een standaardprofiel (huishouden, NEDU E1A 2026) en "
           "1 kWp in De Bilt (PVGIS, 2023), geschaald naar wat sinds de start gemeten is; de "
           "batterij per uur met de opgeslagen instellingen, de inkoopprijs van nu en de "
           "terugleververgoeding (na het salderen). Opbrengst = wat de ontladen kWh uit het net "
           "hadden gekost min de gemiste terugleververgoeding, met de prijsstijging per jaar. "
           "Hoe langer er gemeten is, hoe beter de schatting; in november is de opwek klein."
           + ("" if shaving < 1 else
              " Het profiel rekent FIFO; de batterij staat op Shaving, dus de factor neemt het "
              "verschil daarmee mee.")]
    detail = "\n".join(md)
    m.psql("INSERT INTO solar_result (key, value, detail, updated) VALUES "
           f"('{FORECAST_KEY}', {total - price}, $md${detail}$md$, now()) "
           "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, detail = EXCLUDED.detail, "
           "updated = EXCLUDED.updated")
    m.log(f"battery: forecast factor {factor:.2f}, {avoided - lost:.2f} EUR per year, "
          f"{years:.1f} years, {total:.2f} EUR, net {total - price:.2f} EUR")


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


def import_power(ws, stat, column, name):
    """W per hour from solar_battery_1h: the mean, min and max of its minutes."""
    stats = []
    for line in m.psql(f"SELECT extract(epoch FROM hour)::bigint, {column}_mean, {column}_min, "
                       f"{column}_max FROM solar_battery_1h WHERE {column}_mean IS NOT NULL "
                       "ORDER BY hour").splitlines():
        t, mean, lo, hi = line.split("|")
        stats.append({"start": datetime.datetime.fromtimestamp(
                          int(t), datetime.timezone.utc).isoformat(),
                      "mean": round(float(mean), 1), "min": round(float(lo), 1),
                      "max": round(float(hi), 1)})
    if not stats:
        return
    ws.call("recorder/import_statistics", stats=stats, metadata={
        "statistic_id": stat, "source": SOURCE, "name": name, "has_mean": True, "mean_type": 1,
        "has_sum": False, "unit_of_measurement": "W", "unit_class": "power"})
    m.log(f"{stat}: {len(stats)} hours, peak {max(r['max'] for r in stats):.0f} W")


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
    save_strategy(token)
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
