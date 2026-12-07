// panels/rulings.js — the Steward window's Rulings card (P38-6, owner 802321): Stew's recent rulings, newest first, in a scrolling card.
// A ruling is one of Stew's notes (room.note: a system line whose meta.event is "note"), so routine log items (mail, approvals, tool
// lines) are never in the feed. Pure: the page's api and room are handed to init(), so node tests the exact URL and the filtering.
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));

export const STEWARD_CHAIR = "stew";
export const LIMIT = 30;

// The newest LIMIT notes by Stew: `before` pages down from the head (the default walk returns the OLDEST matches), and every note body
// starts "note:", so q narrows the page before the limit cuts it. A retire or supersede of a shown note is newer, so in the same slice.
export const feedPath = (arc, cursor) =>
  `/api/stream?before=${cursor + 1}&arc=${encodeURIComponent(arc)}&from=${STEWARD_CHAIR}&kind=system&q=${encodeURIComponent("note:")}&limit=${LIMIT}`;

// The feed's events -> Stew's live rulings, newest first. A tombstone, a "no material change" note and a note a later one supersedes are left out.
export function rulings(events) {
  const notes = (events || []).filter((e) => e?.meta?.event === "note" && e.meta.chair === STEWARD_CHAIR);
  const replaced = new Set(notes.flatMap((e) => e.meta.supersedes || []));
  return notes.filter((e) => !e.meta.retire && !e.meta.none && !replaced.has(e.id))
    .sort((a, b) => (b.seq || 0) - (a.seq || 0))
    .map((e) => ({id: e.id, ts: e.ts, ruling: e.meta.ruling || "", why: e.meta.why || ""}));
}

const entry = (r, fmt) => `<li class="directive-entry rulings-entry" data-ruling="${esc(r.id)}"><span class="rulings-time">${esc(fmt(r.ts))}</span>`
  + `<span class="rulings-text"><b>${esc(r.ruling)}</b>${r.why ? ` <span class="rulings-why">${esc(r.why)}</span>` : ""}</span></li>`;

// `view`: {items: rulings() or null while the first read is out, error}. `fmt`: the page's time formatter (ET).
export function cardHtml(view, fmt) {
  const items = view.items;
  const body = items ? (items.map((r) => entry(r, fmt)).join("") || `<li class="empty-mini">No rulings yet.</li>`) : `<li class="empty-mini">Loading…</li>`;
  const err = view.error ? `<p class="lists-error" role="alert">${esc(view.error)}</p>` : "";
  return `<section class="summary-card rulings-card" aria-label="Stew's rulings"><span class="summary-kicker">Rulings <b class="directive-count">${items ? items.length : 0}</b></span>`
    + `<ul class="directive-list rulings-list">${body}</ul>${err}</section>`;
}

// Wire the card. `api`/`room` are the page's; `active()` is true in the Steward window; `repaint` redraws the slot. The feed is read once the
// window is the Steward's, on an arc change and on each new note by Stew. An answer for another arc or an older read is dropped.
export function init({api, room, active, repaint}) {
  const st = {items: null, error: "", stamp: 0, tried: false};
  const view = () => ({items: st.items, error: st.error});
  async function refresh() {
    const arc = room.arc || "", mine = ++st.stamp;
    if (!arc || !active()) return;
    st.tried = true;
    try {
      const out = await api.get(feedPath(arc, room.cursor || 0));
      if (mine !== st.stamp || arc !== (room.arc || "")) return;
      st.items = rulings(out.events); st.error = "";
    } catch (e) {
      if (mine !== st.stamp) return;
      st.error = e.message;
    }
    repaint();
  }
  room.on("arc", () => { st.items = null; st.error = ""; refresh(); });
  room.on("append", (e) => { if (e?.meta?.event === "note" && e.meta.chair === STEWARD_CHAIR) refresh(); });
  return {view, refresh, ensure: () => { if (!st.tried) refresh(); }};
}
