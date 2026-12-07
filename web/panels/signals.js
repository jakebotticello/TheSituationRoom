// panels/signals.js — the Signals body (the first tab of the Control grid's signal card, and of the Steward masthead's Signals tab, P38-3).
// Pure markup: index.html filters and orders the room's events (signals()) and hands in one row per signal, already one line and
// colored by its seat's role; the card and the masthead both draw them here, so the two can never read differently.
import {esc} from "/web/room.js";

// rows: [{color, from, time, text}], newest first. Every field is escaped here; `color` lands in a custom property.
export function body(rows) {
  const list = rows.map((r) => `<div class="signal-row" role="button" tabindex="0" data-go="stream" style="--signal-color:${esc(r.color)}"><i class="signal-dot"></i>`
    + `<strong>${esc(r.from || "room")}</strong><time>${esc(r.time)}</time><span>${esc(r.text)}</span></div>`).join("");
  return `<div class="signal-list">${list || '<p class="empty-mini">No meaningful messages yet.</p>'}</div><button class="text-link" data-go="stream">Open message archive →</button>`;
}
