#!/usr/bin/env python3
"""Set up the comparison gas boiler versus an all-electric heat pump in production Home
Assistant (docs/warmtepomp.md).

Run as root on martha, after install.sh (which applies host/db/heat.sql), setup_p1.py and
setup_solar.py:

    sudo python3 /usr/local/lib/martha/setup_heat.py [--no-backfill]

Idempotent; each run:
  1. makes a backup (martha-ha backup before-heat);
  2. writes the P1 gas meter to the table heat_entity;
  3. makes sure LTSS stores input_number (the helpers keep their history);
  4. writes packages/heat.yaml with the weather entity filled in (martha-ha put_files:
     check_config, restart, health check, the previous file back on errors);
  5. creates the helpers input_number.heat_* from the table heat_param that do not exist
     yet (existing helpers and their values are left alone), and removes helpers whose
     parameter is gone, plus registry entries of sensors no longer in the package;
  6. writes the outdoor temperature and gas market price sensors to heat_entity;
  7. fetches the hourly outdoor temperature of the last 92 days from Open-Meteo into
     heat_weather, and the gas market prices since the first gas data from EnergyZero into
     heat_gas_market (needs internet; skipped with a warning without it, or with
     --no-backfill);
  8. writes the dashboards per domain (host/ha/dashboards.py): the comparison on
     Verwarming, hot water on Tapwater;
  9. calculates all minutes since the first gas data, and the forecast;
 10. simulates the hot water tank (boiler.py) for the page Boilervat on Tapwater.
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.request

sys.path.insert(0, "/usr/local/lib/martha")
import martha_ha as m  # noqa: E402
import boiler  # noqa: E402
import dashboards  # noqa: E402
import setup_p1  # noqa: E402
import setup_solar  # noqa: E402

TEMPLATES = "/usr/local/lib/martha/heat"   # host/ha/packages/heat.yaml
PACKAGE = "packages/heat.yaml"
OPEN_METEO = ("https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
              "&hourly=temperature_2m&past_days=92&forecast_days=1&timezone=UTC")
ENERGYZERO = ("https://api.energyzero.nl/v1/energyprices?fromDate={start}T00:00:00.000Z"
              "&tillDate={end}T23:59:59.999Z&interval=4&usageType=3&inclBtw=false")
GROUPS = [   # dashboard 'Instellingen': title, keys
    ("Contract (geldt vanaf het moment van wijzigen)",
     ["electricity_price", "gas_fixed_month", "maint_boiler", "maint_hp"]),
    ("Marktprijs (geldt vanaf het moment van wijzigen)",
     ["market_gas_markup", "gas_energy_tax", "market_elec_markup", "elec_energy_tax", "vat"]),
    ("Huis en ketel (geldt voor alle historie)",
     ["gas_kwh_per_m3", "boiler_eff_heating", "heating_limit", "gas_last_year"]),
    ("Warmtepomp (geldt voor alle historie)",
     ["supply_design", "supply_min", "carnot_eff", "cop_a7w35", "cop_max", "defrost_loss",
      "hp_capacity"]),
]
GAS_KEYS = ["gas_price"]   # on the page Gas (user's request, 2026-11-17; dashboards.write)
DHW_KEYS = ["dhw_min_kw", "dhw_max_minutes", "boiler_eff_dhw", "dhw_temp"]   # on Tapwater


def check_schema():
    if m.psql("SELECT to_regclass('public.heat_1m') IS NOT NULL") != "t":
        raise m.Error("table heat_1m is missing; run install.sh first (it applies host/db/heat.sql)")


def params():
    rows = m.psql("SELECT json_agg(p ORDER BY sort) FROM heat_param p")
    return json.loads(rows)


def set_role(role, entity_id):
    if not re.fullmatch(r"sensor\.[a-z0-9_]+", entity_id):
        raise m.Error(f"unexpected entity id {entity_id!r}")
    m.psql(f"INSERT INTO heat_entity (role, entity_id) VALUES ('{role}', '{entity_id}') "
           "ON CONFLICT (role) DO UPDATE SET entity_id = EXCLUDED.entity_id")
    m.log(f"{role}: {entity_id}")


def write_gas_role(token):
    entry = setup_p1.dsmr_entry(token)
    if not entry:
        raise m.Error("no DSMR integration; run setup_p1.py first")
    ws = m.WebSocket(m.HA_URL, token)
    try:
        ids = setup_p1.by_key(ws, entry)
    finally:
        ws.close()
    if "gas_meter_reading" not in ids:
        raise m.Error("P1 gas meter not found (DSMR key gas_meter_reading)")
    set_role("gas", ids["gas_meter_reading"])
    # The power now, for the electricity costs now on the start screen (heat_home).
    if "current_electricity_usage" in ids:
        set_role("elec_power", ids["current_electricity_usage"])


def weather_entity(ws):
    """The weather entity of the Met.no integration (HA's default), else any with a temperature."""
    registry = ws.call("config/entity_registry/list")
    met = [e["entity_id"] for e in registry
           if e["entity_id"].startswith("weather.") and e.get("platform") == "met"]
    states = {s["entity_id"]: s for s in ws.call("get_states")}
    for entity_id in met + sorted(states):
        s = states.get(entity_id)
        if s and entity_id.startswith("weather.") and isinstance(s["attributes"].get("temperature"), (int, float)):
            return entity_id
    raise m.Error("no weather entity with a temperature; add the Met.no integration in the UI")


def deploy_package(weather):
    with open(os.path.join(TEMPLATES, "heat.yaml")) as f:
        content = f.read().replace("__WEATHER__", weather)

    return m.put_files({PACKAGE: content}, "heat: gas boiler versus heat pump")


def create_helpers(ws, rows):
    """Create the helpers that are missing; never change the values of existing ones (only
    their display name, to match the label).
    Remove the heat_* helpers whose parameter no longer exists."""
    existing = {i["id"] for i in ws.call("input_number/list")}
    keys = {f"heat_{p['key']}" for p in rows}
    for item_id in sorted(i for i in existing if i.startswith("heat_") and i not in keys):
        ws.call("input_number/delete", input_number_id=item_id)
        m.log(f"removed helper input_number.{item_id} (parameter no longer used)")
    names = {e["entity_id"]: e.get("name") for e in ws.call("config/entity_registry/list")}
    created = 0
    for p in rows:
        item_id = f"heat_{p['key']}"
        if item_id in existing:
            # Keep the display name in step with the label; the value is left alone.
            if names.get(f"input_number.{item_id}") != p["label"]:
                setup_solar.rename(ws, f"input_number.{item_id}", p["label"])
            continue
        args = dict(name=item_id, min=p["min"], max=p["max"], step=p["step"],
                    initial=p["default_val"], mode="box", icon="mdi:heat-pump-outline")
        if p["unit"]:
            args["unit_of_measurement"] = p["unit"]
        ws.call("input_number/create", **args)
        setup_solar.rename(ws, f"input_number.{item_id}", p["label"])
        created += 1
    m.log(f"created {created} helpers" if created else "helpers already present")


def create_boiler_helpers(ws):
    """The settings of the hot water tank (boiler.HELPERS) and its button Opslaan en
    herberekenen; never change existing ones or their values."""
    numbers = {i["id"] for i in ws.call("input_number/list")}
    created = []
    for key, (label, unit, lo, hi, step, initial) in boiler.HELPERS.items():
        if key in numbers:
            continue
        ws.call("input_number/create", name=key, min=lo, max=hi, step=step, initial=initial,
                mode="box", unit_of_measurement=unit, icon="mdi:water-boiler")
        setup_solar.rename(ws, f"input_number.{key}", label)
        created.append(f"input_number.{key}")
    if boiler.BUTTON_ID not in {i["id"] for i in ws.call("input_button/list")}:
        ws.call("input_button/create", name=boiler.BUTTON_ID, icon="mdi:content-save")
        setup_solar.rename(ws, boiler.BUTTON, "Opslaan en herberekenen")
        created.append(boiler.BUTTON)
    if created:
        m.log("created " + ", ".join(created))


PLATFORMS = ("sql", "template", "rest")


def package_unique_ids():
    with open(os.path.join(TEMPLATES, "heat.yaml")) as f:
        return set(re.findall(r"unique_id:\s*(heat_[a-z0-9_]+)", f.read()))


def heat_entities(ws, wait=30):
    """Entity ids of the sensors in packages/heat.yaml, by unique_id."""
    deadline = time.monotonic() + wait
    while True:
        ids = {e["unique_id"]: e["entity_id"] for e in ws.call("config/entity_registry/list")
               if e.get("platform") in PLATFORMS
               and str(e.get("unique_id", "")).startswith("heat_")}
        if {"heat_outdoor_temperature", "heat_gas_market"} <= set(ids) or time.monotonic() > deadline:
            return ids
        time.sleep(2)


def remove_old_sensors(ws):
    """Registry entries of heat_* sensors that are no longer in the package (they would stay
    'unavailable' forever)."""
    wanted = package_unique_ids()
    for e in ws.call("config/entity_registry/list"):
        uid = str(e.get("unique_id", ""))
        if e.get("platform") in PLATFORMS and uid.startswith("heat_") and uid not in wanted:
            ws.call("config/entity_registry/remove", entity_id=e["entity_id"])
            m.log(f"removed {e['entity_id']} (no longer in {PACKAGE})")


def backfill_weather(token):
    """Hourly temperatures of the last 92 days from Open-Meteo, for the minutes before the
    outdoor sensor existed (or while it was unavailable)."""
    config = m.ha_api("GET", "/api/config", token)
    url = OPEN_METEO.format(lat=round(config["latitude"], 4), lon=round(config["longitude"], 4))
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            data = json.load(r)
    except (OSError, ValueError) as e:
        m.log(f"WARNING: no Open-Meteo history ({e}); the reference year fills the gap. "
              "Run again when there is internet.")
        return
    now = time.strftime("%Y-%m-%dT%H:00", time.gmtime())
    rows = [(t, v) for t, v in zip(data["hourly"]["time"], data["hourly"]["temperature_2m"])
            if v is not None and t <= now and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d", t)]
    if not rows:
        m.log("WARNING: Open-Meteo returned no temperatures")
        return
    values = ", ".join(f"('{t}:00+00', {float(v)})" for t, v in rows)
    m.psql("INSERT INTO heat_weather (time, temp) VALUES " + values +
           " ON CONFLICT (time) DO UPDATE SET temp = EXCLUDED.temp, fetched = now()")
    m.log(f"Open-Meteo: {len(rows)} hourly temperatures ({rows[0][0]} .. {rows[-1][0]})")


def backfill_gas_market():
    """Hourly gas market prices since the first gas data from EnergyZero (the REST sensor only
    covers the last 3 days)."""
    start = m.psql("SELECT to_char(coalesce(heat_first(), now()) - INTERVAL '1 day', 'YYYY-MM-DD')")
    end = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 86400))
    try:
        with urllib.request.urlopen(ENERGYZERO.format(start=start, end=end), timeout=30) as r:
            prices = json.load(r)["Prices"]
    except (OSError, ValueError, KeyError) as e:
        m.log(f"WARNING: no EnergyZero gas prices ({e}); the REST sensor fills them from now on. "
              "Run again when there is internet.")
        return
    rows = [(p["readingDate"], float(p["price"])) for p in prices
            if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:00:00Z", p.get("readingDate", ""))
            and isinstance(p.get("price"), (int, float))]
    if not rows:
        m.log("WARNING: EnergyZero returned no gas prices")
        return
    m.psql("INSERT INTO heat_gas_market (time, price) VALUES "
           + ", ".join(f"('{t}', {v})" for t, v in rows)
           + " ON CONFLICT (time) DO UPDATE SET price = EXCLUDED.price, fetched = now()")
    m.log(f"EnergyZero: {len(rows)} hourly gas prices ({rows[0][0]} .. {rows[-1][0]})")


def views(ids, rows, gas_meter=None):
    """The heat views: the comparison on the dashboard Verwarming, hot water on Tapwater
    (host/ha/dashboards.py). 'gas_meter' is the P1 gas meter, for the age of the measurement
    in the table on Tapwater."""
    def e(uid):
        return ids.get(uid)

    def graph(title, uids, period, days, chart_type="bar", color="heat_demand"):
        return {"type": "statistics-graph", "title": title, "chart_type": chart_type,
                "entities": [{"entity": e(u), "color": dashboards.COLORS[color]} for u in uids if e(u)],
                "stat_types": ["change"],
                "period": period, "days_to_show": days}

    def md(title, uid, attribute):
        return {"type": "markdown", "title": title,
                "content": f"{{{{ state_attr('{e(uid)}', '{attribute}') }}}}"}

    def full(card):
        return {**card, "grid_options": {"columns": "full"}}

    calculation = [
        md("Hoe één minuut wordt berekend", "heat_explain", "uitleg"),
        {"type": "history-graph", "title": "Buitentemperatuur (48 uur)", "hours_to_show": 48,
         "entities": [e("heat_outdoor_temperature")]},
        graph("Warmtevraag per uur (48 uur)", ["heat_total_heat"], "hour", 2),
        {"type": "markdown", "title": "De formules", "content": FORMULAS},
    ]

    by_key = {p["key"] for p in rows}
    # Tapwater (user's request, 2026-11-11): only the table Nu, Dag, Week, Maand as on the
    # overviews, then the hot water per hour in litres (user's request, 2026-11-16; at the
    # temperature of the tank on Boilervat, from boiler.py, whole hours) and then the gas.
    table = dashboards.now_table([
        (e("heat_home_dhw_now"), "Nu"), (gas_meter, "_age:last_changed"),
        (e("heat_home_dhw_cost_now"), "Kosten nu"),
        (e("heat_home_dhw_today"), "Vandaag"), (e("heat_home_dhw_cost_today"), "Kosten vandaag"),
        (e("heat_home_dhw_week"), "Deze week"), (e("heat_home_dhw_cost_week"), "Kosten deze week"),
        (e("heat_home_dhw_month"), "Deze maand"), (e("heat_home_dhw_cost_month"), "Kosten deze maand"),
    ], *dashboards.TABLES["dhw"])
    cards = [table] if table else []
    if e("heat_total_gas_dhw"):
        # HA's date picker starts on today and steps through the days, as the power on
        # Zonnepanelen; one picker for both graphs.
        cards += dashboards.picked("dhw", {
            "type": "statistics-graph", "title": "Tapwater per uur", "chart_type": "bar",
            "entities": [{"entity": boiler.stat_id("tapwater"), "name": "Tapwater (L)",
                          "color": dashboards.COLORS["dhw_litres"]}],
            "stat_types": ["change"], "period": "hour"}, summary=[
                # The totals of the chosen days (user's request, 2026-11-17, instead of the
                # table on the overview).
                {"name": "Tapwater", "value": boiler.stat_id("tapwater"), "unit": "L"},
                {"name": "Gas", "value": boiler.GAS_DHW, "unit": "m³", "cost": boiler.GAS_DHW_COST}])
        cards += dashboards.picked("dhw", {
            "type": "statistics-graph", "title": "Gas voor tapwater per uur", "chart_type": "bar",
            "entities": [{"entity": e("heat_total_gas_dhw"), "name": "Gas tapwater",
                          "color": dashboards.COLORS["gas_dhw"]}],
            "stat_types": ["change"], "period": "hour"}, picker=False)
    dhw = {"type": "sections", "max_columns": 4, "title": "Tapwater", "path": "tapwater",
           "icon": "mdi:shower-head",
           "sections": [{"type": "grid", "column_span": 4, "cards": [full(c) for c in cards]}]
           } if cards else None
    boiler_page = boiler_view(e) if dhw else None
    litres_page = litres_view(e("heat_dhw_litres")) if dhw and e("heat_dhw_litres") else None
    grouped = {k for _, keys in GROUPS for k in keys} | set(DHW_KEYS) | set(GAS_KEYS)
    missing = sorted(by_key - grouped)
    settings = []
    for title, keys in GROUPS + ([("Overig", missing)] if missing else []):
        settings.append({"type": "entities", "title": title,
                         "entities": [f"input_number.heat_{k}" for k in keys if k in by_key]})
    settings.append({"type": "markdown", "content":
        "De stroomprijs van het contract komt van **Inkoopprijs normaal/dal** (dashboard "
        "Elektriciteit, pagina Net); de gasprijs staat op de pagina Gas; zolang die op 0 staan (en voor de tijd dat ze dat stonden), geldt *Stroomprijs "
        "contract als die bij Zonnepanelen ontbreekt*. Na een wijziging rekent martha binnen 5 minuten "
        "alles opnieuw uit."})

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

    if not ids:
        return {"heating": [], "dhw": []}
    heating = [("Berekening", "berekening", "mdi:calculator-variant-outline", calculation),
               ("Instellingen", "instellingen", "mdi:cog", settings)]
    # Kosten, Prognose and Aannames are not shown (user's request, 2026-11-11); their sensors stay.
    return {"heating": [{"title": t, "path": p, "icon": i, "cards": clean(c)} for t, p, i, c in heating],
            "dhw": [v for v in (dhw, boiler_page, litres_page) if v]}


def litres_view(sensor):
    """Berekening on Tapwater (user's request, 2026-11-16): how the litres on Tapwater and
    Boilervat come from the gas meter, step by step, with yesterday as the worked example
    (the sensor heat_dhw_litres, its attributes)."""
    def a(name, decimals=0):
        return ("{%% set v = state_attr('%(e)s', '%(a)s') %%}"
                "{%% if v is number %%}{{ ('%%.%(d)sf' %% v) | replace('.', ',') }}"
                "{%% else %%}–{%% endif %%}") % {"e": sensor, "a": name, "d": decimals}

    shower = ("{%% set l = state_attr('%(e)s', 'litres') %%}{%% set t = state_attr('%(e)s', 'temp') %%}"
              "{%% set c = state_attr('%(e)s', 'cold') %%}"
              "{%% if l is number and t is number and c is number %%}"
              "{{ (l * (t - c) / (40 - c)) | round(0) | int }}{%% else %%}–{%% endif %%}"
              ) % {"e": sensor}
    day = "{{ state_attr('%s', 'day') or '–' }}" % sensor   # a text, not a number
    content = (
        "De liters op Tapwater (*Tapwater per uur*) en Boilervat zijn liters water van de "
        f"temperatuur van het boilervat ({a('temp')} °C), berekend uit de gasmeter. Het voorbeeld "
        f"is gisteren ({day}).\n\n"
        "| Stap | Berekening | Gisteren |\n|---|---|---|\n"
        "| 1. Gas voor tapwater | De gasmeter meldt elke 5 minuten zijn stand; die stap wordt over "
        f"de 5 minuten verdeeld. Een melding van minstens {a('min_kw')} kW, hooguit "
        f"{a('max_minutes')} minuten achter elkaar, of een losse melding is warm water; de rest "
        f"is verwarming. | {a('gas', 3)} m³ |\n"
        f"| 2. Warmte in het water | m³ × {a('kwh_per_m3', 3)} kWh/m³ (verbrandingswaarde van "
        f"aardgas) × {a('eff')}% (rendement van de CV-ketel bij warm water) | {a('heat', 2)} kWh |\n"
        "| 3. Warmte per liter | 0,001163 kWh per liter per °C (4,186 kJ per kg per °C) × "
        f"({a('temp')} °C in het vat − {a('cold')} °C koud water) | {a('per_l', 4)} kWh/L |\n"
        f"| 4. Liters | warmte ÷ warmte per liter | **{a('litres')} L** van {a('temp')} °C |\n\n"
        f"Kort: 1 m³ gas voor tapwater is ongeveer **{a('litres_per_m3')} L** water van "
        f"{a('temp')} °C.\n\n"
        "**Op Boilervat** gaat het net zo, met de warmte van het vat in plaats van uit gas: "
        "*Tapwater uit het vat* = de warmte die uit het vat kwam ÷ de warmte per liter; *Warm "
        "water in het vat* = de warmte in het vat ÷ de warmte per liter.\n\n"
        "**Waar je op moet letten**\n"
        f"- Het zijn liters van {a('temp')} °C, niet wat er uit de kraan komt. Onder de douche "
        f"meng je met koud water tot ongeveer 40 °C: gisteren was dat zo'n {shower} L "
        f"douchewater (liters × ({a('temp')} − {a('cold')}) / (40 − {a('cold')})). Voor de "
        "grootte van het vat zijn liters van de temperatuur van het vat de juiste maat.\n"
        f"- Het rendement ({a('eff')}%) en het koude water ({a('cold')} °C) zijn aannames. Is "
        "de ketel bij warm water zuiniger, dan zijn alle liters naar verhouding hoger.\n"
        "- De herkenning kan zich vergissen: een korte stookbeurt van de verwarming kan als "
        "tapwater meetellen, en andersom.\n"
        "- Een andere temperatuur van het vat (op Boilervat, na *Opslaan en herberekenen*) "
        "verandert alle liters: hetere liters bevatten meer warmte, dus het worden er minder.\n"
        "- *Tapwater per uur* in liters toont alleen hele uren; het lopende uur verschijnt als "
        "het voorbij is.")
    return {"type": "sections", "max_columns": 4, "title": "Berekening", "path": "berekening",
            "icon": "mdi:calculator-variant-outline",
            "sections": [{"type": "grid", "column_span": 4, "cards": [
                {"type": "markdown", "content": content, "grid_options": {"columns": "full"}}]}]}


def boiler_view(e):
    """Boilervat on Tapwater (user's request, 2026-11-16, a first version, after the page
    Batterij): a hot water tank heated from the solar surplus by an element (COP 1) as a
    preheater of the gas boiler, simulated by boiler.py. The graphs first, then the settings
    with the button, how it works and the service level since the first measurement."""
    C = dashboards.COLORS
    summary = e("heat_boiler")

    def attr(name, decimals=2):
        return ("{%% set v = state_attr('%(e)s', '%(a)s') %%}"
                "{%% if v is number %%}{{ ('%%.%(d)sf' %% v) | replace('.', ',') }}"
                "{%% else %%}–{%% endif %%}") % {"e": summary, "a": name, "d": decimals}

    service = ("{%% set v = states('%s') %%}{%% if v | is_number %%}"
               "{{ ('%%.1f' %% (v | float)) | replace('.', ',') }}{%% else %%}–{%% endif %%}"
               % summary)
    rows = [("Warmte voor tapwater", attr("demand"), "kWh"),
            ("Uit het boilervat", attr("from_boiler"), "kWh"),
            ("&nbsp;&nbsp;als tapwater", attr("delivered_l", 0), "L"),
            ("Uit gas (CV-ketel)", attr("from_gas"), "kWh"),
            ("<b>Servicegraad</b>", f"<b>{service}</b>", "%"),
            ("Uit het overschot in het vat", attr("charged"), "kWh"),
            ("Warmteverlies van het vat", attr("loss"), "kWh"),
            ("Nog in het vat", attr("stored"), "kWh"),
            # What it saves (user's request, 2026-11-16): the gas not burnt at the gas price,
            # minus the feed-in compensation given up, and the costs of hot water without and
            # with the tank.
            ("Gas bespaard", attr("gas_saved", 3), "m³"),
            ("Bespaard op gas", attr("gas_value"), "€"),
            ("Gemiste terugleververgoeding", attr("feed_in_lost"), "€"),
            ("<b>Netto besparing</b>", f"<b>{attr('net_saving')}</b>", "€"),
            ("Kosten tapwater zonder boilervat", attr("cost_without"), "€"),
            ("Kosten tapwater met boilervat", attr("cost_with"), "€")]
    since = "{{ state_attr('%s', 'since') or '–' }}" % summary
    table = (f"**Servicegraad sinds {since}** (" + attr("volume", 0) + " L)\n\n<table>" + "".join(
        f'<tr><td>{label}</td><td align="right">{value} {unit}</td></tr>'
        for label, value, unit in rows) + "</table>\n\n"
        "Servicegraad = uit het boilervat / warmte voor tapwater. Opgewarmd = uit het boilervat "
        "+ warmteverlies + nog in het vat. Netto besparing = bespaard op gas − gemiste "
        "terugleververgoeding (wat het overschot in het vat aan het net had opgeleverd). Kosten "
        "met boilervat = het gas dat overblijft + de gemiste terugleververgoeding."
        ) if summary else None
    cards = [
        # First the litres delivered from the tank as tap water (user's request, 2026-11-16),
        # in the colour of Uit boilervat; then the litres in the tank; then as Opwek met
        # batterij the surplus, into the tank or to the grid, and as Levering met batterij the
        # heat for hot water, from the tank or from gas.
        *dashboards.picked("boiler", {
            "type": "statistics-graph", "title": "Tapwater uit het vat", "chart_type": "bar",
            "stat_types": ["change"],
            "entities": [{"entity": boiler.stat_id("delivered"), "name": "Uit boilervat (L)",
                          "color": C["boiler_out"]}]}),
        {"type": "statistics-graph", "title": "Warm water in het vat", "chart_type": "line",
         "stat_types": ["mean"], "energy_date_selection": True,
         "collection_key": dashboards.COLLECTIONS["boiler"],
         "entities": [{"entity": boiler.stat_id("level"), "name": "Warm water (L)",
                       "color": C["boiler_level"]}]},
        {"type": "statistics-graph", "title": "Overschot met boilervat",
         "chart_type": "bar-stack", "stat_types": ["change"], "energy_date_selection": True,
         "collection_key": dashboards.COLLECTIONS["boiler"],
         "entities": [{"entity": boiler.stat_id("charge"), "name": "Naar boilervat",
                       "color": C["boiler"]},
                      {"entity": boiler.stat_id("grid_export"), "name": "Naar het net",
                       "color": C["pv_export"]}]},
        {"type": "statistics-graph", "title": "Tapwater met boilervat",
         "chart_type": "bar-stack", "stat_types": ["change"], "energy_date_selection": True,
         "collection_key": dashboards.COLLECTIONS["boiler"],
         "entities": [{"entity": boiler.stat_id("from_boiler"), "name": "Uit boilervat",
                       "color": C["boiler_out"]},
                      {"entity": boiler.stat_id("from_gas"), "name": "Uit gas",
                       "color": C["gas_dhw"]}]},
        {"type": "entities", "title": "Instellingen",
         "entities": [f"input_number.{k}" for k in boiler.SETTINGS]},
        {"type": "button", "name": "Opslaan en herberekenen", "icon": "mdi:content-save",
         "show_state": False,
         "tap_action": {"action": "perform-action", "perform_action": "input_button.press",
                        "target": {"entity_id": boiler.BUTTON}}},
        {"type": "markdown", "content":
            "**Werking**\n"
            "- **Opwarmen** met het overschot van de panelen, wat anders naar het net gaat, met "
            "een element (COP 1: 1 kWh stroom geeft 1 kWh warmte). Nooit sneller dan het "
            "vermogen, nooit warmer dan de maximale temperatuur.\n"
            "- **Voorverwarmen**: het tapwater gaat eerst door het vat. Wat het water daar "
            "warmer wordt dan het koude water (10 °C), hoeft de CV-ketel niet meer te doen; de "
            "rest stookt de CV met gas.\n"
            "- **Warmteverlies**: per dag het ingestelde verlies bij een vol vat, naar "
            "verhouding van de warmte in het vat.\n\n"
            "Gerekend per minuut op alle metingen, vanaf de eerste (" + since + ") met een leeg "
            "vat, tot het laatste hele uur, met de opgeslagen instellingen, los van de batterij. "
            "Vóór 11-11-2026 leverden de panelen niets, dus bleef het vat leeg. De warmte voor tapwater is die van de herkenning op deze pagina (gas × "
            "verbrandingswaarde × rendement CV-ketel bij warm water). Een opzet: het vat is "
            "overal even warm, en elke warmte in het vat telt, hoe weinig ook. Een gewijzigde "
            "instelling telt pas na *Opslaan en herberekenen*; martha rekent het dan binnen "
            "enkele seconden opnieuw uit. Herlaad de pagina om het te zien."},
        *([{"type": "markdown", "content": table}] if table else []),
    ]
    return {"type": "sections", "max_columns": 4, "title": "Boilervat", "path": "boilervat",
            "icon": "mdi:water-boiler",
            "sections": [{"type": "grid", "column_span": 4,
                          "cards": [{**c, "grid_options": {"columns": "full"}} for c in cards]}]}


FORMULAS = """\
| Stap | Formule |
|---|---|
| Gas per minuut | meterstap / 5, over de 5 minuten vóór de melding |
| Warm water | een melding van minstens 8 kW, hooguit 20 minuten achter elkaar, of een losse melding; de rest is verwarming |
| Nuttige warmte | gas × 9,769 kWh/m³ × rendement ketel (verwarming of warm water) |
| Graaduren | max(0, stookgrens − buiten) / 60, per minuut |
| Stooklijn | aanvoer = min + (ontwerp − min) × (stookgrens − buiten) / (stookgrens + 10) |
| COP | Carnot-rendement × (aanvoer + 273,15) / max(aanvoer − buiten, 5) × (1 − ontdooien onder 6 °C), tussen 1 en het maximum |
| Warmtepomp | verwarming / COP + warm water / COP warm water; boven het vermogen per uur: element (COP 1) |
| Stroomkosten | eerst uit het zonne-overschot van die minuut (gemiste terugleververgoeding), de rest × stroomprijs |
| Gaskosten | m³ × gasprijs |
| Marktprijs | (day-ahead-prijs + opslag + energiebelasting) × (1 + btw); stroom per kwartier (Nord Pool), gas per uur (EnergyZero) |
| Vaste kosten | gasaansluiting per maand / minuten in de maand; onderhoud per jaar / minuten in het jaar |
| Warmteverlies H | Σ warmte verwarming / Σ graaduren over volledige, gemeten dagen; zolang onzeker geijkt op het jaarverbruik |
| Prognose | per uur van 2019: H × max(0, stookgrens − buiten), plus het gemeten warm water per dag |
"""


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--no-backfill", action="store_true",
                   help="do not fetch the outdoor temperature history from Open-Meteo")
    a = p.parse_args()
    if os.geteuid() != 0:
        raise m.Error("run as root (sudo)")
    token = m.read_env(m.ROOT_ENV).get("HA_TOKEN")
    if not token:
        raise m.Error(f"no HA_TOKEN in {m.ROOT_ENV}; run 'sudo martha-ha token' first")

    check_schema()
    m.backup("before-heat")
    write_gas_role(token)
    storage_changed = setup_solar.patch_storage()
    ws = m.WebSocket(m.HA_URL, token)
    try:
        weather = weather_entity(ws)
    finally:
        ws.close()
    m.log(f"weather entity: {weather}")
    deployed = deploy_package(weather)
    if storage_changed and not deployed:
        setup_solar.restart()
    rows = params()
    ws = m.WebSocket(m.HA_URL, token)
    try:
        create_helpers(ws, rows)
        create_boiler_helpers(ws)
        remove_old_sensors(ws)
        ids = heat_entities(ws)
        for uid, role in (("heat_outdoor_temperature", "outdoor_temp"), ("heat_gas_market", "gas_market")):
            if uid not in ids:
                raise m.Error(f"sensor {uid} not found; check packages/heat.yaml")
            set_role(role, ids[uid])
        m.log(f"{len(ids)} heat sensors: " + ", ".join(sorted(ids.values())))
        dashboards.write(ws, token)
    finally:
        ws.close()
    if not a.no_backfill:
        backfill_weather(token)
        backfill_gas_market()
    # Calculate everything now instead of waiting for the job.
    m.psql("CALL heat_job(0, NULL)")
    m.psql("SELECT heat_results()")
    m.log("calculated: " + m.psql("SELECT format('%s days, %s minutes', round((sum(minutes) / 1440.0)::numeric, 1), "
                                  "sum(minutes)) FROM heat_1d"))
    # The hot water tank on the page Boilervat, from the minutes just calculated.
    ws = m.WebSocket(m.HA_URL, token)
    try:
        boiler.run(ws, token, force=True)
    finally:
        ws.close()


if __name__ == "__main__":
    try:
        main()
    except m.Error as e:
        sys.exit(f"setup_heat: {e}")
