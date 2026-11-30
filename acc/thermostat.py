#!/usr/bin/env python3
"""Acceptance environment: a simulated HomeKit thermostat, standing in for the Honeywell
Lyric T6 (announced as Tstat-ACC001, setup code 111-22-333), for setup_thermostat.py.

A day program sets the setpoint (19.5 °C from 7:00 to 22:30, otherwise 16 °C); a setpoint
changed from Home Assistant holds until the next program switch. The room warms up while the
boiler heats and cools down slowly otherwise. Whether it is heating is written to
/var/lib/martha/acc-heating.json, so the simulated gas meter follows it.
"""
import datetime, json, logging, os, random, signal

from pyhap.accessory import Accessory
from pyhap.accessory_driver import AccessoryDriver
from pyhap.const import CATEGORY_THERMOSTAT

STATE_DIR = "/var/lib/martha"
HEATING = STATE_DIR + "/acc-heating.json"
PERSIST = STATE_DIR + "/acc-thermostat.state"
CODE = b"111-22-333"
logging.basicConfig(level=logging.INFO)


def program(now):
    h = now.hour + now.minute / 60
    return 19.5 if 7 <= h < 22.5 else 16.0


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
        self.target = svc.configure_char("TargetTemperature", value=19.5,
                                         properties={"minValue": 5, "maxValue": 30, "minStep": 0.5})
        svc.configure_char("TemperatureDisplayUnits", value=0)
        self.prog = None
        self.heating = False
        self.t = 18.5   # kept here: the characteristic rounds to its 0.1 °C step

    @Accessory.run_at_interval(10)
    async def run(self):
        now = datetime.datetime.now()
        p = program(now)
        if p != self.prog:               # program switch: overrides a manual setpoint
            self.prog = p
            self.target.set_value(p)
        t, sp = self.t, self.target.get_value()
        on = self.mode.get_value() == 1
        # Hysteresis like a real thermostat.
        if on and t < sp - 0.2:
            self.heating = True
        elif not on or t > sp + 0.2:
            self.heating = False
        outdoor = 6.0
        # Faster than a real house (about 0.1 °C a minute up, 0.03 down), so the graph of the
        # last half hour shows the boiler switching.
        t += (0.02 if self.heating else 0.0) - 0.0004 * (t - outdoor) + random.uniform(-0.002, 0.002)
        self.t = t
        self.room.set_value(round(t, 1))
        self.cur_state.set_value(1 if self.heating else 0)
        with open(HEATING + ".tmp", "w") as f:
            json.dump({"heating": self.heating, "at": now.isoformat()}, f)
        os.replace(HEATING + ".tmp", HEATING)


driver = AccessoryDriver(port=51826, persist_file=PERSIST, pincode=CODE)
driver.add_accessory(accessory=Thermostat(driver, "Tstat-ACC001"))
signal.signal(signal.SIGTERM, driver.signal_handler)
driver.start()
