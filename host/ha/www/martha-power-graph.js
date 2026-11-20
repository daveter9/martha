// The power from the grid per minute, without and with the simulated battery (user's request,
// 2026-11-20: see how Shaving damps it, at the finest grain there is, not averaged per hour).
// HA keeps statistics per 5 minutes at the finest, so this card reads the minutes themselves
// from the table solar_battery_1m (host/db/solar.sql) with HA's action sql.query, for the days
// of the date picker, and draws them with HA's own chart (ha-chart-base: zoom, hover, legend).
//
//   type: custom:martha-power-graph
//   title: Piekvermogen uit het net
//   collection_key: energy_martha_battery   the date picker it follows
//   table: solar_battery_1m                 a column minute (timestamptz), one per series
//   series:
//     - {column: grid_w, name: Zonder batterij, color: "#00c853"}
//     - {column: grid_after_w, name: Met batterij, color: "#9e9e9e"}
//
// A day is shown per minute. A longer range would be too many points, so then every point is
// the highest minute of 5 minutes (a week), 30 minutes (a month) or more: the peaks stay, the
// label next to the title says which. ha-chart-base is internal to HA's frontend (2026.9: the
// properties hass, data, options); the date picker's collection is found where HA keeps it
// (hass.connection._<collection_key>). Without them the card shows a message, nothing else.

const STEPS = [1, 5, 15, 30, 60, 180, 360, 720, 1440];   // minutes per point
const MAX_POINTS = 2100;                                  // a week per 5 minutes still fits

class MarthaPowerGraph extends HTMLElement {
  setConfig(config) {
    if (!config.table || !config.series?.length || !config.collection_key) {
      throw new Error("table, series and collection_key are required");
    }
    this._config = config;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    if (this._chart) this._chart.hass = hass;
    if (!this._unsub && this.isConnected) this._subscribe();
  }

  connectedCallback() {
    if (this._hass && !this._unsub) this._subscribe();
  }

  disconnectedCallback() {
    this._unsub?.();
    this._unsub = null;
    clearTimeout(this._retry);
  }

  _subscribe() {
    // The date picker makes the collection; until it has, try again shortly.
    const coll = this._hass.connection["_" + this._config.collection_key];
    if (!coll) {
      clearTimeout(this._retry);
      this._retry = setTimeout(() => {
        if (this.isConnected && this._hass && !this._unsub) this._subscribe();
      }, 500);
      return;
    }
    this._unsub = coll.subscribe((data) => this._load(data.start, data.end ?? coll.end));
  }

  _render() {
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; height: 100%; }
        ha-card { height: 100%; display: flex; flex-direction: column; overflow: hidden; }
        .head { display: flex; justify-content: space-between; align-items: baseline; gap: 8px;
                padding: 12px 16px 0; }
        .title { min-width: 0; font-size: var(--ha-card-header-font-size, 24px); line-height: 32px;
                 color: var(--ha-card-header-color, var(--primary-text-color)); }
        .grain { flex: none; font-size: 12px; color: var(--secondary-text-color); }
        .chart { flex: 1; min-height: 0; padding: 0 16px 16px; }
        .msg { padding: 16px 0; color: var(--secondary-text-color); }
      </style>
      <ha-card>
        <div class="head"><div class="title"></div><div class="grain"></div></div>
        <div class="chart"><div class="msg">Laden…</div></div>
      </ha-card>`;
    this.shadowRoot.querySelector(".title").textContent = this._config.title || "";
    this._chart = null;
  }

  _message(text) {
    const box = this.shadowRoot.querySelector(".chart");
    box.innerHTML = '<div class="msg"></div>';
    box.firstChild.textContent = text;
    this._chart = null;
  }

  async _load(start, end) {
    if (!start || !this._hass) return;
    const s = new Date(start);
    const e = end ? new Date(end) : new Date(s.getTime() + 864e5);
    const minutes = (e - s) / 6e4;
    const step = STEPS.find((x) => minutes / x <= MAX_POINTS) ?? STEPS[STEPS.length - 1];
    const tz = (this._hass.config?.time_zone || "Europe/Amsterdam").replace(/'/g, "");
    const cols = this._config.series.map((r, i) => `round(max(${r.column})) AS v${i}`).join(", ");
    // Buckets from local midnight, so an hour or a day starts where the picker's does.
    const query =
      `SELECT (extract(epoch FROM date_bin(INTERVAL '${step} minutes', minute, ` +
      `TIMESTAMP '2000-01-01' AT TIME ZONE '${tz}')) * 1000)::bigint AS t, ${cols} ` +
      `FROM ${this._config.table} WHERE minute >= '${s.toISOString()}' ` +
      `AND minute < '${e.toISOString()}' GROUP BY 1 ORDER BY 1`;
    const token = (this._token = (this._token || 0) + 1);
    let rows;
    try {
      const res = await this._hass.callWS({
        type: "call_service", domain: "sql", service: "query", service_data: { query },
        return_response: true });
      rows = res.response?.result || [];
    } catch (err) {
      if (token === this._token) this._message(`Kon de minuten niet ophalen: ${err.message || err.code || err}`);
      return;
    }
    if (token !== this._token) return;
    await this._draw(s, e, step, rows);
  }

  async _chartElement() {
    if (this._chart) return this._chart;
    // HA loads the chart with its first graph; this page has others, so it comes.
    if (!customElements.get("ha-chart-base")) {
      await Promise.race([customElements.whenDefined("ha-chart-base"),
                          new Promise((r) => setTimeout(r, 15e3))]);
    }
    if (!customElements.get("ha-chart-base")) return null;
    const box = this.shadowRoot.querySelector(".chart");
    box.innerHTML = "";
    const chart = document.createElement("ha-chart-base");
    chart.hass = this._hass;
    box.appendChild(chart);
    this._chart = chart;
    return chart;
  }

  async _draw(s, e, step, rows) {
    const label = step === 1 ? "per minuut"
      : `hoogste minuut per ${step < 60 ? `${step} min` : step === 60 ? "uur"
         : step < 1440 ? `${step / 60} uur` : "dag"}`;
    this.shadowRoot.querySelector(".grain").textContent = label;
    if (!rows.length) {
      this._message("Geen minuten in deze periode.");
      return;
    }
    const chart = await this._chartElement();
    if (!chart) {
      this._message("HA's grafiek is niet geladen; herlaad de pagina.");
      return;
    }
    const lang = this._hass.locale?.language || this._hass.language || "nl";
    const n = (v) => Math.round(v).toLocaleString(lang);
    const days = (e - s) / 864e5 > 1.5;
    const when = (t) => new Date(t).toLocaleString(lang, {
      ...(days ? { weekday: "short", day: "numeric", month: "short" } : {}),
      hour: "2-digit", minute: "2-digit" });
    chart.data = this._config.series.map((r, i) => ({
      type: "line", id: r.column, name: r.name, color: r.color,
      itemStyle: { color: r.color }, lineStyle: { color: r.color, width: 1 },
      // A minute's power holds for that whole minute.
      showSymbol: false, step: "end",
      data: rows.map((x) => [x.t, x["v" + i]]) }));
    chart.options = {
      xAxis: { type: "time", min: s.getTime(), max: e.getTime() },
      yAxis: { type: "value", name: "W", nameGap: 2, nameTextStyle: { align: "left" }, min: 0,
               splitLine: { show: true }, axisLabel: { formatter: (v) => n(v) } },
      grid: { top: 15, left: 1, right: 1, bottom: 0, containLabel: true },
      legend: { type: "custom", show: true },
      tooltip: {
        trigger: "axis", renderMode: "html", confine: true,
        formatter: (params) => {
          const list = Array.isArray(params) ? params : [params];
          if (!list.length) return "";
          return `${when(list[0].value[0])}<br>` + list.map((p) =>
            `${p.marker} ${p.seriesName}: <b>${n(p.value[1])} W</b>`).join("<br>");
        } },
    };
  }

  getCardSize() { return 5; }

  getGridOptions() { return { columns: "full", min_rows: 3 }; }
}

customElements.define("martha-power-graph", MarthaPowerGraph);
window.customCards = window.customCards || [];
window.customCards.push({ type: "martha-power-graph", name: "martha: vermogen per minuut" });
