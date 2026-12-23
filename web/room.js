// room.js — the shared core every cockpit panel imports.
// One SSE connection per page, one state object, one token, one set of helpers.
// `?fixtures=1` swaps the daemon for inline sample payloads shaped exactly like the contract.
//
// The contract (frozen by oc, base http://127.0.0.1:8787):
//   GET  /api/state                        {boot_id, now, cursor, arcs[], roster[], board{}, desk[], usage}
//   GET  /api/stream?since=&arc=&from=&kind=&q=&limit=   {boot_id, cursor, events[]}
//   GET  /api/chair/<instance>/transcript?since=&limit=  {cursor, session_id, lines[]}
//   GET  /events                           SSE: hello · append · roster · desk · board · ": heartbeat"
//   POST /api/broadcast                    {arc, target, kind, body} -> {path, filename, seq}
//   POST /api/desk/answer                  {arc, ask_file, answers[]} -> {path, filename}
//   POST /api/attachment?name=<filename>     raw file bytes -> {id}; /api/say uses the id.
//   Every POST carries X-Room-Token from <meta name="room-token">. Errors come back {error, detail}.

export {fmtTime, fmtDate, fmtDateTime} from "/web/time.js";
import {mark} from "/web/switchstamp.js";      // P54-50: the switch's timing marks, written to frame.log by index.html

export const PARAMS = new URLSearchParams(location.search);
export const FIXTURES = PARAMS.get("fixtures") === "1";
export const FIX_Q = FIXTURES ? "?fixtures=1" : "";

// ---------- cockpit popup dismissal ----------
// DOM markers + weak callbacks leave removed/repainted roots out of the registry.
const dismissible = new WeakMap();
export function registerDismissible(root, close) {
  root.setAttribute("data-dismissible", "");
  dismissible.set(root, close);
}
function visiblePopup(root) {
  if (!root.isConnected || !root.getClientRects().length) return false;
  for (let node = root; node; node = node.parentElement) {
    const style = getComputedStyle(node);
    if (node.hidden || style.display === "none" || style.visibility === "hidden" || style.visibility === "collapse") return false;
  }
  return true;
}
// Today's body modals, pane menus and quick-list share the page layer. Permissions
// are inside .team-row.perm-open (z3); their own z4 cannot escape that row.
const popupLayer = (root) => root.closest(".team-row.perm-open") || root;
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || e.defaultPrevented || e.isComposing) return;
  // Native pickers own Escape; plain text/comment fields inside a popup do not.
  if (e.target.closest?.('select, input[list], input[type="color"], input[type="file"], input[type="date"], input[type="time"], input[type="datetime-local"], input[type="month"], input[type="week"]')) return;
  let top = null, layer = null, z = -Infinity;
  for (const root of document.querySelectorAll("[data-dismissible]")) {
    if (!dismissible.has(root) || !visiblePopup(root)) continue;
    const next = popupLayer(root), nextZ = Number(getComputedStyle(next).zIndex) || 0;
    if (!top || nextZ > z || (nextZ === z && (layer.compareDocumentPosition(next) & Node.DOCUMENT_POSITION_FOLLOWING))) {
      top = root; layer = next; z = nextZ;
    }
  }
  if (!top) return;
  e.preventDefault(); e.stopPropagation();
  dismissible.get(top)();
});

// ---------- storage (per-viewer conveniences only) ----------
export const store = {
  get(key, fallback) { try { const v = localStorage.getItem("tsar." + key); return v == null ? fallback : JSON.parse(v); } catch (_) { return fallback; } },
  set(key, value) { try { localStorage.setItem("tsar." + key, JSON.stringify(value)); } catch (_) {} },
};

// ---------- token ----------
// The daemon injects the token into every .html under /web/ (server.py _static). It is read from the page and never stored:
// a localStorage copy lands in the frame's WebView2 profile on disk. A page served without one has no token.
// Copies that earlier builds stored for this origin are removed on load (R3).
try { localStorage.removeItem("tsar.token"); } catch (_) {}
export function token() {
  for (const meta of document.querySelectorAll('meta[name="room-token"]')) {
    if (meta.content && !meta.content.startsWith("{{")) return meta.content;
  }
  return "";
}
// The SSE `id:` line is "<boot_id>:<seq>"; the event body itself carries no seq.
export const seqOf = (lastEventId) => { const m = String(lastEventId || "").match(/:(\d+)$/); return m ? Number(m[1]) : 0; };

// ---------- text helpers ----------
import {esc, linkify} from "/web/links.js";
import {CLOSED, SseStream} from "/web/sse.js";
export {esc};
// Code spans are set aside while emphasis runs: `rm *.tmp *.log` shows and copies as written, and **bold around
// `code`** still pairs.
function inline(s) {
  const codes = [];
  return linkify(s).replace(/`([^`]+)`/g, (_, c) => `\u0000${codes.push(c) - 1}\u0000`)
    .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>").replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<i>$2</i>")
    .replace(/\u0000(\d+)\u0000/g, (_, n) => `<code>${codes[n]}</code>`);
}
// oc#103: a command the owner is handed gets a copy button right after it. The button copies its previous sibling's text.
const COPY = `<button type="button" class="copy-code" data-copy title="copy to the clipboard">copy</button>`;
const WHOLE_CODE_LINE = /^\s*`[^`]+`\s*$/;
// A Desk item's text: plain, with each backticked span shown as code and given its own copy button.
export const cmdText = (s) => esc(s).replace(/`([^`]+)`/g, `<code>$1</code>${COPY}`);
// A pipe-table row's cells (P33-1): split on "|" outside backtick spans, "\|" is a literal pipe, the outer pipes are optional.
// An odd backtick leaves its span open to the row's end; that opener is then plain text (`lone`) and the row is scanned again.
export function tableCells(line, lone = -1) {
  const s = line.trim(), cells = [];
  let cur = "", tick = false, opener = -1;
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (c === "\\" && s[i + 1] === "|") { cur += "|"; i++; }
    else if (c === "`" && i !== lone) { tick = !tick; opener = i; cur += c; }
    else if (c === "|" && !tick) { cells.push(cur); cur = ""; }
    else cur += c;
  }
  if (tick) return tableCells(line, opener);
  cells.push(cur);
  if (s.startsWith("|")) cells.shift();
  if (cells.length && s.endsWith("|") && !s.endsWith("\\|")) cells.pop();
  return cells.map((c) => c.trim());
}
// The header's next line is a separator (`---`, `:--`, `--:`, `:-:` per column, as many columns as the header) or the lines are no table.
const tableAligns = (sep, cols) => {
  if (!sep.includes("|")) return null;
  const cells = tableCells(sep);
  return cells.length === cols && cells.every((c) => /^:?-+:?$/.test(c)) ? cells.map((c) => c.endsWith(":") ? (c.startsWith(":") ? "c" : "r") : "l") : null;
};
// The console's small markdown: paragraphs, h1-h3, fenced and indented code, and pipe tables. A code block, and a line
// that is only a code span, carry a copy button.
export function md(text) {
  const out = [], lines = String(text ?? "").replace(/\r\n/g, "\n").split("\n");
  let i = 0, para = [];
  const flush = () => { if (para.length) { out.push("<p>" + para.map((l) => inline(l) + (WHOLE_CODE_LINE.test(l) ? COPY : "")).join("<br>") + "</p>"); para = []; } };
  while (i < lines.length) {
    const ln = lines[i];
    if (/^```/.test(ln) || /^    \S/.test(ln)) {
      flush();
      const fenced = /^```/.test(ln), buf = [];
      if (fenced) i++;
      while (i < lines.length && (fenced ? !/^```/.test(lines[i]) : /^    /.test(lines[i]) || lines[i] === "")) {
        buf.push(fenced ? lines[i] : lines[i].slice(4)); i++;
      }
      if (fenced) i++;
      out.push("<pre><code>" + esc(buf.join("\n").replace(/\n+$/, "")) + "</code></pre>" + COPY);
      continue;
    }
    const h = ln.match(/^(#{1,3})\s+(.*)$/);
    if (h) { flush(); out.push(`<h${h[1].length}>${inline(h[2])}</h${h[1].length}>`); i++; continue; }
    const head = ln.includes("|") && i + 1 < lines.length ? tableCells(ln) : null, aligns = head && tableAligns(lines[i + 1], head.length);
    if (aligns?.length) {
      flush();
      const row = (tag, cells) => "<tr>" + aligns.map((a, k) => `<${tag}${a === "l" ? "" : ` class="al-${a}"`}>${inline(cells[k] ?? "")}</${tag}>`).join("") + "</tr>";
      const body = [];
      for (i += 2; i < lines.length && lines[i].includes("|") && lines[i].trim() !== ""; i++) body.push(row("td", tableCells(lines[i])));
      out.push(`<div class="md-table"><table><thead>${row("th", head)}</thead><tbody>${body.join("")}</tbody></table></div>`);
      continue;
    }
    if (ln.trim() === "") { flush(); i++; continue; }
    para.push(ln); i++;
  }
  flush();
  return out.join("");
}
// The owner can copy from anywhere (room:49421). While text is selected, room updates wait (Room.emit, Room.whenFree), so a
// repaint never replaces the nodes under their selection.
export const selecting = () => { const s = window.getSelection(); return !!(s && !s.isCollapsed && s.rangeCount); };
// A click that ends a drag-select is the selection, not a request to open or toggle what it landed on. A plain click
// collapses the selection on mousedown, so it passes.
document.addEventListener("click", (e) => {
  const s = window.getSelection();
  if (s && !s.isCollapsed && s.containsNode(e.target, true) && !e.target.closest("a, button, input, select, label, textarea")) {
    e.stopImmediatePropagation(); e.preventDefault();
  }
}, true);
// The one way a page puts text on the clipboard: the clipboard API, else a hidden textarea plus execCommand. true when it landed.
export async function copyText(text) {
  if (navigator.clipboard?.writeText) { try { await navigator.clipboard.writeText(text); return true; } catch (_) {} }
  const ta = document.createElement("textarea"); ta.value = text; ta.readOnly = true;
  ta.style.cssText = "position:fixed;top:0;left:0;opacity:0";
  document.body.appendChild(ta); ta.select();
  let ok = false; try { ok = document.execCommand("copy"); } catch (_) {}
  ta.remove(); return ok;
}
// One click handler for every copy button: it copies the text just before it, and says whether it landed.
document.addEventListener("click", async (e) => {
  const b = e.target.closest?.("[data-copy]"); if (!b) return;
  const src = b.previousElementSibling; if (!src) return;
  e.preventDefault(); e.stopPropagation();
  b.textContent = (await copyText(src.textContent)) ? "copied" : "copy failed";
  setTimeout(() => { b.textContent = "copy"; }, 1500);
});
// oc#184/oc#191: a local path in the chat. The daemon launches it with Windows' default action and refuses what it will
// not open; the link says which, in the daemon's own words.
document.addEventListener("click", async (e) => {
  const a = e.target.closest?.("[data-open-file]"); if (!a) return;
  e.preventDefault(); e.stopPropagation();
  // The note goes outside the link's <code> and past its copy button, so a copied path is only the path.
  const code = a.closest("code"), copy = code?.nextElementSibling?.matches("[data-copy]") ? code.nextElementSibling : null;
  const host = copy || code || a;
  host.nextElementSibling?.matches(".file-note") && host.nextElementSibling.remove();
  const note = document.createElement("span");
  note.className = "note file-note";
  host.after(note);
  try {
    const out = await api.post("/api/file/open", a.dataset.openVia ? {path: a.dataset.openFile, via: a.dataset.openVia} : {path: a.dataset.openFile});
    note.textContent = ` ${out.message}`;
  } catch (err) { note.className = "bad file-note"; note.textContent = ` ${err.message}`; }
  setTimeout(() => note.remove(), 6000);
});
export function ageLabel(seconds) {
  const age = Math.max(0, Number(seconds) || 0);
  if (age < 60) return `${Math.floor(age)}s`;
  if (age < 3600) return `${Math.floor(age / 60)}m`;
  if (age < 86400) return `${Math.floor(age / 3600)}h ${Math.floor((age % 3600) / 60)}m`;
  return `${Math.floor(age / 86400)}d ${Math.floor((age % 86400) / 3600)}h`;
}
export const shortId = (id) => String(id || "").slice(0, 8);
// /api/state.arcs is [{arc, files, events, latest_ts, writable}] on the live daemon and ["NAME"]
// in fixtures. 19 of the 25 arcs on this box kept `read\` and lost `inbox\`, so they can be READ
// but never written: a Send to one returns 404 `arc has no inbox`. Viewing a retired arc is fine;
// offering it as a send target is not.
export const arcName = (a) => typeof a === "string" ? a : (a && a.arc) || "";
export const arcNames = (arcs) => (arcs || []).map(arcName).filter(Boolean);
export const arcRows = (arcs) => (arcs || []).map((a) => typeof a === "string" ? {arc: a} : a).filter((a) => a && a.arc);
// True once the daemon actually reports writability; until then we must not pretend to know.
export const knowsWritable = (arcs) => arcRows(arcs).some((r) => "writable" in r);
export const writableArcs = (arcs) => {
  const rows = arcRows(arcs);
  return knowsWritable(arcs) ? rows.filter((r) => r.writable) : rows;
};
export function ageOf(iso) { const d = new Date(iso); return isNaN(d) ? 0 : (Date.now() - d.getTime()) / 1000; }
// A stable colour per chair: hashed hue, so cc1 is the same colour on every panel. The light theme sets --chair-l, so
// the same hue stays readable as text on white.
export function chairColor(name) {
  let h = 0; for (const c of String(name || "")) h = (h * 31 + c.charCodeAt(0)) >>> 0;
  return `hsl(${h % 360} 60% var(--chair-l, 62%))`;
}
export const whoHtml = (name) => `<span class="who" style="--c:${chairColor(name)}">${esc(name)}</span>`;

// ---------- <select> rebuilding, safely ----------
// 🔴 Replacing a live <select>'s options while its popup is OPEN locks that popup on Windows
// Chrome: the native dropdown holds a pointer grab, the element under it is swapped out, and the
// grab is never released — the pane stops accepting typing, paste and clicks. The owner hit this with
// their own hands on the broadcast arc list, which the roster push rebuilt every few seconds.
// So: never rebuild when nothing changed, and never while the control is focused.
// `items` are {value, label, style?}. Returns true only if the DOM was actually touched.
const deferredOpts = new WeakMap();
export function setOptions(sel, items, keep) {
  const want = keep != null ? keep : sel.value;
  const sig = items.map((o) => `${o.value}\u0001${o.label}\u0001${o.style || ""}`).join("\u0002");
  if (sel.dataset.opts === sig) {                       // the real fix: a stable list never churns
    if (want !== sel.value && items.some((o) => o.value === want)) sel.value = want;
    return false;
  }
  if (document.activeElement === sel) {                 // the belt: never under an open popup
    if (!deferredOpts.has(sel)) sel.addEventListener("blur", () => {
      const p = deferredOpts.get(sel); deferredOpts.delete(sel);
      if (p) setOptions(sel, p.items, p.keep);
    }, {once: true});
    deferredOpts.set(sel, {items, keep});
    return false;
  }
  sel.dataset.opts = sig;
  sel.innerHTML = items.map((o) =>
    `<option value="${esc(o.value)}"${o.style ? ` style="${esc(o.style)}"` : ""}>${esc(o.label)}</option>`).join("");
  if (items.some((o) => o.value === want)) sel.value = want;
  return true;
}

// ---------- loud error surface ----------
// Every panel shows its broken source. An empty panel on a dead daemon is the one bug this cockpit must not have.
export function showError(el, err, what = "source unreadable") {
  let box = el.querySelector(":scope > .err");
  if (!box) { box = document.createElement("div"); box.className = "err"; el.prepend(box); }
  const e = err instanceof Error ? err : new Error(String(err));
  box.innerHTML = `⚠ ${esc(what.toUpperCase())}<small>${esc(e.message)}</small>`;
}
// A source error the daemon reported while answering is "<source> error"; any other error keeps the panel's own title
// (a failed fetch is "cannot reach the room").
export const errorLabel = (e, what = "cannot reach the room") => (e?.source ? `${e.source} error` : what);
export function clearError(el) { const box = el.querySelector(":scope > .err"); if (box) box.remove(); }

// ---------- http ----------
let fixtures = null;
async function fx() { if (!fixtures) fixtures = await import("/web/fixtures.js" + FIX_Q); return fixtures; }
async function parse(r) {
  const text = await r.text();
  let data; try { data = JSON.parse(text); } catch (_) { throw new Error(`HTTP ${r.status}: ${text.slice(0, 300) || "(empty body)"}`); }
  if (!r.ok || (data && data.error)) throw new Error(`${data.error || "HTTP " + r.status}${data.detail ? ": " + data.detail : ""}`);
  return data;
}
async function sendPost(path, headers, body) {
  // redirect: "error": a redirect rejects the fetch, so X-Room-Token never travels to another origin (P19 credential path)
  const r = await fetch(path, {method: "POST", headers: {"X-Room-Token": token(), ...headers}, body, redirect: "error"});
  return parse(r);
}
// A GET the daemon keeps private (_authorize): the same token and no-redirect rule as sendPost. Every api.get goes through it (R5).
export async function privateGet(path) {
  const r = await fetch(path, {cache: "no-store", headers: {"X-Room-Token": token()}, redirect: "error"});
  return parse(r);
}
// A private event stream (R5): EventSource cannot send the token, so this is the header-capable reader in sse.js.
export const openStream = (path) => new SseStream(path, {headers: () => ({"X-Room-Token": token()})});
export const api = {
  async get(path) {
    if (FIXTURES) return (await fx()).get(path);
    return privateGet(path);      // R5: the daemon's private GETs need the token; the public ones ignore it
  },
  async getPrivate(path) {
    if (FIXTURES) return (await fx()).get(path);
    return privateGet(path);
  },
  async post(path, body) {
    if (FIXTURES) return (await fx()).post(path, body);
    return sendPost(path, {"Content-Type": "application/json"}, JSON.stringify(body));
  },
  async upload(path, blob) {
    if (FIXTURES) return (await fx()).upload(path, blob);
    return sendPost(path, {"Content-Type": blob.type || "application/octet-stream"}, blob);
  },
};

// ---------- the room: one state, one event bus ----------
class Room extends EventTarget {
  constructor() {
    super();
    this.state = null; this.bootId = null; this.cursor = 0;
    this.connected = false; this.lastError = null; this.es = null; this.started = false;
    this.rooms = null; this.roomsRequest = null;
    this.held = [];   // {key, run}: updates waiting for the owner's selection to end
    this.arc = store.get("arc", null);   // null = never chosen; "" = deliberately every arc
  }
  // First run has no saved arc. Defaulting to "every arc" makes the broadcast box point at whichever
  // arc sorts first, which is how the owner's words end up on the wrong arc. Pick the live one instead.
  // Prefer a WRITABLE arc: picking the newest across the whole box can land a fresh profile on a
  // retired arc, and the owner's first Send 404s. They got the right arc at 21:12 by luck, not by design.
  defaultArc(arcs) {
    if (this.arc != null) return this.arc;
    const pick = (rows) => rows.filter((r) => r.latest_ts).sort((a, b) => String(b.latest_ts).localeCompare(String(a.latest_ts)))[0] || rows[0];
    const best = pick(writableArcs(arcs)) || pick(arcRows(arcs));
    this.arc = (best && best.arc) || "";
    store.set("arc", this.arc);
    return this.arc;
  }
  on(type, fn) {
    let active = true;
    const listener = (e) => { if (active) fn(e.detail); };
    this.addEventListener(type, listener);
    return () => { if (active) { active = false; this.removeEventListener(type, listener); } };
  }
  // While text is selected, an update is held: appends replay in order, any other event keeps only its newest. A
  // reset or an arc switch drops what is held, since it belongs to the old boot or arc.
  emit(type, detail) {
    if (type === "reset" || type === "arc") { this.held = []; this.paintHeld(); }
    else if (selecting()) return this.hold(type === "append" ? null : type, () => this.dispatchEvent(new CustomEvent(type, {detail})));
    this.dispatchEvent(new CustomEvent(type, {detail}));
  }
  // A timer's repaint: now, or once the selection ends (the newest per fn).
  whenFree(fn) { if (selecting()) this.hold(fn, fn); else fn(); }
  hold(key, run) {
    if (key) this.held = this.held.filter((h) => h.key !== key);
    this.held.push({key, run}); this.paintHeld();
  }
  // `flushing` tells a panel's own selection guard to paint what is being replayed: after a copy the selection is
  // still live, and the copy rule says the held update lands now (P54-36).
  flushHeld() {
    const held = this.held; this.held = [];
    this.flushing = true;
    try { for (const h of held) h.run(); } finally { this.flushing = false; }
    this.paintHeld();
  }
  paintHeld() {
    let pill = document.getElementById("heldPill");
    if (!pill && !this.held.length) return;
    if (!pill) { pill = document.createElement("div"); pill.id = "heldPill"; pill.setAttribute("role", "status"); document.body.appendChild(pill); }
    pill.hidden = !this.held.length;
    pill.textContent = `${this.held.length} update${this.held.length === 1 ? "" : "s"} held: text selected`;
  }
  setArc(arc) { this.arc = arc || ""; store.set("arc", this.arc); this.emit("arc", this.arc); }
  chairsOn(arc) { return (this.state?.roster || []).filter((r) => !arc || r.arc === arc); }

  async start() {
    if (this.started) return; this.started = true;
    mark("start");
    if (FIXTURES) (await fx()).drive(this);
    else {
      this.connect();                      // a no-op when index.html already opened the stream before the panels mounted
      await this.needState();
      setInterval(() => this.tick(), 5000);
    }
    this.refetchRooms().catch((e) => this.emit("rooms-error", e));
    setInterval(() => {
      if (document.visibilityState === "visible")
        this.refetchRooms().catch((e) => this.emit("rooms-error", e));
    }, 30000);
  }
  refetchRooms() {
    if (this.roomsRequest) return this.roomsRequest;
    this.roomsRequest = api.get("/api/rooms").then((out) => {
      if (!Array.isArray(out?.rooms) || !out.current) throw new Error("incomplete rooms list");
      this.rooms = out;
      this.emit("rooms", out);
      return out;
    }).finally(() => { this.roomsRequest = null; });
    return this.roomsRequest;
  }
  // Every 5 s: keep knocking while the daemon is down, and reopen a live stream the browser has given up on. A
  // network drop the browser retries itself (CONNECTING); a response it will not accept mid-restart CLOSES the source
  // for good, and the page sat Offline until a reload (oc#63, after R3). `hello` on the new stream does the recovery.
  tick() {
    if (!this.state) this.needState();
    if (!this.es || this.es.readyState === CLOSED) { this.es?.close(); this.openSse(); }
    // The Steward window's Active Rooms is its room list, so it refreshes every tick; any other room's list waits for the 30 s timer.
    const stewardOpen = this.rooms?.current === "steward" && document.visibilityState === "visible";
    if (stewardOpen || this.rooms?.rooms?.some((entry) => entry.status?.up == null))
      this.refetchRooms().catch((e) => this.emit("rooms-error", e));
    this.checkWeb();
  }
  // oc#198: a landing that changes only web/ restarts nothing, so an open page would run its old code until the owner reloads.
  // The daemon served this page at <meta name="room-web">; when /api/web-version moves past it, a bar offers a Refresh.
  // It never reloads by itself, so a typed draft stays until the owner chooses. A failed read waits for the next tick: the
  // status line already says when the daemon is down.
  async checkWeb() {
    const loaded = document.querySelector('meta[name="room-web"]')?.content;
    if (!loaded || document.getElementById("webBar")) return;
    let version;
    try { ({version} = await api.get("/api/web-version")); } catch (_) { return; }
    if (!version || version === loaded) return;
    const bar = document.createElement("div");
    bar.id = "webBar"; bar.setAttribute("role", "status");
    bar.innerHTML = `The cockpit's code changed on main. Unsent text is lost on refresh. <button type="button">Refresh</button>`;
    bar.querySelector("button").addEventListener("click", () => this.reload());
    document.body.appendChild(bar);
  }
  // P54-50: the live stream opens before the page's first fetches (index.html), not after /api/state, so it never queues behind them in the
  // browser's per-host connection limit (Archi's Network receipt, room:1733349: 0.47-2.45 s stalled). Appends that arrive before the state
  // are held and replayed past the state's cursor; a hello before start() leaves the first state read to start().
  connect() { if (!FIXTURES && !this.es) this.openSse(); }
  // The first load (start, hello, tick while no state is held) shares the one /api/state read in flight. A nudge (refetchState) that comes while
  // one is in flight asks for exactly one more when it ends, so a change that landed mid-read is never lost and a burst costs at most two reads.
  needState() { return this.stateBusy || this.runState(); }
  refetchState() {
    if (this.stateBusy) { this.stateAgain = true; return this.stateBusy; }
    return this.runState();
  }
  runState() {
    return this.stateBusy = this.fetchState().finally(() => {
      this.stateBusy = null;
      if (this.stateAgain) { this.stateAgain = false; this.refetchState(); }
    });
  }
  async fetchState() {
    try {
      mark("state_sent");
      const s = await api.get("/api/state");
      mark("state_recv");
      if (this.bootId && s.boot_id !== this.bootId) this.reset(s.boot_id);
      this.bootId = s.boot_id; this.state = s; this.cursor = s.cursor || 0; this.lastError = null;
      // Each daemon owns one project. A saved relay-arc selection from an older cockpit cannot move this room.
      if (s.room_arc && this.arc !== s.room_arc) this.setArc(s.room_arc);
      this.emit("state", s); this.emit("status", this.status());
      const held = this.early || []; this.early = [];
      for (const ev of held) if ((ev.seq || 0) > this.cursor) this.append(ev);      // arrived while the state was in flight, after what it holds
      // The daemon fails loud per source: state.errors is {source: detail}. Surface every one.
      // Each value is a string, or {detail, at} (the daemon's shape from boot 041740d9). Never print an object.
      for (const [src, d] of Object.entries(s.errors || {})) if (d) this.emit("error", Object.assign(new Error(`${src}: ${typeof d === "string" ? d : (d.detail || JSON.stringify(d)) + (d.at ? ` (since ${d.at})` : "")}`), {source: src}));
    } catch (e) {
      this.lastError = e; this.emit("error", e); this.emit("status", this.status());
    }
  }
  // 🔴 A boot_id we have not seen means the daemon restarted: drop everything and reload the page itself. A restart
  // is how a landing goes live, and a refetch alone kept the frame window on the JS it loaded days ago (oc#30,
  // oc g48 room:31021). An unsent draft on the page is lost; that is accepted. Fixtures never reload.
  reset(newBoot) {
    this.state = null; this.cursor = 0; this.emit("reset", newBoot);
    if (!FIXTURES) this.reload();
  }
  reload() { location.reload(); }
  stream(path) { return openStream(path); }      // a method so a test can stand in for the wire
  openSse() {
    const es = this.stream("/events"); this.es = es;
    es.onopen = () => { mark("events"); this.connected = true; this.emit("status", this.status()); };
    es.onerror = () => { this.connected = false; this.emit("status", this.status()); };   // SseStream reconnects itself
    es.addEventListener("hello", async (e) => {
      const h = JSON.parse(e.data);
      if (this.bootId && h.boot_id !== this.bootId) { this.reset(h.boot_id); this.bootId = h.boot_id; await this.refetchState(); return; }
      this.bootId = h.boot_id;
      if (!this.state) { if (this.started) await this.needState(); return; }
      // Same boot, reconnected: pull what the wire dropped while we were away.
      if ((h.cursor || 0) > this.cursor) await this.backfill();
    });
    es.addEventListener("append", (e) => { const ev = JSON.parse(e.data); if (ev.seq == null) ev.seq = seqOf(e.lastEventId); this.append(ev); });
    for (const k of ["roster", "desk", "board", "tests", "usage"]) es.addEventListener(k, (e) => {
      const v = JSON.parse(e.data); if (this.state) this.state[k] = v; this.emit(k, v);
    });
    es.addEventListener("tests_by_arc", () => { this.refetchState(); });
    es.addEventListener("arcs", () => { this.refetchState(); });
    es.addEventListener("silence", () => { this.refetchState(); });
    es.addEventListener("mode", () => { this.refetchState(); });
    // The Reviews card is projected by the daemon from the room's review events (oc#72), and the SSE event only
    // announces a change. Pull one fresh state snapshot then, so due work clears without a reload.
    es.addEventListener("reviews", () => { this.refetchState(); });
    es.addEventListener("reviews_by_arc", () => { this.refetchState(); });
    // canon/phases.json changed (oc#72): the phase tracker refetches /api/phases, with no reload.
    es.addEventListener("phases", (e) => { this.emit("phases", JSON.parse(e.data)); });
    // A huddle's members changed, from any window ({arc, members}, server.py _huddle_set): every Huddle follows it.
    es.addEventListener("huddle", (e) => { this.emit("huddle", JSON.parse(e.data)); });
  }
  append(ev) {
    if (ev.boot_id && this.bootId && ev.boot_id !== this.bootId) { this.reset(ev.boot_id); this.refetchState(); return; }
    if (!this.state) { (this.early ||= []).push(ev); return; }      // the stream is open before the state (connect): hold it until the state lands
    if ((ev.seq || 0) > this.cursor) this.cursor = ev.seq;   // seq is a change cursor; `id` is the event's identity
    this.emit("append", ev);
  }
  async backfill() {
    try {
      const r = await api.get(`/api/stream?since=${this.cursor}&limit=500`);
      if (this.bootId && r.boot_id !== this.bootId) { this.reset(r.boot_id); await this.refetchState(); return; }
      // More missed than one page: reload the state, whose `state` event repaints every panel, rather than drop the
      // rest silently (a gap in Conversation after a long sleep; oc#63).
      if (r.more) { await this.refetchState(); return; }
      for (const ev of r.events || []) this.append(ev);
    } catch (e) { this.emit("error", e); }
  }
  status() {
    return {connected: this.connected, bootId: this.bootId, cursor: this.cursor, fixtures: FIXTURES,
            error: this.lastError ? this.lastError.message : null, hasState: !!this.state};
  }
}
export const room = new Room();
document.addEventListener("selectionchange", () => { if (room.held.length && !selecting()) room.flushHeld(); });
// After the copy, not in it: a repaint inside the copy event can empty the DOM before the browser reads the selection.
document.addEventListener("copy", () => setTimeout(() => room.flushHeld(), 0));

// Panels register here so index.html and the standalone wrappers mount them the same way.
export function panelHeader(title, popHref) {
  return `<header><h2>${esc(title)}</h2><span class="sub"></span><span class="spacer"></span>` +
         (popHref ? `<a class="pop" href="${esc(popHref)}${FIX_Q}" target="_blank" title="open in its own window">↗</a>` : "") + `</header>`;
}
