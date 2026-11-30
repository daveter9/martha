"""Acceptance environment: the household behind the simulated meters (simulator.py) and the
history (history.py), so both behave the same.

Martha's house, by the user's own yearly figures: 1,800 kWh electricity and 800 m3 gas, on
induction (no gas for cooking), with a combi boiler, 3 kWp of solar panels facing south on a
pitched roof (35°) on a Growatt MIN 3000TL-XH, and a thermostat program of 19.5 / 15.5 °C.

- Electricity: the day follows the standard profile E1A (NEDU/MFFBAS 2026, November weekday and
  Sunday; Saturday in between), as a base load, a fridge, a smooth part for lights, screens and
  standby, and appliances on top (kettle, induction, oven, dishwasher, washing machine, dryer).
  The daily total is the profile's share of the year (0.292 % on weekdays, 0.31 % in weekends).
- Gas: a combi boiler. Heating comes from a one-node model of the house (heat loss H, heat
  capacity C, internal and solar gains) and the thermostat program, calibrated to degree days
  (about 575 m3 a year for heating: 0.205 m3 per weighted degree day, 2,800 a year). Hot water
  (about 225 m3 a year, 28 %) is simulated per draw: showers (7.4 min on average, about
  0.24 m3) and short taps, with priority over heating, as in a combi boiler.
- Solar: plane-of-array irradiance (35°, south) from Open-Meteo, with a performance ratio.
- Weather: hourly temperature and irradiance from Open-Meteo (the real weather of the last
  weeks, and the forecast for now), cached in /var/lib/martha/acc-weather.json.

Every day has its own plan (showers, appliances, how busy), seeded by the date, so a day looks
the same in the history and live.
"""
import datetime
import json
import math
import os
import random
import urllib.request

LAT, LON = 52.09, 5.12            # as in the core config of the acc environment
KWP = 3.0
INVERTER_MAX_KW = 3.0
ANNUAL_KWH = 1800
ANNUAL_GAS_M3 = 800
GAS_PER_DEGREE_DAY = 0.205       # m3 for heating per weighted degree day (2,800 a year)
WEATHER_CACHE = "/var/lib/martha/acc-weather.json"

# E1A (column E1A_AZI_A), share of the day per hour in %, November.
E1A_WEEKDAY = [3.1, 2.6, 2.3, 2.2, 2.1, 2.3, 2.7, 3.6, 4.0, 4.3, 4.2, 4.3,
               4.4, 4.2, 4.2, 4.4, 5.2, 7.0, 6.9, 6.3, 5.8, 5.3, 4.6, 3.9]
E1A_SUNDAY = [3.1, 2.6, 2.3, 2.1, 2.1, 2.1, 2.2, 2.7, 3.5, 4.4, 4.8, 5.0,
              5.2, 5.1, 4.9, 4.9, 5.4, 6.7, 6.6, 6.1, 5.6, 5.0, 4.3, 3.5]

BASE_KW = 0.05                    # router, standby, alarm, ...
FRIDGE_KW, FRIDGE_ON, FRIDGE_PERIOD = 0.07, 15, 45

# House and boiler.
H_KW_PER_K = 0.108                # heat loss: calibrated to GAS_PER_DEGREE_DAY (history.py --calibrate)
C_KWH_PER_K = 6.0                 # heat capacity of the air, furniture and inner walls
BOILER_MAX_KW, BOILER_MIN_KW = 24.0, 4.0
SHOWER_KW = 17.0                  # boiler input while someone showers
TAP_KW = 20.0
GAS_KWH_PER_M3 = 8.8              # lower heating value of Dutch gas (31.65 MJ/m3)
EFFICIENCY = 0.92                 # condensing boiler
SOLAR_GAIN_M2 = 3.0               # effective window area for solar gains (m2)
PR = 0.63                         # calibrated so November gives the PVGIS average (~3.9 kWh/day for 3 kWp)
SETPOINT_DAY, SETPOINT_NIGHT = 19.5, 15.5


def is_weekend(day):
    return day.weekday() >= 5


def low_tariff(t):
    """Dutch double tariff: low from 23:00 to 7:00 and all weekend."""
    return is_weekend(t) or t.hour >= 23 or t.hour < 7


def program(t):
    """Setpoint of the thermostat program, and the minute of the day of its next switch."""
    on, off = (7 * 60 + 30, 23 * 60) if is_weekend(t) else (6 * 60 + 30, 22 * 60 + 30)
    m = t.hour * 60 + t.minute
    return SETPOINT_DAY if on <= m < off else SETPOINT_NIGHT


def e1a(day):
    if day.weekday() == 6:
        shares = E1A_SUNDAY
    elif day.weekday() == 5:
        shares = [(a + b) / 2 for a, b in zip(E1A_WEEKDAY, E1A_SUNDAY)]
    else:
        shares = E1A_WEEKDAY
    total = sum(shares)
    return [s / total for s in shares]


class Weather:
    """Hourly temperature (°C), global horizontal and tilted irradiance (W/m2), by UTC hour."""

    def __init__(self, cache=WEATHER_CACHE):
        self.cache = cache
        self.hours = {}
        try:
            with open(cache) as f:
                self.hours = {int(k): v for k, v in json.load(f).items()}
        except (OSError, ValueError):
            pass

    def refresh(self, past_days=45):
        url = ("https://api.open-meteo.com/v1/forecast"
               f"?latitude={LAT}&longitude={LON}"
               "&hourly=temperature_2m,shortwave_radiation,global_tilted_irradiance"
               f"&tilt=35&azimuth=0&past_days={past_days}&forecast_days=2&timezone=GMT")
        with urllib.request.urlopen(url, timeout=30) as resp:
            h = json.load(resp)["hourly"]
        for t, temp, ghi, gti in zip(h["time"], h["temperature_2m"], h["shortwave_radiation"],
                                     h["global_tilted_irradiance"]):
            if temp is None:
                continue
            ts = int(datetime.datetime.fromisoformat(t).replace(tzinfo=datetime.timezone.utc).timestamp())
            self.hours[ts] = [temp, ghi or 0.0, gti or 0.0]
        tmp = self.cache + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.hours, f)
        os.replace(tmp, self.cache)

    def _interp(self, ts, idx, shift):
        """Linear between the hours; radiation is the mean of the hour before its stamp, so it
        is placed half an hour earlier (shift)."""
        x = ts + shift
        h0 = int(x // 3600 * 3600)
        a, b = self.hours.get(h0), self.hours.get(h0 + 3600)
        if a is None and b is None:
            return None
        if a is None or b is None:
            return (a or b)[idx]
        f = (x - h0) / 3600
        return a[idx] * (1 - f) + b[idx] * f

    def at(self, ts):
        """(temperature, ghi, gti) at a unix time; a plain November day without data."""
        temp = self._interp(ts, 0, 0)
        ghi = self._interp(ts, 1, 1800)
        gti = self._interp(ts, 2, 1800)
        if temp is None:
            t = datetime.datetime.fromtimestamp(ts)
            h = t.hour + t.minute / 60
            sun = max(0.0, math.sin(math.pi * (h - 8.3) / 8.4))
            temp, ghi, gti = 7.0 + 2.5 * math.sin(math.pi * (h - 9) / 12), 180 * sun, 300 * sun
        return temp, max(ghi, 0.0), max(gti, 0.0)


class DayPlan:
    """What happens in the house on one day; minutes are minutes of the local day."""

    def __init__(self, day):
        r = random.Random(f"martha-acc-{day.isoformat()}")
        weekend = is_weekend(day)
        self.day = day
        self.shares = e1a(day)
        self.target_kwh = ANNUAL_KWH * (0.0031 if weekend else 0.00292) * r.lognormvariate(0, 0.12)
        self.fridge_phase = r.randrange(FRIDGE_PERIOD)

        # Hot water: (start, minutes, kW of the boiler).
        self.draws = []
        start = r.randint(510, 630) if weekend else r.randint(395, 455)
        for i in range(2):
            if i and r.random() > 0.7:
                break
            dur = max(4, round(r.gauss(7.4, 2.0)))
            self.draws.append((start, dur, SHOWER_KW))
            start += dur + r.randint(2, 30)
        if r.random() < 0.3:
            self.draws.append((r.randint(1200, 1330), max(4, round(r.gauss(7.4, 2.0))), SHOWER_KW))
        for _ in range(r.randint(2, 5)):            # dishes, hands, cleaning
            hour = r.choices(range(24), weights=[s if 7 <= i <= 22 else 0 for i, s in enumerate(self.shares)])[0]
            self.draws.append((hour * 60 + r.randrange(60), 1, TAP_KW))

        # Appliances: (start, minutes, kW) pieces.
        ev = []
        def add(start, *pieces):
            for dur, kw in pieces:
                ev.append((start, dur, kw))
                start += dur
            return start
        for lo, hi, p in ((420, 470, 0.8), (750, 800, 0.5), (930, 990, 0.6), (1190, 1260, 0.6)):
            if weekend:
                lo, hi = lo + 60, hi + 60
            if r.random() < p:
                add(r.randint(lo, hi), (3, 2.0))                     # kettle
        if r.random() < 0.5:
            add(r.randint(735, 780), (3, 1.0))                       # microwave
        dinner = r.randint(1035, 1095)
        add(dinner, *[(5, r.uniform(0.8, 2.8)) for _ in range(r.randint(5, 8))])   # induction
        if r.random() < 0.15:
            add(dinner - 20, *[(5, 2.0 if i % 3 != 2 else 0.3) for i in range(9)])  # oven
        if r.random() < 0.5:
            add(r.randint(1170, 1320), (20, 2.0), (80, 0.1), (10, 2.0))            # dishwasher
        if r.random() < (0.4 if weekend else 0.2):
            end = add(r.randint(540, 1140), (15, 2.0), (75, 0.25), (10, 0.5))       # washing machine
            if r.random() < 0.4:
                add(end + r.randint(5, 40), (60, 2.1))                              # dryer
        if weekend and r.random() < 0.7:
            add(r.randint(600, 720), (25, 0.8))                                     # vacuum
        self.events = ev

        # The smooth part makes up the rest of the day's total, spread like E1A above the base.
        event_kwh = sum(d * kw for _, d, kw in ev) / 60
        base_kwh = 24 * (BASE_KW + FRIDGE_KW * FRIDGE_ON / FRIDGE_PERIOD)
        smooth = max(0.5, self.target_kwh - event_kwh - base_kwh)
        w = [max(s * 100 - 1.6, 0.3) for s in self.shares]
        self.smooth_kw = [smooth * x / sum(w) for x in w]

    def appliances_kw(self, minute):
        return sum(kw for s, d, kw in self.events if s <= minute < s + d)

    def draw_kw(self, minute):
        return max((kw for s, d, kw in self.draws if s <= minute < s + d), default=0.0)

    def fridge_kw(self, minute):
        return FRIDGE_KW if (minute + self.fridge_phase) % FRIDGE_PERIOD < FRIDGE_ON else 0.0


class Household:
    """Steps minute by minute; keeps the slow state (room temperature, noise, boiler)."""

    def __init__(self, weather, room=18.0, seed=None):
        self.weather = weather
        self.room = room
        self.heating = False
        self.boiler_kw = 0.0
        self.setpoint = SETPOINT_DAY
        self.rng = random.Random(seed)
        self.noise_use = 0.0
        self.noise_pv = 0.0
        self.plans = {}
        self.h = H_KW_PER_K

    def plan(self, day):
        p = self.plans.get(day)
        if p is None:
            p = self.plans[day] = DayPlan(day)
            for d in list(self.plans):
                if d < day - datetime.timedelta(days=1):
                    del self.plans[d]
        return p

    def step(self, ts, setpoint=None):
        """Advance one minute at unix time ts. Returns a dict with use_kw, pv_kw, gas_m3h
        (and its parts), room, setpoint, heating, outdoor."""
        t = datetime.datetime.fromtimestamp(ts)
        p = self.plan(t.date())
        minute = t.hour * 60 + t.minute
        temp, ghi, gti = self.weather.at(ts)

        # Electricity.
        r = self.rng
        self.noise_use = 0.96 * self.noise_use + r.gauss(0, 0.07)
        smooth = p.smooth_kw[t.hour] * max(0.2, 1 + self.noise_use)
        use = BASE_KW + p.fridge_kw(minute) + smooth + p.appliances_kw(minute) + r.uniform(-0.005, 0.005)

        # Solar.
        pv = 0.0
        if gti > 2:
            self.noise_pv = 0.9 * self.noise_pv + r.gauss(0, 0.04)
            cell = temp + gti * 0.03
            pv = KWP * gti / 1000 * PR * (1 - 0.004 * (cell - 25)) * max(0.3, 1 + self.noise_pv)
            pv = min(max(pv, 0.0), INVERTER_MAX_KW)

        # Thermostat and boiler; hot water first.
        self.setpoint = program(t) if setpoint is None else setpoint
        dhw_kw = p.draw_kw(minute)
        awake = 7 <= t.hour < 23
        gains = use + (0.15 if awake else 0.08) + ghi * SOLAR_GAIN_M2 / 1000
        loss = self.h * (self.room - temp)
        if self.room < self.setpoint - 0.15:
            self.heating = True
        elif self.room > self.setpoint + 0.15:
            self.heating = False
        space_kw = 0.0
        if self.heating and dhw_kw == 0:
            # Modulates on the heat loss plus a proportional part, at least its minimum.
            want = self.h * (self.setpoint - temp) - gains + 12.0 * (self.setpoint + 0.15 - self.room)
            space_kw = min(BOILER_MAX_KW, max(BOILER_MIN_KW, want))
        self.room += (space_kw * EFFICIENCY + gains - loss) / 60 / C_KWH_PER_K
        self.boiler_kw = space_kw + dhw_kw
        to_m3h = 1 / GAS_KWH_PER_M3
        return {"use_kw": max(use, 0.03), "pv_kw": pv, "outdoor": temp,
                "gas_m3h": (space_kw + dhw_kw) * to_m3h, "gas_space_m3h": space_kw * to_m3h,
                "gas_dhw_m3h": dhw_kw * to_m3h, "room": self.room, "setpoint": self.setpoint,
                "heating": self.boiler_kw > 0 and dhw_kw == 0, "low": low_tariff(t)}
