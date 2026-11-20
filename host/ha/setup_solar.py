#!/usr/bin/env python3
"""Set up the solar panel calculations in production Home Assistant (docs/zonnepanelen.md).

Run as root on martha, after install.sh (which applies host/db/solar.sql) and setup_p1.py:

    sudo python3 /usr/local/lib/martha/setup_solar.py [--start 2026-10-23] [--inverter [--host IP]]

Idempotent; each run:
  1. makes a backup (martha-ha backup before-solar);
  2. writes the P1 entities the calculations use to the table solar_entity;
  3. adds input_number and input_datetime to the LTSS include in
     packages/martha_storage.yaml, so the helpers keep their history;
  4. adds the Nord Pool integration (area NL, EUR) if it is not there yet; that needs
     internet, and without it the step is skipped with a warning;
  5. writes packages/solar.yaml and packages/solar_prices.yaml (martha-ha put_files:
     check_config, restart, health check, the previous files back on errors);
  6. creates the helpers (tariffs, investment, forecast, battery) that do not exist yet;
     existing helpers and their values are left alone;
  7. fills the hourly statistics of the energy totals before HA's first one from solar_1m
     (backfill_statistics), so a new total has its history in the graphs;
  8. writes the dashboards per domain (host/ha/dashboards.py): the solar tabs are on
     Elektriciteit.

With --inverter (phase 5, the Growatt through Modbus TCP on its ShineLink), also:
  - the fixed IP address of the ShineLink (--host, once) in /etc/martha/inverter, and from
    there as martha_growatt_host in secrets.yaml;
  - packages/solar_growatt.yaml (Home Assistant's Modbus integration reads the inverter);
  - the roles pv_power and pv_total in solar_entity, so the calculations use the generation;
deploy.ps1 runs --inverter when /etc/martha/inverter exists.
"""

import argparse
import datetime
import os
import re
import sys
import time

sys.path.insert(0, "/usr/local/lib/martha")
import martha_ha as m  # noqa: E402
import dashboards  # noqa: E402
import setup_p1  # noqa: E402
import battery  # noqa: E402

TEMPLATES = "/usr/local/lib/martha/solar"   # host/ha/packages/solar*.yaml
PACKAGES = ("packages/solar.yaml", "packages/solar_prices.yaml")
GROWATT_PACKAGE = "packages/solar_growatt.yaml"
STORAGE = m.CONFIG + "/packages/martha_storage.yaml"
SECRETS = m.CONFIG + "/secrets.yaml"
HOST_SECRET = "martha_growatt_host"
INVERTER = "/etc/martha/inverter"   # IP address of the ShineLink; deploy.ps1 checks it exists
PV_ROLES = {"solar_growatt_power": "pv_power", "solar_growatt_energy_total": "pv_total"}
LTSS_DOMAINS = ("input_number", "input_datetime")
DEFAULT_START = "2026-10-23"   # the panels are installed

# DSMR sensor key -> role in solar_entity (host/db/solar.sql). In the Netherlands tariff 1
# is the low tariff and tariff 2 the normal one.
ROLES = {
    "electricity_used_tariff_1": "import_low",
    "electricity_used_tariff_2": "import_normal",
    "electricity_delivered_tariff_1": "export_low",
    "electricity_delivered_tariff_2": "export_normal",
    "electricity_active_tariff": "tariff",
    "current_electricity_delivery": "export_power",   # kW, for solar_home()
}

# Helpers: key -> (label, unit, min, max, step, initial). The entity is
# input_number.solar_<key>; host/db/solar.sql reads the history by that key.
# Prices are all-in (incl. VAT) unless the label says otherwise. A value first changed
# after the start date holds from the start date (solar_setting_ranges).
HELPERS = {
    # Contract (doel 1, 2)
    "import_normal": ("Inkoopprijs normaal", "EUR/kWh", 0, 2, 0.0001, 0),
    "import_low": ("Inkoopprijs dal", "EUR/kWh", 0, 2, 0.0001, 0),
    "feed_in": ("Terugleververgoeding", "EUR/kWh", -1, 2, 0.0001, 0),
    # No feed-in costs (per kWh, per month): removed, the user has none (2026-11-14).
    # Dynamic contract for the comparison (V1); excl. VAT
    "dyn_import_markup": ("Dynamisch: opslag inkoop (excl. btw)", "EUR/kWh", 0, 1, 0.0001, 0),
    "dyn_feed_in_markup": ("Dynamisch: opslag teruglevering (excl. btw)", "EUR/kWh", 0, 1, 0.0001, 0),
    "energy_tax": ("Energiebelasting (excl. btw)", "EUR/kWh", 0, 1, 0.0001, 0),
    "vat": ("Btw", "%", 0, 50, 0.1, 21),
    # Investment (doel 3)
    "investment": ("Investering zonnepanelen", "EUR", 0, 100000, 1, 0),
    "extra_costs": ("Bijkomende kosten (totaal)", "EUR", 0, 100000, 1, 0),
    # What came back and the mortgage the money could have paid off (user's request,
    # 2026-11-14): the gross interest and the tax deduction on it.
    "refund": ("Teruggekregen (subsidie, btw)", "EUR", 0, 100000, 1, 0),
    "mortgage_rate": ("Hypotheekrente (bruto)", "%/jaar", 0, 20, 0.01, 3.88),
    "mortgage_deduction": ("Hypotheekrenteaftrek", "%", 0, 60, 0.01, 37.56),
    # Forecast (doel 5)
    "expected_yield": ("Verwachte opwek per jaar", "kWh", 0, 50000, 1, 0),
    "self_use_assumed": ("Aangenomen eigengebruik", "%", 0, 100, 1, 30),
    "degradation": ("Degradatie panelen", "%/jaar", 0, 5, 0.01, 0.5),
    "lifetime_panels": ("Levensduur panelen", "jaar", 1, 50, 1, 25),
    "lifetime_inverter": ("Levensduur omvormer", "jaar", 1, 50, 1, 12),
    "inverter_replacement": ("Vervangingskosten omvormer", "EUR", 0, 20000, 1, 800),
    "growth_import": ("Prijsstijging inkoop", "%/jaar", -20, 20, 0.1, 2),
    "growth_feed_in": ("Prijsstijging teruglevering", "%/jaar", -20, 20, 0.1, 0),
    "discount_rate": ("Discontovoet", "%/jaar", 0, 20, 0.1, 3),
    # Battery simulation (doel 4)
    "battery_capacity": ("Batterij: capaciteit", "kWh", 0, 100, 0.1, 5),
    "battery_power": ("Batterij: laad- en ontlaadvermogen", "kW", 0, 50, 0.1, 2.5),
    # Losses set per direction (user's request, 2026-11-14; replaces one round-trip
    # efficiency): the share of a kWh that ends up in the battery when charging, and the share
    # of the battery's kWh that reaches the house when discharging.
    "battery_charge_efficiency": ("Batterij: rendement opladen", "%", 1, 100, 0.1, 95),
    "battery_discharge_efficiency": ("Batterij: rendement ontladen", "%", 1, 100, 0.1, 95),
    # Wear: the purchase price spread over the cycles the battery lasts (user's request,
    # 2026-11-17). Estimates: about 500 EUR per kWh installed, LFP about 6000 cycles.
    "battery_price": ("Batterij: aanschafprijs", "EUR", 0, 100000, 1, 2500),
    "battery_cycles": ("Batterij: aantal cycli", "cycli", 1, 50000, 1, 6000),
    # For the forecast (user's request, 2026-11-19): the years it lasts, unless the cycles run
    # out first. Estimate: LFP about 15 years.
    "battery_lifetime": ("Batterij: levensduur", "jaar", 1, 40, 1, 15),
    # The strategy Shaving (user's request, 2026-11-20): discharge only what the house would
    # take from the grid above this power, except when the battery is at least the first
    # percentage full: then as FIFO until it is down to the second.
    "battery_shaving_power": ("Shaving: ontladen boven", "W", 0, 20000, 10, 500),
    "battery_shaving_fifo_from": ("Shaving: als FIFO vanaf lading", "%", 0, 100, 1, 90),
    "battery_shaving_fifo_to": ("Shaving: als FIFO tot lading", "%", 0, 100, 1, 50),
}


def check_schema():
    if m.psql("SELECT to_regclass('public.solar_1m') IS NOT NULL") != "t":
        raise m.Error("table solar_1m is missing; run install.sh first (it applies host/db/solar.sql)")


def write_roles(token):
    entry = setup_p1.dsmr_entry(token)
    if not entry:
        raise m.Error("no DSMR integration; run setup_p1.py first")
    ws = m.WebSocket(m.HA_URL, token)
    try:
        ids = setup_p1.by_key(ws, entry)
    finally:
        ws.close()
    missing = [k for k in ROLES if k not in ids]
    if missing:
        raise m.Error("P1 sensors not found: " + ", ".join(missing))
    values = ", ".join(f"('{ROLES[k]}', '{ids[k]}')" for k in ROLES
                       if re.fullmatch(r"sensor\.[a-z0-9_]+", ids[k]))
    m.psql("INSERT INTO solar_entity (role, entity_id) VALUES " + values +
           " ON CONFLICT (role) DO UPDATE SET entity_id = EXCLUDED.entity_id")
    m.log("P1 entities: " + ", ".join(f"{ROLES[k]}={ids[k]}" for k in ROLES))


def patch_storage():
    """Add the helper domains to the LTSS include. True when the file changed. The file is
    managed by install.sh and edited on the server, so only this list is touched."""
    with open(STORAGE) as f:
        text = f.read()
    ltss = text.split("\nltss:", 1)
    if len(ltss) != 2:
        raise m.Error(f"no 'ltss:' section in {STORAGE}")
    missing = [d for d in LTSS_DOMAINS if not re.search(rf"^\s+- {d}\s*$", ltss[1], re.M)]
    if not missing:
        return False
    match = re.search(r"^(\s+)domains:\s*\n((?:\1\s+(?:- \S+|#.*)\s*\n)+)", ltss[1], re.M)
    if not match:
        raise m.Error(f"add {', '.join(missing)} to ltss: include: domains: in {STORAGE} "
                      "by hand (see host/ha/packages/martha_storage.yaml) and run again")
    indent = re.match(r"(\s+)-", match.group(2).splitlines()[0]).group(1)
    added = "".join(f"{indent}- {d}\n" for d in missing)
    end = match.end(2)
    ltss[1] = ltss[1][:end] + added + ltss[1][end:]
    with open(STORAGE, "w") as f:
        f.write(ltss[0] + "\nltss:" + ltss[1])
    m.log(f"LTSS now also stores {', '.join(missing)} ({STORAGE})")
    return True


def add_nordpool(token):
    entries = m.ha_api("GET", "/api/config/config_entries/entry?domain=nordpool", token)
    if entries:
        m.log(f"Nord Pool integration already present ({entries[0]['title']})")
        return
    m.log("adding Nord Pool integration (area NL, EUR)")
    try:
        flow = m.ha_api("POST", "/api/config/config_entries/flow", token, {"handler": "nordpool"})
        result = m.ha_api("POST", f"/api/config/config_entries/flow/{flow['flow_id']}", token,
                          {"areas": ["NL"], "currency": "EUR"}, timeout=60)
    except (m.urllib.error.URLError, OSError) as e:
        m.log(f"WARNING: Nord Pool not added ({e}); run again when there is internet")
        return
    if result.get("type") != "create_entry":
        m.log(f"WARNING: Nord Pool not added ({result.get('errors') or result}); "
              "it needs internet; run again later")


def inverter_host(host):
    """The IP address of the ShineLink: from --host (stored in /etc/martha/inverter), else
    the stored one."""
    if host:
        if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", host):
            raise m.Error(f"--host must be an IPv4 address, got {host}")
        os.makedirs(os.path.dirname(INVERTER), exist_ok=True)
        with open(INVERTER, "w") as f:
            f.write(host + "\n")
        return host
    try:
        with open(INVERTER) as f:
            return f.read().strip()
    except OSError:
        raise m.Error(f"no {INVERTER}; give the fixed IP address of the ShineLink with --host")


def write_secret(key, value):
    """Set key in secrets.yaml (0600); True when it changed."""
    text = ""
    if os.path.exists(SECRETS):
        with open(SECRETS) as f:
            text = f.read()
    line = f'{key}: "{value}"'
    if re.search(rf"^{re.escape(line)}\s*$", text, re.M):
        return False
    if re.search(rf"^{key}:", text, re.M):
        text = re.sub(rf"^{key}:.*$", line, text, flags=re.M)
    else:
        text += ("\n" if text and not text.endswith("\n") else "") + line + "\n"
    with open(SECRETS + ".tmp", "w") as f:
        f.write(text)
    os.chmod(SECRETS + ".tmp", 0o600)
    os.replace(SECRETS + ".tmp", SECRETS)
    m.log(f"{key} in {SECRETS}: {value}")
    return True


# Energy totals (state_class total) whose statistics are filled from solar_1m: unique_id ->
# kWh per minute. Their state is the sum since solar_start(), as these sums.
BACKFILL = {"solar_total_use": "import_low + import_normal + coalesce(self_use, 0)",
            "solar_total_import": "import_low + import_normal",
            "solar_total_export": "export_low + export_normal",
            "solar_total_self_use": "coalesce(self_use, 0)"}


def backfill_statistics(ws, ids):
    """HA keeps statistics of a sensor only from when it exists: the feed-in of the day it
    was added was missing from the graph (2026-11-11). Write every hour that has ended, from
    the start, with the sum since the start from solar_1m. Where HA already has the hour its
    state stays, since HA continues from the state and sum of the last row; hours that have
    not ended are left to HA."""
    now = datetime.datetime.now(datetime.timezone.utc)
    hour = datetime.timedelta(hours=1)
    for uid, expr in BACKFILL.items():
        entity = ids.get(uid)
        if not entity:
            continue
        meta = ws.call("recorder/get_statistics_metadata", statistic_ids=[entity])
        if not meta:
            continue
        rows = m.psql(
            f"SELECT extract(epoch FROM date_trunc('hour', minute))::bigint, sum({expr}) "
            "FROM solar_1m WHERE minute >= solar_start() GROUP BY 1 ORDER BY 1")
        hours, total = [], 0.0
        for line in rows.splitlines():
            t, v = line.split("|")
            total += float(v or 0)
            hours.append((datetime.datetime.fromtimestamp(int(t), datetime.timezone.utc), total))
        if not hours:
            continue
        have = ws.call("recorder/statistics_during_period", statistic_ids=[entity],
                       start_time=hours[0][0].isoformat(), period="hour",
                       types=["state", "sum"]).get(entity, [])
        state = {datetime.datetime.fromtimestamp(r["start"] / 1000, datetime.timezone.utc): r["state"]
                 for r in have}
        stats = [{"start": h.isoformat(), "state": state.get(h, round(c, 3)), "sum": round(c, 3)}
                 for h, c in hours if h + hour <= now or h in state]
        if not stats:
            continue
        md = meta[0]
        ws.call("recorder/import_statistics", stats=stats, metadata={
            "statistic_id": entity, "source": md["source"], "name": md.get("name"),
            "has_mean": False, "mean_type": md.get("mean_type", 0), "has_sum": True,
            "unit_of_measurement": md["statistics_unit_of_measurement"],
            "unit_class": md.get("unit_class")})
        m.log(f"statistics {entity}: {len(stats)} hours from solar_1m ({len(state)} kept HA's state)")
        align_short_term(entity)


def align_short_term(entity):
    """HA continues the 5-minute statistics from their own last sum, not from the hourly sums
    written above, and the graphs take the current hour from them: Gebruik woning showed
    -127 kWh for the running hour (2026-11-13). Shift every 5-minute sum by the difference at
    the last hour both have: the hourly sum (end of the hour) minus the 5-minute sum of that
    hour's last 5 minutes."""
    shift = m.psql(f"""
        WITH meta AS (SELECT id FROM statistics_meta WHERE statistic_id = '{entity}'),
        diff AS (
            SELECT h.sum - s.sum AS d FROM statistics h
            JOIN statistics_short_term s ON s.metadata_id = h.metadata_id
                                        AND s.start_ts = h.start_ts + 3300
            WHERE h.metadata_id = (SELECT id FROM meta)
            ORDER BY h.start_ts DESC LIMIT 1)
        UPDATE statistics_short_term SET sum = sum + (SELECT d FROM diff)
        WHERE metadata_id = (SELECT id FROM meta) AND abs((SELECT d FROM diff)) > 0.0005
        RETURNING (SELECT d FROM diff)""").splitlines()
    if shift:
        m.log(f"statistics {entity}: 5-minute sums shifted by {float(shift[0]):.3f}")


def write_pv_roles(ws):
    ids = sql_entities(ws)
    missing = [uid for uid in PV_ROLES if uid not in ids]
    if missing:
        raise m.Error("Growatt sensors not found: " + ", ".join(missing))
    m.psql("INSERT INTO solar_entity (role, entity_id) VALUES " +
           ", ".join(f"('{role}', '{ids[uid]}')" for uid, role in PV_ROLES.items()
                     if re.fullmatch(r"sensor\.[a-z0-9_]+", ids[uid])) +
           " ON CONFLICT (role) DO UPDATE SET entity_id = EXCLUDED.entity_id")
    m.log("inverter entities: " + ", ".join(f"{r}={ids[u]}" for u, r in PV_ROLES.items()))


def deploy_packages(paths):
    """Write the packages through martha-ha. True when something changed."""
    contents = {}
    for path in paths:
        with open(os.path.join(TEMPLATES, os.path.basename(path))) as f:
            contents[path] = f.read()
    return m.put_files(contents, "solar: calculations and day-ahead prices")


def restart():
    since = time.time()
    m.compose("restart")
    ok, msg = m.wait_healthy(since)
    if not ok:
        raise m.Error(f"Home Assistant unhealthy after restart: {msg}")


def rename(ws, entity_id, name, wait=15):
    """Give a new helper its display name. The helper is created with its key as name, so
    the entity id is input_*.solar_<key>; its registry entry appears a moment later."""
    deadline = time.monotonic() + wait
    while True:
        try:
            ws.call("config/entity_registry/update", entity_id=entity_id, name=name)
            return
        except m.Error:
            if time.monotonic() > deadline:
                raise
            time.sleep(1)


def create_helpers(ws, start):
    """Create the helpers that are missing; never change existing ones or their values."""
    numbers = {i["id"] for i in ws.call("input_number/list")}
    created = []
    for key, (label, unit, lo, hi, step, initial) in HELPERS.items():
        item_id = f"solar_{key}"
        if item_id in numbers:
            continue
        ws.call("input_number/create", name=item_id, min=lo, max=hi, step=step,
                initial=initial, mode="box", unit_of_measurement=unit, icon="mdi:solar-power")
        rename(ws, f"input_number.{item_id}", label)
        created.append(f"input_number.{item_id}")
    if "solar_start" not in {i["id"] for i in ws.call("input_datetime/list")}:
        ws.call("input_datetime/create", name="solar_start", has_date=True, has_time=False,
                initial=start, icon="mdi:calendar-start")
        rename(ws, "input_datetime.solar_start", "Startdatum zonnepanelen")
        created.append("input_datetime.solar_start")
    # The button that saves the battery settings and recomputes (user's request, 2026-11-14).
    if battery.BUTTON_ID not in {i["id"] for i in ws.call("input_button/list")}:
        ws.call("input_button/create", name=battery.BUTTON_ID, icon="mdi:content-save")
        rename(ws, battery.BUTTON, "Opslaan en herberekenen")
        created.append(battery.BUTTON)
    # The strategy of the battery, FIFO or Shaving (user's request, 2026-11-20). No initial:
    # that would set it back to FIFO at every start of HA; without it HA keeps the last choice.
    if battery.STRATEGY_ID not in {i["id"] for i in ws.call("input_select/list")}:
        ws.call("input_select/create", name=battery.STRATEGY_ID,
                options=list(battery.STRATEGIES), icon="mdi:battery-sync")
        rename(ws, battery.STRATEGY, "Batterij: strategie")
        created.append(battery.STRATEGY)
    m.log(f"created {len(created)} helpers" if created else "helpers already present")


def sql_entities(ws):
    """Entity ids of the SQL and template sensors in the packages, by unique_id."""
    return {e["unique_id"]: e["entity_id"] for e in ws.call("config/entity_registry/list")
            if e.get("platform") in ("sql", "template", "modbus")
            and str(e.get("unique_id", "")).startswith("solar_")}


def views(ids, use_power=None, net=None):
    """The solar views on the dashboard Elektriciteit (host/ha/dashboards.py). use_power: the
    gross use of the house in W (heat_home_elec_power), for the graph Vermogen. net: the page
    Net (setup_p1.views), which gets a button on Levering and the contract settings."""
    def e(uid):
        return ids.get(uid)

    def helpers(title, keys):
        return {"type": "entities", "title": title,
                "entities": [f"input_number.solar_{k}" for k in keys]}

    def attr_of(entity, name, sign=""):
        """An attribute of 'entity' with two decimals and a decimal comma, or – if unknown."""
        return ("{%% set v = state_attr('%(e)s', '%(a)s') %%}"
                "{%% if v is number %%}%(s)s{{ ('%%.2f' %% v) | replace('.', ',') }}"
                "{%% else %%}–{%% endif %%}") % {"e": entity, "a": name, "s": sign}

    def summary(title, rows):
        return {"type": "markdown", "content": f"**{title}**\n\n<table>" + "".join(
            f'<tr><td>{label}</td><td align="right">{v}</td></tr>' for label, v in rows)
            + "</table>"}

    # Zonnepanelen (user's request, 2026-11-11): only the table Nu, Dag, Week and Maand as on
    # the overviews (generation, its split and the saving of the feed-in, solar_home) and per day what went to the grid
    # and what to the house, stacked.
    periods = (("Nu", "now"), ("Dag", "today"), ("Week", "week"), ("Maand", "month"))
    fee, earned = [], []
    if all(e(f"solar_home_revenue_{k}") for _, k in periods):
        # What the feed-in earned, as 'vergoeding' right under 'naar net' (user's request,
        # 2026-11-14; first below the saving as 'Teruglevering').
        fee = [("&nbsp;&nbsp;vergoeding €", {c: dashboards.number(e(f"solar_home_revenue_{k}"))
                                             for c, k in periods})]
        earned = [
            ("Totaal €", {c: dashboards.number_sum(e(f"solar_home_benefit_{k}"),
                                                   e(f"solar_home_revenue_{k}"))
                          for c, k in periods if e(f"solar_home_benefit_{k}")})]
    table = dashboards.now_table([
        (e("solar_home_pv_now"), "Nu"), (e("solar_growatt_power"), "_age:last_reported"),
        (e("solar_home_benefit_now"), "Kosten nu"),
        (e("solar_home_pv_today"), "Vandaag"), (e("solar_home_benefit_today"), "Kosten vandaag"),
        (e("solar_home_pv_week"), "Deze week"), (e("solar_home_benefit_week"), "Kosten deze week"),
        (e("solar_home_pv_month"), "Deze maand"), (e("solar_home_benefit_month"), "Kosten deze maand"),
    ], "Opwek kWh", "Besparing €", split=[
        (f"&nbsp;&nbsp;{label}", [(e(f"solar_home_{col}_now"), "Nu"), (e(f"solar_home_{col}_today"), "Vandaag"),
                                  (e(f"solar_home_{col}_week"), "Deze week"),
                                  (e(f"solar_home_{col}_month"), "Deze maand")])
        for label, col in (("naar net", "export"), ("naar huis", "self"))],
        # Below the saving the total of saving and compensation (user's request, 2026-11-14).
        after=earned, under={0: fee})
    C = dashboards.COLORS
    # To the house first, so it is the bottom of the stack with to the grid on top (user's
    # request, 2026-11-13).
    split = [{"entity": x, "name": n, "color": c}
             for x, n, c in ((e("solar_total_self_use"), "Naar het huis", C["pv_self"]),
                             (e("solar_total_export"), "Naar het net", C["pv_export"])) if x]
    # One date picker for the three graphs (user's request, 2026-11-16; before, each its own),
    # toggling day, week, month and year, starting on today: the generation and the use per
    # hour for a day, per day for a week or month, per month for a year; the power always per
    # 5 minutes (statistics kept as long as the recorder keeps its states).
    # At the top the use of the house split into from the panels and from the grid, stacked,
    # PV at the bottom (user's request, 2026-11-16; moved here from Gebruik woning, then to
    # the top of the page), with the date picker; the table under it.
    use = [{"entity": x, "name": n, "color": c}
           for x, n, c in ((e("solar_total_self_use"), "PV", C["pv_self"]),
                           (e("solar_total_import"), "Net", C["grid"])) if x]
    # The page Levering has only this graph and under it a button to the page Zonnepanelen
    # with all the PV information (user's request, 2026-11-16), each with its own picker.
    supply = []
    if len(use) == 2:
        supply += dashboards.picked("solar", {
            # Titled Levering (user's request, 2026-11-16; before, Gebruik woning).
            "type": "statistics-graph", "title": "Levering", "chart_type": "bar-stack",
            "entities": use, "stat_types": ["change"]}, toggle=True)
        # Next to the title the totals of the chosen days, kWh and euros, for the grid, the
        # panels and both (user's request, 2026-11-17; instead of the table). PV in euros: what
        # that power would have cost from the grid (martha-period-graph.js, battery.py): a
        # saving, not a cost, so marked bespaard and not in the euros of Totaal (user's
        # request, 2026-11-17).
        supply[-1]["summary"] = [
            {"name": "Net", "value": e("solar_total_import"), "unit": "kWh",
             "cost": battery.GRID_COST},
            {"name": "PV", "value": e("solar_total_self_use"), "unit": "kWh",
             "cost": battery.PV_SAVING, "cost_label": "-", "in_total": False}]
    # No table (user's request, 2026-11-17): next to the title of Opwek the totals of the
    # chosen days, to the house (kWh, saving) and to the grid (kWh, compensation).
    cards = [] if split else [c for c in (table,) if c]
    if split:
        cards += dashboards.picked("solar", {
            "type": "statistics-graph", "title": "Opwek", "chart_type": "bar-stack",
            "entities": split, "stat_types": ["change"]}, toggle=True, summary=[
                # Which euros these are (user's request, 2026-11-17).
                {"name": "Naar huis", "value": e("solar_total_self_use"), "unit": "kWh",
                 "cost": battery.PV_SAVING, "cost_label": "-"},
                {"name": "Naar net", "value": e("solar_total_export"), "unit": "kWh",
                 "cost": battery.PV_REVENUE, "cost_label": "-"}])
    if e("solar_growatt_power"):
        cards += dashboards.picked("solar", {
            "type": "statistics-graph", "title": "Vermogen", "chart_type": "line",
            "entities": [{"entity": e("solar_growatt_power"), "name": "Opwek", "color": C["pv"]}]
            # The gross use of the house as a blue line (user's request, 2026-11-13).
            + ([{"entity": use_power, "name": "Gebruik", "color": C["home"]}] if use_power else []),
            # Always per 5 minutes, whatever the date picker chose (user's request,
            # 2026-11-13: per hour was too smooth). HA keeps 5-minute statistics only as long
            # as the recorder keeps its states, so older ranges stay empty.
            "stat_types": ["mean"], "period": "5minute"}, picker=not split)
    # At the bottom a short summary since the panels deliver (user's request, 2026-11-11):
    # nothing went to the grid before 2026-11-11, so the totals since the start date are the
    # totals since then. Generation = to the grid + to the house; saving = to the house x the
    # price of its minute.
    total = [e("solar_total_export"), e("solar_total_self_use"), e("solar_total_saving_self")]
    if all(total):
        ex, house, saving = total
        # What the feed-in earned as 'Vergoeding' right under what went to the grid, and the
        # total earned at the bottom (user's request, 2026-11-14).
        revenue = e("solar_total_revenue_export")
        rows = [("Opwek", f"{dashboards.number_sum(ex, house)} kWh"),
                ("Teruggeleverd aan het net", f"{dashboards.number(ex)} kWh")]
        if revenue:
            rows.append(("Vergoeding", f"{dashboards.number(revenue)} €"))
        rows += [("Gebruikt in het huis", f"{dashboards.number(house)} kWh"),
                 ("Besparing", f"{dashboards.number(saving)} €")]
        if revenue:
            rows.append(("Totaal verdiend", f"{dashboards.number_sum(saving, revenue)} €"))
        cards.append(summary("Sinds 11-11-2026", rows))
    # Under it the same per period (user's request, 2026-11-16): first from 2027, with the
    # feed-in compensation, then November and December 2026, with netting (the full import
    # price per kWh fed in; solar_netting_end() in solar.sql).
    for uid, title, fee_label in (
            ("solar_period_feed_in", "Vanaf 1-1-2027 (terugleververgoeding)", "Vergoeding"),
            ("solar_period_netting", "11-11 t/m 31-12-2026 (salderen)",
             "Gesaldeerd (volle prijs)")):
        per = e(uid)
        if per:
            cards.append(summary(title, [
                ("Opwek", f"{attr_of(per, 'pv')} kWh"),
                ("Teruggeleverd aan het net", f"{attr_of(per, 'export')} kWh"),
                (fee_label, f"{attr_of(per, 'revenue')} €"),
                ("Gebruikt in het huis", f"{attr_of(per, 'self_use')} kWh"),
                ("Besparing", f"{attr_of(per, 'saving')} €"),
                ("Totaal verdiend", f"{attr_of(per, 'earned')} €")]))
    # Below it the investment (user's request, 2026-11-14): net costs, what the panels earned
    # back and what paying off the mortgage with that money would have saved.
    inv = e("solar_investment")
    if inv:
        def attr(name, sign=""):
            return attr_of(inv, name, sign)
        rows = [("Kosten zonnepanelen", f"{attr('costs')} €"),
                ("Teruggekregen", f"{attr('refund', '-')} €"),
                ("<b>Netto investering</b>", f"<b>{dashboards.number(inv)} €</b>"),
                ("Terugverdiend", f"{attr('earned')} €"),
                ("Nog terug te verdienen", f"{attr('remaining')} €"),
                (f"Rente bespaard als ik de hypotheek had afgelost ({attr('rate_net')}% netto)",
                 f"{attr('interest')} €"),
                ("<b>Panelen min aflossen</b>", f"<b>{attr('difference')} €</b>")]
        cards.append({"type": "markdown", "content":
            "**Investering**\n\n<table>" + "".join(
                f'<tr><td>{label}</td><td align="right">{v}</td></tr>' for label, v in rows)
            + "</table>\n\nTerugverdiend = besparing + vergoeding (vóór 11-11-2026 leverden de "
            "panelen niets). De rente: de netto investering × de hypotheekrente na aftrek, over de "
            "dagen sinds de panelen leveren (" + "{{ state_attr('%s', 'since') or '–' }}" % inv
            + "). "
            "Positief bij *Panelen min aflossen*: de panelen leverden meer op dan aflossen."})
    # 'parent': a page reached from the page Levering instead of from the overview
    # (dashboards.write).
    pv_page = {"type": "sections", "max_columns": 4, "title": "Zonnepanelen",
               "path": "zonnepanelen", "icon": "mdi:solar-power", "parent": "levering",
               "sections": [{"type": "grid", "column_span": 4,
                             "cards": [{**c, "grid_options": {"columns": "full"}} for c in cards]}]
               } if cards else None
    # Next to it the button to Batterij, which moved here from the overview (user's request,
    # 2026-11-16).
    supply.append({"type": "grid", "columns": 3, "square": False, "cards": [{
        "type": "button", "name": name, "icon": icon, "show_state": False, "tap_action": {
            "action": "navigate",
            "navigation_path": f"/{dashboards.DASHBOARDS['electricity'][0]}/{path}"}}
        for name, icon, path in ((("Net", "mdi:transmission-tower", "net"),) if net else ()) + (
                                 (("Zonnepanelen", "mdi:solar-power", "zonnepanelen"),)
                                 if pv_page else ()) + (("Batterij", "mdi:home-battery", "batterij"),)]})
    overview = {"type": "sections", "max_columns": 4, "title": "Levering",
                # The icon of Elektriciteit (user's request, 2026-11-17); the mast is Net's.
                "path": "levering", "icon": "mdi:flash",
                "sections": [{"type": "grid", "column_span": 4,
                              "cards": [{**c, "grid_options": {"columns": "full"}} for c in supply]}]
                } if supply else None
    # No page Instellingen (user's request, 2026-11-17): the settings of the grid contract are
    # at the bottom of Net (of Levering without that page), those of the panels at the bottom
    # of Zonnepanelen.
    grid_settings = [
        helpers("Contract (incl. btw)", ["import_normal", "import_low", "feed_in"]),
        {"type": "markdown", "content":
            "Een tarief geldt voor alle data, ook de dagen hiervoor. Na een wijziging rekent "
            "martha binnen 5 minuten alles opnieuw uit."},
    ]
    pv_settings = [
        {"type": "entities", "title": "Start", "entities": ["input_datetime.solar_start"]},
        # For the investment overview (user's request, 2026-11-14).
        helpers("Investering", ["investment", "extra_costs", "refund", "mortgage_rate",
                                "mortgage_deduction"]),
    ]

    def clean(cards):
        out = []
        for c in cards:
            if "entities" in c:
                c["entities"] = [x for x in c["entities"] if x]
                if not c["entities"]:
                    continue
            if "cards" in c:
                c["cards"] = [x for x in c["cards"] if x.get("entity")]
            if c.get("type") == "statistic" and not c.get("entity"):
                continue
            out.append(c)
        return out

    def add(page, cards):
        page["sections"][0]["cards"] += [{**c, "grid_options": {"columns": "full"}}
                                         for c in clean(cards)]
    if net:
        add(net, grid_settings)
    if overview:
        add(overview, ([] if net else grid_settings) + ([] if pv_page else pv_settings))
    if pv_page:
        add(pv_page, pv_settings)

    # Batterij (user's request, 2026-11-13): the size and power of a home battery, and how it
    # would have charged and discharged with the measured surplus and purchase (battery.py:
    # external statistics per hour, recomputed within seconds after a change). Pink (C27).
    elec = dashboards.DASHBOARDS['electricity'][0]

    def full(cards):
        return [{**c, "grid_options": {"columns": "full"}} for c in cards]

    def sub(title, path, icon, cards, parent="batterij"):
        return {"type": "sections", "max_columns": 4, "title": title, "path": path, "icon": icon,
                **({"parent": parent} if parent else {}),
                "sections": [{"type": "grid", "column_span": 4, "cards": full(cards)}]}

    # The settings count only after the button (user's request, 2026-11-14); on both pages
    # that have settings.
    save = [{"type": "button", "name": "Opslaan en herberekenen",
             "icon": "mdi:content-save", "show_state": False,
             "tap_action": {"action": "perform-action",
                            "perform_action": "input_button.press",
                            "target": {"entity_id": battery.BUTTON}}},
            {"type": "markdown", "content":
                "Een gewijzigde instelling telt pas na *Opslaan en herberekenen*; martha rekent "
                "het dan binnen enkele seconden opnieuw uit."}]

    # Batterij (user's request, 2026-11-13): the size and power of a home battery, and how it
    # would have charged and discharged with the measured surplus and purchase (battery.py:
    # external statistics per hour, recomputed within seconds after a change). Pink (C27).
    # On the page itself only Levering met batterij, with under it the buttons Lading,
    # Investering and Instellingen to pages of their own (user's request, 2026-11-17), then
    # the policy.
    battery_page = sub("Batterij", "batterij", "mdi:home-battery", [
                            # Opwek met batterij is called Opladen van de batterij (user's
                            # request, 2026-11-17).
                            # Levering met batterij first (user's request, 2026-11-17; was
                            # Gebruik met batterij under Opwek met batterij): as Levering, with
                            # the battery discharge as a third colour. Grid = what would still
                            # come from or go to the grid with the battery.
                            *dashboards.picked("battery", {
                                "type": "statistics-graph", "title": "Levering met batterij",
                                "chart_type": "bar-stack", "stat_types": ["change"],
                                "entities": [x for x in (
                                    {"entity": e("solar_total_self_use"), "name": "PV",
                                     "color": C["pv_self"]},
                                    {"entity": battery.stat_id("discharge"),
                                     "name": "Batterij ontladen", "color": C["battery_discharge"]},
                                    {"entity": battery.stat_id("grid_import"), "name": "Net",
                                     "color": C["grid"]}) if x["entity"]]},
                                # The totals with the costs next to the title, as on
                                # Levering (user's request, 2026-11-17): Net at the import
                                # price, PV at what it would have cost from the grid, the
                                # battery at its wear.
                                summary=[r for r in (
                                    {"name": "Net", "value": battery.stat_id("grid_import"),
                                     "unit": "kWh", "cost": battery.stat_id("grid_import_cost")},
                                    {"name": "PV", "value": e("solar_total_self_use"),
                                     "unit": "kWh", "cost": battery.PV_SAVING,
                                     "cost_label": "-", "in_total": False},
                                    {"name": "Batterij", "value": battery.stat_id("discharge"),
                                     # What it saved, as PV, not the wear (user's request,
                                     # 2026-11-17), so not in the euros of Totaal.
                                     "unit": "kWh", "cost": battery.stat_id("discharge_value"),
                                     "cost_label": "-", "in_total": False})
                                    if r["value"]]),
                            # The strategy (user's request, 2026-11-20): FIFO as before,
                            # Shaving discharges only above a power. A press chooses it and
                            # martha recomputes all battery data with it within seconds. Each
                            # button twice, shown by the chosen one: chosen with a filled
                            # radio icon in the colour of an active state, else an empty one.
                            # Right after the graph, so the back button comes under it
                            # (dashboards.titled) and the three buttons under that.
                            {"type": "grid", "columns": 2, "square": False, "cards": [
                                {"type": "button", "name": name, "show_state": False,
                                 "icon": "mdi:radiobox-marked" if chosen else "mdi:radiobox-blank",
                                 **({"entity": battery.STRATEGY, "state_color": True}
                                    if chosen else {}),
                                 "tap_action": {"action": "perform-action",
                                                "perform_action": "input_select.select_option",
                                                "target": {"entity_id": battery.STRATEGY},
                                                "data": {"option": name}},
                                 "visibility": [{"condition": "state", "entity": battery.STRATEGY,
                                                 ("state" if chosen else "state_not"): name}]}
                                for name in battery.STRATEGIES for chosen in (True, False)]},
                            {"type": "grid", "columns": 3, "square": False, "cards": [{
                                "type": "button", "name": name, "icon": icon, "show_state": False,
                                "tap_action": {"action": "navigate",
                                               "navigation_path": f"/{elec}/{path}"}}
                                for name, icon, path in (
                                    ("Lading", "mdi:battery-charging", "batterij-lading"),
                                    ("Investering", "mdi:cash", "batterij-investering"),
                                    ("Instellingen", "mdi:cog", "batterij-instellingen"))]},
                            # How the battery damps the power from the grid (user's request,
                            # 2026-11-20, for Shaving), at the finest grain (user's request, the
                            # same day; first the highest minute per hour as a statistic): every
                            # minute without and with the battery, from solar_battery_1m
                            # (martha-power-graph.js, via sql.query); over more than a day the
                            # highest minute per 5 minutes or more. On the date picker at the top.
                            {"type": "custom:martha-power-graph",
                             "title": "Piekvermogen uit het net",
                             "collection_key": dashboards.COLLECTIONS["battery"],
                             "table": "solar_battery_1m", "series": [
                                 {"column": "grid_w", "name": "Zonder batterij",
                                  "color": C["grid_no_battery"]},
                                 {"column": "grid_after_w", "name": "Met batterij",
                                  "color": C["grid"]}]},
                            # The policy in short (user's request, 2026-11-13).
                            {"type": "markdown", "content":
                                "**Beleid**\n"
                                "- **Opladen** als de panelen meer opwekken dan het huis "
                                "gebruikt: het overschot gaat in de batterij in plaats van "
                                "naar het net.\n"
                                "- **Ontladen** met **FIFO** als het huis stroom uit het net "
                                "zou halen: de batterij levert die in plaats van het net. Met "
                                "**Shaving** alleen wat het huis boven *Shaving: ontladen "
                                "boven* uit het net zou halen; tot dat vermogen levert het net. "
                                "Is de batterij *Shaving: als FIFO vanaf lading* vol, dan "
                                "ontlaadt ze als FIFO tot *Shaving: als FIFO tot lading*.\n"
                                "- Nooit sneller dan het vermogen, nooit voller dan de "
                                "capaciteit. Bij opladen gaat het rendement opladen in de "
                                "batterij, bij ontladen komt het rendement ontladen in het "
                                "huis; de rest is verlies. Niet laden uit het net, "
                                "niet ontladen naar het net.\n\n"
                                "Gerekend per minuut op de metingen vanaf 11-11-2026 (sinds "
                                "die dag leveren de panelen) tot nu, met de "
                                "opgeslagen instellingen. Een gewijzigde instelling telt pas na "
                                "*Opslaan en herberekenen*; martha rekent het dan binnen enkele "
                                "seconden opnieuw uit. FIFO en Shaving gelden meteen. Herlaad "
                                "de pagina om het te zien."},
                        ], parent="levering")
    # Lading: the two graphs that were under Levering met batterij (user's request,
    # 2026-11-17): Opladen van de batterij, with the battery charge (user's request,
    # 2026-11-13), and the charge level.
    battery_charge = sub("Lading", "batterij-lading", "mdi:battery-charging", [
                            *dashboards.picked("battery", {
                                "type": "statistics-graph", "title": "Opladen van de batterij",
                                "chart_type": "bar-stack", "stat_types": ["change"],
                                "entities": [x for x in (
                                    {"entity": e("solar_total_self_use"), "name": "Naar het huis",
                                     "color": C["pv_self"]},
                                    {"entity": battery.stat_id("charge"), "name": "Batterij opladen",
                                     "color": C["battery"]},
                                    {"entity": battery.stat_id("grid_export"), "name": "Naar het net",
                                     "color": C["pv_export"]}) if x["entity"]]}),
                            # Above Lading and Cycli the date picker once more (user's
                            # request, 2026-11-17); the same collection, so it moves with the
                            # one at the top.
                            {"type": "energy-date-selection",
                             "collection_key": dashboards.COLLECTIONS["battery"]},
                            # The y-axis always from 0 to the battery capacity, also when
                            # it changes (user's request, 2026-11-20).
                            {"type": "custom:martha-period-graph", "toggle": False,
                             "max_y_entity": "input_number.solar_battery_capacity", "card": {
                                "type": "statistics-graph", "title": "Lading", "chart_type": "line",
                                "stat_types": ["mean"], "energy_date_selection": True,
                                "collection_key": dashboards.COLLECTIONS["battery"],
                                "min_y_axis": 0,
                                "entities": [{"entity": battery.stat_id("level"), "name": "Lading",
                                              "color": C["battery_level"]}]}},
                            # Under it the part of a full cycle per hour, charging and
                            # discharging stacked, so the top of a bar is the total (user's
                            # request, 2026-11-17). The colours of charging and discharging.
                            # Top right the totals of the chosen days, as elsewhere (user's
                            # request, 2026-11-17).
                            {"type": "custom:martha-period-graph", "toggle": False, "card": {
                                "type": "statistics-graph", "title": "Cycli",   # was Cycli per uur
                                "chart_type": "bar-stack", "stat_types": ["change"],
                                "period": "hour", "energy_date_selection": True,
                                "collection_key": dashboards.COLLECTIONS["battery"],
                                "entities": [
                                    {"entity": battery.stat_id("cycle_charge"), "name": "Opladen",
                                     "color": C["battery"]},
                                    {"entity": battery.stat_id("cycle_discharge"),
                                     "name": "Ontladen", "color": C["battery_discharge"]}]},
                             "summary": [
                                 {"name": "Opladen", "value": battery.stat_id("cycle_charge"),
                                  "unit": "cycli"},
                                 {"name": "Ontladen", "value": battery.stat_id("cycle_discharge"),
                                  "unit": "cycli"}]},
                        ])
    # Investering (user's request, 2026-11-17): per hour the yield of the battery (the net
    # saving: what the discharged kWh would have cost from the grid minus the feed-in
    # compensation given up by charging) as a stacked bar of the costs (cycles x the price of a
    # cycle) and the net profit (yield - costs), so the top is the yield (user's request,
    # 2026-11-17; before, three bars Kosten, Opbrengst, Resultaat); then the table and the
    # financial settings.
    battery_money = sub("Investering", "batterij-investering", "mdi:cash", [
                            *dashboards.picked("battery", {
                                "type": "statistics-graph", "title": "Opbrengst",
                                "chart_type": "bar-stack", "stat_types": ["change"],
                                "period": "hour", "entities": [
                                    {"entity": battery.stat_id("wear"), "name": "Kosten",
                                     "color": C["battery_cost"]},
                                    {"entity": battery.stat_id("result"), "name": "Netto winst",
                                     "color": C["battery_profit"]}]},
                                # Top right the totals of the chosen days, Totaal = the yield,
                                # named Bruto winst (user's request, 2026-11-17).
                                total_name="Bruto winst", summary=[
                                    {"name": "Kosten", "value": battery.stat_id("wear"),
                                     "unit": "€"},
                                    {"name": "Netto winst", "value": battery.stat_id("result"),
                                     "unit": "€"}]),
                            # The saving since the start (user's request,
                            # 2026-11-13): kWh from the battery instead of the grid, and
                            # what it would have cost from the grid; in total, per day on
                            # average, and that per day times 365 for a year.
                            *([{"type": "markdown", "content":
                                "**Besparing sinds 11-11-2026**\n\n<table>"
                                '<tr><th></th><th align="right">Totaal</th>'
                                '<th align="right">Per dag</th><th align="right">Per jaar</th>'
                                '<th align="right">Per cyclus</th></tr>'
                                + "".join(
                                    # What is still in the battery has only a total, so the
                                    # kWh rows add up (user's request, 2026-11-14).
                                    f'<tr><td>{label}</td>'
                                    f'<td align="right">{dashboards.number(e(key))} {unit}</td>'
                                    '<td></td><td></td><td></td></tr>'
                                    if key == "solar_battery_stored" else
                                    f'<tr><td>{label}</td>'
                                    f'<td align="right">{dashboards.number(e(key))} {unit}</td>'
                                    f'<td align="right">{dashboards.number(e(key + "_day"))} {unit}</td>'
                                    f'<td align="right">{dashboards.number(e(key + "_day"), 365)} {unit}</td>'
                                    # Per full cycle, to compare batteries (user's request,
                                    # 2026-11-14).
                                    f'<td align="right">{dashboards.number_per(e(key), e("solar_battery_cycles"))} {unit}</td></tr>'
                                    for label, key, unit in (
                                        # From the panels into the battery, before the
                                        # conversion losses; the lost feed-in compensation
                                        # is over these kWh (user's request, 2026-11-14).
                                        ("Uit de pv in de batterij geladen",
                                         "solar_battery_charged", "kWh"),
                                        ("Verlies door omvormers",
                                         "solar_battery_loss", "kWh"),
                                        ("Nog in de batterij",
                                         "solar_battery_stored", "kWh"),
                                        ("Uit de batterij in plaats van het net",
                                         "solar_battery_from_battery", "kWh"),
                                        ("Wat dat uit het net had gekost",
                                         "solar_battery_from_battery_value", "€"),
                                        # The feed-in compensation given up and the net
                                        # saving (user's request, 2026-11-14).
                                        ("Gemiste terugleververgoeding",
                                         "solar_battery_lost_feed_in", "€"),
                                        ("<b>Netto besparing</b>",
                                         "solar_battery_net_saving", "€")))
                                + "</table>\n\nCycli: "
                                + dashboards.number(e("solar_battery_cycles"))
                                + " volle cycli (wat in de batterij ging, na het verlies bij "
                                "opladen, gedeeld door de capaciteit). Geladen = verlies + nog in de batterij "
                                "(eind van het laatste hele uur) + uit de batterij. De gemiste "
                                "terugleververgoeding geldt voor alles wat uit de pv in de "
                                "batterij ging, vóór het verlies. Per jaar is het gemiddelde per "
                                "dag keer 365; dat volgt de seizoenen niet."}]
                              if all(e(k) for k in (
                                  "solar_battery_from_battery", "solar_battery_from_battery_value",
                                  "solar_battery_from_battery_day",
                                  "solar_battery_from_battery_value_day",
                                  "solar_battery_lost_feed_in", "solar_battery_lost_feed_in_day",
                                  "solar_battery_net_saving",
                                  "solar_battery_net_saving_day", "solar_battery_charged",
                                  "solar_battery_charged_day", "solar_battery_loss",
                                  "solar_battery_loss_day", "solar_battery_cycles",
                                  "solar_battery_stored")) else []),
                            {"type": "entities", "title": "Investering", "entities": [
                                f"input_number.solar_{k}" for k in battery.MONEY]},
                            *save])
    # Instellingen: only the settings of the battery itself (user's request, 2026-11-17).
    battery_settings = {
        "title": "Instellingen batterij", "path": "batterij-instellingen", "icon": "mdi:cog",
        "parent": "batterij", "cards": [
            {"type": "entities", "title": "Batterij", "entities": [
                f"input_number.solar_{k}" for k in battery.SETTINGS
                if k not in battery.MONEY + battery.SHAVING]},
            # The settings of Shaving (user's request, 2026-11-20).
            {"type": "entities", "title": "Shaving", "entities": [
                f"input_number.solar_{k}" for k in battery.SHAVING]},
            *save]}
    # Omvormer, Overschot and the dynamic contract are not shown (user's request, 2026-11-11);
    # their sensors and helpers stay.
    if not ids:
        return []
    # Prognose (user's request, 2026-11-19): what the battery yields over its lifetime, from a
    # model year (standard use profile and pv in De Bilt) scaled to the measurements and to
    # what the battery does now (battery.py forecast()). A button on the start screen next to
    # Levering; the tables come as markdown from the attribute detail of the sensor.
    forecast_page = sub("Prognose", "prognose", "mdi:crystal-ball", [
        {"type": "markdown", "content":
            f"{{{{ state_attr('{e('solar_battery_forecast')}', 'detail') "
            "or 'Nog geen prognose: die komt bij het volgende hele uur.' }}"}],
        parent=None) if e("solar_battery_forecast") else None
    return [v for v in (overview, net, pv_page) if v] + [battery_page, battery_charge,
                                                          battery_money, battery_settings] + (
        [forecast_page] if forecast_page else [])


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--start", default=DEFAULT_START,
                   help=f"start date of the investment, for a new helper (default {DEFAULT_START})")
    p.add_argument("--inverter", action="store_true",
                   help="also read the Growatt through Modbus TCP on its ShineLink (phase 5)")
    p.add_argument("--host", help=f"fixed IP address of the ShineLink (stored in {INVERTER})")
    a = p.parse_args()
    datetime.date.fromisoformat(a.start)
    if os.geteuid() != 0:
        raise m.Error("run as root (sudo)")
    token = m.read_env(m.ROOT_ENV).get("HA_TOKEN")
    if not token:
        raise m.Error(f"no HA_TOKEN in {m.ROOT_ENV}; run 'sudo martha-ha token' first")

    check_schema()
    m.backup("before-solar")
    write_roles(token)
    storage_changed = patch_storage()
    add_nordpool(token)
    packages = list(PACKAGES)
    secret_changed = False
    if a.inverter:
        # Before the deploy: check_config needs the secret.
        secret_changed = write_secret(HOST_SECRET, inverter_host(a.host))
        packages.append(GROWATT_PACKAGE)
    deployed = deploy_packages(packages)
    if (storage_changed or secret_changed) and not deployed:
        restart()
    ws = m.WebSocket(m.HA_URL, token)
    try:
        create_helpers(ws, a.start)
        if a.inverter:
            write_pv_roles(ws)
        ids = sql_entities(ws)
        m.log(f"{len(ids)} solar sensors: " + ", ".join(sorted(ids.values())))
        backfill_statistics(ws, ids)
        dashboards.write(ws, token)
    finally:
        ws.close()
    # Fill solar_1m from the start now instead of waiting for the job.
    n = m.psql("SELECT solar_recompute(solar_start(), now())")
    m.log(f"calculated {n} minutes since the start")
    # The battery on the page Batterij, from the minutes just calculated.
    ws = m.WebSocket(m.HA_URL, token)
    try:
        battery.run(ws, token, force=True)
    finally:
        ws.close()

if __name__ == "__main__":
    try:
        main()
    except m.Error as e:
        sys.exit(f"setup_solar: {e}")
