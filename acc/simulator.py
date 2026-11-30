#!/usr/bin/env python3
"""Acceptance environment: simulated meters of martha's house, driven by household.py.

- P1 port (DSMR 5, like the Landis+Gyr E360): TCP 127.0.0.1:2001, a telegram every second to
  whoever connects; Home Assistant's DSMR integration reads it as socket://127.0.0.1:2001.
- Growatt MIN 3000TL-XH on its ShineLink: Modbus TCP on 0.0.0.0:502 (unit 1, input registers
  as in host/ha/packages/solar_growatt.yaml). Like the real one it is off at night: the
  port then refuses to answer.
- The house: room temperature and boiler for the simulated thermostat (thermostat.py), in
  /var/lib/martha/acc-house.json; a setpoint set from Home Assistant comes back through
  /var/lib/martha/acc-setpoint.json and holds until the next switch of the program.

Meter readings and the room temperature are kept in a state file, so they continue across
restarts; history.py writes the weeks before the first live reading from the same model.
"""
import argparse, asyncio, datetime, json, os, random, struct, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import household as hh

STATE = "/var/lib/martha/acc-p1.json"
HOUSE = "/var/lib/martha/acc-house.json"        # read by thermostat.py
SETPOINT = "/var/lib/martha/acc-setpoint.json"  # written by thermostat.py


def crc16(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def write_json(path, obj):
    with open(path + ".tmp", "w") as f:
        json.dump(obj, f)
    os.replace(path + ".tmp", path)


class Meter:
    def __init__(self, weather):
        self.s = {"t1": 4123.456, "t2": 3987.654, "r1": 812.345, "r2": 1534.210,
                  "gas": 3456.789, "gas_ts": None, "failures": 4, "long_failures": 1,
                  "pv_total": 2345.6, "pv_today": 0.0, "pv_day": None, "room": 18.5}
        try:
            with open(STATE) as f:
                self.s.update(json.load(f))
        except (FileNotFoundError, ValueError):
            pass
        self.house = hh.Household(weather, room=self.s["room"])
        self.minute = None
        self.now = {"use_kw": 0.3, "pv_kw": 0.0, "gas_m3h": 0.0}
        self.last = None
        self.saved = 0
        self.volts = [230.0, 230.0, 230.0]

    def override(self, t):
        """A setpoint from Home Assistant, while the program has not switched since."""
        try:
            with open(SETPOINT) as f:
                o = json.load(f)
        except (OSError, ValueError):
            return None
        return o["setpoint"] if o.get("program") == hh.program(t) and \
            time.time() - o.get("at", 0) < 86400 else None

    def tick(self):
        """Once a minute: the next state of the house."""
        ts = int(time.time()) // 60 * 60
        if ts == self.minute:
            return
        self.minute = ts
        t = datetime.datetime.fromtimestamp(ts)
        self.now = self.house.step(ts, self.override(t))
        self.s["room"] = self.house.room
        write_json(HOUSE, {"room": round(self.house.room, 2), "setpoint": self.now["setpoint"],
                           "heating": self.now["heating"], "at": t.isoformat()})

    @property
    def gen(self):
        return self.now["pv_kw"]

    def save(self):
        write_json(STATE, self.s)

    def telegram(self):
        self.tick()
        now = datetime.datetime.now().astimezone()
        dt = 1.0 if self.last is None else max(0.0, (now - self.last).total_seconds())
        self.last = now
        use = self.now["use_kw"] * (1 + random.uniform(-0.01, 0.01))
        gen = self.now["pv_kw"] * (1 + random.uniform(-0.005, 0.005))
        if self.s["pv_day"] != now.date().isoformat():
            self.s["pv_day"], self.s["pv_today"] = now.date().isoformat(), 0.0
        self.s["pv_today"] += gen * dt / 3600
        self.s["pv_total"] += gen * dt / 3600
        net = use - gen
        imp, exp = max(net, 0.0), max(-net, 0.0)
        low = hh.low_tariff(now)
        self.s["t1" if low else "t2"] += imp * dt / 3600
        self.s["r1" if low else "r2"] += exp * dt / 3600
        self.s["gas"] += self.now["gas_m3h"] * dt / 3600
        # The gas meter reports every 5 minutes, with the time of its reading.
        slot = now.replace(minute=now.minute - now.minute % 5, second=0, microsecond=0)
        if self.s["gas_ts"] != slot.isoformat():
            self.s["gas_ts"] = slot.isoformat()
            self.s["gas_reported"] = self.s["gas"]
        gas_reported = self.s.get("gas_reported", self.s["gas"])
        if now.timestamp() - self.saved > 30:
            self.save()
            self.saved = now.timestamp()

        def ts(t):
            return t.strftime("%y%m%d%H%M%S") + ("S" if t.dst() else "W")

        # Three phases, the import and export spread over them.
        share = (0.45, 0.30, 0.25)
        volts = self.volts = [230.0 + random.uniform(-2.5, 3.5) for _ in range(3)]
        lines = [
            "/XMX5LGBBFG1012463717", "",
            "1-3:0.2.8(50)",
            f"0-0:1.0.0({ts(now)})",
            "0-0:96.1.1(4530303331303033303031363939353135)",
            f"1-0:1.8.1({self.s['t1']:010.3f}*kWh)",
            f"1-0:1.8.2({self.s['t2']:010.3f}*kWh)",
            f"1-0:2.8.1({self.s['r1']:010.3f}*kWh)",
            f"1-0:2.8.2({self.s['r2']:010.3f}*kWh)",
            f"0-0:96.14.0({1 if low else 2:04d})",
            f"1-0:1.7.0({imp:06.3f}*kW)",
            f"1-0:2.7.0({exp:06.3f}*kW)",
            f"0-0:96.7.21({self.s['failures']:05d})",
            f"0-0:96.7.9({self.s['long_failures']:05d})",
            "1-0:99.97.0(1)(0-0:96.7.19)(250312101520W)(0000000245*s)",
            "1-0:32.32.0(00002)", "1-0:52.32.0(00001)", "1-0:72.32.0(00002)",
            "1-0:32.36.0(00000)", "1-0:52.36.0(00000)", "1-0:72.36.0(00000)",
            "0-0:96.13.0()",
            *(f"1-0:{c}.7.0({v:05.1f}*V)" for c, v in zip((32, 52, 72), volts)),
            *(f"1-0:{c}.7.0({round(max(imp, exp) * s * 1000 / v):03d}*A)"
              for c, s, v in zip((31, 51, 71), share, volts)),
            *(f"1-0:{c}.7.0({imp * s:06.3f}*kW)" for c, s in zip((21, 41, 61), share)),
            *(f"1-0:{c}.7.0({exp * s:06.3f}*kW)" for c, s in zip((22, 42, 62), share)),
            "0-1:24.1.0(003)",
            "0-1:96.1.0(4730303339303031393336393930363139)",
            f"0-1:24.2.1({ts(slot)})({gas_reported:09.3f}*m3)",
            "!",
        ]
        body = "\r\n".join(lines).encode()
        return body + f"{crc16(body):04X}\r\n".encode()

    def inverter_on(self):
        return self.gen > 0.005

    def input_registers(self):
        """Input registers 0-124 of the Growatt Modbus protocol."""
        regs = [0] * 125
        w = self.gen * 1000
        v1, v2 = 360.0, 340.0          # two strings
        def u32(addr, value):
            value = max(0, int(round(value)))
            regs[addr], regs[addr + 1] = value >> 16, value & 0xFFFF
        regs[0] = 1                    # status: normal
        u32(1, w * 1.03 * 10)          # Ppv
        regs[3], regs[4] = int(v1 * 10), int(w * 0.55 / v1 * 10)
        u32(5, w * 0.55 * 10)
        regs[7], regs[8] = int(v2 * 10), int(w * 0.48 / v2 * 10)
        u32(9, w * 0.48 * 10)
        u32(35, w * 10)                # Pac
        regs[37] = int(5000 + random.randint(-3, 3))
        regs[38] = int(self.volts[0] * 10)
        u32(53, self.s["pv_today"] * 10)
        u32(55, self.s["pv_total"] * 10)
        regs[93] = int((15 + 20 * self.gen / hh.INVERTER_MAX_KW) * 10)
        return regs


async def modbus(meter, reader, writer):
    """Modbus TCP: function 4 (read input registers) and 3 (holding, all zero)."""
    try:
        while True:
            head = await reader.readexactly(7)
            tid, proto, length, unit = struct.unpack(">HHHB", head)
            pdu = await reader.readexactly(length - 1)
            if not meter.inverter_on():
                break                  # night: the ShineLink is off
            fc = pdu[0]
            if fc in (3, 4) and len(pdu) >= 5:
                start, count = struct.unpack(">HH", pdu[1:5])
                regs = meter.input_registers() if fc == 4 else [0] * 125
                if count < 1 or count > 125 or start + count > len(regs):
                    body = bytes([fc | 0x80, 2])
                else:
                    data = b"".join(struct.pack(">H", r) for r in regs[start:start + count])
                    body = bytes([fc, len(data)]) + data
            else:
                body = bytes([fc | 0x80, 1])
            writer.write(struct.pack(">HHHB", tid, proto, len(body) + 1, unit) + body)
            await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError, OSError):
        pass
    finally:
        writer.close()


async def refresh_weather(weather):
    """The forecast for now, every hour; without internet the cached weather stays."""
    while True:
        try:
            await asyncio.to_thread(weather.refresh, 3)
        except Exception as e:   # noqa: BLE001 - keep the meters running
            print(f"[acc-sim] weather refresh failed: {e}", flush=True)
        await asyncio.sleep(3600)


async def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=2001)
    p.add_argument("--modbus-port", type=int, default=502)
    a = p.parse_args()
    weather = hh.Weather()
    meter = Meter(weather)
    clients = set()

    async def handle(reader, writer):
        clients.add(writer)
        try:
            await reader.read()   # until the client disconnects
        finally:
            clients.discard(writer)
            writer.close()

    asyncio.create_task(refresh_weather(weather))
    server = await asyncio.start_server(handle, a.host, a.port)
    inverter = await asyncio.start_server(lambda r, w: modbus(meter, r, w), "0.0.0.0", a.modbus_port)
    print(f"[acc-sim] DSMR 5 telegrams on socket://{a.host}:{a.port}, "
          f"Growatt Modbus TCP on port {a.modbus_port}", flush=True)
    async with server, inverter:
        while True:
            data = meter.telegram()
            for w in list(clients):
                try:
                    w.write(data)
                    await w.drain()
                except (ConnectionError, OSError):
                    clients.discard(w)
            await asyncio.sleep(1 - (datetime.datetime.now().microsecond / 1e6))


if __name__ == "__main__":
    asyncio.run(main())
