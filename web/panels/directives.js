// panels/directives.js — the Standing Orders and Current Goals cards of the Control grid (P22-3/P22-4, oc#215; owner room:186397).
// Two boards in the right-hand pane: the owner's standing orders and OC's goals and parallel build paths. OC keeps them with the
// `directive` tool and every OC boot carries them whole; the owner adds, edits and removes here. GET /api/directives is the read and
// POST /api/directives the only write; an entry changes on the page only after the daemon echoes the same write back, and the
// board is then re-read, never patched from this side. index.html owns the grid; this module owns its state and returns markup.
import {api, esc, room} from "/web/room.js";

const BOARDS = {
  orders: {title: "Standing Orders", add: "Add a standing order", head: "Revoke"},
  goals: {title: "Current Goals", add: "Add a goal or build path", head: "Completed"},
};
const st = {data: null, arc: null, stamp: 0, editing: null, draft: {orders: "", goals: ""}, pending: false, error: "", repaint: () => {}};

export const boards = () => Object.keys(BOARDS);

// Wire the cards: `repaint` redraws the grid. The boards are read at start, on an arc change and on every directive event.
export function init(repaint) {
  st.repaint = repaint;
  room.on("arc", () => { ++st.stamp; Object.assign(st, {data: null, arc: room.arc, editing: null, error: ""}); refresh(); });
  room.on("append", (e) => { if (e.meta?.event === "directive") refresh(); });
  refresh();
}

// One read. An answer that isn't for the arc and request that asked is dropped, so A never repaints B.
export async function refresh() {
  const arc = room.arc || "", mine = ++st.stamp;
  if (!arc) { st.data = null; st.repaint(); return; }
  try {
    const out = await api.get("/api/directives?arc=" + encodeURIComponent(arc));
    if (mine !== st.stamp || arc !== (room.arc || "")) return;
    st.data = out; st.arc = arc; st.error = "";
  } catch (e) {
    if (mine !== st.stamp) return;
    st.error = e.message;
  }
  st.repaint();
}

// One write. Success is the echo naming this board, op and key with the entry as it now stands, not the status code.
// The grid does not repaint under a focused box, so the box the owner wrote from is blurred first: the pending state, the board
// and any refusal all show. A refused write puts them back in that box, their text intact (P23-69, QCA 597856 F2).
async function write(body) {
  if (st.pending || !room.arc) return;
  const box = document.activeElement?.matches?.("[data-dir-new], [data-dir-edit]") ? document.activeElement : null;
  const again = box && (box.dataset.dirNew !== undefined ? `[data-dir-new="${CSS.escape(box.dataset.dirNew)}"]` : `[data-dir-edit="${CSS.escape(box.dataset.dirEdit)}"]`);
  box?.blur();
  st.pending = true; st.error = ""; st.repaint();
  try {
    const out = await api.post("/api/directives", {arc: room.arc, ...body});
    const removed = body.op === "remove" || body.op === "done";
    if (out.board !== body.board || out.op !== body.op || (body.key && out.key !== body.key)
        || (removed ? out.entry : out.entry?.text !== body.text)) throw new Error("the room's answer did not match the change; reload the board");
    if (body.op === "add") st.draft[body.board] = "";
    st.editing = null;
    await refresh();
  } catch (e) { st.error = e.message; }
  finally { st.pending = false; st.repaint(); }
  if (st.error && again) document.querySelector(again)?.focus();
}

// ---- markup ------------------------------------------------------------------------------------------------------------
// The left checkbox removes the entry by the owner. A goal's is live only once the Orch has marked it done (`shut`, struck through,
// removed by its number); an open goal's waits for that, so the Orch's completion step is never skipped.
function check(board, e, shut) {
  const live = board === "orders" || shut, off = st.pending || !live ? " disabled" : "";
  const title = live ? "" : ` title="The Orch marks a goal done first"`;
  return `<input type="checkbox" class="directive-check" data-dir-check="${esc(shut ? e.no : e.key)}" data-board="${board}" aria-label="${esc(BOARDS[board].head)} ${esc(e.no || e.key)}"${title}${off}>`;
}

function entry(board, e, shut = false) {
  const off = st.pending ? " disabled" : "";
  if (st.editing && st.editing.board === board && st.editing.key === e.key) {
    return `<li class="directive-entry editing"><input class="directive-input" data-dir-edit="${esc(e.key)}" data-board="${board}" maxlength="400" value="${esc(st.editing.text)}" aria-label="Edit ${esc(e.key)}">
      <button type="button" data-dir-save="${esc(e.key)}" data-board="${board}"${off}>Save</button><button type="button" data-dir-cancel${off}>Cancel</button></li>`;
  }
  const owner = e.owner ? `<span class="directive-owner">${esc(e.owner)}</span>` : "";
  const by = e.by === "jake" ? `<span class="directive-by" title="Added or last edited by the owner">Owner</span>` : "";
  const no = e.no ? `<span class="directive-no">${esc(e.no)}</span>` : "";
  const edit = shut ? "" : `<span class="directive-actions"><button type="button" data-dir-start="${esc(e.key)}" data-board="${board}"${off}>Edit</button></span>`;
  return `<li class="directive-entry${shut ? " done" : ""}">${check(board, e, shut)}${no}<span class="directive-text">${esc(e.text)}</span>${owner}${by}${edit}</li>`;
}

export function card(board, attrs = "", grip = "") {
  const meta = BOARDS[board], rows = st.data?.[board] || [], shut = board === "goals" ? st.data?.closed || [] : [];
  const off = st.pending || !room.arc ? " disabled" : "";
  const body = !room.arc ? `<p class="empty-mini">Pick an arc to see its ${esc(meta.title.toLowerCase())}.</p>`
    : st.data ? ((rows.map((e) => entry(board, e)).join("") + shut.map((e) => entry(board, e, true)).join("")) || `<li class="empty-mini">Nothing here yet.</li>`)
    : `<li class="empty-mini">Loading…</li>`;
  const size = st.data ? `<span class="directive-size" title="Both boards are carried whole at an OC's boot; the bound is on the two together">${Math.round(st.data.bytes / 102.4) / 10} of ${Math.round(st.data.bound / 1024)} KiB</span>` : "";
  const err = st.error ? `<p class="lists-error" role="alert">${esc(st.error)}</p>` : "";
  // P39: what the folded Control card shows in place of the list: the real entry numbers as chips, the full text on hover and to a reader.
  const chip = (e, done) => `<span class="cc-chip${done ? " done" : ""}" tabindex="0" title="${esc(e.text)}" aria-label="${esc((e.no || e.key) + ": " + e.text)}">${esc(e.no || e.key)}</span>`;
  const ids = st.data ? `<span class="cc-compact cc-ids">${rows.map((e) => chip(e, false)).join("")}${shut.map((e) => chip(e, true)).join("")}</span>` : "";
  return `<section class="summary-card directive-card directive-${board}" data-board="${board}"${attrs}><span class="summary-kicker">${esc(meta.title)} <b class="directive-count">${rows.length}</b>${size}</span>${ids}
    <span class="directive-colhead">${esc(meta.head)}</span>
    <ul class="directive-list">${body}</ul>
    <div class="directive-add"><input class="directive-input" data-dir-new="${board}" maxlength="400" placeholder="${esc(meta.add)}" value="${esc(st.draft[board])}" aria-label="${esc(meta.add)}"${off}>
      <button type="button" data-dir-add="${board}"${off}>Add</button></div>${err}${grip}</section>`;
}

// ---- handlers: true when the event was this panel's -------------------------------------------------------------------
export function onClick(e) {
  const t = e.target.closest?.("[data-dir-add], [data-dir-start], [data-dir-save], [data-dir-check], [data-dir-cancel]");
  if (!t) return false;
  const d = t.dataset, board = d.board || d.dirAdd;
  if (d.dirAdd !== undefined) {
    const text = (st.draft[board] || "").trim();
    if (text) write({board, op: "add", text});
  } else if (d.dirStart !== undefined) {
    const e0 = st.data?.[board]?.find((x) => x.key === d.dirStart);
    if (e0) { st.editing = {board, key: e0.key, text: e0.text}; st.repaint(); }
  } else if (d.dirSave !== undefined) {
    const text = (st.editing?.text || "").trim();
    if (text) write({board, op: "edit", key: d.dirSave, text});
  } else if (d.dirCheck !== undefined) {
    write({board, op: "remove", key: d.dirCheck});
  } else { st.editing = null; st.repaint(); }
  return true;
}

// The cards' handlers on any container that shows them, so a second home (the Steward's left pane) needs no copy of the Control grid's wiring.
export function bind(el) {
  el.addEventListener("input", onInput);
  el.addEventListener("click", onClick);
  el.addEventListener("keydown", onKeydown);
}

// What the owner types is kept in state, so a repaint of the grid never drops it.
export function onInput(e) {
  const t = e.target;
  if (t.matches?.("[data-dir-new]")) { st.draft[t.dataset.dirNew] = t.value; return true; }
  if (t.matches?.("[data-dir-edit]") && st.editing) { st.editing.text = t.value; return true; }
  return false;
}

export function onKeydown(e) {
  const t = e.target;
  if (!t.matches?.("[data-dir-new], [data-dir-edit]")) return false;
  if (e.key === "Enter") {
    e.preventDefault();
    if (t.matches("[data-dir-new]")) onClick({target: {closest: () => ({dataset: {dirAdd: t.dataset.dirNew}})}});
    else onClick({target: {closest: () => ({dataset: {dirSave: t.dataset.dirEdit, board: t.dataset.board}})}});
  } else if (e.key === "Escape" && st.editing) { e.preventDefault(); e.stopPropagation(); st.editing = null; t.blur(); st.repaint(); }   // blur, or the guard holds the repaint (F1)
  return true;
}
