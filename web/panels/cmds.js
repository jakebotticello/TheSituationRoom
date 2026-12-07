// panels/cmds.js — the Commands tab of the Control grid's signal card (P23-80; owner in-window 10-23-26).
// Commands the arc's OC hands the owner for their own terminal: each in a block that shows its text exactly as posted, with its own
// Copy button, and a Copy all for a batch. A batch also has a Completed button (orch#173): the one write this card makes,
// POST /api/cmds/clear {arc, id}, the owner's clear of that batch. Nothing here runs a command.
// Copy takes the STORED string by batch and index, never the page's text, so rendering cannot change what lands on the
// clipboard. The button says "copied" or "copy failed", never nothing. lists.js owns which tab shows; this module owns the data.
import {api, copyText, esc, room} from "/web/room.js";

const SAID_MS = 1500;
const st = {data: [], arc: null, stamp: 0, error: "", said: {}, busy: {}, failed: {}, repaint: () => {}, active: () => false};

// Wire the card: `repaint` redraws it, `active` says whether this tab is the one showing.
export function init(repaint, active) {
  Object.assign(st, {repaint, active});
  room.on("arc", () => { ++st.stamp; Object.assign(st, {data: [], arc: room.arc, error: ""}); if (st.active()) refresh(); });
  room.on("append", (e) => { if (e.meta?.event === "cmds" && st.active()) refresh(); });
  if (st.active()) refresh();
}

// One read. An answer that isn't for the arc and request that asked is dropped, so A never repaints B.
export async function refresh() {
  const arc = room.arc || "", mine = ++st.stamp;
  try {
    const out = await api.get("/api/cmds?arc=" + encodeURIComponent(arc));
    if (mine !== st.stamp || arc !== (room.arc || "")) return;
    st.data = out.batches; st.arc = arc; st.error = "";
  } catch (e) {
    if (mine !== st.stamp) return;
    st.error = e.message;
  }
  st.repaint();
}

// "copied" or "copy failed" shows on the button that was pressed for a moment, then it reads Copy again.
async function copy(text, key) {
  st.said[key] = (await copyText(text)) ? "copied" : "copy failed";
  st.repaint();
  setTimeout(() => { delete st.said[key]; st.repaint(); }, SAID_MS);
}

// Completed: one post per batch at a time. The server's own refusal shows under that batch; a clear that took leaves with the
// batch on the refresh. The arc is the one the press was made in, so a switch mid-post can't clear another arc's batch.
async function complete(id) {
  const arc = room.arc || "";
  st.busy[id] = true; delete st.failed[id]; st.repaint();
  try {
    await api.post("/api/cmds/clear", {arc, id});
  } catch (e) {
    st.failed[id] = e.message;
  }
  delete st.busy[id];
  await refresh();
}

const done = (id) => `<button type="button" class="cmd-done" data-cmd-done="${esc(id)}"${st.busy[id] ? " disabled" : ""}>` +
  `${st.busy[id] ? "clearing…" : "Completed"}</button>`;

const button = (attr, key, plain) => `<button type="button" class="cmd-copy" ${attr}="${esc(key)}">${esc(st.said[key] || plain)}</button>`;

function item(b, it, n) {
  const key = `${b.id}:${n}`;
  return `<div class="cmd-item">${it.label ? `<em class="cmd-label">${esc(it.label)}</em>` : ""}` +
    `<div class="cmd-row"><pre class="cmd-text"><code>${esc(it.text)}</code></pre>${button("data-cmd-copy", key, "copy")}</div></div>`;
}

export function body() {
  const err = st.error ? `<p class="lists-error" role="alert">${esc(st.error)}</p>` : "";
  if (!st.data.length) return `<div class="cmds-card"><p class="empty-mini">No commands yet. The orchestrator hands you one here.</p>${err}</div>`;
  return `<div class="cmds-card">${st.data.map((b) => `<section class="cmd-batch"><div class="cmd-head"><strong>${esc(b.title)}</strong>` +
    `<span class="cmd-actions">${b.items.length > 1 ? button("data-cmd-all", b.id, "copy all") : ""}${done(b.id)}</span></div>` +
    `${st.failed[b.id] ? `<p class="lists-error" role="alert">${esc(st.failed[b.id])}</p>` : ""}` +
    `${b.items.map((it, n) => item(b, it, n)).join("")}</section>`).join("")}${err}</div>`;
}

// The card's delegated click; true when it was this panel's.
export function onClick(e) {
  const t = e.target.closest?.("[data-cmd-copy], [data-cmd-all], [data-cmd-done]");
  if (!t) return false;
  if (t.dataset.cmdDone) { if (!st.busy[t.dataset.cmdDone]) complete(t.dataset.cmdDone); return true; }
  const key = t.dataset.cmdCopy ?? t.dataset.cmdAll, [id, n] = key.split(":");
  const b = st.data.find((x) => x.id === id);
  if (b) copy(t.dataset.cmdAll ? b.items.map((it) => it.text).join("\n") : b.items[Number(n)].text, key);
  return true;
}
