// A card around another card, such as HA's history graph, that opens HA's own history page of
// its entities on a tap (user's request, 2026-12-15): there the period is set with HA's own
// date picker; it starts at the last 'hours' (12). HA's history graph only links there from
// the arrow in its title, from the hours it shows itself, and has no tap action.
//
//   type: custom:martha-graph-link
//   hours: 12             (optional, default 12)
//   card: {type: history-graph, entities: [...], ...}
//
// A tap anywhere on the card opens the page, also on the line of the graph (which otherwise
// opens the entity's more-info dialog).

class MarthaGraphLink extends HTMLElement {
  setConfig(config) {
    if (!config.card) throw new Error("card is required");
    this._config = config;
    this._build();
  }

  async _build() {
    const helpers = await window.loadCardHelpers();
    const card = helpers.createCardElement(this._config.card);
    if (this._hass) card.hass = this._hass;
    this.replaceChildren(card);
    this._card = card;
    if (!this._listening) {
      this._listening = true;
      this.style.cursor = "pointer";
      // In the capture phase, so the graph itself does not act on the tap as well.
      this.addEventListener("click", (ev) => {
        ev.stopPropagation();
        ev.preventDefault();
        this._open();
      }, true);
    }
  }

  _entities() {
    return (this._config.card.entities || [])
      .map((e) => (typeof e === "string" ? e : e.entity)).filter(Boolean);
  }

  _open() {
    const start = new Date(Date.now() - (this._config.hours || 12) * 3600 * 1000);
    const query = new URLSearchParams({ entity_id: this._entities().join(","), back: "1",
                                        start_date: start.toISOString() });
    history.pushState(null, "", `/history?${query}`);
    window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
  }

  set hass(hass) {
    this._hass = hass;
    if (this._card) this._card.hass = hass;
  }

  getCardSize() { return this._card?.getCardSize ? this._card.getCardSize() : 3; }

  getGridOptions() { return this._card?.getGridOptions ? this._card.getGridOptions() : undefined; }
}

customElements.define("martha-graph-link", MarthaGraphLink);
window.customCards = window.customCards || [];
window.customCards.push({ type: "martha-graph-link", name: "Martha grafiek-link",
  description: "Een kaart die bij een tik de geschiedenis van HA opent, de laatste 12 uur" });
