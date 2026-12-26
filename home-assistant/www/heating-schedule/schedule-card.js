// Heating dashboard: today's Heating / Hot Water schedule as two colour-coded
// 24 h bars. Display only: tapping a bar opens the
// vendored scheduler-card's editor dialog through a hidden scheduler-card
// instance, falling back to more-info on the schedule switch.
//
// The pure functions below are exported so they can be
// unit-tested under Node; the custom element is only defined in a browser.

const DAY = 1440;
const RANK = { none: 0, off: 1, on: 2 };
const KINDS = ["none", "off", "on"];
const WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];

// "06:00:00 - 07:00:00" -> {start: 360, end: 420}; "06:00:00" -> {start: 360, end: null}.
// Returns null for anything that is not plain HH:MM[:SS] (e.g. sun-relative slots).
export function parseTimeslot(str) {
  if (typeof str !== "string") return null;
  const parts = str.split(" - ");
  const toMin = (s) => {
    const m = /^(\d{1,2}):(\d{2})(?::(\d{2}))?$/.exec((s || "").trim());
    if (!m) return null;
    const h = Number(m[1]), mi = Number(m[2]);
    if (h > 23 || mi > 59) return null;
    return h * 60 + mi;
  };
  const start = toMin(parts[0]);
  if (start === null) return null;
  if (parts.length < 2) return { start, end: null };
  const end = toMin(parts[1]);
  if (end === null) return null;
  return { start, end };
}

// weekdays attribute -> does the schedule run on dayKey ("mon".."sun")?
export function scheduleAppliesToday(weekdays, dayKey) {
  const list = Array.isArray(weekdays) ? weekdays : [];
  return list.some((w) =>
    w === "daily" ||
    w === dayKey ||
    (w === "workday" && WEEKDAYS.slice(0, 5).includes(dayKey)) ||
    (w === "weekend" && (dayKey === "sat" || dayKey === "sun")));
}

// Same "enabled" rule as the *_schedule_wants_on template sensors.
export function isScheduleEnabled(st) {
  return !!st && !["off", "unavailable", "unknown"].includes(st.state) &&
    !!(st.attributes && st.attributes.next_trigger);
}

// Every Scheduler switch whose `entities` include the relay, split by enabled.
export function schedulesForRelay(states, relayId) {
  const enabled = [], disabled = [];
  for (const [id, st] of Object.entries(states || {})) {
    const a = st && st.attributes;
    if (!id.startsWith("switch.") || !a || !Array.isArray(a.timeslots)) continue;
    if (!Array.isArray(a.entities) || !a.entities.includes(relayId)) continue;
    (isScheduleEnabled(st) ? enabled : disabled).push(id);
  }
  enabled.sort();
  disabled.sort();
  return { enabled, disabled };
}

// One schedule's attributes -> list of [start, end, kind] minute intervals within 0..1440.
function scheduleIntervals(attrs) {
  const slots = (attrs.timeslots || []).map(parseTimeslot);
  const actions = attrs.actions || [];
  const out = [];
  slots.forEach((slot, i) => {
    if (!slot) return;
    const kind = actions[i] && actions[i].service === "switch.turn_on" ? "on" : "off";
    let end = slot.end;
    if (end === null) {
      // Point slot: runs until the next parseable slot's start (cyclic).
      end = slot.start;
      for (let k = 1; k <= slots.length; k++) {
        const nxt = slots[(i + k) % slots.length];
        if (nxt && (i + k) % slots.length !== i) { end = nxt.start; break; }
      }
    }
    if (end === slot.start) out.push([0, DAY, kind]);
    else if (end > slot.start) out.push([slot.start, end, kind]);
    else {
      out.push([slot.start, DAY, kind]);
      if (end > 0) out.push([0, end, kind]);
    }
  });
  return out;
}

// Today's merged segments for a relay: [{start, end, kind}] covering 0..1440,
// on beats off beats none across schedules, adjacent same-kind runs merged.
export function segmentsForRelay(states, relayId, dayKey) {
  const minute = new Uint8Array(DAY);
  for (const id of schedulesForRelay(states, relayId).enabled) {
    const attrs = states[id].attributes;
    if (!scheduleAppliesToday(attrs.weekdays, dayKey)) continue;
    for (const [s, e, kind] of scheduleIntervals(attrs)) {
      const r = RANK[kind];
      for (let m = s; m < e; m++) if (minute[m] < r) minute[m] = r;
    }
  }
  const segs = [];
  for (let m = 0; m < DAY; m++) {
    const kind = KINDS[minute[m]];
    const last = segs[segs.length - 1];
    if (last && last.kind === kind) last.end = m + 1;
    else segs.push({ start: m, end: m + 1, kind });
  }
  return segs;
}

export function fmtMinutes(m) {
  return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
}

// "On 06:00–07:00 · 12:00–12:45", or "Off all day" when nothing is on.
export function onPeriodsLabel(segments) {
  const on = segments.filter((s) => s.kind === "on");
  if (!on.length) return "Off all day";
  return "On " + on.map((s) => `${fmtMinutes(s.start)}–${fmtMinutes(s.end)}`).join(" · ");
}

// Minutes since midnight and weekday key for `date` in the HA server's time zone.
export function nowInZone(date, timeZone) {
  let parts;
  try {
    parts = new Intl.DateTimeFormat("en-GB", {
      timeZone: timeZone || undefined, weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
    }).formatToParts(date);
  } catch {
    parts = new Intl.DateTimeFormat("en-GB", {
      weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
    }).formatToParts(date);
  }
  const get = (t) => (parts.find((p) => p.type === t) || {}).value;
  return {
    minutes: (Number(get("hour")) % 24) * 60 + Number(get("minute")),
    dayKey: String(get("weekday")).slice(0, 3).toLowerCase(),
  };
}

// --- Custom element (browser only) ----------------------------------------

const ROWS = [
  { name: "Heating", relay: "switch.heating_controller_heating_relay", on: "var(--orange-color, #ff9800)" },
  { name: "Hot Water", relay: "switch.heating_controller_hot_water_relay", on: "var(--red-color, #f44336)" },
];

// Mirrors the scheduler-card in dashboards/heating.yaml; only used to host the editor dialog.
const EDITOR_CONFIG = {
  type: "custom:scheduler-card",
  include: ROWS.map((r) => r.relay),
  discover_existing: false,
  time_step: 15,
  customize: Object.fromEntries(ROWS.map((r) => [r.relay, { name: r.name }])),
};

const STYLE = `
  .wrap { padding: 12px 16px 16px; display: flex; flex-direction: column; gap: 16px; }
  .head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 6px; }
  .name { color: var(--primary-text-color, #212121); font-weight: 500; }
  .chip { font: inherit; font-size: 12px; cursor: pointer; border-radius: 12px; padding: 2px 10px;
    border: 1px solid var(--divider-color, #8884); background: none; color: var(--secondary-text-color, #727272); }
  .chip.on { border-color: transparent; color: var(--text-primary-color, #fff); }
  .tap { cursor: pointer; outline: none; border-radius: 6px; }
  .tap:focus-visible { box-shadow: 0 0 0 2px var(--primary-color, #03a9f4); }
  .bar { position: relative; height: 28px; border-radius: 6px; overflow: hidden; }
  .seg { position: absolute; top: 0; bottom: 0; box-sizing: border-box; display: flex; align-items: center;
    justify-content: center; overflow: hidden; white-space: nowrap; font-size: 11px; }
  .seg.off { background: var(--secondary-background-color, #e5e5e5); }
  .seg.none { border: 1px dashed var(--divider-color, #8884); }
  .seg.on { color: var(--text-primary-color, #fff); }
  .seg span { padding: 0 2px; }
  .now { position: absolute; top: 0; bottom: 0; width: 2px; margin-left: -1px;
    background: var(--primary-text-color, #eee); pointer-events: none; }
  .ticks { position: relative; height: 14px; font-size: 10px; color: var(--secondary-text-color, #727272); }
  .ticks span { position: absolute; transform: translateX(-50%); }
  .ticks span:first-child { transform: none; }
  .ticks span:last-child { transform: translateX(-100%); }
  .text { margin-top: 2px; font-size: 13px; color: var(--secondary-text-color, #727272); }
`;

const Base = typeof HTMLElement !== "undefined" ? HTMLElement : class {};

class HeatingScheduleCard extends Base {
  setConfig(config) { this._config = config || {}; }
  getCardSize() { return 4; }

  set hass(hass) {
    this._hass = hass;
    if (!this._built) this._build();
    if (this._editor) this._editor.hass = hass;
    this._update();
  }

  connectedCallback() {
    if (!this._timer) this._timer = setInterval(() => this._hass && this._update(), 30000);
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    this._timer = null;
  }

  _build() {
    const root = this.attachShadow({ mode: "open" });
    root.innerHTML = `<style>${STYLE}</style>
      <ha-card${(this._config || {}).title ? ` header="${this._config.title}"` : ""}>
        <div class="wrap">${ROWS.map((r, i) => `
          <div class="row">
            <div class="head">
              <span class="name">${r.name}</span>
              <button class="chip" id="chip-${i}" title="${r.relay}"></button>
            </div>
            <div class="tap" id="tap-${i}" role="button" tabindex="0" aria-label="Edit ${r.name} schedule">
              <div class="bar" id="bar-${i}"></div>
              <div class="ticks">${[0, 6, 12, 18, 24].map((h) =>
                `<span style="left:${(h / 24) * 100}%">${String(h).padStart(2, "0")}</span>`).join("")}</div>
              <div class="text" id="text-${i}"></div>
            </div>
          </div>`).join("")}
        </div>
        <div hidden id="editor-host"></div>
      </ha-card>`;
    ROWS.forEach((r, i) => {
      root.getElementById(`chip-${i}`).addEventListener("click", () => this._fire("hass-more-info", { entityId: r.relay }));
      const tap = root.getElementById(`tap-${i}`);
      tap.addEventListener("click", () => this._edit(r));
      tap.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); this._edit(r); }
      });
    });
    if (typeof ResizeObserver !== "undefined") {
      new ResizeObserver(() => this._fitLabels()).observe(root.querySelector(".wrap"));
    }
    customElements.whenDefined("scheduler-card").then(() => {
      try {
        const el = document.createElement("scheduler-card");
        el.setConfig(EDITOR_CONFIG);
        if (this._hass) el.hass = this._hass;
        root.getElementById("editor-host").appendChild(el);
        this._editor = el;
      } catch {
        this._editor = null; // tap falls back to more-info
      }
    });
    this._built = true;
  }

  _update() {
    const hass = this._hass;
    const root = this.shadowRoot;
    const now = nowInZone(new Date(), hass.config && hass.config.time_zone);
    ROWS.forEach((r, i) => {
      const relay = hass.states[r.relay];
      const chip = root.getElementById(`chip-${i}`);
      const on = relay && relay.state === "on";
      chip.textContent = !relay || relay.state === "unavailable" || relay.state === "unknown" ? "Unavailable" : on ? "On" : "Off";
      chip.classList.toggle("on", !!on);
      chip.style.background = on ? r.on : "";

      const { enabled, disabled } = schedulesForRelay(hass.states, r.relay);
      const segs = segmentsForRelay(hass.states, r.relay, now.dayKey);
      const text = enabled.length ? onPeriodsLabel(segs) : disabled.length ? "Schedule disabled" : "No HA schedule";
      const sig = JSON.stringify([segs, text]);
      const bar = root.getElementById(`bar-${i}`);
      if (bar._sig !== sig) {
        bar._sig = sig;
        bar.innerHTML = segs.map((s) => {
          const left = (s.start / DAY) * 100, width = ((s.end - s.start) / DAY) * 100;
          const style = `left:${left}%;width:${width}%;${s.kind === "on" ? `background:${r.on};` : ""}`;
          const label = s.kind === "on" ? `<span>${fmtMinutes(s.start)}–${fmtMinutes(s.end)}</span>` : "";
          return `<div class="seg ${s.kind}" style="${style}">${label}</div>`;
        }).join("") + `<div class="now"></div>`;
        root.getElementById(`text-${i}`).textContent = text;
        this._fitLabels();
      }
      bar.querySelector(".now").style.left = `${(now.minutes / DAY) * 100}%`;
    });
  }

  // Show an in-bar time label only where it fits; the text line below always lists them.
  _fitLabels() {
    const root = this.shadowRoot;
    if (!root) return;
    root.querySelectorAll(".seg span").forEach((sp) => { sp.style.visibility = ""; });
    root.querySelectorAll(".seg span").forEach((sp) => {
      if (sp.offsetWidth > sp.parentElement.clientWidth) sp.style.visibility = "hidden";
    });
  }

  _edit(row) {
    const { enabled, disabled } = schedulesForRelay(this._hass.states, row.relay);
    const id = enabled[0] || disabled[0];
    if (!id) return;
    const host = this._editor;
    const item = host && Array.isArray(host.schedules) ? host.schedules.find((s) => s.entity_id === id) : null;
    if (item && typeof host._handleEditClick === "function") {
      try {
        host._handleEditClick({ target: this }, item);
        return;
      } catch {
        // fall through to more-info
      }
    }
    this._fire("hass-more-info", { entityId: id });
  }

  _fire(type, detail) {
    const ev = new Event(type, { bubbles: true, composed: true });
    ev.detail = detail;
    this.dispatchEvent(ev);
  }
}

if (typeof customElements !== "undefined" && !customElements.get("heating-schedule-card")) {
  customElements.define("heating-schedule-card", HeatingScheduleCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "heating-schedule-card",
    name: "Heating Schedule",
    description: "Today's Heating and Hot Water Scheduler slots as colour-coded 24 h bars; tap to edit.",
  });
}
