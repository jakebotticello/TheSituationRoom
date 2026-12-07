// panels/stream.js — §5.2 THE STREAM. The whole log, newest at the bottom, live over SSE.
// Tabs: SIGNALS is the default (no tool calls or chatter); MINE (to room / to jake / from jake) and ALL (everything) follow.
// Filters: arc, chair, kind, free text, "since I last looked". Tool calls and results collapse to one line.
import {room, api, esc, md, fmtTime, fmtDateTime, whoHtml, store, showError, errorLabel, clearError, FIX_Q, arcNames} from "/web/room.js";
import {followTail} from "/web/panel.js";
import {mountAction} from "/web/panels/approval-overrule.js";

const TOOL_KINDS = new Set(["tool_call", "tool_result", "tool", "tool_use"]);
// cxw's QC (`from_cxw_to_oc_17.md` #2): relay-kind is free prose, so the raw kind list grew to dozens of
// one-offs and filtering by it was clerical work. FAMILIES are what the owner filters by; the raw kind stays on
// every row and stays selectable below the families.
const ORDERS = new Set(["order", "priority", "correction", "spec"]);
const ASKS = new Set(["ask", "question", "query", "request", "answer", "closes"]);
const FAMILIES = [["orders", "orders, specs & corrections"], ["asks", "asks & answers"], ["reports", "reports & says"],
                  ["broadcasts", "broadcasts"], ["system", "room system"], ["tools", "tool calls"]];
export function familyOf(ev) {
  if (TOOL_KINDS.has(ev.kind)) return "tools";
  if (ev.kind === "system" || ev.kind === "failure") return "system";
  if (ev.kind === "broadcast" || (ev.to || []).includes("all")) return "broadcasts";
  if (ORDERS.has(ev.kind)) return "orders";
  if (ASKS.has(ev.kind)) return "asks";
  return "reports";
}
// The room's own bookkeeping about mail: true, and the most frequent rows in the log.
const CHATTER = new Set(["woke", "delivered", "list", "list_mark"]);   // oc#177: a list and its marks are a card, not a signal
const fromRoom = (ev) => (ev.source || {}).type === "room";
// MINE also carries the room chair's own events (not its tool calls): in Phase 2 they ARE the walk,
// and an escalation to @OC or a rule's deny would otherwise show only on ALL.
const isMine = (ev) => ev.from === "jake" || (ev.to || []).some((t) => t === "all" || t === "room" || t === "jake")
  || (fromRoom(ev) && !TOOL_KINDS.has(ev.kind));
// SIGNALS is the useful front door: people talking, questions, orders, and lifecycle changes.
// Tool spill and mail-delivery bookkeeping remain available under Mine / All.
export const isChatter = (ev) => (ev.kind === "system" && CHATTER.has((ev.meta || {}).event)) || (ev.meta || {}).event === "list_done";   // list_done is a say
const isSignal = (ev) => !TOOL_KINDS.has(ev.kind) && !isChatter(ev);
// System events name what happened in meta.event; a deny names its rule and the reason the model read.
const SYSTEM_WORDS = {spawn: "spawned", death: "died", resume: "resumed", deny: "DENIED", allow: "allowed", escalate: "escalated",
                      detached: "is gone", woke: "woken", delivered: "handed mail"};
// A resume is logged as a `spawn` event with action "resume"; saying "spawned" for it read wrong on the
// walk (cxw, row 6).
const systemWord = (m) => (m.event === "spawn" && m.action === "resume" ? "resumed" : SYSTEM_WORDS[m.event] || m.event || "system");

export function mount(body) {
  body.innerHTML = `
    <div class="toolbar">
      <span role="tablist"><button class="quiet" role="tab" data-tab="signals">Signals</button><button class="quiet" role="tab" data-tab="mine">Mine</button><button class="quiet" role="tab" data-tab="all">All</button></span>
      <label>arc <select data-f="arc"><option value="">every arc</option></select></label>
      <label>chair <select data-f="from"><option value="">any</option></select></label>
      <label>kind <select data-f="kind"><option value="">any</option>${FAMILIES.map(([v, l]) => `<option value="fam:${v}">${l}</option>`).join("")}<optgroup label="exact kind" data-exact></optgroup></select></label>
      <label title="hide the room's woke / handed-mail rows"><input data-f="quiet" type="checkbox"> hide chatter</label>
      <input data-f="q" type="search" placeholder="find text" size="18">
      <label><input data-f="since" type="checkbox"> since I last looked</label>
      <button class="quiet" data-mark title="Everything up to now counts as looked at">mark looked</button>
      <span class="spacer" style="flex:1"></span><span class="count note"></span>
    </div>
    <div class="scroll"></div>
    <button class="jump"></button>`;
  const scroll = body.querySelector(".scroll"), jump = body.querySelector(".jump"), count = body.querySelector(".count");
  const f = {};
  body.querySelectorAll("[data-f]").forEach((el) => f[el.dataset.f] = el);
  const sel = (name) => body.querySelector(`select[data-f=${name}]`);

  // ---- filters, remembered ----
  const saved = store.get("stream.filters", {});
  const signalsDefaultSeen = store.get("stream.signalsDefault", false);
  let tab = signalsDefaultSeen ? (saved.tab || "signals") : "signals";
  if (!signalsDefaultSeen) store.set("stream.signalsDefault", true);
  f.arc.value = room.arc ?? ""; f.q.value = saved.q || ""; f.since.checked = !!saved.since;
  f.quiet.checked = saved.quiet ?? true;
  // A remembered chair or exact kind rides the first page's request, so its option exists before any row does.
  if (saved.from) { addOption(sel("from"), saved.from); f.from.value = saved.from; }
  if (saved.kind) { if (!saved.kind.startsWith("fam:")) addOption(sel("kind").querySelector("[data-exact]"), saved.kind); f.kind.value = saved.kind; }
  let lastLooked = store.get("stream.lastLooked", 0);
  const saveFilters = () => store.set("stream.filters", {tab, arc: f.arc.value, from: f.from.value, kind: f.kind.value, q: f.q.value, quiet: f.quiet.checked, since: f.since.checked});
  function paintTabs() { body.querySelectorAll("[data-tab]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === tab))); }
  body.querySelectorAll("[data-tab]").forEach((b) => b.addEventListener("click", () => { tab = b.dataset.tab; paintTabs(); saveFilters(); repaint(); }));
  paintTabs();

  // ---- the log ----
  // `id` is an event's identity for life; `seq` is a CHANGE cursor. A read marker or an inbox->read
  // move re-publishes the same id under a new seq, so: key on id, order by ts (seq breaks ties).
  let events = [];                 // every event we hold, by ts ascending
  const byId = new Map();          // id -> event
  const permissions = new Map(); // target approval id -> latest safe permission state
  const revealed = new Set();      // ids a ref chip jumped to: shown whatever the filters say
  let maxSeq = 0;
  const kinds = new Set(), froms = new Set();
  const order = (a, b) => (a.ts || "").localeCompare(b.ts || "") || (a.seq || 0) - (b.seq || 0);

  // `select` may be a <select> or an <optgroup> (the exact kinds sit under the families), and an optgroup
  // has no `.options`: its children are the options.
  function addOption(select, value) {
    if ([...(select.options || select.children)].some((o) => o.value === value)) return;
    const o = document.createElement("option"); o.value = o.textContent = value; select.appendChild(o);
  }
  // Returns "new", "update" (same id, newer seq) or "stale" (same id, older or equal seq).
  function absorb(ev) {
    if ((ev.seq || 0) > maxSeq) maxSeq = ev.seq;
    const had = byId.get(ev.id);
    if (had) {
      if ((ev.seq || 0) < (had.seq || 0)) return "stale";
      const i = events.indexOf(had); if (i >= 0) events[i] = ev; byId.set(ev.id, ev);
      return "update";
    }
    byId.set(ev.id, ev); events.push(ev);
    if (ev.kind && !kinds.has(ev.kind)) { kinds.add(ev.kind); addOption(sel("kind").querySelector("[data-exact]"), ev.kind); }
    if (ev.from && !froms.has(ev.from)) { froms.add(ev.from); addOption(sel("from"), ev.from); }
    return "new";
  }
  function visible(ev) {
    if (revealed.has(ev.id)) return true;
    if (tab === "signals" && !isSignal(ev)) return false;
    if (tab === "mine" && !isMine(ev)) return false;
    if (f.arc.value && ev.arc !== f.arc.value) return false;
    if (f.from.value && ev.from !== f.from.value) return false;
    const k = f.kind.value;
    if (k && (k.startsWith("fam:") ? familyOf(ev) !== k.slice(4) : ev.kind !== k && ev.relay_kind !== k)) return false;
    if (f.quiet.checked && isChatter(ev)) return false;
    if (f.since.checked && ev.seq <= lastLooked) return false;
    const q = f.q.value.trim().toLowerCase();
    if (q && !((ev.subject || "") + "\n" + (ev.body || "") + "\n" + ev.from + " " + (ev.to || []).join(" ")).toLowerCase().includes(q)) return false;
    return true;
  }

  // ---- follow the bottom; count what lands below while the owner reads above ----
  const tail = followTail(scroll, jump);

  function chips(ev) {
    const to = ev.to || [];
    const targets = to.includes("all") || to.includes("room")
      ? room.chairsOn(ev.arc).filter((r) => r.declared && r.instance !== ev.from).map((r) => r.instance)
      : to.filter((t) => t !== "jake");
    const read = new Set(ev.read_by || []);
    return targets.map((t) => `<span class="chip ${read.has(t) ? "read" : "unread"}" title="${read.has(t) ? "read" : "unread"}">${esc(t)}</span>`).join("");
  }
  function render(ev) {
    const el = document.createElement("article");
    const tool = TOOL_KINDS.has(ev.kind);
    const meta_ = ev.meta || {};
    el.className = "ev" + (ev.from === "jake" ? " jake" : "") + (ev.kind === "priority" || ev.kind === "order" ? " prio" : "") + (tool ? " tool" : "")
      + (fromRoom(ev) ? " room" : "") + (ev.kind === "system" ? " sys" + (meta_.event === "deny" || meta_.decision === "deny" ? " deny" : "") : "");
    el.dataset.id = ev.id; el.dataset.ts = ev.ts || ""; el.dataset.seq = ev.seq;
    if (revealed.has(ev.id)) el.classList.add("revealed");
    const to = (ev.to || []).join(", ");
    const meta = `<div class="meta">${whoHtml(ev.from)}<span>→ ${esc(to)}</span><span class="tag">${esc(ev.kind)}</span>` +
                 `<span class="t" title="${esc(fmtDateTime(ev.ts))}">${fmtTime(ev.ts)}</span><span>${esc(ev.arc)}</span><span>#${ev.seq}</span>` +
                 `${revealed.has(ev.id) ? '<span class="jumped">jumped to</span>' : ""}</div>`;
    const refs = (ev.refs || []).map((r) => `<a class="chip plain ref" data-ref="${esc(r)}" title="jump to #${esc(r)}">re #${esc(r)}</a>`).join("");
    if (ev.kind === "system") {
      // The room writes these ABOUT a chair, so name the chair, not the sender: "room spawned" read
      // wrong on the walk. meta.chair when it is there, else the one recipient.
      const who = ev.from === "room" ? (meta_.chair || (ev.to || []).find((t) => t !== "room") || ev.from) : ev.from;
      const what = meta_.event === "approval" && meta_.decision === "deny" ? "DENIED" : systemWord(meta_);
      const why = meta_.event === "deny" ? ` — rule <code>${esc(meta_.rule || "?")}</code>: ${esc(meta_.reason || "")}` : "";
      el.innerHTML = meta + `<div class="sysline"><b>${esc(who)} ${esc(what)}</b>${why}${ev.body ? " · " + esc(ev.body.split("\n")[0]) : ""}</div>` + (refs ? `<div class="chips">${refs}</div>` : "");
    } else if (tool) {
      el.innerHTML = `<div class="line" title="click to expand">${esc(ev.from)} · ${esc(ev.kind)} · ${esc(ev.subject || (ev.body || "").split("\n")[0])}</div>` +
                     `<div class="full">${meta}<div class="md">${md(ev.body)}</div></div>`;
      el.querySelector(".line").addEventListener("click", () => el.classList.toggle("open"));
    } else {
      const att = (ev.attachments || []).map((a) => `<span class="chip plain">📎 ${esc(a.name || a)}</span>`).join("");
      el.innerHTML = meta + `<div class="md">${md(ev.body)}</div>` + `<div class="chips">${refs}${att}${chips(ev)}</div>`;
    }
    if (meta_.event === "approval_pending" || meta_.event === "approval" && meta_.decision === "deny") {
      const control = document.createElement("div"); el.appendChild(control);
      mountAction(control, {approval: ev.id, chair: meta_.chair, call_sha256: meta_.call_sha256,
                           state: meta_.event === "approval_pending" ? "pending" : "denied",
                           mode: meta_.event === "approval_pending" ? "held" : "retry",
                           ...permissions.get(ev.id)});
    }
    return el;
  }
  function repaint() {
    scroll.replaceChildren();
    const frag = document.createDocumentFragment();
    let n = 0;
    if (more) {
      const b = document.createElement("button"); b.className = "quiet older"; b.dataset.older = ""; b.textContent = "load older";
      frag.appendChild(b);
    }
    for (const ev of events) if (visible(ev)) { frag.appendChild(render(ev)); n++; }
    scroll.appendChild(frag);
    count.textContent = `${n} of ${events.length} shown · up to #${maxSeq}`;
    if (n === 0) { const d = document.createElement("div"); d.className = "empty"; d.textContent = events.length ? "nothing matches these filters" : "no events yet"; scroll.appendChild(d); }
    tail.repainted();
  }
  const ROOM_ID = /^room:\d+$/;
  // A ref names an event by its id. One held and shown scrolls into view; one not held, or hidden by the filters, is
  // fetched by id and shown as "jumped to". Relay files and shas are not room events, so they have nothing to jump to.
  scroll.addEventListener("click", async (e) => {
    if (e.target.closest("[data-older]")) { loadOlder(); return; }
    const a = e.target.closest("a.ref"); if (!a) return;
    const id = a.dataset.ref;
    let row = findRow(id);
    if (!row && !ROOM_ID.test(id)) { a.title = `${id} is not a room event, so there is no row to jump to`; return; }
    if (!row) {
      const mine = gen;
      try {
        if (!byId.has(id)) {
          const got = (await api.get(`/api/stream?id=${encodeURIComponent(id)}`)).event;
          if (mine !== gen) return;                                // hidden or reloaded while it was fetched (P23-69 F2)
          absorb(got); events.sort(order);
        }
      } catch (err) {
        a.classList.add("missing"); a.title = `${id}: ${err.message}`;
        a.textContent = `re #${id} · ${/not found/.test(err.message) ? "not in the room log" : "unreadable"}`;
        return;
      }
      revealed.add(id); tail.release(); repaint(); row = findRow(id);
    }
    if (row) { tail.release(); row.scrollIntoView({block: "center"}); row.classList.add("flash"); setTimeout(() => row.classList.remove("flash"), 1500); }
  });
  const findRow = (id) => [...scroll.querySelectorAll(".ev")].find((r) => r.dataset.id === id);
  function appendOne(ev) {
    if (ev.meta?.approval && ["issued", "consumed", "expired"].includes(ev.meta?.state)) {
      permissions.set(ev.meta.approval, {state: ev.meta.state, mode: ev.meta.mode});
      const target = byId.get(ev.meta.approval), old = findRow(ev.meta.approval);
      if (target && old) old.replaceWith(render(target));
    }
    if (!active) return;   // the next activation reloads the newest page
    const what = absorb(ev);
    if (what === "stale") return;
    if (what === "update") {   // read chips changed, or the file moved: swap in place, keep the row where it is
      const old = findRow(ev.id);
      if (old) { const wasOpen = old.classList.contains("open"); const nu = render(ev); if (wasOpen) nu.classList.add("open"); old.replaceWith(nu); }
      else if (visible(ev)) insertByTime(render(ev));
      return;
    }
    events.sort(order);
    if (!visible(ev)) { count.textContent = `${scroll.querySelectorAll(".ev").length} of ${events.length} shown · up to #${maxSeq}`; return; }
    const empty = scroll.querySelector(".empty"); if (empty) empty.remove();
    insertByTime(render(ev));
    count.textContent = `${scroll.querySelectorAll(".ev").length} of ${events.length} shown · up to #${maxSeq}`;
    tail.added(1);
  }
  // A rescan can publish an old file late; it belongs where its ts puts it, not at the bottom.
  function insertByTime(el) {
    const rows = scroll.querySelectorAll(".ev");
    for (let i = rows.length - 1; i >= 0; i--) if (rows[i].dataset.ts <= el.dataset.ts) { rows[i].after(el); return; }
    scroll.prepend(el);
  }

  // ---- loading: the newest page first, then older pages on demand, through /api/stream?before= ----
  // Arc, chair, an exact kind and the search text go to the server, so a search reaches the whole log. Tabs, kind
  // families, "hide chatter" and "since I last looked" filter the held rows here. `older` is the server's cursor for
  // the next page down, never the lowest seq held: a republish moves a held event up, and must not move this boundary.
  const LIMIT = 500;
  let older = 0, more = false, gen = 0, olderBusy = false, fetched = "";
  // P23-67: the cockpit keeps this panel mounted behind its other views. While it is not shown it holds no rows, fetches
  // nothing and draws nothing; showing it loads the newest page under the current filters. A pop-out is always active.
  let active = true;
  function setActive(on) {
    if (on === active) return;
    active = on;
    // Shown: the newest page, read from its bottom (P23-69 F1). Hidden: the watermark is kept first, since this is the
    // moment the page leaves his view (F4); gen++ drops a page or a jump still in flight (page() and the jump check it).
    if (on) { tail.follow(); if (room.state) load(); }
    else { if (maxSeq) { lastLooked = maxSeq; store.set("stream.lastLooked", lastLooked); } gen++; clearAll(); }
  }
  function serverQuery() {
    const p = new URLSearchParams();
    if (f.arc.value) p.set("arc", f.arc.value);
    if (f.from.value) p.set("from", f.from.value);
    if (f.kind.value && !f.kind.value.startsWith("fam:")) p.set("kind", f.kind.value);
    if (f.q.value.trim()) p.set("q", f.q.value.trim());
    return p;
  }
  async function page(before, mine) {
    const p = serverQuery(); p.set("before", before); p.set("limit", LIMIT);
    const r = await api.get(`/api/stream?${p}`);
    if (mine !== gen) return false;
    if (room.bootId && r.boot_id && r.boot_id !== room.bootId) throw new Error(`boot_id changed mid-load (${r.boot_id}); waiting for reset`);
    for (const ev of r.events || []) absorb(ev);
    events.sort(order);
    older = r.cursor; more = !!r.more;
    return true;
  }
  async function load() {
    if (!active) return;
    const mine = ++gen;
    fetched = serverQuery().toString();
    clearError(body);
    count.textContent = "loading…";
    try {
      if (await page((room.cursor || 0) + 1, mine)) repaint();
    } catch (e) { if (mine === gen) showError(body, e, "stream unreadable"); }
  }
  // Older rows land above the reader, so the row at the top of the view is put back where it was. Rows size lazily
  // (content-visibility in room.css), so this is close, not exact: rows rendering near the view can still move it.
  const topOf = (el) => el.getBoundingClientRect().top - scroll.getBoundingClientRect().top;
  async function loadOlder() {
    if (olderBusy || !more) return;
    olderBusy = true;
    const mine = gen, anchor = [...scroll.querySelectorAll(".ev")].find((r) => topOf(r) + r.offsetHeight > 0);
    const id = anchor?.dataset.id, was = anchor ? topOf(anchor) : 0;
    try {
      if (await page(older, mine)) {
        tail.release(); repaint();
        const row = id && findRow(id);
        if (row) scroll.scrollTop += topOf(row) - was;
      }
    } catch (e) { showError(body, e, "stream unreadable"); }
    finally { olderBusy = false; }
  }
  function clearAll() { events = []; byId.clear(); revealed.clear(); maxSeq = 0; older = 0; more = false; scroll.replaceChildren(); }
  // A filter the server applies refetches the newest page; the rest only repaint what is held.
  function refilter() {
    saveFilters();
    if (serverQuery().toString() !== fetched) { clearAll(); load(); } else repaint();
  }

  function onState(s) {
    arcNames(s.arcs).forEach((a) => addOption(sel("arc"), a));
    // The header's arc may have been chosen before these options existed, which would silently
    // leave this filter on "every arc" while the rest of the cockpit is on one.
    const want = room.arc ?? "";
    f.arc.value = [...sel("arc").options].some((o) => o.value === want) ? want : "";
    saveFilters();
    clearAll(); load();
  }
  room.on("state", onState);
  room.on("reset", () => { clearAll(); showError(body, new Error("daemon restarted (new boot_id): reloading"), "stale"); });
  room.on("append", appendOne);
  room.on("roster", () => { /* read chips depend on who is on the arc */ });
  room.on("error", (e) => showError(body, e, errorLabel(e, "stream unreadable")));
  room.on("arc", (a) => { f.arc.value = a; refilter(); });

  let qTimer = 0;
  for (const el of Object.values(f)) {
    if (el === f.q) el.addEventListener("input", () => { clearTimeout(qTimer); qTimer = setTimeout(refilter, 300); });
    else el.addEventListener("change", refilter);
  }
  body.querySelector("[data-mark]").addEventListener("click", () => { lastLooked = maxSeq; store.set("stream.lastLooked", lastLooked); repaint(); });
  // "Since I last looked" = since this page was last in front of him.
  document.addEventListener("visibilitychange", () => { if (document.hidden && maxSeq) { lastLooked = maxSeq; store.set("stream.lastLooked", lastLooked); } });
  addEventListener("pagehide", () => { if (maxSeq) store.set("stream.lastLooked", maxSeq); });
  return {title: "Stream", pop: "/web/stream.html" + FIX_Q, setActive};
}
