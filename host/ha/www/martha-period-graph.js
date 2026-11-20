// HA's statistics graph with a toggle between per 5 minutes and per hour when the date
// picker shows one day (user's request, 2026-11-14: Opwek on Zonnepanelen and Gebruik on
// Gebruik woning). For a day it starts on per hour (user's request, 2026-11-14; first per 5
// minutes); for a week, month or year the picker
// chooses the period as before and the toggle is hidden.
//
//   type: custom:martha-period-graph
//   card: {type: statistics-graph, energy_date_selection: true, collection_key: ..., ...}
//   summary:                 (optional) totals of the chosen days next to the title:
//     - {name: Net, value: <statistic id>, unit: kWh, cost: <statistic id in EUR, optional>}
//     - {name: PV, ..., cost_label: "-", in_total: false}   euros that are no costs: with a
//       word before them, or "-" right before the amount for a saving (user's request,
//       2026-11-17; was the word bespaard), and not counted in the euros of Totaal
//     - ...                  and first a line Totaal with the sums when all rows have one unit
//   toggle: false            (optional) no toggle per 5 minutes, only the summary
//   total_name: Bruto winst  (optional) the name of the line Totaal (user's request, 2026-11-17)
//   max_y_entity: input_number.solar_battery_capacity
//                            (optional) the top of the y-axis is the state of this entity,
//                            and follows it when it changes (Lading: always 0 to the battery
//                            capacity; user's request, 2026-11-20)
//
// With a summary this card draws the title itself, as one line with the totals on the right
// (user's request, 2026-11-17: Levering), and HA's card goes inside it without its own title,
// border or background.
//
// HA's card has no such toggle: its period comes from the getter _period (frontend
// 2026.9: config.period, else the period that suits the picker's range). This card creates
// the HA card and shadows that getter on the instance, so it depends on that internal name;
// without it the card simply behaves as HA's own. The choice is not stored: every page load
// starts on per hour.
// Per 5 minutes the graph opens zoomed in on the last two hours (user's request, 2026-11-14):
// up to now for today, the end of the day for an earlier day. Zooming out works as in HA's
// graphs (ctrl + scroll wheel, two fingers, the reset button).

const DAY_MS = 36 * 3600e3;   // a range up to this long is one day (also 23 or 25 hours with DST)
const CHOICES = [["5minute", "5 min"], ["hour", "uur"]];
const ZOOM_MS = 2 * 3600e3;   // the last two hours

class MarthaPeriodGraph extends HTMLElement {
  setConfig(config) {
    if (!config.card) throw new Error("card is required");
    this._config = config;
    this._mode = "hour";
    this._summary = config.summary || null;
    this._toggle = config.toggle !== false;
    this._inner = null;
    this._build();
  }

  async _build() {
    const helpers = await window.loadCardHelpers();
    const card = { ...this._config.card };
    if (this._summary) delete card.title;
    this._card = card;
    this._maxApplied = this._maxY();
    if (this._maxApplied !== null) card.max_y_axis = this._maxApplied;
    const inner = helpers.createCardElement(card);
    // HA loads its card class on first use: until then the element is not upgraded and has no
    // _period to shadow (the toggle was missing on Opwek, 2026-11-14).
    const tag = inner.localName;
    if (tag.includes("-") && !customElements.get(tag)) {
      await Promise.race([customElements.whenDefined(tag), new Promise((r) => setTimeout(r, 10e3))]);
    }
    customElements.upgrade(inner);
    const proto = Object.getPrototypeOf(inner);
    const desc = this._toggle ? this._getter(proto) : null;
    const self = this;
    if (desc) {
      Object.defineProperty(inner, "_period", {
        configurable: true,
        get() {
          return self._isDay(this) ? self._mode : desc.get.call(this);
        },
      });
    }
    // Show or hide the toggle and fetch the totals whenever the card fetches (also after the
    // picker changed).
    const fetch = inner._getStatistics;
    if (typeof fetch === "function") {
      inner._getStatistics = async function (...args) {
        self._showToggle();
        self._sum();
        const result = await fetch.apply(this, args);
        if (desc) self._zoom();
        return result;
      };
    }
    if (this._hass) inner.hass = this._hass;
    this._inner = inner;
    this._render();
  }

  _getter(proto) {
    // The getter may sit on a parent class.
    for (let p = proto; p && p !== HTMLElement.prototype; p = Object.getPrototypeOf(p)) {
      const d = Object.getOwnPropertyDescriptor(p, "_period");
      if (d && d.get) return d;
    }
    return null;
  }

  _isDay(card) {
    const s = card._energyStart, e = card._energyEnd;
    return !!(s && e && e - s <= DAY_MS);
  }

  _render() {
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    if (this._summary) return this._renderSummary();
    const root = this.shadowRoot;
    root.innerHTML = `
      <style>
        :host { display: block; position: relative; height: 100%; }
        .toggle { position: absolute; top: 12px; right: 12px; z-index: 1; display: none;
                  border: 1px solid var(--divider-color); border-radius: 16px; overflow: hidden; }
        .toggle.on { display: flex; }
        button { font: inherit; font-size: 12px; padding: 4px 10px; border: 0; cursor: pointer;
                 background: none; color: var(--primary-text-color); }
        button.sel { background: var(--primary-color); color: var(--text-primary-color, #fff); }
      </style>
      <div class="toggle">${CHOICES.map(([v, l]) =>
        `<button data-v="${v}" class="${v === this._mode ? "sel" : ""}">${l}</button>`).join("")}</div>`;
    root.appendChild(this._inner);
    root.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
      this._mode = b.dataset.v;
      root.querySelectorAll("button").forEach((x) => x.classList.toggle("sel", x === b));
      if (this._inner._getStatistics) this._inner._getStatistics();
      else this._inner.requestUpdate?.();
    }));
    this._showToggle();
  }

  _renderSummary() {
    // Our own card: the title on the left, the totals on the right and the toggle in between,
    // on one line so it takes no extra height (user's request, 2026-11-17); HA's card under it
    // without title, border or background.
    const root = this.shadowRoot;
    const title = this._config.card.title || "";
    root.innerHTML = `
      <style>
        :host { display: block; height: 100%; }
        ha-card { height: 100%; display: flex; flex-direction: column; overflow: hidden; }
        .head { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px;
                padding: 12px 16px 0; }
        .title { min-width: 0; font-size: var(--ha-card-header-font-size, 24px); line-height: 32px;
                 color: var(--ha-card-header-color, var(--primary-text-color)); }
        .sum { flex: none; font-size: 12px; line-height: 16px; text-align: right; white-space: nowrap;
               color: var(--secondary-text-color); font-variant-numeric: tabular-nums; }
        .sum { display: grid; grid-template-columns: auto auto auto; column-gap: 8px; }
        .sum b { font-weight: 500; color: var(--primary-text-color); text-align: left; }
        .toggle { display: none; flex: none; margin-top: 3px;
                  border: 1px solid var(--divider-color); border-radius: 16px; overflow: hidden; }
        .toggle.on { display: flex; }
        button { font: inherit; font-size: 12px; padding: 4px 8px; border: 0; cursor: pointer;
                 background: none; color: var(--primary-text-color); }
        button.sel { background: var(--primary-color); color: var(--text-primary-color, #fff); }
        .inner { flex: 1; min-height: 0; --ha-card-border-width: 0; --ha-card-box-shadow: none;
                 --ha-card-background: transparent; --card-background-color: transparent; }
      </style>
      <ha-card>
        <div class="head">
          <div class="title">${title}</div>
          <div class="toggle">${CHOICES.map(([v, l]) =>
            `<button data-v="${v}" class="${v === this._mode ? "sel" : ""}">${l}</button>`).join("")}</div>
          <div class="sum"></div>
        </div>
        <div class="inner"></div>
      </ha-card>`;
    root.querySelector(".inner").appendChild(this._inner);
    root.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
      this._mode = b.dataset.v;
      root.querySelectorAll("button").forEach((x) => x.classList.toggle("sel", x === b));
      if (this._inner._getStatistics) this._inner._getStatistics();
      else this._inner.requestUpdate?.();
    }));
    this._showToggle();
    this._sum();
  }

  async _sum() {
    // The totals of the chosen days: kWh and euros per row, and Totaal. Whole hours, as in
    // the graph.
    const el = this.shadowRoot?.querySelector(".sum");
    const s = this._inner?._energyStart, e = this._inner?._energyEnd;
    if (!this._summary || !el || !this._hass || !s || !e) return;
    const token = (this._sumToken = (this._sumToken || 0) + 1);
    const ids = this._summary.flatMap((r) => [r.value, r.cost]).filter(Boolean);
    let res;
    try {
      res = await this._hass.callWS({
        type: "recorder/statistics_during_period", start_time: new Date(s).toISOString(),
        end_time: new Date(e).toISOString(), statistic_ids: ids,
        period: e - s <= DAY_MS ? "hour" : "day", types: ["change"] });
    } catch (err) {
      return;
    }
    if (token !== this._sumToken) return;
    const total = (id) => (id ? (res[id] || []).reduce((a, r) => a + (r.change || 0), 0) : null);
    const rows = this._summary.map((r) => ({ name: r.name, unit: r.unit || "", value: total(r.value),
                                             eur: total(r.cost), label: r.cost_label || "",
                                             inTotal: r.in_total !== false }));
    if (rows.length > 1 && rows.every((r) => r.unit === rows[0].unit)) {
      const add = (k, list) => (list.length && list.every((r) => r[k] !== null)
        ? list.reduce((a, r) => a + r[k], 0) : null);
      // Totaal first (user's request, 2026-11-17).
      // When everything in Totaal is a saving (a minus), Totaal is one too (Opwek; user's
      // request, 2026-11-17).
      const counted = rows.filter((r) => r.inTotal);
      rows.unshift({ name: this._config.total_name || "Totaal", unit: rows[0].unit, value: add("value", rows),
                     eur: add("eur", counted),
                     label: counted.length && counted.every((r) => r.label === "-") ? "-" : "" });
    }
    const n = (v, d) => v.toLocaleString("nl-NL", { minimumFractionDigits: d, maximumFractionDigits: d });
    // Litres without decimals, the rest with two.
    // Three columns, the amounts right-aligned, so the kWh and the euros line up (user's
    // request, 2026-11-17); no dot between them, only some space.
    el.innerHTML = rows.map((r) => `<b>${r.name}</b>` +
      `<span>${n(r.value || 0, r.unit === "L" ? 0 : 2)} ${r.unit}</span>` +
      `<span>${r.eur !== null ? `${r.label === "-" ? "-" : r.label ? r.label + " " : ""}` +
        `${n(r.eur, 2)} €` : ""}</span>`).join("");
  }

  _showToggle() {
    const t = this.shadowRoot?.querySelector(".toggle");
    if (t && this._inner) t.classList.toggle("on", this._toggle && this._isDay(this._inner));
  }

  _chart() {
    // HA's echarts instance: card > statistics-chart > ha-chart-base.
    const stats = this._inner?.shadowRoot?.querySelector("statistics-chart");
    return stats?.shadowRoot?.querySelector("ha-chart-base")?.chart || null;
  }

  async _zoom() {
    // After the new data is drawn: zoom in per 5 minutes, show everything per hour.
    const token = (this._zoomToken = (this._zoomToken || 0) + 1);
    const five = this._isDay(this._inner) && this._mode === "5minute";
    for (let i = 0; i < 40 && token === this._zoomToken; i++) {
      await new Promise((r) => setTimeout(r, 100));
      const chart = this._chart();
      if (!chart || !(chart.getOption()?.series || []).length) continue;
      if (five) {
        const end = Math.min(Date.now(), this._inner._energyEnd.getTime());
        chart.dispatchAction({ type: "dataZoom", startValue: end - ZOOM_MS, endValue: end });
      } else {
        chart.dispatchAction({ type: "dataZoom", start: 0, end: 100 });
      }
      return;
    }
  }

  _maxY() {
    const id = this._config.max_y_entity;
    const v = id && this._hass ? parseFloat(this._hass.states[id]?.state) : NaN;
    return Number.isFinite(v) && v > 0 ? v : null;
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) this._sum();
    if (!this._inner) return;
    // A new value of max_y_entity (or the first, when hass came after the card was made):
    // give HA's card its config again with the new top.
    const max = this._maxY();
    if (max !== null && max !== this._maxApplied) {
      this._maxApplied = max;
      this._inner.setConfig({ ...this._card, max_y_axis: max });
    }
    this._inner.hass = hass;
  }

  getCardSize() { return this._inner?.getCardSize?.() ?? 5; }

  getGridOptions() {
    const o = { columns: "full", ...(this._inner?.getGridOptions?.() || {}) };
    // The totals take about one row more than HA's title.
    if (this._summary && typeof o.rows === "number") o.rows += 1;
    if (this._summary && typeof o.min_rows === "number") o.min_rows += 1;
    return o;
  }
}

customElements.define("martha-period-graph", MarthaPeriodGraph);
window.customCards = window.customCards || [];
window.customCards.push({ type: "martha-period-graph", name: "martha: grafiek per 5 min of uur" });
