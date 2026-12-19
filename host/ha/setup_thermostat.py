#!/usr/bin/env python3
"""Pair the Honeywell thermostat (Lyric T6, Apple HomeKit) with Home Assistant, locally over
Wi-Fi through the built-in integration HomeKit Device (homekit_controller), and show its
temperature and setpoint on the dashboard Verwarming.

Run as root on martha, after 'martha-ha token':

    sudo python3 /usr/local/lib/martha/setup_thermostat.py --code XXX-XX-XXX

The code is the HomeKit setup code on the sticker on the side of the thermostat; it is not
stored anywhere (the repository is public). The thermostat must not be paired with Apple Home:
a HomeKit accessory has one owner. Remove it there first, or reset its HomeKit pairing.

Idempotent; each run:
  1. makes a backup (martha-ha backup before-thermostat);
  2. pairs the thermostat if there is no HomeKit Device entry yet (needs --code then).
     HomeKit Device loads zeroconf (mDNS) to find it (DESIGN.md, C24);
  3. writes packages/radiators.yaml with the thermostat filled in (martha-ha put_files:
     check_config, reload or restart, health check, the previous file back on errors): the
     boiler on while a radiator valve (Zigbee) has not reached its temperature; and
     packages/thermostat_schedule.yaml, the Honeywell's schedule in HA;
  4. writes the dashboards per domain (host/ha/dashboards.py): one graph with the room
     temperature, the setpoint and gas for heating now (second axis) is on the overview of
     Verwarming, and under it HA's thermostat card to set the setpoint and the mode, and one
     per radiator valve.
"""

import argparse
import os
import re
import sys
import time

sys.path.insert(0, "/usr/local/lib/martha")
import martha_ha as m  # noqa: E402
import dashboards  # noqa: E402

DOMAIN = "homekit_controller"
TEMPLATES = "/usr/local/lib/martha/thermostat"   # host/ha/packages/radiators.yaml
PACKAGE = "packages/radiators.yaml"
SCHEDULE = "packages/thermostat_schedule.yaml"   # host/ha/packages/thermostat_schedule.yaml
# Themes for the thermostat cards while heating, one per colour (configuration.yaml loads the
# folder themes/; written by write_package()).
THEMES = "themes/martha_heating.yaml"
NAMES = ("tstat", "lyric", "honeywell", "t6")   # how the thermostat announces itself (Tstat-XXXXXX)


def entries(token):
    return m.ha_api("GET", f"/api/config/config_entries/entry?domain={DOMAIN}", token) or []


def pair(token, code, device=None):
    """Run the config flow: pick the thermostat among the unpaired HomeKit accessories, then
    pair with the setup code."""
    if not re.fullmatch(r"\d{3}-\d{2}-\d{3}", code or ""):
        raise m.Error("the setup code looks like 123-45-678 (on the sticker of the thermostat)")
    m.log("looking for unpaired HomeKit accessories (loads HomeKit Device and zeroconf)")
    # Right after zeroconf is loaded, or after the thermostat joined the network, HA may not
    # have its mDNS record cached yet ("no_devices"); try again a few times.
    for attempt in range(4):
        flow = m.ha_api("POST", "/api/config/config_entries/flow", token, {"handler": DOMAIN}, timeout=120)
        if flow.get("type") != "abort" or flow.get("reason") != "no_devices" or attempt == 3:
            break
        m.log("nothing found yet; trying again in 15 seconds")
        time.sleep(15)
    if flow.get("type") == "abort":
        raise m.Error(f"HomeKit Device found nothing to pair ({flow.get('reason')}); is the "
                      "thermostat removed from Apple Home and on the same network as martha?")
    schema = {f["name"]: f for f in flow.get("data_schema", [])}
    options = schema.get("device", {}).get("options", [])
    # The frontend gets the options as [[value, label], ...] or as {value: label}.
    if isinstance(options, dict):
        options = list(options.items())
    options = [tuple(o) if isinstance(o, (list, tuple)) else (o, o) for o in options]
    m.log("found: " + ", ".join(f"{label} ({value})" for value, label in options))
    if device:
        chosen = [o for o in options if device in (o[0], o[1])]
    else:
        chosen = [o for o in options if any(n in str(o[1]).lower() for n in NAMES)]
        if not chosen and len(options) == 1:
            chosen = options
    if len(chosen) != 1:
        m.ha_api("DELETE", f"/api/config/config_entries/flow/{flow['flow_id']}", token)
        raise m.Error("cannot tell which accessory is the thermostat; pass --device with one of "
                      "the ids above")
    value, label = chosen[0]
    m.log(f"pairing with {label}")
    step = m.ha_api("POST", f"/api/config/config_entries/flow/{flow['flow_id']}", token,
                    {"device": value}, timeout=60)
    if step.get("type") == "form" and step.get("step_id") == "pair":
        step = m.ha_api("POST", f"/api/config/config_entries/flow/{flow['flow_id']}", token,
                        {"pairing_code": code}, timeout=120)
    if step.get("type") != "create_entry":
        raise m.Error(f"pairing failed: {step.get('errors') or step.get('reason') or step}")
    m.log(f"paired: {step.get('title')}")


def write_package(entity):
    """The boiler on for the radiator valves (user's request, 2026-12-05): while a valve has
    not reached its temperature, the Honeywell goes to the living room temperature + 0.5 °C,
    and back afterwards. With it the Honeywell's schedule, in HA instead of in the thermostat
    (user's request, 2026-12-06), so the automation knows a change of the schedule from one by
    hand. True when a package changed."""
    files = {THEMES: themes()}
    for path in (PACKAGE, SCHEDULE):
        with open(os.path.join(TEMPLATES, os.path.basename(path))) as f:
            files[path] = f.read().replace("__THERMOSTAT__", entity)
    return m.put_files(files, "radiators: boiler on for the radiator valves, thermostat schedule")


def theme(color):
    """The name of the theme that gives a thermostat card 'color' while heating."""
    return "martha-stoken-" + color.lstrip("#")


def themes():
    """A theme per line colour of the thermostat graph (the living room, every room): HA's
    thermostat card draws heat and heating in --state-climate-heat-color, so a card with the
    theme shows that colour (user's request, 2026-12-07)."""
    lines = ["# Written by setup_thermostat.py (martha); the colours are COLORS in dashboards.py."]
    for color in (dashboards.COLORS["room_temp"], *dashboards.COLORS["rooms"]):
        lines += [f"{theme(color)}:", f'  state-climate-heat-color: "{color}"']
    return "\n".join(lines) + "\n"


def climate_entity(ws, wait=60):
    """The thermostat's climate entity; it appears a moment after pairing."""
    deadline = time.monotonic() + wait
    while True:
        found = sorted(e["entity_id"] for e in ws.call("config/entity_registry/list")
                       if e.get("platform") == DOMAIN and e["entity_id"].startswith("climate."))
        if found or time.monotonic() > deadline:
            return found[0] if found else None
        time.sleep(2)


def radiators(ws):
    """Radiator valves on Zigbee (SONOFF TRVZB through ZHA) as (climate entity, device name),
    by name; the name is the one given in HA (e.g. Thermostaat gang)."""
    devices = {d["id"]: d for d in ws.call("config/device_registry/list")}
    found = []
    for e in ws.call("config/entity_registry/list"):
        if (e.get("platform") == "zha" and e["entity_id"].startswith("climate.")
                and not e.get("disabled_by")):
            d = devices.get(e.get("device_id")) or {}
            found.append((e["entity_id"], d.get("name_by_user") or d.get("name") or e["entity_id"]))
    return sorted(found, key=lambda f: f[1])


def batteries(ws):
    """The battery sensor of every thermostat that has one, as {climate entity: battery
    entity}: the radiator valves (ZHA, device class battery, %). The Honeywell has none over
    HomeKit."""
    entities = [e for e in ws.call("config/entity_registry/list") if not e.get("disabled_by")]
    # The registry list has no device class; the state has it.
    batteries = {s["entity_id"] for s in ws.call("get_states")
                 if s["entity_id"].startswith("sensor.")
                 and s["attributes"].get("device_class") == "battery"}
    battery = {e["device_id"]: e["entity_id"] for e in entities
               if e["entity_id"] in batteries and e.get("device_id")}
    return {e["entity_id"]: battery[e["device_id"]] for e in entities
            if e["entity_id"].startswith("climate.") and e.get("device_id") in battery}


def room_sensors(ws, valves):
    """A temperature sensor in the room of a radiator valve, as {climate entity: temperature
    entity} (user's request, 2026-12-19: SONOFF SNZB-02D on ZHA, the room's temperature on
    Verwarming). A sensor belongs to a valve by their names in HA: the device "Temperatuur
    gang" to "Thermostaat gang" (room_name(), regardless of capitals); its entity of device
    class temperature."""
    devices = {d["id"]: d for d in ws.call("config/device_registry/list")}
    temperatures = {s["entity_id"] for s in ws.call("get_states")
                    if s["entity_id"].startswith("sensor.")
                    and s["attributes"].get("device_class") == "temperature"}
    by_room = {}
    for e in ws.call("config/entity_registry/list"):
        if e["entity_id"] not in temperatures or e.get("disabled_by"):
            continue
        d = devices.get(e.get("device_id")) or {}
        name = d.get("name_by_user") or d.get("name") or ""
        if re.match(r"^Temperatuur\s+", name):
            by_room[re.sub(r"^Temperatuur\s+", "", name).lower()] = e["entity_id"]
    return {e: by_room[room_name(n).lower()] for e, n in valves if room_name(n).lower() in by_room}


def extra(entity, outdoor=None, valves=(), batteries=None, gas=None, sensors=None):
    """Cards on the overview of Verwarming (user's request, 2026-12-07): squares with the
    outdoor temperature and, per room, its temperature and setpoint (squares()); then the switch,
    HA's history graph of the living room (room_graph()) above the thermostat card (control()),
    and per radiator valve in 'valves' its history graph above its thermostat card (user's
    request, 2026-12-05: the SONOFF in the hall, its own card). Until 2026-12-07 our own graph
    of the Honeywell (martha-thermostat-graph.js) was at the top."""
    # A colour per valve, in the order of their names (C27); a valve past the last colour gets
    # HA's own colours.
    colors = (dashboards.COLORS["rooms"] + [None] * len(valves))[:len(valves)]
    valve_cards = [c for (e, n), color in zip(valves, colors)
                   for c in (valve_graph(e), *control(e, n, color),
                             last_update(e, (batteries or {}).get(e), polled=True))]
    top = squares(entity, outdoor, valves, gas, sensors)
    if not entity:
        return [top, *valve_cards]
    # The switch right under the back button (user's request, 2026-12-06): titled() puts that
    # after the buttons of overview().
    return [top, *boost_switch(), room_graph(entity),
            *control(entity, color=dashboards.COLORS["room_temp"]),
            last_update(entity), last_check(), boost_notice(), schedule(), *valve_cards]


def room_name(name):
    """A valve's name without "Thermostaat ", with a capital: "Thermostaat gang" is "Gang"."""
    name = re.sub(r"^Thermostaat\s+", "", name)
    return name[:1].upper() + name[1:]


def squares(entity, outdoor, valves, gas=None, sensors=None):
    """At the top of Verwarming, in place of the graph of the Honeywell (user's request,
    2026-12-07): a square with the outdoor temperature, and one per room (the living room, then
    every radiator valve) with its temperature and, when it is set, its setpoint. A valve at
    5 °C or less is off: the TRVZB stays closed at its lowest. Tapping a room scrolls to its
    thermostat card (user's request, 2026-12-07): our own card host/ha/www/martha-room-square.js,
    since HA's markdown card has no tap action. Under them gas_graph(gas). In a vertical stack,
    so that titled() does not take the grid for the buttons of the page.
    A room with a temperature sensor of its own (room_sensors(), in 'sensors') shows the
    temperature of that sensor instead of the valve's (user's request, 2026-12-19)."""
    sensors = sensors or {}

    def square(e, name, closed=None):
        card = {"type": "custom:martha-room-square", "entity": e, "name": name}
        if closed is not None:
            card["closed"] = closed
        if e in sensors:
            card["temperature"] = sensors[e]
        return card
    cards = []
    if outdoor:
        cards.append(square(outdoor, "Buiten"))
    if entity:
        cards.append(square(entity, "Woonkamer"))
    # The rooms by name regardless of capitals, so Gang comes right after Woonkamer (user's
    # request, 2026-12-07); radiators() sorts "Thermostaat gang" after the capitals.
    cards += [square(e, name, closed=5)
              for e, name in sorted(((e, room_name(n)) for e, n in valves), key=lambda r: r[1].lower())]
    return {"type": "vertical-stack",
            "cards": [{"type": "grid", "columns": 3, "square": True, "cards": cards},
                      *([gas_graph(gas)] if gas else [])]}


def gas_graph(gas):
    """Under the squares: bars with the gas used per 5 minutes, the smallest step there is
    (user's request, 2026-12-10). The P1 gas meter reports every 5 minutes, and 5 minutes is
    HA's shortest period of statistics (kept 10 days). A report a few seconds late falls in the
    next 5 minutes: then one bar is 0 and the next twice as high.
    Only the last hour (user's request, 2026-12-10). The card has days_to_show and no hours,
    and starts 24 * days_to_show + 1 hours ago (HA 2026.9 frontend); 0 means its default, so
    a tiny days_to_show: 1 hour and 1.4 minutes."""
    return {"type": "statistics-graph", "title": "Gas per 5 minuten", "chart_type": "bar",
            "period": "5minute", "stat_types": ["change"], "days_to_show": 0.001,
            "hide_legend": True,
            "entities": [{"entity": gas, "name": "Gas", "color": dashboards.COLORS["gas"]}]}


def room_graph(entity):
    """Above the thermostat card of the living room: HA's history graph of the last hour,
    refreshed every minute (user's request, 2026-12-07, as above the valves), with under it who
    changed the setpoint last (sensor.heat_setpoint_source: automatisering or hand), in place
    of the markers on the line of our own graph."""
    return linked({"type": "history-graph", "hours_to_show": 1, "refresh_interval": 60,
                   "entities": [{"entity": entity},
                                {"entity": SOURCE, "name": "Doel gewijzigd door"}]})


def valve_graph(entity):
    """Above the card of a radiator valve: HA's own history graph of the last hour, refreshed
    every minute: its temperature, its setpoint and when it was heating (user's request,
    2026-12-07; first its lines were in the graph of the Honeywell, then in our own small graph,
    which the user swapped for HA's)."""
    return linked({"type": "history-graph", "entities": [{"entity": entity}], "hours_to_show": 1,
                   "refresh_interval": 60})


def linked(card):
    """A graph that opens HA's history page of its entities on a tap, at the last 12 hours,
    where the period is set with HA's own date picker (user's request, 2026-12-15): our own
    card host/ha/www/martha-graph-link.js around it, since HA's history graph has no tap
    action (only the arrow in a title, from the hours it shows itself)."""
    return {"type": "custom:martha-graph-link", "hours": 12, "card": card}


AUTOMATION = "automation.ketel_aan_voor_de_radiatorkranen"   # packages/radiators.yaml
SWITCH = "input_boolean.heat_radiator_boost"                  # packages/radiators.yaml
CLOSED = "input_boolean.heat_living_closed"                    # packages/radiators.yaml
CLOSED_SCHEDULED = "input_boolean.heat_living_closed_scheduled"  # packages/thermostat_schedule.yaml
POLLED = "sensor.radiator_valves_polled"                      # host/ha/poll_valves.py
SOURCE = "sensor.heat_setpoint_source"                       # packages/thermostat_schedule.yaml
SCHEDULE_AUTOMATION = "automation.schema_thermostaat_woonkamer"  # packages/thermostat_schedule.yaml
# Helpers with their value when they are new (HA starts an input_boolean off, an input_number at
# its minimum and an input_datetime at 00:00): the switch on (user's request, 2026-12-06), and
# the schedule as it was in the thermostat itself (its history, 2026-11-26 to 2026-12-06).
DEFAULTS = (
    (SWITCH, "input_boolean", "turn_on", {}),
    # Woonkamer dicht follows the schedule (user's request, 2026-12-13).
    (CLOSED_SCHEDULED, "input_boolean", "turn_on", {}),
    ("input_datetime.heat_schedule_day", "input_datetime", "set_datetime", {"time": "04:30:00"}),
    ("input_datetime.heat_schedule_night_weekday", "input_datetime", "set_datetime",
     {"time": "19:30:00"}),
    ("input_datetime.heat_schedule_night_weekend", "input_datetime", "set_datetime",
     {"time": "23:00:00"}),
    ("input_number.heat_schedule_day_temperature", "input_number", "set_value", {"value": 18.5}),
    ("input_number.heat_schedule_night_temperature", "input_number", "set_value", {"value": 16}),
)


def ago(time):
    """Jinja for 'om 15:41 (2 min geleden)' of a datetime expression; with now() in it, HA's
    frontend renders the template again every minute."""
    return ("{% set t = " + time + " %}{% if t %}om {{ as_local(t).strftime('%H:%M') }} "
            "({{ ((now() - t).total_seconds() // 60) | int }} min geleden){% else %}nog niet"
            "{% endif %}")


def last_update(entity, battery=None, polled=False):
    """Under a thermostat card: its battery level, when it has a battery sensor (user's
    request, 2026-12-07), and when it was last brought up to date (user's request,
    2026-12-05): for a radiator valve when poll_valves.py last read it (every minute, user's
    request, 2026-12-07; sensor.radiator_valves_polled), else when a value last changed
    (last_reported: HA only writes a state when something changed)."""
    level = ""
    if battery:
        level = ("{% set b = states('" + battery + "') %}"
                 "Batterij {{ b | int ~ '%' if b | is_number else '–' }} · ")
    if polled:
        when = "Uitgelezen " + ago(f"as_datetime(state_attr('{POLLED}', '{entity}'))")
    else:
        when = "Laatste verandering " + ago(f"states['{entity}'].last_reported")
    return {"type": "markdown", "text_only": True, "content": "<small>" + level + when + "</small>"}


def last_check():
    """When the automation of packages/radiators.yaml last looked (user's request, 2026-12-05;
    it looks every minute)."""
    return {"type": "markdown", "text_only": True,
            "content": "<small>Ketel aan voor de radiatorkranen: laatste check " +
                       ago(f"state_attr('{AUTOMATION}', 'last_triggered')") + "</small>"}


def boost_notice():
    """Under the thermostat card, only while packages/radiators.yaml has raised the Honeywell
    (user's request, 2026-12-05: make clear the system raised it, not a person): to what, from
    what, for which rooms, and that it goes back afterwards."""
    def c(x):
        return "{{ '%.1f' | format(" + x + " | float) | replace('.', ',') }}"
    content = (
        "{% set p = states('input_text.heat_radiator_restore').split(';') %}"
        "{% set rooms = state_attr('binary_sensor.heat_radiator_demand', 'kamers') or [] %}"
        # Hidden while not raised, but render without errors then too.
        "{% if p | count >= 3 %}"
        "**Automatisch verhoogd** naar " + c("p[2]") + " °C"
        "{% if p[0] == 'off' %} (stond uit){% elif p[1] not in ['', 'None'] %} (stond op "
        + c("p[1]") + " °C){% endif %}, zodat de ketel stookt"
        "{% if rooms %} voor {{ rooms | map('replace', 'Thermostaat ', '') | join(', ') }}{% endif %}. "
        "Zijn alle kamers warm genoeg, dan gaat de thermostaat vanzelf terug. "
        "Verander je de temperatuur zelf, dan blijft die staan.{% endif %}")
    return {"type": "markdown", "content": content,
            "visibility": [{"condition": "state", "entity": "input_text.heat_radiator_restore",
                            "state_not": ["", "unknown", "unavailable"]}]}


def boost_switch():
    """Switch for the automation of packages/radiators.yaml (user's request, 2026-12-06), right
    under the back button. Switching off puts a raised Honeywell back, so it asks first and says so (user's
    request); switching on does not ask. Two tile cards, one per state, since a confirmation
    applies to both directions otherwise. Then the switches Woonkamer dicht and Woonkamer dicht
    volgens schema."""
    off = {"action": "perform-action", "perform_action": "input_boolean.turn_off",
           "target": {"entity_id": SWITCH},
           "confirmation": {"text": (
               "Slim stoken voor de radiatorkranen uitzetten? De woonkamerthermostaat gaat dan "
               "niet meer vanzelf omhoog als een kamer met een radiatorkraan te koud is. Staat "
               "hij nu automatisch verhoogd, dan zet het systeem hem meteen terug op de "
               "temperatuur waar hij daarvoor op stond (zie de melding hieronder). Heb je de "
               "temperatuur intussen zelf veranderd, dan blijft die staan.")}}
    on = {"action": "perform-action", "perform_action": "input_boolean.turn_on",
          "target": {"entity_id": SWITCH}}
    toggle = {"action": "toggle"}
    return [*({"type": "tile", "entity": SWITCH, "name": "Slim stoken voor de radiatorkranen",
               "tap_action": action, "icon_tap_action": action,
               "visibility": [{"condition": "state", "entity": SWITCH, "state": state}]}
              for state, action in (("on", off), ("off", on))),
            # Under it Woonkamer dicht (user's request, 2026-12-13; packages/radiators.yaml),
            # without a confirmation: both ways only change what the Honeywell is set to. At
            # most one of the two is on (automation Woonkamer dicht of slim stoken).
            {"type": "tile", "entity": CLOSED, "name": "Woonkamer dicht (radiatoren met de hand uit)",
             "tap_action": toggle, "icon_tap_action": toggle},
            # And whether the schedule switches Woonkamer dicht (user's request, 2026-12-13;
            # packages/thermostat_schedule.yaml).
            {"type": "tile", "entity": CLOSED_SCHEDULED,
             "name": "Woonkamer dicht volgens schema ('s avonds aan, 's ochtends uit)",
             "tap_action": toggle, "icon_tap_action": toggle}]


def schedule():
    """The schedule of the Honeywell (packages/thermostat_schedule.yaml), to see and change on
    Verwarming (user's request, 2026-12-06), under the notice of the living room."""
    return {"type": "entities", "title": "Schema woonkamer",
            "entities": ["input_datetime.heat_schedule_day",
                         "input_number.heat_schedule_day_temperature",
                         "input_datetime.heat_schedule_night_weekday",
                         "input_datetime.heat_schedule_night_weekend",
                         "input_number.heat_schedule_night_temperature"]}


def control(entity, name="Thermostaat", color=None):
    """HA's thermostat card to switch the boiler on from HA (user's request, 2026-11-29): the
    thermostat calls for heat, and the boiler fires and pumps hot water through the radiators,
    as long as the setpoint is above the room temperature. Over HomeKit the thermostat only
    offers its mode (off, heat) and the setpoint (5-35 °C); there is no way to run the pump
    without the burner or to set the flow temperature. In overview() it comes after the first
    graph and the buttons, so titled() puts it under the back button.

    With 'color' two cards, one shown at a time: while it is heating (hvac_action) in the colour
    of its line in the graph (user's request, 2026-12-07; theme()), otherwise in HA's own
    colours. A theme cannot follow hvac_action itself: HA draws the mode heat and the action
    heating in the same colour."""
    card = {"type": "thermostat", "entity": entity, "name": name,
            "features": [{"type": "climate-hvac-modes", "hvac_modes": ["off", "heat"]}]}
    if not color:
        return [card]

    def when(test):
        return [{"condition": "state", "entity": entity, "attribute": "hvac_action", **test}]
    return [{**card, "theme": theme(color), "visibility": when({"state": "heating"})},
            {**card, "visibility": when({"state_not": "heating"})}]


def pause(ws, service):
    """Switch both automations off or on again (around giving new helpers their value)."""
    for automation in (AUTOMATION, SCHEDULE_AUTOMATION):
        data = {"stop_actions": False} if service == "turn_off" else {}
        ws.call("call_service", domain="automation", service=service,
                target={"entity_id": automation}, service_data=data)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--code", help="HomeKit setup code on the sticker (only needed to pair)")
    p.add_argument("--device", help="id of the accessory, when more than one is found")
    a = p.parse_args()
    if os.geteuid() != 0:
        raise m.Error("run as root (sudo)")
    token = m.read_env(m.ROOT_ENV).get("HA_TOKEN")
    if not token:
        raise m.Error(f"no HA_TOKEN in {m.ROOT_ENV}; run 'sudo martha-ha token' first")

    m.backup("before-thermostat")
    if entries(token):
        m.log("HomeKit Device already set up")
    elif not a.code:
        raise m.Error("not paired yet: pass --code with the setup code on the thermostat")
    else:
        pair(token, a.code, a.device)
    ws = m.WebSocket(m.HA_URL, token)
    try:
        entity = climate_entity(ws)
        if not entity:
            raise m.Error("no climate entity of HomeKit Device found")
        state = next(s for s in ws.call("get_states") if s["entity_id"] == entity)
        attrs = state["attributes"]
        m.log(f"{entity}: {attrs.get('current_temperature')} °C, set to {attrs.get('temperature')} °C "
              f"({state['state']}, {attrs.get('hvac_action')})")
        known = {e["entity_id"] for e in ws.call("config/entity_registry/list")}
        new = [d for d in DEFAULTS if d[0] not in known]
        if new:
            # Until the new helpers have their value, the automations would act on it (the
            # switch off would put a raised Honeywell back, a schedule at 00:00 would set it);
            # HA keeps an automation off across the restart of put_files.
            pause(ws, "turn_off")
    finally:
        ws.close()
    # put_files may restart HA, so the websocket is opened again afterwards.
    try:
        write_package(entity)
    except Exception:
        if new:   # the old packages are back: switch their automations on again
            ws = m.WebSocket(m.HA_URL, token)
            try:
                pause(ws, "turn_on")
            finally:
                ws.close()
        raise
    ws = m.WebSocket(m.HA_URL, token)
    try:
        for entity_id, domain, service, data in new:
            ws.call("call_service", domain=domain, service=service,
                    target={"entity_id": entity_id}, service_data=data)
            m.log(f"{entity_id}: {service} {data}")
        if new:
            pause(ws, "turn_on")
        dashboards.write(ws, token)
    finally:
        ws.close()


if __name__ == "__main__":
    try:
        main()
    except m.Error as e:
        sys.exit(f"setup_thermostat: {e}")
