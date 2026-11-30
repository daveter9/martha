#!/usr/bin/env python3
"""Acceptance environment: a simulated HomeKit thermostat, standing in for the Honeywell
Lyric T6 (announced as Tstat-ACC001, setup code 111-22-333), for setup_thermostat.py.

The house itself is simulated by simulator.py (household.py): this accessory shows its room
temperature, setpoint (the program: 19.5 °C by day, 15.5 °C at night) and whether the boiler
heats, from /var/lib/martha/acc-house.json. A setpoint set from Home Assistant is written to
/var/lib/martha/acc-setpoint.json and holds until the next switch of the program.
"""
import datetime, json, logging, os, signal, sys, time

from pyhap.accessory import Accessory
from pyhap.accessory_driver import AccessoryDriver
from pyhap.const import CATEGORY_THERMOSTAT

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import household as hh

HOUSE = "/var/lib/martha/acc-house.json"
SETPOINT = "/var/lib/martha/acc-setpoint.json"
PERSIST = "/var/lib/martha/acc-thermostat.state"
CODE = b"111-22-333"
logging.basicConfig(level=logging.INFO)


class Thermostat(Accessory):
    category = CATEGORY_THERMOSTAT

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.set_info_service(firmware_revision="1.0", manufacturer="Honeywell",
                              model="Lyric T6 (acc)", serial_number="ACC001")
        svc = self.add_preload_service("Thermostat", chars=["CurrentHeatingCoolingState",
            "TargetHeatingCoolingState", "CurrentTemperature", "TargetTemperature",
            "TemperatureDisplayUnits"])
        self.cur_state = svc.configure_char("CurrentHeatingCoolingState", value=0)
        self.mode = svc.configure_char("TargetHeatingCoolingState", value=1,
                                       valid_values={"Off": 0, "Heat": 1})
        self.room = svc.configure_char("CurrentTemperature", value=18.5)
        self.target = svc.configure_char("TargetTemperature", value=hh.SETPOINT_DAY,
                                         properties={"minValue": 5, "maxValue": 30, "minStep": 0.5},
                                         setter_callback=self.set_target)
        svc.configure_char("TemperatureDisplayUnits", value=0)

    def set_target(self, value):
        """From Home Assistant: hold until the program switches."""
        now = datetime.datetime.now()
        with open(SETPOINT + ".tmp", "w") as f:
            json.dump({"setpoint": value, "program": hh.program(now), "at": time.time()}, f)
        os.replace(SETPOINT + ".tmp", SETPOINT)

    @Accessory.run_at_interval(10)
    async def run(self):
        try:
            with open(HOUSE) as f:
                house = json.load(f)
        except (OSError, ValueError):
            return
        self.room.set_value(round(house["room"], 1))
        setpoint = house["setpoint"]
        try:   # a fresh setpoint from HA, before the house has picked it up
            with open(SETPOINT) as f:
                o = json.load(f)
            if o["program"] == hh.program(datetime.datetime.now()) and time.time() - o["at"] < 120:
                setpoint = o["setpoint"]
        except (OSError, ValueError, KeyError):
            pass
        self.target.set_value(setpoint)
        self.cur_state.set_value(1 if house["heating"] else 0)


driver = AccessoryDriver(port=51826, persist_file=PERSIST, pincode=CODE)
driver.add_accessory(accessory=Thermostat(driver, "Tstat-ACC001"))
signal.signal(signal.SIGTERM, driver.signal_handler)
driver.start()
