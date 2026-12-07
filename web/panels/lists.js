// panels/lists.js — the Lists tab of the Control grid's signal card (oc#177; owner in-window 9-30-26).
// Titled lists a chair hands the owner, one item per card: "N of M", a bold lede, its description, a link button when the item
// has one, ◀ ▶ inside the card, and Complete / Defer / Dismiss at the lower right. GET /api/lists is the read; POST /api/lists/mark
// is the only write. A mark belongs to the item's KEY, never its position, and the card advances only after the daemon
// echoes the same mark back. index.html owns the card; this module owns its state and returns its markup.
import {api, esc, room, store} from "/web/room.js";
import {linkify} from "/web/links.js";
import * as cmds from "./cmds.js";
import * as progress from "./progress.js";
import {fmtDateTime, zoneLabel} from "../time.js";
import {keepScroll} from "/web/panel.js";

const STATES = {open: "Open", complete: "Complete", defer: "Deferred", dismiss: "Dismissed"};
const SAFE_LINK = /^https?:\/\/[^\s]+$/i;        // the tool refuses anything else; the card does not trust that alone
const LOCAL_PATH = /^[A-Za-z]:[\\/]/;            // a local file or folder: the daemon opens it under the Lists policy (via: list)

// One button per link, in the publisher's order: a web address opens a tab, a local path asks the daemon to open it.
export function linkButtons(item) {
  return (item.links || []).map((l) => {
    const text = esc(l.label || "Open");
    if (SAFE_LINK.test(l.url || "")) return `<a class="list-link" href="${esc(l.url)}" target="_blank" rel="noopener noreferrer">${text}</a>`;
    if (LOCAL_PATH.test(l.url || "")) return `<button type="button" class="list-link" data-open-file="${esc(l.url)}" data-open-via="list">${text}</button>`;
    return "";
  }).join("");
}
const st = {tab: "signals", listId: null, itemKey: null, data: [], arc: null, stamp: 0, pending: false, error: "", repaint: () => {}};

// The owner's unsent comment on an item, kept on this device per arc, list and item until the daemon echoes the mark that
// sends it: a reload (a daemon landing) or a refusal must not lose what the owner typed.
const draftKey = (lst, item) => `${lst.arc}/${lst.id}/${item.key}`;
const draftOf = (lst, item) => store.get("lists.drafts", {})[draftKey(lst, item)] ?? item.comment ?? "";
function setDraft(lst, item, text) {
  const all = store.get("lists.drafts", {});
  if (text === (item.comment ?? "")) delete all[draftKey(lst, item)]; else all[draftKey(lst, item)] = text;
  store.set("lists.drafts", all);
}
const saved = () => store.get("lists.view." + (room.arc || "*"), {});
const persist = () => store.set("lists.view." + (room.arc || "*"), {tab: st.tab, listId: st.listId, itemKey: st.itemKey});
const current = () => st.data.find((l) => l.id === st.listId && l.arc === st.arc) || st.data.find((l) => l.id === st.listId) || st.data[0];
const position = (lst) => Math.max(0, lst ? lst.items.findIndex((i) => i.key === st.itemKey) : 0);

export function tab() { return st.tab; }

// Wire the card: `repaint` redraws it. Lists are read when the tab opens and again on every list or mark event.
export function init(repaint) {
  st.repaint = () => { repaint(); paintHost(); };            // the card and a mounted host (below) redraw together
  const restore = () => { Object.assign(st, {tab: "signals", listId: null, itemKey: null}, saved(), {data: [], arc: room.arc, error: ""}); };
  restore();
  room.on("arc", () => { ++st.stamp; restore(); if (st.tab === "lists") refresh(); else st.repaint(); });
  room.on("append", (e) => { if (["list", "list_mark"].includes(e.meta?.event) && st.tab === "lists") refresh(); });
  // A host's Signals body follows the event feed and the roster colors; index.html updates those on the same events, so draw one frame later.
  let frame = 0;
  const later = () => { if (!frame) frame = requestAnimationFrame(() => { frame = 0; paintHost(); }); };
  for (const type of ["append", "state", "roster"]) room.on(type, later);
  if (st.tab === "lists") refresh();
  cmds.init(st.repaint, () => st.tab === "commands");
  progress.init(st.repaint, () => st.tab === "progress");
}

// One read. An answer that isn't for the arc and request that asked is dropped, so A never repaints B.
export async function refresh() {
  const arc = room.arc || "", mine = ++st.stamp;
  try {
    const out = await api.get("/api/lists?arc=" + encodeURIComponent(arc));
    if (mine !== st.stamp || arc !== (room.arc || "")) return;
    st.data = out.lists; st.arc = arc; st.error = "";
  } catch (e) {
    if (mine !== st.stamp) return;
    st.error = e.message;
  }
  st.repaint();
}

function setTab(name) {
  if (name === st.tab) return;
  st.tab = name; persist();
  openTab(name);
}

// Draw the tab that just became the shown one and read its data, so a tab never shows what it held when it was last open.
function openTab(name) {
  if (name === "lists") { st.repaint(); refresh(); } else if (name === "commands") { st.repaint(); cmds.refresh(); }
  else if (name === "progress") { st.repaint(); progress.refresh(); } else st.repaint();
}

// ---- the tab host (P38-3): the Steward masthead shows Signals, Lists and Commands as its own tabs ----------------------------
// mountHost(el, name) makes el the shown body of that tab: it picks the tab (so the Lists, Commands and Progress readers track the
// shown body, as they do in the card), draws it, redraws it on every change the card redraws on, and takes this panel's input,
// change, click and keyboard events on el. index.html supplies the Signals markup (signalsSource) since it owns the event feed.
// unmountHost(el) lets go. One host at a time; mounting another moves it.
const host = {el: null, name: "", source: () => "", html: null, off: null, pressed: false};
export function signalsSource(fn) { host.source = fn; }

// In use: a press is down (pointerdown to pointerup or cancel) or a box has focus. A repaint then replaces the pressed button before its
// click, or drops the box's focus, so it waits for pointerup or focusout (the Control card's rule, index.html typingInControl).
const busy = (el) => host.pressed || (el.contains(document.activeElement) && document.activeElement.matches("input:not([type=checkbox]), textarea, select"));

// Redraw the host's body, keeping its scroll places. Held while the owner presses, types or selects in it; what the hold missed is drawn on
// release. The state is read again when the paint runs, since a selection can hold it for a while.
export function paintHost() {
  const el = host.el;
  if (!el?.isConnected) return;
  room.whenFree(() => {
    if (el !== host.el || busy(el)) return;
    const html = host.name === "signals" ? host.source() : body();
    if (html !== host.html) keepScroll(el, () => { el.innerHTML = host.html = html; });
  });
}

export function mountHost(el, name) {
  if (!["signals", "lists", "commands"].includes(name)) throw new Error(`no such tab to host: ${name}`);
  unmountHost(host.el);
  Object.assign(host, {el, name, html: null, pressed: false});
  const onFocusOut = (e) => { if (!el.contains(e.relatedTarget)) setTimeout(paintHost, 0); };
  const onDown = () => { host.pressed = true; };
  const onUp = () => { if (host.pressed) setTimeout(() => { host.pressed = false; paintHost(); }, 0); };      // after the click that ends the press
  const listeners = [[el, "input", onInput], [el, "change", onChange], [el, "click", onClick], [el, "focusout", onFocusOut], [el, "pointerdown", onDown],
                     [document, "pointerup", onUp], [document, "pointercancel", onUp]];
  for (const [target, type, fn] of listeners) target.addEventListener(type, fn);
  host.off = () => { for (const [target, type, fn] of listeners) target.removeEventListener(type, fn); };
  if (st.tab === name) openTab(name); else setTab(name);
}

export function unmountHost(el) {
  if (!host.el || (el && el !== host.el)) return;
  host.off?.();
  Object.assign(host, {el: null, name: "", html: null, off: null, pressed: false});
}

async function mark(state) {
  const lst = current(), item = lst?.items[position(lst)];
  if (!item || st.pending) return;
  const next = item.state === state ? "open" : state;             // the active button again reverts the mark
  st.pending = true; st.error = ""; st.repaint();
  try {
    const out = await api.post("/api/lists/mark", {arc: lst.arc, id: lst.id, item_key: item.key, state: next, comment: draftOf(lst, item)});
    if (out.id !== lst.id || out.item_key !== item.key || out.state !== next) throw new Error("the room's answer did not match the mark; reload the list");
    item.state = out.state; item.comment = out.comment ?? item.comment;
    if (out.marked_at) item.marked_at = out.marked_at; else delete item.marked_at;       // the room's recorded time, never this clock's
    setDraft(lst, item, item.comment);                                   // sent: only now does the draft go
    const items = lst.items, at = items.indexOf(item);
    if (out.state !== "open" && at < items.length - 1) st.itemKey = items[at + 1].key;    // on to the next; the last one stays
  } catch (e) { st.error = e.message; }
  finally { st.pending = false; persist(); st.repaint(); }
}

function go(step) {
  const lst = current(), at = position(lst) + step;
  if (!lst || st.pending || at < 0 || at >= lst.items.length) return;
  st.itemKey = lst.items[at].key; persist(); st.repaint();
}

function pick(value) {
  const [arc, id] = JSON.parse(value);
  const lst = st.data.find((l) => l.arc === arc && l.id === id);
  if (!lst) return;
  st.arc = arc; st.listId = id; st.itemKey = lst.items[0].key; persist(); st.repaint();
}

// ---- markup ------------------------------------------------------------------------------------------------------------
export function tabs() {
  const t = (name, label) => `<button type="button" class="signal-tab${st.tab === name ? " active" : ""}" data-list-tab="${name}" aria-pressed="${st.tab === name}">${label}</button>`;
  return `<span class="signal-tabs">${t("signals", "Signals")}${t("lists", "Lists")}${t("commands", "Commands")}${t("progress", "Progress")}</span>`;
}

const option = (l, selected) => `<option value="${esc(JSON.stringify([l.arc, l.id]))}"${selected ? " selected" : ""}>${esc((room.arc ? "" : `[${l.arc}] `) + l.title)}</option>`;

// The chip's text: a ruled item carries the time the room recorded the mark, on the machine's clock, labelled with its zone; open, or no time, stays bare.
const stateLabel = (item) => {
  const word = STATES[item.state] || esc(item.state);
  return item.state !== "open" && item.marked_at ? `${word} · ${esc(fmtDateTime(item.marked_at))} ${esc(zoneLabel)}` : word;
};

export function body() {
  if (st.tab === "commands") return cmds.body();
  if (st.tab === "progress") return progress.body();
  const lst = current();
  const err = st.error ? `<p class="lists-error" role="alert">${esc(st.error)}</p>` : "";
  if (!lst) return `<div class="lists-card"><p class="empty-mini">No lists yet. A chair hands you one with the list tool.</p>${err}</div>`;
  const at = position(lst), item = lst.items[at], off = st.pending ? " disabled" : "";
  const buttons = linkButtons(item), link = buttons ? `<div class="list-links">${buttons}</div>` : "";
  const active = (s) => ` aria-pressed="${item.state === s}"`;
  return `<div class="lists-card">
    <div class="lists-head"><select class="lists-pick" data-list-pick aria-label="List"${off}>${st.data.map((l) => option(l, l === lst)).join("")}</select>
      <span class="lists-pos">${at + 1} of ${lst.items.length}</span><span class="list-state ${esc(item.state)}">${stateLabel(item)}</span></div>
    <div class="lists-item"><button type="button" class="lists-nav" data-list-nav="-1" aria-label="Previous item"${at === 0 ? " disabled" : off}>◀</button>
      <div class="lists-text"><strong>${linkify(item.lede, "list")}</strong>${item.description ? `<p>${linkify(item.description, "list")}</p>` : ""}${link}</div>
      <button type="button" class="lists-nav" data-list-nav="1" aria-label="Next item"${at === lst.items.length - 1 ? " disabled" : off}>▶</button></div>
    <textarea class="lists-comment" data-list-comment rows="2" maxlength="2000" aria-label="Comment on this item" placeholder="Comment · goes with Complete or Defer">${esc(draftOf(lst, item))}</textarea>
    <div class="lists-actions"><button type="button" data-list-mark="complete"${active("complete")}${off}>Complete</button>
      <button type="button" data-list-mark="defer"${active("defer")}${off}>Defer</button>
      <button type="button" data-list-mark="dismiss"${active("dismiss")}${off}>Dismiss</button></div>${err}</div>`;
}

// The card's delegated handlers; true when the event was this panel's.
export function onClick(e) {
  if (cmds.onClick(e)) return true;
  const t = e.target.closest?.("[data-list-tab], [data-list-nav], [data-list-mark]");
  if (!t) return false;
  if (t.dataset.listTab) setTab(t.dataset.listTab);
  else if (t.dataset.listNav) go(Number(t.dataset.listNav));
  else mark(t.dataset.listMark);
  return true;
}

export function onInput(e) {
  if (!e.target.matches?.("[data-list-comment]")) return false;
  const lst = current(), item = lst?.items[position(lst)];
  if (item) setDraft(lst, item, e.target.value);
  return true;
}

export function onChange(e) {
  if (!e.target.matches?.("[data-list-pick]")) return false;
  e.target.blur();                                                 // a focused select holds the card's repaint
  pick(e.target.value);
  return true;
}
