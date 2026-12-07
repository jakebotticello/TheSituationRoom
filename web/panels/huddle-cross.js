// The Steward window's cross-room Huddle parts (orch#140 S3 composer, G29): the room ticks, the per-room result of a send and the
// replies the daemon ties to it. Pure (data in, escaped HTML or text out) so node can test them; huddle.js mounts them.
// A letter is queued, never delivered: the words here are the daemon's own states, and no state is ever shown as "delivered".
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));

export const MARKER = /^\[huddle h-[0-9a-f]{12} \|[^\n\]]*\]\n?/;

// A state as it reads to the owner. refused is the daemon's word for a room it could not address; an unknown word is kept, not upgraded.
export const stateWord = (state) => ({queued: "queued", unconfirmed: "unconfirmed", "not queued": "not queued", refused: "not sent"}[state] ?? `unknown (${state})`);

const nameOf = (rooms, id) => (rooms || []).find((r) => r.id === id)?.display_name || id;

// One tick per active room; the ticks live in the page only.
export function roomTicksHtml(rooms, ticked) {
  if (!rooms?.length) return `<span class="note">no other room is up</span>`;
  return `<span class="note">rooms</span>` + rooms.map((r) => `<label class="huddle-tick huddle-room">`
    + `<input type="checkbox" data-xroom value="${esc(r.id)}"${ticked?.has(r.id) ? " checked" : ""}> ${esc(r.display_name || r.id)}</label>`).join("");
}

// "2 queued, 1 not sent: site (its brief is unavailable)". A partial reads as a partial; nothing is counted as delivered.
export function partialsText(rows, rooms = []) {
  const by = (word) => (rows || []).filter((r) => stateWord(r.state) === word);
  const parts = [];
  for (const word of ["queued", "unconfirmed"]) if (by(word).length) parts.push(`${by(word).length} ${word}`);
  const named = (list) => list.map((r) => `${nameOf(rooms, r.room)} (${r.reason || stateWord(r.state)})`).join(", ");
  const notSent = (rows || []).filter((r) => ["refused", "not queued"].includes(r.state));
  const unknown = (rows || []).filter((r) => !["queued", "unconfirmed", "refused", "not queued"].includes(r.state));
  if (notSent.length) parts.push(`${notSent.length} not sent: ${named(notSent)}`);
  if (unknown.length) parts.push(`${unknown.length} unknown state: ${named(unknown)}`);
  return parts.join(", ") || "no room answered";
}

// A reply's author as the daemon recorded it, `chair@tag`: "tag · chair". The marker line is the daemon's, not part of the words.
export const replyWho = (from) => { const [chair, ...tag] = String(from || "").split("@"); return tag.length ? `${tag.join("@")} · ${chair}` : chair; };
export const replyText = (body) => String(body || "").replace(MARKER, "");
// The same sender as a pane turn's label, "chair · room tag" (orch#180): the stored `chair@tag` stays on the event for provenance.
export const turnLabel = (from) => { const [chair, ...tag] = String(from || "").split("@"); return tag.length ? `${chair} · ${tag.join("@")}` : chair; };
// A reply the daemon stamped meta.huddle is a turn of the Conversation pane already, so the strip names who answered and not what.
const replyHtml = (ev) => ev.meta?.huddle
  ? `<div class="xhuddle-reply" data-from="${esc(ev.from)}"><b class="huddle-who">${esc(replyWho(ev.from))}</b> <span class="note">answered in the conversation</span></div>`
  : `<div class="xhuddle-reply" data-from="${esc(ev.from)}"><b class="huddle-who">${esc(replyWho(ev.from))}</b> <span>${esc(replyText(ev.body))}</span></div>`;

export function threadsHtml(sends, rooms = [], fmt = (secs) => new Date(secs * 1000).toLocaleTimeString()) {
  if (!sends?.length) return `<div class="empty">no cross-room messages yet</div>`;
  return sends.map((s) => `<div class="xhuddle" data-xhuddle="${esc(s.id)}">`
    + `<div class="xhuddle-head"><span class="note">${esc(fmt(s.created))}</span> <span class="note">${esc(partialsText(s.rooms, rooms))}</span></div>`
    + ((s.replies || []).length ? s.replies.map(replyHtml).join("") : `<div class="note xhuddle-none">no reply yet</div>`)
    + `</div>`).join("");
}
