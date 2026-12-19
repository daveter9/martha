#!/usr/bin/env python3
"""The dashboards per domain (DESIGN.md, C25): Elektriciteit, Verwarming and Tapwater.

Every setup script (setup_p1, setup_solar, setup_heat) ends with write(), which rebuilds all
three from what is installed, so the order of the scripts does not matter. It can also be run
on its own, as root on martha:

    sudo python3 /usr/local/lib/martha/dashboards.py

The cards themselves are defined next to the sensors they show, in views() of each setup
script. A domain without any views is not created; the dashboards of the earlier layout
(per source: P1-meter, Zonnepanelen, Warmtepomp) are removed.
"""

import hashlib
import os
import sys
import time

sys.path.insert(0, "/usr/local/lib/martha")
import martha_ha as m  # noqa: E402

# url_path (HA requires a hyphen), title, icon
DASHBOARDS = {
    "electricity": ("huis-elektriciteit", "Elektriciteit", "mdi:flash"),
    "heating": ("huis-verwarming", "Verwarming", "mdi:radiator"),
    "dhw": ("huis-tapwater", "Tapwater", "mdi:shower-head"),
}
OLD = ("p1-meter", "zonne-energie", "warmte-pomp")

HEADINGS_GAS = "Gas"   # user's request, 2026-11-17; before, Gasmeter
# Pages whose button is on the start screen under the gas flow, not on the overview of their
# dashboard, and that go back to the start screen (user's request, 2026-11-17: Gas).
START_PAGES = {("heating", "gas")}
# Every page starts with a title that says what is on it (C25), by dashboard and view path;
# no subtitle under it (user's request, 2026-11-11).
HEADINGS = {
    ("electricity", "gebruik-woning"): "Gebruik woning",
    ("electricity", "levering"): "Levering",
    ("electricity", "net"): "Net",
    ("electricity", "zonnepanelen"): "Zonnepanelen",
    ("electricity", "batterij"): "Batterij",
    ("electricity", "batterij-instellingen"): "Instellingen batterij",
    ("heating", "gas"): HEADINGS_GAS,
    ("heating", "berekening"): "Berekening",
    ("heating", "instellingen"): "Instellingen verwarming",
    ("dhw", "boilervat"): "Boilervat",
    ("dhw", "berekening"): "Berekening liters",
}
# Built-in panels hidden from the sidebar (C24). They stay loaded: the dashboards need history
# (history graphs) and energy (period selection); logbook and media come with them.
HIDDEN_PANELS = ["home", "energy", "logbook", "history", "media-browser"]


# HA's date pickers with their own period (collection) per graph; martha-defaults.js gives
# each its default period: today, or this week for the gas (user's requests, 2026-11-11 and
# 2026-11-13).
COLLECTIONS = {"solar": "energy_martha_solar",
               "use": "energy_martha_use", "gas": "energy_martha_gas", "dhw": "energy_martha_dhw",
               "battery": "energy_martha_battery", "boiler": "energy_martha_boiler",
               "grid": "energy_martha_grid"}


def picked(name, graph, toggle=False, picker=True, summary=None, total_name=None):
    """A date picker and the statistics-graph 'graph' that follows it, in the collection
    COLLECTIONS[name]. 'toggle': for a day per 5 minutes, with a toggle to per hour
    (martha-period-graph.js; user's request, 2026-11-14). 'picker' False: only the graph, on
    the picker of an earlier graph in the same collection. 'summary': the totals of the chosen
    days next to the title, as rows {name, value, unit, cost} (statistic ids; user's request,
    2026-11-17, instead of the tables)."""
    key = COLLECTIONS[name]
    graph = {**graph, "energy_date_selection": True, "collection_key": key}
    if toggle or summary:
        graph = {"type": "custom:martha-period-graph", "card": graph,
                 **({"summary": summary, "toggle": bool(toggle)} if summary else {}),
                 **({"total_name": total_name} if total_name else {})}
    return ([{"type": "energy-date-selection", "collection_key": key}] if picker else []) + [graph]


def heading(title, subtitle=""):
    content = f"# {title}\n{subtitle}" if subtitle else f"# {title}"
    return {"type": "markdown", "text_only": True, "content": content,
            "grid_options": {"columns": "full"}}


# Fixed colours in all graphs (user's request, 2026-11-13), unique application-wide (user's
# request, 2026-11-16): every series gets its own, really different colour, not a shade, and
# the same series has the same colour on every page. Gas is green; heating and hot water each
# have their own. Our own cards (host/ha/www/*.js) use the same values.
COLORS = {
    "grid": "#9e9e9e",               # Net: from the grid (grey)
    "grid_tariffs": ["#795548", "#546e7a"],   # Dal (brown), Normaal (blue grey)
    "pv": "#fdd835",                 # Opwek, Zonnepanelen: what the panels generate (yellow)
    "pv_self": "#c0ca33",            # PV, Naar het huis: solar used in the house (lime)
    "pv_export": "#00897b",          # Naar het net, Teruglevering (teal)
    "home": "#1e88e5",               # Gebruik, Woning: the use of the house (blue)
    "battery": "#e91e63",            # Batterij opladen (pink)
    "battery_discharge": "#8e24aa",  # Batterij ontladen (purple)
    "battery_level": "#3949ab",      # Lading van de batterij (indigo)
    "battery_cost": "#d500f9",       # Kosten of the battery: cycles x cycle price (magenta;
                                     # black was invisible in the dark theme, 2026-11-17)
    "battery_profit": "#7cb342",     # Netto winst of the battery: yield - costs (light green)
    "grid_no_battery": "#00c853",    # Zonder batterij: the power from the grid as measured,
                                     # next to Met batterij in grey (spring green)
    "gas": "#43a047",                # gas, all of it (green)
    "gas_space": "#e53935",          # gas for heating (red)
    "gas_cost": "#c2185b",           # Kosten of gas in euros (raspberry)
    "gas_dhw": "#00acc1",            # gas for hot water (cyan)
    "dhw_litres": "#1565c0",         # Tapwater in litres (dark blue)
    "heat_demand": "#f4511e",        # Warmtevraag: useful heat (deep orange)
    "boiler": "#fb8c00",             # Naar boilervat: surplus into the tank (orange)
    "boiler_out": "#ab47bc",         # Uit boilervat: hot water from the tank (orchid)
    "boiler_level": "#9e9d24",       # Warm water in het vat (olive)
    "room_temp": "#ffb300",          # thermostat: Huidige temperatuur (amber)
    "setpoint": "#5e35b1",           # thermostat: Doeltemperatuur (deep purple)
    "outdoor": "#039be5",            # Buiten: outdoor temperature (light blue)
    # thermostat graph: a room with a radiator valve each, in the order of their names
    # (user's request, 2026-12-07): mint, coral, sand, lavender, maroon, chartreuse.
    "rooms": ["#1de9b6", "#ff8a80", "#d4b483", "#b39ddb", "#880e4f", "#aeea00"],
}
_ALL = [c for v in COLORS.values() for c in (v if isinstance(v, list) else [v])]
assert len(_ALL) == len(set(_ALL)), "every series needs its own colour (C27)"


# The fixed layout of a page with use and costs over time (C25): today first, then ever longer
# ranges as you scroll down; details last. label, calendar period, graph period, days shown.
RANGES = [("Deze dag", "day", "hour", 1, "per uur"),
          ("Deze week", "week", "day", 7, "per dag"),
          ("Deze maand", "month", "day", 30, "per dag"),
          ("Dit jaar", "year", "month", 365, "per maand")]


def page(title, path, icon, usage=(), costs=(), today=(), details=()):
    """A sections view: Deze dag, Deze week, Deze maand, Dit jaar, Details. 'usage' and 'costs'
    are (entity_id, name) pairs of sensors with long-term statistics (state_class total or
    total_increasing); each range shows their change in that calendar period and a graph.
    'today' are extra cards at the top (what happens now), 'details' extra cards at the end.
    Returns None when there is nothing to show."""
    usage = [(e, n) for e, n in usage if e]
    costs = [(e, n) for e, n in costs if e]
    if not (usage or costs or today):
        return None

    def stat(entity, name, calendar):
        card = {"type": "statistic", "entity": entity, "stat_type": "change",
                "period": {"calendar": {"period": calendar}}}
        if name:
            card["name"] = name
        return card

    def graph(name, pairs, period, days):
        return {"type": "statistics-graph", "title": name, "chart_type": "bar",
                "entities": [{"entity": e, "name": n} if n else e for e, n in pairs],
                "stat_types": ["change"], "period": period, "days_to_show": days,
                "grid_options": {"columns": "full"}}

    sections = []
    for i, (label, calendar, period, days, per) in enumerate(RANGES):
        cards = [{"type": "heading", "heading": label}]
        if i == 0:
            cards += list(today)
        cards += [stat(e, n, calendar) for e, n in usage + costs]
        if usage:
            cards.append(graph(f"Gebruik {per}", usage, period, days))
        if costs:
            cards.append(graph(f"Kosten {per}", costs, period, days))
        sections.append({"type": "grid", "cards": cards})
    kept = []
    for c in details:
        if c and "entities" in c:
            c = {**c, "entities": [x for x in c["entities"]
                                   if x and (not isinstance(x, dict) or x.get("entity"))]}
        if c and (c.get("entities") or c.get("type") == "markdown" or c.get("entity")):
            kept.append(c)   # a card without entities is an error in the frontend
    details = kept
    if details:
        sections.append({"type": "grid", "cards": [{"type": "heading", "heading": "Details"}, *details]})
    return {"type": "sections", "max_columns": 4, "title": title, "path": path, "icon": icon,
            "sections": sections}


def collect(ws, token):
    """The views per domain, from each part that is installed."""
    import setup_heat
    import setup_p1
    import setup_solar
    out = {k: [] for k in DASHBOARDS}
    solar = setup_solar.sql_entities(ws)
    try:
        rows = setup_heat.params()
    except m.Error:   # heat.sql not applied
        rows = []
    heat = setup_heat.heat_entities(ws, wait=0) if rows else {}

    p1_ids, net = {}, None
    entry = setup_p1.dsmr_entry(token)
    if entry:
        p1_ids = setup_p1.by_key(ws, entry)
        # Gebruik woning shows the use of the house, grid plus solar, when the panels are there.
        p1 = setup_p1.views(p1_ids, use_total=solar.get("solar_total_use"),
                              use_power=heat.get("heat_home_elec_power"),
                              import_total=solar.get("solar_total_import"), costs=bool(solar))
        # The page Net goes to setup_solar.views(), which puts its button on Levering and
        # the contract settings on it.
        net = next((v for v in p1["electricity"] if v["path"] == "net"), None)
        out["electricity"] += [v for v in p1["electricity"] if v is not net]
        out["heating"] += p1["gas"]

    out["electricity"] += setup_solar.views(solar, use_power=heat.get("heat_home_elec_power"),
                                            net=net)
    # Levering first, so its button is on the left, Gebruik woning next to it (user's request,
    # 2026-11-16); the rest keeps its order.
    # Prognose last (user's request, 2026-11-19: under Levering).
    out["electricity"].sort(key=lambda v: (v["path"] != "levering", v["path"] == "prognose"))
    if rows:
        h = setup_heat.views(heat, rows, p1_ids.get("gas_meter_reading"))
        out["heating"] += h["heating"]
        out["dhw"] += h["dhw"]
    # Start screen and overviews: use and costs now and today (heat_home in heat.sql).
    gas_meter = p1_ids.get("gas_meter_reading")
    # Electricity use: import plus solar self-use, wherever it comes from (heat_home).
    home = {"electricity": [(heat.get("heat_home_elec_now") or p1_ids.get("current_electricity_usage"), "Nu"),
                            (p1_ids.get("current_electricity_usage"), "_age:last_reported"),
                            (heat.get("heat_home_elec_today"), "Vandaag"),
                            (heat.get("heat_home_elec_cost_now"), "Kosten nu"),
                            (heat.get("heat_home_elec_cost_today"), "Kosten vandaag"),
                            # Week and month: only on the overviews, not on the start screen.
                            (heat.get("heat_home_elec_week"), "Deze week"),
                            (heat.get("heat_home_elec_cost_week"), "Kosten deze week"),
                            (heat.get("heat_home_elec_month"), "Deze maand"),
                            (heat.get("heat_home_elec_cost_month"), "Kosten deze maand")],
            "heating": [(heat.get("heat_home_space_now"), "Nu"),
                        (gas_meter, "_age:last_changed"),
                        (heat.get("heat_home_space_today"), "Vandaag"),
                        (heat.get("heat_home_space_cost_now"), "Kosten nu"),
                        (heat.get("heat_home_space_cost_today"), "Kosten vandaag"),
                        (heat.get("heat_home_space_week"), "Deze week"),
                        (heat.get("heat_home_space_cost_week"), "Kosten deze week"),
                        (heat.get("heat_home_space_month"), "Deze maand"),
                        (heat.get("heat_home_space_cost_month"), "Kosten deze maand")],
            "dhw": [(heat.get("heat_home_dhw_now"), "Nu"),
                    (gas_meter, "_age:last_changed"),
                    (heat.get("heat_home_dhw_today"), "Vandaag"),
                    (heat.get("heat_home_dhw_cost_now"), "Kosten nu"),
                    (heat.get("heat_home_dhw_cost_today"), "Kosten vandaag"),
                    (heat.get("heat_home_dhw_week"), "Deze week"),
                    (heat.get("heat_home_dhw_cost_week"), "Kosten deze week"),
                    (heat.get("heat_home_dhw_month"), "Deze maand"),
                    (heat.get("heat_home_dhw_cost_month"), "Kosten deze maand")]}
    return out, home, (p1_ids, solar, heat)


def write(ws, token):
    views, home, (p1_ids, solar_ids, heat_ids) = collect(ws, token)
    write_energy(ws, p1_ids, solar_ids)
    write_resource(ws, "martha-defaults.js")
    write_resource(ws, "martha-period-graph.js")
    write_resource(ws, "martha-power-graph.js")
    existing = {d["url_path"]: d for d in ws.call("lovelace/dashboards/list")}
    start_pages, start_gas = [], []
    # On the start screen (user's request, 2026-11-16; before, on the overviews of
    # Elektriciteit and Verwarming, and not shown twice): where the power comes from and goes
    # to, now, and where the gas goes, each with its buttons right under it, without a page
    # in between (write_start). Our own cards: HA's power-sankey always shows "untracked
    # consumption" (C25).
    extra, flows = {}, {}
    if "current_electricity_usage" in p1_ids and write_resource(ws, "martha-power-flow.js"):
        card = {"type": "custom:martha-power-flow", "title": DASHBOARDS["electricity"][1],
                "grid_import": p1_ids["current_electricity_usage"],
                # How long ago the last telegram came (user's request, 2026-11-16).
                "age": p1_ids["current_electricity_usage"], "age_attribute": "last_reported"}
        if p1_ids.get("current_electricity_delivery"):
            card["grid_export"] = p1_ids["current_electricity_delivery"]
        if solar_ids.get("solar_growatt_power"):
            card["solar"] = solar_ids["solar_growatt_power"]
        flows["electricity"] = card
    # On Verwarming: squares with the outdoor temperature and every room, the thermostat of the
    # living room and a thermostat card per radiator valve on Zigbee (user's request,
    # 2026-12-05), each under HA's history graph (2026-12-07). Our own graph of the thermostat
    # is gone (user's request, 2026-12-07), and with it its card.
    import setup_thermostat
    drop_resource(ws, "martha-thermostat-graph.js")
    write_resource(ws, "martha-room-square.js")   # the squares at the top
    write_resource(ws, "martha-graph-link.js")    # a tap on a graph opens HA's history
    climate = setup_thermostat.climate_entity(ws, wait=0)
    valves = setup_thermostat.radiators(ws)
    if climate or valves:
        extra["heating"] = setup_thermostat.extra(
            climate, outdoor=heat_ids.get("heat_outdoor_temperature"), valves=valves,
            batteries=setup_thermostat.batteries(ws), gas=p1_ids.get("gas_meter_reading"),
            sensors=setup_thermostat.room_sensors(ws, valves))
    # Where the gas goes now: heating and hot water (martha-gas-flow.js).
    space, dhw = heat_ids.get("heat_home_space_now"), heat_ids.get("heat_home_dhw_now")
    if space and dhw and write_resource(ws, "martha-gas-flow.js"):
        flows["gas"] = {"type": "custom:martha-gas-flow", "title": "Gas", "space": space,
                        "dhw": dhw,
                        # The gas meter only changes with use: its last change.
                        **({"age": p1_ids["gas_meter_reading"], "age_attribute": "last_changed"}
                           if p1_ids.get("gas_meter_reading") else {})}
    # The page Gas. The graph per meter report (martha-gas-split.js) and its page Gas verdeeld
    # are gone (user's request, 2026-11-17): Gasverbruik itself shows heating and hot water.
    gas_page = next((v for v in views["heating"] if v["path"] == "gas"), None)
    if gas_page:
        if heat_ids:
            import boiler
            cards = gas_page["sections"][0]["cards"]
            at = next((i + 1 for i, c in enumerate(cards) if c.get("type") == "statistics-graph"),
                      len(cards))
            # Next to the title of Gasverbruik the totals of the chosen days, heating and hot
            # water in m³ and euros (user's request, 2026-11-17, instead of the table on the
            # overview of Verwarming).
            if at and cards[at - 1].get("type") == "statistics-graph":
                graph = {k: v for k, v in cards[at - 1].items() if k != "grid_options"}
                # The bars split: heating at the bottom, hot water on top (user's request,
                # 2026-11-17; before, the gas meter as one bar). Whole hours (boiler.py).
                graph.update(chart_type="bar-stack", entities=[
                    {"entity": boiler.GAS_SPACE, "name": "Verwarming", "color": COLORS["gas_space"]},
                    {"entity": boiler.GAS_DHW, "name": "Tapwater", "color": COLORS["gas_dhw"]}])
                cards[at - 1] = {
                    "type": "custom:martha-period-graph", "card": graph, "toggle": False,
                    "grid_options": {"columns": "full"}, "summary": [
                        {"name": "Verwarming", "value": boiler.GAS_SPACE, "unit": "m³",
                         "cost": boiler.GAS_SPACE_COST},
                        {"name": "Tapwater", "value": boiler.GAS_DHW, "unit": "m³",
                         "cost": boiler.GAS_DHW_COST}]}
            # The graph Kosten is gone (user's request, 2026-11-17): the euros are next to the
            # title of Gasverbruik.
        # At the bottom the gas price of the contract (user's request, 2026-11-17; before, on
        # Instellingen of Verwarming).
        if heat_ids:
            import setup_heat
            gas_page["sections"][0]["cards"].append({
                "type": "entities", "title": "Contract (geldt vanaf het moment van wijzigen)",
                "entities": [f"input_number.heat_{k}" for k in setup_heat.GAS_KEYS],
                "grid_options": {"columns": "full"}})
    # Under the use on Elektriciteit: from the grid and from the panels (user's request,
    # 2026-11-11); without the panels the use is all from the grid.
    splits = {}
    if solar_ids.get("solar_home_self_now"):
        splits["electricity"] = [
            (f"&nbsp;&nbsp;{label}", [(ids.get(f"{prefix}_now"), "Nu"), (ids.get(f"{prefix}_today"), "Vandaag"),
                                      (ids.get(f"{prefix}_week"), "Deze week"),
                                      (ids.get(f"{prefix}_month"), "Deze maand")])
            for label, ids, prefix in (("uit net", heat_ids, "heat_home_import"),
                                       ("uit pv", solar_ids, "solar_home_self"))]
    for key, (path, title, icon) in DASHBOARDS.items():
        if not views[key]:
            continue
        pages = views[key]
        # Tapwater (user's request, 2026-11-11): the overview with the graph of the page
        # Tapwater under its table, no page Gas; the other pages (Boilervat, user's request,
        # 2026-11-16) get a button.
        if key == "dhw":
            dhw_page = next((v for v in pages if v["path"] == "tapwater"), None)
            if dhw_page:
                extra["dhw"] = [c for s in dhw_page.get("sections", []) for c in s["cards"]
                                if "<table" not in c.get("content", "")]
            pages = [v for v in pages if v["path"] != "tapwater"]
        # Progressive disclosure: an overview, the pages as subviews that go back to it.
        # A page with a 'parent' gets no button on the overview; its parent page has one, and
        # its back arrow goes there (Zonnepanelen under Levering, user's request, 2026-11-16).
        # No table on the overviews (user's request, 2026-11-17): the totals of the chosen
        # days are next to the titles of the graphs (picked(summary=...)).
        first = overview(path, title, [v for v in pages if not v.get("parent")
                                       and (key, v["path"]) not in START_PAGES],
                         home.get(key, []), extra.get(key, []), TABLES.get(key),
                         splits.get(key, ()), use=False)

        # No table on Levering (user's request, 2026-11-17): the totals of the chosen days are
        # next to the title of its graph (setup_solar.views, martha-period-graph.js).

        # The pages of Elektriciteit have their buttons on the start screen, under the power
        # flow, and go back to it (user's request, 2026-11-16); the overview stays for the
        # sidebar.
        if key == "electricity":
            start_pages = [(v["title"], v.get("icon"), f"/{path}/{v['path']}")
                           for v in pages if not v.get("parent")]
        # Pages with their button on the start screen, under the gas flow, instead of on
        # their overview (START_PAGES).
        start_gas += [(v["title"], v.get("icon"), f"/{path}/{v['path']}")
                      for v in pages if (key, v["path"]) in START_PAGES]

        def back(v, key=key, path=path):
            if v.get("parent"):
                return f"/{path}/{v['parent']}"
            if key == "electricity" or (key, v["path"]) in START_PAGES:
                return START
            return f"/{path}/overzicht"
        views[key] = [titled(first, (title, ""), START)] + [
            {**titled(v, (HEADINGS.get((key, v["path"]), v["title"]), ""), back(v)),
             "subview": True, "back_path": back(v)} for v in pages]
        if path not in existing:
            ws.call("lovelace/dashboards/create", url_path=path, title=title, icon=icon,
                    show_in_sidebar=True, require_admin=False, mode="storage")
        ws.call("lovelace/config/save", url_path=path,
                config={"title": title, "views": views[key]})
        m.log(f"dashboard {title}: {m.HA_URL}/{path} ({len(views[key])} pages)")
    for path in OLD:
        if path in existing:
            ws.call("lovelace/dashboards/delete", dashboard_id=existing[path]["id"])
            m.log(f"removed old dashboard /{path}")
    shown = [k for k in DASHBOARDS if views[k]]
    write_sidebar(ws, [DASHBOARDS[k][0] for k in shown])
    # The start screen: under the power flow the pages of Elektriciteit, under the gas flow
    # the dashboards that use gas.
    groups = [(flows.get("electricity"), start_pages),
              # Gas on the left (user's request, 2026-11-17).
              (flows.get("gas"), start_gas + [
                  (DASHBOARDS[k][1], DASHBOARDS[k][2], f"/{DASHBOARDS[k][0]}")
                  for k in ("heating", "dhw") if k in shown])]
    write_start(ws, groups)   # last: it may restart HA


CARDS = m.CONFIG + "/www/martha/"   # our own cards, installed by install.sh


def write_resource(ws, name):
    """Our own card 'name' as a Lovelace resource, with a hash of the file in the URL so
    browsers load a new version. Returns False when install.sh has not installed the card."""
    try:
        with open(CARDS + name, "rb") as f:
            digest = hashlib.sha1(f.read()).hexdigest()[:10]
    except OSError:
        return False
    url = f"/local/martha/{name}?v={digest}"
    resources = ws.call("lovelace/resources")
    mine = [r for r in resources if r["url"].split("?")[0] == f"/local/martha/{name}"]
    if any(r["url"] == url for r in mine):
        return True
    for r in mine:
        ws.call("lovelace/resources/delete", resource_id=r["id"])
    ws.call("lovelace/resources/create", res_type="module", url=url)
    m.log(f"lovelace resource: {url}")
    return True


def drop_resource(ws, name):
    """Remove the Lovelace resource of a card of ours that is gone; install.sh removes its file."""
    for r in ws.call("lovelace/resources"):
        if r["url"].split("?")[0] == f"/local/martha/{name}":
            ws.call("lovelace/resources/delete", resource_id=r["id"])
            m.log(f"lovelace resource removed: {r['url']}")


def write_energy(ws, p1, solar):
    """HA's energy settings (C25): the grid per tariff
    from the P1 meter, with the power now on the first, and the solar panels once the
    inverter is connected (setup_solar.py --inverter). Written only when it changed."""
    if "electricity_used_tariff_1" not in p1:
        return
    sources = []
    for n, power in ((1, True), (2, False)):
        src = {"type": "grid", "stat_energy_from": p1.get(f"electricity_used_tariff_{n}"),
               "stat_energy_to": p1.get(f"electricity_delivered_tariff_{n}"),
               "stat_cost": None, "entity_energy_price": None, "number_energy_price": None,
               "stat_compensation": None, "entity_energy_price_export": None,
               "number_energy_price_export": None, "cost_adjustment_day": 0.0,
               "name": "Net dal" if n == 1 else "Net normaal"}
        if power and "current_electricity_usage" in p1:
            src["power_config"] = {"stat_rate_from": p1["current_electricity_usage"],
                                   "stat_rate_to": p1.get("current_electricity_delivery")
                                   or p1["current_electricity_usage"]}
        sources.append(src)
    if solar.get("solar_growatt_energy_total"):
        src = {"type": "solar", "stat_energy_from": solar["solar_growatt_energy_total"],
               "config_entry_solar_forecast": None, "name": "Zonnepanelen"}
        if solar.get("solar_growatt_power"):
            src["stat_rate"] = solar["solar_growatt_power"]
        sources.append(src)
    try:
        current = ws.call("energy/get_prefs").get("energy_sources")
    except m.Error:   # no energy settings yet
        current = None
    wanted = [{k: v for k, v in x.items()} for x in sources]

    def key(srcs):
        return [{k: x.get(k) for k in ("type", "stat_energy_from", "stat_energy_to", "name")}
                for x in srcs or []]
    if key(current) != key(wanted):
        ws.call("energy/save_prefs", energy_sources=wanted)
        m.log(f"energy settings: {len(wanted)} sources (grid per tariff" + (", solar)" if len(wanted) > 2 else ")"))


def overview(path, title, subviews, values, extra=(), table=None, split=(), use=True):
    """Progressive disclosure (C25): a dashboard opens on an overview with its use now and
    today and a button per page; the pages are subviews (no tab bar, a back arrow). With
    'table' (the unit labels of the use and the costs row) the use is a table instead of
    blocks (now_table), with the extra rows 'split'. 'use' False: without the use."""
    buttons = [{"type": "button", "name": v["title"], "icon": v.get("icon"), "show_state": False,
                "tap_action": {"action": "navigate", "navigation_path": f"/{path}/{v['path']}"}}
               for v in subviews]
    top = (None if not use else now_table(values, *table, split=split) if table
           else now_today(values, horizontal=True))
    # First the first graph (with its date picker), then the buttons, then the rest: the table
    # and the other graphs (user's request, 2026-11-17, as on Levering; before, the table, the
    # graphs and the buttons at the bottom).
    extra = list(extra)
    n = next((i + 1 for i, c in enumerate(extra) if c.get("type") != "energy-date-selection"), 0)
    cards = [*extra[:n],
             {"type": "grid", "columns": 3, "square": False, "cards": buttons} if buttons else None,
             top, *extra[n:]]
    return {"title": title, "path": "overzicht", "icon": "mdi:view-dashboard",
            "cards": [c for c in cards if c]}


START = "/lovelace/thuis"


GRAPHS = ("statistics-graph", "history-graph", "custom:martha-period-graph",
          "custom:martha-power-graph",
          "custom:martha-gas-split")


def titled(view, head, back):
    """The view as a sections view with a back button (C25). No title on the page (user's
    request, 2026-11-17; 'head' is no longer shown): the back button is page wide, under the
    buttons, or else under the first graph, or at the top of a page with neither. A button
    row right after the first graph counts as its buttons. A masonry view's cards become one
    full-width section."""
    button = {"type": "button", "icon": "mdi:arrow-left", "show_name": False, "show_state": False,
              "tap_action": {"action": "navigate", "navigation_path": back},
              "grid_options": {"columns": "full", "rows": 1}}
    if view.get("type") == "sections":
        sections = [dict(s, cards=list(s["cards"])) for s in view["sections"]]
    else:
        sections = [{"type": "grid", "column_span": 4,
                     "cards": [{**c, "grid_options": {"columns": "full"}} for c in view["cards"]]}]
    if not sections or sections[0].get("column_span") != 4:
        sections.insert(0, {"type": "grid", "column_span": 4, "cards": []})
    cards = sections[0]["cards"]

    def kind(c):
        t = c.get("type")
        return "grid" if t == "grid" else "graph" if t in GRAPHS else None
    kinds = [kind(c) for c in cards]
    graph = kinds.index("graph") if "graph" in kinds else None
    grid = kinds.index("grid") if "grid" in kinds else None
    if graph is not None and graph + 1 < len(cards) and kinds[graph + 1] == "grid":
        at = graph + 2
    elif grid is not None and (graph is None or grid < graph):
        at = grid + 1
    elif graph is not None:
        at = graph + 1
    else:
        at = 0
    cards.insert(at, button)
    keep = {k: view[k] for k in ("title", "path", "icon") if k in view}
    return {**keep, "type": "sections", "max_columns": 4, "sections": sections}


def value(entity):
    """Jinja for a value with its unit, with a decimal comma; euros as '1,23€' or '0,12€/u'."""
    return ("{%% set u = state_attr('%(e)s', 'unit_of_measurement') %%}"
            "{%% set v = states('%(e)s') %%}"
            "{%% if v in ['unknown', 'unavailable'] %%}–"
            "{%% elif u in ['EUR', 'EUR/h', '€', '€/u'] %%}{{ ('%%.2f' %% (v | float(0))) | replace('.', ',') }}€{{ '/u' if u in ['EUR/h', '€/u'] else '' }}"
            "{%% elif v | is_number %%}{{ ('%%.2f' %% (v | float)) | replace('.', ',') }} {{ u | replace('/h', '/u') }}"
            "{%% else %%}{{ v }} {{ u }}{%% endif %%}") % {"e": entity}


def number(entity, factor=1):
    """Jinja for a value (times 'factor') without its unit: two decimals with a decimal comma,
    or '–'."""
    times = f" * {factor}" if factor != 1 else ""
    return ("{%% set v = states('%(e)s') %%}"
            "{%% if v | is_number %%}{{ ('%%.2f' %% ((v | float)%(t)s)) | replace('.', ',') }}"
            "{%% else %%}–{%% endif %%}") % {"e": entity, "t": times}


def number_per(entity, divisor):
    """Jinja for the value of 'entity' divided by that of 'divisor', without unit: two decimals
    with a decimal comma, or '–' (also when the divisor is 0)."""
    return ("{%% set v = states('%(e)s') %%}{%% set n = states('%(d)s') %%}"
            "{%% if v | is_number and n | is_number and n | float > 0 %%}"
            "{{ ('%%.2f' %% ((v | float) / (n | float))) | replace('.', ',') }}"
            "{%% else %%}–{%% endif %%}") % {"e": entity, "d": divisor}


def number_sum(*entities):
    """Jinja for the sum of the values without unit: two decimals with a decimal comma, or '–'
    when one of them is not a number."""
    states = ", ".join(f"states('{e}')" for e in entities)
    return ("{%% set vs = [%(s)s] %%}"
            "{%% if vs | select('is_number') | list | length == vs | length %%}"
            "{{ ('%%.2f' %% (vs | map('float') | sum)) | replace('.', ',') }}"
            "{%% else %%}–{%% endif %%}") % {"s": states}


def ago(entity, attribute):
    """Jinja: how long ago a state was reported or changed, in seconds, whole minutes or
    whole hours. It re-renders every minute (now()) and with every state change."""
    return ("{%% set t = states.%(e)s.%(a)s if states.%(e)s else none %%}"
            "{%% if t %%}{%% set s = ((now() - t).total_seconds()) | int %%}"
            "{%% if s < 60 %%}{{ s }} s geleden"
            "{%% elif s < 7200 %%}{{ s // 60 }} min geleden"
            "{%% else %%}{{ s // 3600 }} uur geleden{%% endif %%}{%% endif %%}") % {"e": entity, "a": attribute}


# The blocks of now_today(): label, then the names of the use and the costs in 'values'.
BLOCKS = [("Nu", "Nu", "Kosten nu"), ("Dag", "Vandaag", "Kosten vandaag"),
          ("Week", "Deze week", "Kosten deze week"),
          ("Maand", "Deze maand", "Kosten deze maand")]


# Overviews that show the use as a table, with the unit labels of the use and the costs row.
TABLES = {"electricity": ("kWh", "€"), "heating": ("m³", "€"), "dhw": ("m³", "€")}


def now_table(values, use_unit, cost_unit, split=(), after=(), under=None):
    """The use and costs per period as one table, the units named once per row and how long
    ago the measurement behind 'Nu' is in the top-left cell (asked by the user for
    Elektriciteit):

        12 s geleden    Nu    Dag   Week   Maand
        kWh           0,17   2,68  30,87  125,23
        €             0,05   0,74   8,33   33,81

    'split' are extra rows between the two, as (label, values) with the names of 'values'
    (Zonnepanelen: the generation to the grid and to the house); under each value its share
    of the use row, as '(42%)' on a new line (user's request, 2026-11-11). 'after' are rows
    below the costs, as (label, {column name: Jinja}) (Zonnepanelen: earned by the feed-in and
    the total earned, user's request, 2026-11-14). 'under' puts such rows right below a row
    of the split, as {index in split: [(label, cells)]} (Zonnepanelen: the feed-in
    compensation under 'naar net', user's request, 2026-11-14).
    """
    by = {n: e for e, n in values if e}
    age = next(((e, n.split(":", 1)[1]) for n, e in by.items() if n.startswith("_age:")), None)
    cols = [(label, use, cost) for label, use, cost in BLOCKS if use in by or cost in by]
    if not cols:
        return None

    # HTML instead of a markdown table, so it can be centred (align passes HA's sanitizer).
    def row(unit, i, part=None, others=()):
        cells = []
        for c in cols:
            if part is None:
                cells.append(number(by[c[i]]) if c[i] in by else "–")
            elif c[i] in part:
                share = (share_of(part[c[i]], by[c[i]], [o[c[i]] for o in others if c[i] in o])
                         if c[i] in by else "")
                cells.append(number(part[c[i]]) + share)
            else:
                cells.append("–")
        return (f'<tr><td valign="top">{unit}</td>'
                + "".join(f'<td align="right">{x}</td>' for x in cells) + "</tr>")
    parts = [{n: e for e, n in vals if e} for _, vals in split]
    # The last row of the split: 100% minus the others, so the shares add up.
    def plain(rows):
        return "".join(f'<tr><td valign="top">{label}</td>'
                       + "".join(f'<td align="right">{cells.get(c[0], "–")}</td>' for c in cols)
                       + "</tr>" for label, cells in rows)
    extra = "".join(row(label, 1, part, parts[:k] if k == len(parts) - 1 else ())
                    + plain((under or {}).get(k, ()))
                    for k, ((label, _), part) in enumerate(zip(split, parts)))
    below = plain(after)
    corner = f"<small>{ago(*age)}</small>" if age else ""
    head = f"<tr><th>{corner}</th>" + "".join(f'<th align="right">{c[0]}</th>' for c in cols) + "</tr>"
    return {"type": "markdown",
            "content": f'<table align="center">{head}{row(use_unit, 1)}{extra}{row(cost_unit, 2)}{below}</table>'}


def _share(part, whole, others, fmt, empty):
    """Jinja for the share of 'part' in 'whole' in whole percents, written with 'fmt' (with
    '{pct}'), or 'empty'. With 'others' (the other parts of the split) it is 100 minus their
    rounded shares, so the shares of a split always add up to 100%."""
    calc = (" - ".join(["100"] + ["((100 * states('%s') | float(0) / w | float) | round(0) | int)" % o
                                  for o in others])
            if others else "(100 * p | float / w | float) | round(0) | int")
    return ("{%% set p = states('%(p)s') %%}{%% set w = states('%(w)s') %%}"
            "{%% if p | is_number and w | is_number and w | float > 0 %%}"
            + fmt.replace("{pct}", "{{ %s }}%%%%" % calc)
            + "{%% else %%}" + empty + "{%% endif %%}") % {"p": part, "w": whole}


def share_of(part, whole, others=()):
    """Jinja: '<br><small>(42%)</small>', the share of 'part' in 'whole', or nothing."""
    return _share(part, whole, others, "<br><small>({pct})</small>", "")


def percent(part, whole, others=()):
    """Jinja: the share of 'part' in 'whole' as '42%', or '–'."""
    return _share(part, whole, others, "{pct}", "–")


def block_lines(values, labels=None, more=None, under_use=None):
    """The lines per block of now_today(), as [(label, [line, ...])]: the use, 'under_use',
    the costs, then 'more'. A block without lines is left out."""
    by = {n: e for e, n in values if e}
    out = []
    for label, use, cost in BLOCKS:
        if labels and label not in labels:
            continue
        lines = (([value(by[use])] if use in by else []) + list((under_use or {}).get(label, ()))
                 + ([value(by[cost])] if cost in by else []) + list((more or {}).get(label, ())))
        if lines:
            out.append((label, lines))
    return out


def now_today(values, horizontal=False, labels=None, more=None, under_use=None, age_last=False,
              pad=None):
    """Use and costs now and today (C25), as the user asked:

        **Nu**          **Dag**         **Week**        **Maand**
        0,17 kW         5,95 kWh        41,20 kWh       180,33 kWh
        0,05€/u         1,61€           11,12€          48,69€
        12 s geleden

    'values' are (entity_id, name) with the names of BLOCKS; a block without values is left
    out. 'labels' limits the blocks (Thuis shows only Nu and Dag); 'more' are extra lines per
    block label, under the use and the costs; 'under_use' extra lines between the two. With
    'age_last' how long ago the measurement is goes at the very bottom, under all blocks
    (Thuis); 'pad' fills a block up to that many lines, so the boxes next to each other have
    it at the same height."""
    by = {n: e for e, n in values if e}
    age = next(((e, n.split(":", 1)[1]) for n, e in by.items() if n.startswith("_age:")), None)
    blocks = []
    for label, lines in block_lines(values, labels, more, under_use):
        lines += ["&nbsp;"] * ((pad or {}).get(label, 0) - len(lines))
        # How long ago the measurement behind 'Nu' is: small, at the bottom of the Nu block.
        if label == "Nu" and age and not age_last:
            lines.append(f"<small>{ago(*age)}</small>")
        blocks.append(f"<b>{label}</b><br>" + "<br>".join(lines))
    if not blocks:
        return None
    if age_last and age:
        blocks.append(f"<small>{ago(*age)}</small>")
    if horizontal:   # on the overviews: the blocks side by side
        return {"type": "horizontal-stack",
                "cards": [{"type": "markdown", "content": b} for b in blocks]}
    return {"type": "markdown", "content": "\n\n".join(blocks)}


def write_start(ws, groups):
    """The start screen (C25), the default panel for everyone instead of HA's generated home
    screen (weather, devices): per group a flow card (the power or the gas flow now; may be
    None) with its buttons right under it, as (name, icon, navigation path); no page in
    between (user's request, 2026-11-16; before, a column per dashboard with its use now and
    today).

    Since HA 2026 the frontend only uses the default panel 'lovelace' when it is a dashboard
    entry with that url_path; otherwise it falls back to the home screen. HA turns the legacy
    default config into such an entry when it starts, so the first time this saves the legacy
    config and restarts HA; after that it writes to the entry. Call it last: a restart closes
    the websocket."""
    # The title is HA's location name (Instellingen > Systeem > Algemeen), so the address
    # stays out of this repository.
    name = ws.call("get_config").get("location_name") or "Thuis"
    # No heading with the name on the page (user's request, 2026-11-16).
    cards, buttons = [], []
    for flow, pages in groups:
        group = [{"type": "button", "name": n, "icon": icon, "show_state": False,
                  "tap_action": {"action": "navigate", "navigation_path": to}}
                 for n, icon, to in pages]
        buttons += group
        cards += ([flow] if flow else []) + (
            [{"type": "grid", "columns": 3, "square": False, "cards": group}] if group else [])
    config = {"title": name, "views": [
        {"title": name, "path": "thuis", "icon": "mdi:home", "cards": cards}]}
    core = ws.call("frontend/get_system_data", key="core").get("value") or {}
    if core.get("default_panel") != "lovelace":
        ws.call("frontend/set_system_data", key="core", value={**core, "default_panel": "lovelace"})
        m.log("default panel: the start screen (/lovelace) instead of HA's home screen")
    entry = next((d for d in ws.call("lovelace/dashboards/list") if d["url_path"] == "lovelace"), None)
    if entry:
        ws.call("lovelace/config/save", url_path="lovelace", config=config)
        if entry.get("title") != name or entry.get("icon") != "mdi:home":
            ws.call("lovelace/dashboards/update", dashboard_id=entry["id"], title=name, icon="mdi:home")
        m.log(f"start screen: {len(buttons)} buttons")
        return
    ws.call("lovelace/config/save", config=config)
    m.log("start screen saved; restarting Home Assistant so it becomes the dashboard 'lovelace'")
    since = time.time()
    m.compose("restart")
    ok, msg = m.wait_healthy(since)
    if not ok:
        raise m.Error(f"Home Assistant unhealthy after restart: {msg}")
    token = m.read_env(m.ROOT_ENV)["HA_TOKEN"]
    ws2 = m.WebSocket(m.HA_URL, token)
    try:
        entry = next((d for d in ws2.call("lovelace/dashboards/list") if d["url_path"] == "lovelace"), None)
        if not entry:
            raise m.Error("HA did not create the dashboard 'lovelace' from the start screen")
        ws2.call("lovelace/dashboards/update", dashboard_id=entry["id"], title=name, icon="mdi:home")
    finally:
        ws2.close()
    m.log(f"start screen: {len(buttons)} buttons")


def write_sidebar(ws, paths):
    """Sidebar of the token's user (the owner): the start screen and the dashboards, without
    HA's built-in panels. Sidebar settings are per user in HA; another user sets them under
    Profiel or by long-pressing the sidebar."""
    ws.call("frontend/set_user_data", key="sidebar",
            value={"panelOrder": ["lovelace", *paths], "hiddenPanels": HIDDEN_PANELS})
    m.log("sidebar: " + ", ".join(["lovelace", *paths]) + "; hidden: " + ", ".join(HIDDEN_PANELS))


def main():
    if os.geteuid() != 0:
        raise m.Error("run as root (sudo)")
    token = m.read_env(m.ROOT_ENV).get("HA_TOKEN")
    if not token:
        raise m.Error(f"no HA_TOKEN in {m.ROOT_ENV}; run 'sudo martha-ha token' first")
    ws = m.WebSocket(m.HA_URL, token)
    try:
        write(ws, token)
    finally:
        ws.close()


if __name__ == "__main__":
    try:
        main()
    except m.Error as e:
        sys.exit(f"dashboards: {e}")
