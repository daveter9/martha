// A square at the top of Verwarming (user's request, 2026-12-07): a room with its temperature
// and, when it is set, its setpoint; or the outdoor temperature. Tapping a room scrolls to its
// thermostat card further down the page (user's request, 2026-12-07). HA's markdown card shows
// the text but has no tap action, and HA cannot navigate to a card on the same page.
//
//   type: custom:martha-room-square
//   entity: climate.x       (a thermostat; or a sensor, e.g. the outdoor temperature)
//   name: Gang
//   closed: 5               (optional: a setpoint at or below this is off, not shown;
//                           the TRVZB stays closed at its lowest)
//   temperature: sensor.y   (optional: the room's own temperature sensor, shown in place of
//                           the thermostat's temperature; user's request, 2026-12-19)

const fmt = (v) => Number(v).toLocaleString("nl-NL", { minimumFractionDigits: 1, maximumFractionDigits: 1 });

// The thermostat card of 'entity' that is shown now (there are two per thermostat, one for
// while it heats; setup_thermostat.control()), searched through the shadow roots.
function thermostatCard(entity, root = document) {
  for (const el of root.querySelectorAll("*")) {
    if (el.tagName === "HUI-THERMOSTAT-CARD" && el._config?.entity === entity
        && el.getClientRects().length) return el;
    if (el.shadowRoot) {
      const found = thermostatCard(entity, el.shadowRoot);
      if (found) return found;
    }
  }
  return null;
}

class MarthaRoomSquare extends HTMLElement {
  setConfig(config) {
    if (!config.entity) throw new Error("entity is required");
    this._config = config;
  }

  getCardSize() { return 2; }

  set hass(hass) {
    const s = hass.states[this._config.entity];
    const own = this._config.temperature ? hass.states[this._config.temperature] : null;
    this._own = own;
    const key = (s ? `${s.state}|${s.attributes.current_temperature}|${s.attributes.temperature}` : "")
      + `|${own ? own.state : ""}`;
    if (this._card && key === this._key) return;
    this._key = key;
    this._render(s);
  }

  _render(s) {
    if (!this._card) {
      // In its own shadow root, so its style stays with it.
      const root = this.attachShadow({ mode: "open" });
      root.innerHTML = `
        <style>
          :host { display: block; height: 100%; }
          ha-card { height: 100%; box-sizing: border-box; padding: 12px; display: flex;
                    flex-direction: column; justify-content: center; gap: 4px; }
          .name { font-weight: 600; }
          .temp { font-size: 1.6em; }
          .goal { color: var(--secondary-text-color); }
        </style>`;
      this._card = document.createElement("ha-card");
      root.appendChild(this._card);
      if (this._config.entity.startsWith("climate.")) {
        this._card.style.cursor = "pointer";
        this._card.addEventListener("click", () => {
          const card = thermostatCard(this._config.entity);
          if (card) card.scrollIntoView({ behavior: "smooth", block: "center" });
        });
      }
    }
    const { entity, name, closed } = this._config;
    let temp = null, goal = null;
    if (s && entity.startsWith("climate.")) {
      const c = Number(s.attributes.current_temperature), t = Number(s.attributes.temperature);
      if (s.attributes.current_temperature != null && isFinite(c)) temp = c;
      // Only when it is set: not while off, nor at or below 'closed'.
      if (s.state !== "off" && s.attributes.temperature != null && isFinite(t)
          && !(closed != null && t <= closed)) goal = t;
    } else if (s && s.state !== "" && isFinite(Number(s.state))) {
      temp = Number(s.state);
    }
    // The room's own sensor, when it has one; "–" while that sensor is unavailable.
    if (this._config.temperature) {
      const o = this._own;
      temp = o && o.state !== "" && isFinite(Number(o.state)) ? Number(o.state) : null;
    }
    this._card.innerHTML = `
      <div class="name">${name || entity}</div>
      <div class="temp">${temp == null ? "–" : `${fmt(temp)} °C`}</div>
      <div class="goal">${goal == null ? "&nbsp;" : `doel ${fmt(goal)} °C`}</div>`;
  }
}

customElements.define("martha-room-square", MarthaRoomSquare);
window.customCards = window.customCards || [];
window.customCards.push({ type: "martha-room-square", name: "Martha kamer",
  description: "Een kamer met temperatuur en doel; tikken scrollt naar zijn thermostaat" });
