// Unsent drafts (phase 14): text the owner typed and has not sent survives the reload a landing causes. One localStorage
// entry, so it is per viewer; every read and write is store's try/catch, and a failure leaves the text in the live box.
// A draft is removed only by its own send echo or by being emptied, never by time: an expiry would delete words that
// were never sent (cxs2 room:121800).
import {store} from "/web/room.js";

const KEY = "drafts";
const all = () => { const v = store.get(KEY, {}); return v && typeof v === "object" && !Array.isArray(v) ? v : {}; };

// A chair's draft follows the chair across generations, so it is keyed by its name, not its session.
export const chairKey = (arc, chair) => `chair:${arc || ""}:${chair}`;
export const deskKey = (arc, ask, tag) => `desk:${arc || ""}:${ask}:${tag}`;

export const get = (key) => all()[key] ?? null;
export function put(key, value) {
  const d = all();
  if (value == null || value === "") delete d[key]; else d[key] = value;
  store.set(KEY, d);
}
// The send echo cleared a draft only if it is still the text that was sent: a line typed since stays.
export function clearIf(key, sameAsSent) { if (key && sameAsSent(get(key))) put(key, null); }
