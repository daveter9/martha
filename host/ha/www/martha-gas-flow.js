// Gas flow now, as a small sankey like martha-power-flow.js: gas on the left, heating and hot
// water on the right (user's request, 2026-11-16).
//
//   type: custom:martha-gas-flow
//   title: ...
//   navigation_path: /a/b   (optional: a tap opens that page)
//   age: sensor.x           (optional: how long ago this entity was measured, right of the title)
//   age_attribute: last_reported | last_changed   (default last_reported)
//   space: sensor.x   (gas for heating now, m³/h)
//   dhw: sensor.y     (gas for hot water now, m³/h)

// Low, with the title and the age on one line, so both flows and their buttons fit on a
// phone screen at a glance (user's request, 2026-11-17).
const W = 400, H = 160, NODE = 10, GAP = 14, TOP = 18, LABEL = 4;
// Unique colours application-wide (COLORS in dashboards.py): gas green, for heating red, for
// hot water cyan.
const COLOR = { gas: "#43a047", space: "#e53935", dhw: "#00acc1" };

class MarthaGasFlow extends HTMLElement {
  setConfig(config) {
    if (!config.space || !config.dhw) throw new Error("space and dhw are required");
    this._config = config;
  }

  getCardSize() { return 3; }

  getGridOptions() { return { columns: "full", min_rows: 3 }; }

  set hass(hass) {
    this._hass = hass;
    this._age();
    const states = [this._config.space, this._config.dhw].map((e) => hass.states[e]);
    const sig = states.map((s) => (s ? s.state : "")).join("|");
    if (sig === this._sig) return;
    this._sig = sig;
    this._render(states.map(num));
  }

  connectedCallback() { this._timer = setInterval(() => this._age(), 1000); }

  disconnectedCallback() { clearInterval(this._timer); }

  // How long ago the last measurement was fetched, as in the tables (user's request,
  // 2026-11-16).
  _age() {
    const el = this._card && this._card.querySelector(".age");
    const s = this._config.age && this._hass && this._hass.states[this._config.age];
    if (!el || !s) return;
    const t = s[this._config.age_attribute || "last_reported"] || s.last_updated;
    const sec = Math.max(Math.round((Date.now() - new Date(t).getTime()) / 1000), 0);
    el.textContent = sec < 60 ? `${sec} s geleden`
      : sec < 7200 ? `${Math.floor(sec / 60)} min geleden` : `${Math.floor(sec / 3600)} uur geleden`;
  }

  _render([space, dhw]) {
    if (!this._card) {
      this._card = document.createElement("ha-card");
      this.appendChild(this._card);
      // With a navigation_path a tap opens that page (user's request, 2026-11-16).
      if (this._config.navigation_path) {
        this._card.style.cursor = "pointer";
        this._card.addEventListener("click", () => {
          history.pushState(null, "", this._config.navigation_path);
          window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
        });
      }
    }
    const gas = space + dhw;
    const left = [{ id: "gas", name: "Gas", value: gas, color: COLOR.gas, always: true }];
    const right = [
      { id: "space", name: "Verwarming", value: space, color: COLOR.space, always: true },
      { id: "dhw", name: "Tapwater", value: dhw, color: COLOR.dhw, always: true },
    ];
    const links = [{ from: "gas", to: "space", value: space }, { from: "gas", to: "dhw", value: dhw }];

    const avail = H - TOP - GAP * (right.length - 1) - 4;
    const scale = gas > 0 ? avail / gas : 0;
    const size = (v) => (v > 0 ? Math.max(v * scale, 2) : 0);
    const place = (nodes) => {
      let y = TOP;
      for (const n of nodes) { n.y = y; n.h = size(n.value); n.used = 0; y += Math.max(n.h, 2) + GAP; }
    };
    place(left);
    place(right);
    const byId = Object.fromEntries([...left, ...right].map((n) => [n.id, n]));

    let svg = "";
    for (const l of links) {
      const h = size(l.value);
      if (!h) continue;
      const a = byId[l.from], b = byId[l.to];
      const y0 = a.y + a.used, y1 = b.y + b.used;
      a.used += h; b.used += h;
      const x0 = NODE, x1 = W - NODE, mx = W / 2;
      svg += `<path d="M${x0},${y0} C${mx},${y0} ${mx},${y1} ${x1},${y1} L${x1},${y1 + h} ` +
             `C${mx},${y1 + h} ${mx},${y0 + h} ${x0},${y0 + h} Z" fill="${b.color}" opacity="0.35"/>`;
    }
    const node = (n, x, anchor, tx) =>
      `<rect x="${x}" y="${n.y}" width="${NODE}" height="${Math.max(n.h, 2)}" fill="${n.color}"/>` +
      `<text x="${tx}" y="${n.y - LABEL}" text-anchor="${anchor}">${n.name} ${fmt(n.value)}</text>`;
    for (const n of left) svg += node(n, 0, "start", 0);
    for (const n of right) svg += node(n, W - NODE, "end", W);

    // The title on the left, how long ago the measurement is on the right, on one line.
    const title = this._config.title || this._config.age
      ? `<div style="display: flex; justify-content: space-between; align-items: baseline; ` +
        `padding: 12px 16px 0"><span style="font-size: 16px; font-weight: 500">` +
        `${this._config.title || ""}</span><span class="age" style="font-size: 12px; ` +
        `color: var(--secondary-text-color)"></span></div>` : "";
    this._card.innerHTML = `${title}<div style="padding: ${title ? 8 : 16}px 16px 12px">` +
      `<svg viewBox="0 0 ${W} ${H}" width="100%" style="display:block;overflow:visible;` +
      `font: 12px var(--ha-font-family-body, sans-serif); fill: var(--primary-text-color)">${svg}</svg>` +
      `</div>`;
    this._age();
  }
}

// A state as a number; unknown or unavailable counts as nothing.
function num(s) {
  const v = s ? parseFloat(s.state) : NaN;
  return isNaN(v) ? 0 : Math.max(v, 0);
}

function fmt(v) {
  return v.toFixed(2).replace(".", ",") + " m³/u";
}

if (!customElements.get("martha-gas-flow")) {
  customElements.define("martha-gas-flow", MarthaGasFlow);
  window.customCards = window.customCards || [];
  window.customCards.push({ type: "martha-gas-flow", name: "Gas nu (martha)" });
}
