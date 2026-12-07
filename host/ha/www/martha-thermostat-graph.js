// The thermostat over the last hours in one graph: room temperature, setpoint, the outdoor
// temperature and the temperature of every room with a radiator valve on the left axis (°C),
// gas for heating on the right axis (m³/h). HA's history-graph cannot combine a
// climate entity and a sensor, nor show a second y-axis (DESIGN.md, C25).
//
//   type: custom:martha-thermostat-graph
//   climate: climate.x      (current_temperature and temperature attributes)
//   gas: sensor.y           (gas for heating now, m³/h; optional)
//   outdoor: sensor.z       (outdoor temperature, °C; optional)
//   hours: 1                (range shown; default 24)
//   source: sensor.w        (optional: who changed the setpoint, 'automatisering' or 'hand',
//                           with the attribute temperature; a marker per change on the line)
//   rooms:                  (optional; user's request, 2026-12-07: all rooms in the graph)
//     - entity: climate.v   (a radiator valve: its current_temperature, and its temperature
//                           dashed in the same colour; user's request, 2026-12-07)
//       name: Gang
//       color: "#1de9b6"
//
// History comes from HA's websocket (history/history_during_period, the recorder). New
// states are added as they arrive; the graph is redrawn every minute, so it moves on with
// time also when nothing changes, and the history is fetched again every 15 minutes.

const W = 640, L = 44, R = 52, B = 26;   // size and margins (viewBox units)
const PLOT = 500, ROW = 18;              // height of the plot (user's request, 2026-12-07:
                                         // taller, was 330); a row of the legend
const MINUTE = 60e3, REFETCH = 15 * MINUTE;
// Unique colours application-wide (user's request, 2026-11-16; COLORS in dashboards.py): room
// temperature amber, setpoint deep purple, gas for heating red, outdoor light blue.
const COLORS = { temp: "#ffb300", set: "#5e35b1", gas: "#e53935", out: "#039be5" };

const fmt = (v, d) => v.toLocaleString("nl-NL", { minimumFractionDigits: d, maximumFractionDigits: d });

function nice(min, max, ticks) {
  // A tick step of 1, 2 or 5 x 10^n and the axis range rounded to it.
  const raw = (max - min) / ticks || 1;
  const p = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((f) => f * p).find((s) => s >= raw);
  return { lo: Math.floor(min / step) * step, hi: Math.ceil(max / step) * step, step };
}

class MarthaThermostatGraph extends HTMLElement {
  setConfig(config) {
    if (!config.climate) throw new Error("climate is required");
    this._config = { hours: 24, ...config };
    this._series = null;
  }

  getCardSize() { return 10; }

  getGridOptions() { return { columns: "full", min_rows: 9 }; }

  connectedCallback() {
    this._timer = setInterval(() => this._tick(), MINUTE);
  }

  disconnectedCallback() {
    clearInterval(this._timer);
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._series || Date.now() - this._fetched > REFETCH) {
      if (!this._loading) this._load();
      return;
    }
    // Live: add a point when an entity got a new state.
    let changed = false;
    for (const [entity, add] of this._live()) {
      const s = hass.states[entity];
      if (s && s.last_updated !== this._seen[entity]) {
        this._seen[entity] = s.last_updated;
        add(Date.parse(s.last_updated), s);
        changed = true;
      }
    }
    if (changed) this._render();
  }

  _live() {
    const { climate, gas, outdoor, source, rooms = [] } = this._config;
    const out = [[climate, (t, s) => this._addClimate(t, s.attributes)]];
    if (source) out.push([source, (t, s) => this._addSource(t, s.state, s.attributes)]);
    if (gas) out.push([gas, (t, s) => this._addValue("gas", t, s.state)]);
    if (outdoor) out.push([outdoor, (t, s) => this._addValue("out", t, s.state)]);
    for (const r of rooms) out.push([r.entity, (t, s) => this._addRoom(r.entity, t, s.attributes)]);
    return out;
  }

  _addSource(t, state, a) {
    // A change of the setpoint: who did it, and to what.
    const v = Number(a.temperature);
    if ((state === "automatisering" || state === "hand") && a.temperature != null && isFinite(v)) {
      this._series.changes.push([t, v, state]);
    }
  }

  _addRoom(entity, t, a) {
    const v = Number(a.current_temperature);
    if (a.current_temperature != null && isFinite(v)) {
      (this._series.rooms[entity] = this._series.rooms[entity] || []).push([t, v]);
    }
    // The setpoint; null while the valve is off (no setpoint, or the TRVZB's lowest, 5 °C or
    // less, where it stays closed), a gap in its line.
    const set = Number(a.temperature);
    const sets = (this._series.roomSets[entity] = this._series.roomSets[entity] || []);
    const value = a.temperature != null && isFinite(set) && set > 5 ? set : null;
    if (!sets.length || sets[sets.length - 1][1] !== value) sets.push([t, value]);
  }

  _addClimate(t, a) {
    const temp = Number(a.current_temperature), set = Number(a.temperature);
    if (a.current_temperature != null && isFinite(temp)) this._series.temp.push([t, temp]);
    if (a.temperature != null && isFinite(set)) this._series.set.push([t, set]);
  }

  _addValue(series, t, state) {
    const v = Number(state);
    if (state !== "" && state != null && isFinite(v)) this._series[series].push([t, v]);
  }

  async _load() {
    this._loading = true;
    const { climate, gas, outdoor, source, hours, rooms = [] } = this._config;
    const end = new Date(), start = new Date(end - hours * 3600e3);
    try {
      const res = await this._hass.callWS({
        type: "history/history_during_period", start_time: start.toISOString(),
        end_time: end.toISOString(),
        entity_ids: [climate, gas, outdoor, source, ...rooms.map((r) => r.entity)].filter(Boolean),
        minimal_response: false, no_attributes: false, significant_changes_only: false,
      });
      this._series = { temp: [], set: [], gas: [], out: [], rooms: {}, roomSets: {}, changes: [] };
      this._seen = {};
      for (const st of res[climate] || []) {
        if (st.a) this._lastAttrs = st.a;
        this._addClimate(st.lu * 1000, st.a || this._lastAttrs || {});
      }
      for (const st of (gas && res[gas]) || []) this._addValue("gas", st.lu * 1000, st.s);
      for (const st of (outdoor && res[outdoor]) || []) this._addValue("out", st.lu * 1000, st.s);
      let attrs = {};
      for (const st of (source && res[source]) || []) {
        if (st.a) attrs = st.a;
        this._addSource(st.lu * 1000, st.s, attrs);
      }
      for (const r of rooms) {
        attrs = {};
        for (const st of res[r.entity] || []) {
          if (st.a) attrs = st.a;
          this._addRoom(r.entity, st.lu * 1000, attrs);
        }
      }
      for (const [entity] of this._live()) {
        const s = this._hass.states[entity];
        if (s) this._seen[entity] = s.last_updated;
      }
      this._fetched = Date.now();
      this._error = null;
    } catch (e) {
      this._error = e.message || String(e);
      this._fetched = Date.now();   // try again at the next refetch, not on every state
      this._series = this._series || { temp: [], set: [], gas: [], out: [], rooms: {}, roomSets: {}, changes: [] };
    }
    this._loading = false;
    this._render();
  }

  _tick() {
    if (this._series && Date.now() - this._fetched > REFETCH) this._load();
    else this._render();
  }

  _render() {
    if (!this._series) return;
    if (!this._card) {
      this._card = document.createElement("ha-card");
      this.appendChild(this._card);
    }
    const now = Date.now(), t0 = now - this._config.hours * 3600e3;
    // Each series as steps from t0 to now: the value before t0 carries over, the last value
    // runs on until now.
    const clip = (pts) => {
      const before = pts.filter(([t]) => t <= t0).pop();
      const inside = pts.filter(([t]) => t > t0 && t <= now);
      return (before ? [[t0, before[1]]] : []).concat(inside);
    };
    const temp = clip(this._series.temp), set = clip(this._series.set);
    const gas = this._config.gas ? clip(this._series.gas) : [];
    const out = this._config.outdoor ? clip(this._series.out) : [];
    // A setpoint that lasted less than 30 seconds is left out: switching a valve on, ZHA reports
    // 7 and 6.5 °C for a moment before the real one (seen 2026-12-07).
    const settled = (pts) => pts.filter(([t], i) => i === pts.length - 1 || pts[i + 1][0] - t >= 30e3);
    const rooms = (this._config.rooms || []).map((r) => ({
      ...r, pts: clip(this._series.rooms[r.entity] || []),
      sets: clip(settled(this._series.roomSets[r.entity] || [])) }));

    // The legend has two entries a row; the plot keeps its height under it.
    const changes = this._series.changes.filter(([t]) => t > t0 && t <= now);
    const entries = 2 + (this._config.outdoor ? 1 : 0) + (this._config.gas ? 1 : 0) + rooms.length
      + (this._config.source ? 2 : 0);
    const T = Math.ceil(entries / 2) * ROW + 8, H = T + PLOT + B;

    const temps = temp.concat(set, out, ...rooms.map((r) => r.pts), ...rooms.map((r) => r.sets))
      .map((p) => p[1]).filter((v) => v != null);
    const ty = temps.length ? nice(Math.min(...temps) - 0.5, Math.max(...temps) + 0.5, 12)
                            : { lo: 15, hi: 22, step: 1 };
    const gy = nice(0, Math.max(0.1, ...gas.map((p) => p[1])), 5);
    const x = (t) => L + ((t - t0) / (now - t0)) * (W - L - R);
    const yT = (v) => T + (1 - (v - ty.lo) / (ty.hi - ty.lo)) * (H - T - B);
    const yG = (v) => T + (1 - (v - gy.lo) / (gy.hi - gy.lo)) * (H - T - B);
    const steps = (pts, y) => pts.length
      ? pts.map(([t, v], i) => (i ? `H${x(t).toFixed(1)}V${y(v).toFixed(1)}` : `M${x(t).toFixed(1)},${y(v).toFixed(1)}`)).join("")
        + `H${x(now).toFixed(1)}`
      : "";
    // The same, with a gap where the value is null (a valve that is off).
    const gaps = (pts, y) => {
      let d = "", on = false;
      for (const [t, v] of pts) {
        const X = x(t).toFixed(1);
        if (v == null) { if (on) d += `H${X}`; on = false; continue; }
        d += on ? `H${X}V${y(v).toFixed(1)}` : `M${X},${y(v).toFixed(1)}`;
        on = true;
      }
      return on ? d + `H${x(now).toFixed(1)}` : d;
    };

    let grid = "";
    for (let v = ty.lo; v <= ty.hi + 1e-9; v += ty.step) {
      grid += `<line x1="${L}" x2="${W - R}" y1="${yT(v)}" y2="${yT(v)}" class="grid"/>`
        + `<text x="${L - 6}" y="${yT(v) + 4}" text-anchor="end" fill="${COLORS.temp}">${fmt(v, ty.step < 1 ? 1 : 0)}</text>`;
    }
    if (this._config.gas) {
      for (let v = gy.lo; v <= gy.hi + 1e-9; v += gy.step) {
        grid += `<text x="${W - R + 6}" y="${yG(v) + 4}" fill="${COLORS.gas}">${fmt(v, gy.step < 0.1 ? 2 : 1)}</text>`;
      }
    }
    // Time axis: a line per step and a label per 'label' minutes, by the range shown.
    const h = this._config.hours;
    const [step, label] = h <= 0.5 ? [5, 10] : h <= 1 ? [15, 15] : h <= 3 ? [15, 30] : h <= 12 ? [60, 60] : [60, 180];
    const first = new Date(t0); first.setMinutes(0, 0, 0);
    for (let t = first.getTime(); t <= now; t += step * MINUTE) {
      if (t <= t0) continue;
      const d = new Date(t), mins = d.getHours() * 60 + d.getMinutes();
      grid += `<line x1="${x(t)}" x2="${x(t)}" y1="${T}" y2="${H - B}" class="grid"/>`;
      if (mins % label === 0) {
        grid += `<text x="${x(t)}" y="${H - B + 16}" text-anchor="middle">`
          + `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}</text>`;
      }
    }

    const last = (pts) => (pts.length ? pts[pts.length - 1][1] : null);
    const lines = [
      [rooms.length ? "Woonkamer" : "Huidige temperatuur", last(temp), "°C", 1, COLORS.temp, ""],
      ["Doeltemperatuur", last(set), "°C", 1, COLORS.set, "4 3"],
      ...(this._config.outdoor ? [["Buiten", last(out), "°C", 1, COLORS.out, ""]] : []),
      ...(this._config.gas ? [["Gas verwarming", last(gas), "m³/h", 2, COLORS.gas, ""]] : []),
      ...rooms.map((r) => [r.name, last(r.pts), "°C", 1, r.color, "",
                           r.sets.length ? `doel ${last(r.sets) == null ? "uit" : fmt(last(r.sets), 1) + " °C"}` : ""]),
    ];
    const legend = lines.map(([name, v, unit, d, color, dash, more = ""], i) =>
      // Two entries a row.
      `<g transform="translate(${(i % 2) * 300 + 8},${14 + Math.floor(i / 2) * ROW})"><line x1="0" x2="18" y1="0" y2="0" stroke="${color}" stroke-width="2.5" stroke-dasharray="${dash}"/>`
      + `<text x="24" y="4">${name} <tspan font-weight="600">${v == null ? "–" : fmt(v, d)} ${unit}</tspan>`
      + `${more ? ` · ${more}` : ""}</text></g>`).join("");
    // The markers of a change of the setpoint (user's request, 2026-12-07): a filled circle when
    // an automation did it, an open square when someone did (in HA or on the thermostat).
    const marker = (cx, cy, kind) => kind === "automatisering"
      ? `<circle cx="${cx}" cy="${cy}" r="5" fill="${COLORS.set}"/>`
      : `<rect x="${cx - 5}" y="${cy - 5}" width="10" height="10" fill="var(--card-background-color, #fff)" stroke="${COLORS.set}" stroke-width="2"/>`;
    const keys = this._config.source ? [["automatisering", "Doel aangepast door automatisering"],
                                        ["hand", "Doel aangepast met de hand"]]
      .map(([kind, name], j) => {
        const i = lines.length + j;
        return `<g transform="translate(${(i % 2) * 300 + 8},${14 + Math.floor(i / 2) * ROW})">`
          + marker(9, 0, kind) + `<text x="24" y="4">${name}</text></g>`;
      }).join("") : "";
    const hhmm = (t) => new Date(t).toLocaleTimeString("nl-NL", { hour: "2-digit", minute: "2-digit" });
    const marks = changes.map(([t, v, kind]) => `<g>${marker(x(t), yT(v), kind)}`
      + `<title>${fmt(v, 1)} °C om ${hhmm(t)}, ${kind === "hand" ? "met de hand" : "door automatisering"}</title></g>`).join("");

    const gasArea = gas.length
      ? `<path d="${steps(gas, yG)}V${yG(0)}H${x(gas[0][0])}Z" fill="${COLORS.gas}" fill-opacity="0.15"/>`
        + `<path d="${steps(gas, yG)}" fill="none" stroke="${COLORS.gas}" stroke-width="1.5"/>`
      : "";
    this._card.innerHTML = `
      <style>
        .wrap { padding: 12px 12px 6px; }
        svg { width: 100%; height: auto; display: block; font: 12px var(--ha-font-family-body, sans-serif); }
        svg text { fill: var(--secondary-text-color); }
        svg g text { fill: var(--primary-text-color); }
        .grid { stroke: var(--divider-color); stroke-width: 1; }
        .err { color: var(--error-color); padding: 0 12px 8px; }
      </style>
      <div class="wrap"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Thermostaat en gas verwarming">
        ${grid}${legend}${keys}
        ${gasArea}
        <path d="${steps(set, yT)}" fill="none" stroke="${COLORS.set}" stroke-width="2" stroke-dasharray="4 3"/>
        ${out.length ? `<path d="${steps(out, yT)}" fill="none" stroke="${COLORS.out}" stroke-width="2"/>` : ""}
        ${rooms.map((r) => (r.pts.length ? `<path d="${steps(r.pts, yT)}" fill="none" stroke="${r.color}" stroke-width="1.5"/>` : "")
          + `<path d="${gaps(r.sets, yT)}" fill="none" stroke="${r.color}" stroke-width="1.5" stroke-dasharray="4 3"/>`).join("")}
        <path d="${steps(temp, yT)}" fill="none" stroke="${COLORS.temp}" stroke-width="2.5"/>
        ${marks}
        <text x="${L - 6}" y="${H - B + 16}" text-anchor="end" fill="${COLORS.temp}">°C</text>
        ${this._config.gas ? `<text x="${W - R + 6}" y="${H - B + 16}" fill="${COLORS.gas}">m³/h</text>` : ""}
      </svg></div>
      ${this._error ? `<div class="err">Geschiedenis niet geladen: ${this._error}</div>` : ""}`;
  }
}

customElements.define("martha-thermostat-graph", MarthaThermostatGraph);
window.customCards = window.customCards || [];
window.customCards.push({ type: "martha-thermostat-graph", name: "Martha thermostaat",
  description: "Temperatuur, ingestelde temperatuur, buitentemperatuur, kamers en gas voor verwarming in één grafiek" });
