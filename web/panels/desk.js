// panels/desk.js v1.1 — §5.5 THE DESK + §5.6 action items. Every open ask addressed to the owner, oldest first,
// D<n> and A<n> in their existing grammar, one reply box per item, three dispositions, one Send.
// A<n> items get a checkbox; checked means done. Anything open and older than a day shows its age in red.
// A delete request or prune rule (a.approvable) shows Approve and Deny buttons instead: one click answers, no text, no Send, no done.
// A push approval is never here (room/desk.py on_desk): the push broker card and the phone answer it.
import {room, api, esc, cmdText, ageLabel, fmtDateTime, whoHtml, showError, errorLabel, clearError, FIX_Q} from "/web/room.js";
import * as saved from "/web/panels/drafts.js";
import {mountAction} from "/web/panels/approval-overrule.js";

const DISPOSITIONS = ["done", "deferred", "withdrawn"];
const DAY = 86400;
// An answered item carries either a string or {disposition, text}; never print [object Object].
const answerText = (a) => !a ? "" : typeof a === "string" ? a : [a.disposition, a.text].filter(Boolean).join(": ");

export function mount(body) {
  body.classList.add("desk-panel");
  body.innerHTML = `<div class="toolbar"><span class="desk-views"><button data-view="open" aria-pressed="true">Open</button><button
      data-view="answered" aria-pressed="false">Answered</button></span><span class="count note"></span><span style="flex:1"></span>
      <button data-send disabled>Send 0 answers</button></div>
    <div class="desk-feedback"><div class="note result" role="status"></div></div>
    <div class="desk-stage"><div class="scroll"><div class="desk-reading">
      <section class="desk-permissions" hidden><h3 class="desk-section-title">Permission Calls</h3><div class="permission-list"></div></section>
      <section><h3 class="desk-section-title desk-ask-title">Open Asks</h3><div class="desk-list"></div></section>
    </div></div></div>`;
  const scroll = body.querySelector(".scroll"), sendBtn = body.querySelector("[data-send]"), count = body.querySelector(".count"), result = body.querySelector(".result");
  const list = body.querySelector(".desk-list");
  const permissionList = body.querySelector(".permission-list");
  const permissionGroup = body.querySelector(".desk-permissions");
  let permissionRequest = 0, permData = null, permError = "", askCount = "";
  let asks = [], stamped = Date.now(), knownAsks = null, flashUntil = new Map(), paintPending = false, arcVersion = 0;
  let view = "open", answeredAsk = 0;
  // The Open count is the asks plus the permission calls the owner can still act on; a failed read says so, it is never a zero.
  function showCount() {
    if (view !== "open") return;
    count.textContent = askCount + (permError ? " · permission calls unavailable"
      : permData ? ` · ${permData.due} permission call${permData.due === 1 ? "" : "s"}` : "");
  }
  // Open lists what the owner can act on; Answered lists the rest read-only (superseded, dismissed, issued, expired, older occupants).
  function paintPermissions() {
    permissionList.replaceChildren();
    const rows = permData ? (view === "open" ? permData.approvals : permData.answered) : [];
    permissionGroup.hidden = !permError && !rows.length;
    permissionGroup.querySelector("h3").textContent = view === "open" ? "Permission Calls" : "Permission History";
    if (permError) { permissionList.textContent = `Permission calls unavailable: ${permError}`; return; }
    for (const row of rows) {
      const card = document.createElement("section"); card.className = "ask permission-call";
      permissionList.appendChild(card); mountAction(card, row, {changed: permissions, presentation: "desk"});
    }
  }
  // The dashboard cards read the same number: room.permDue = {arc, due}, due null when the read failed.
  function publishDue(arc, due) {
    if (room.permDue?.arc === arc && room.permDue.due === due) return;
    room.permDue = {arc, due}; room.emit("permdue", room.permDue);
  }
  // P54-50: the list read scans the whole arc under the log's one lock, so a state refetch (an SSE nudge or the 60 s timer) only repeats it
  // after PERM_FLOOR_MS since the last good read and with none in flight. The mount read, an approval event, an arc change and a
  // changed overrule's own refresh are not throttled; a change missed in an SSE gap is repaired at the next state event after the floor.
  const PERM_FLOOR_MS = 30000;
  let permAt = 0, permBusy = 0;
  async function permissions() {
    const mine = ++permissionRequest, arc = room.arc;
    if (!arc) { permData = null; permError = ""; paintPermissions(); showCount(); return; }
    try {
      permBusy++;
      const out = await api.getPrivate(`/api/approvals/overrules?arc=${encodeURIComponent(arc)}`).finally(() => { permBusy--; });
      if (mine !== permissionRequest || arc !== room.arc) return;
      if (!Array.isArray(out?.approvals) || !Array.isArray(out.answered) || !Number.isInteger(out.due)) throw new Error("permission list unreadable");
      permData = out; permError = ""; permAt = Date.now();
    } catch (e) {
      if (mine !== permissionRequest) return;
      permData = null; permError = e.message;
    }
    publishDue(arc, permError ? null : permData.due);
    if (permissionList.contains(document.activeElement)) return;
    paintPermissions(); showCount();
  }
  const cache = new Map();   // key -> {text, disp, checked}: this page's copy of what drafts.js keeps across a reload
  // 🔴 Printable. A draft is stored under the item's `data-k` and read back under this key: a NUL separator came
  // back from the HTML attribute as U+FFFD, the two never matched, and Send counted 0 for every typed reply
  // (found 9-23 on the row 3 rehearsal, driving the real panel).
  const key = (a, it) => saved.deskKey(a.arc, a.ask, it.tag);
  // A reply typed before a reload comes back with its item: read once, and only into a box not yet typed in.
  const draftOf = (k) => {
    if (!cache.has(k)) { const d = saved.get(k); if (d && typeof d === "object") cache.set(k, d); }
    return cache.get(k);
  };
  const keep = (k, d) => { cache.set(k, d); saved.put(k, d.text || d.disp || d.checked ? d : null); };
  const drop = (k) => { cache.delete(k); saved.put(k, null); };

  const hasOptions = (a, it) => !a.approvable && Array.isArray(it.options) && it.options.length > 0;
  function collect() {
    const perAsk = new Map();
    for (const a of asks) if (a.arc === room.arc && !a.approvable) for (const it of a.items || []) {   // an approvable ask answers by its own buttons, never by Send
      if (it.state && it.state !== "open") continue;
      if (hasOptions(a, it)) continue;      // an option card answers by its own buttons; a stale text or dropdown draft never lights Send or goes around them
      const d = draftOf(key(a, it)); if (!d) continue;
      const disp = d.checked ? "done" : d.disp;
      if (!disp && !d.text) continue;
      if (!perAsk.has(a)) perAsk.set(a, []);
      perAsk.get(a).push({tag: it.tag, disposition: disp || "done", text: d.text || ""});
    }
    return perAsk;
  }
  function updateSend() {
    const n = [...collect().values()].reduce((s, l) => s + l.length, 0);
    sendBtn.textContent = `Send ${n} answer${n === 1 ? "" : "s"}`; sendBtn.disabled = n === 0;
  }
  const sizeLabel = (n) => n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : n >= 1024 ? `${Math.round(n / 1024)} KB` : `${n} B`;
  // A delete request's full list (a.detail, from the stored entries the tap deletes) sits behind a labelled control on the one card.
  function detailHtml(a) {
    if (!a.approvable || !Array.isArray(a.detail) || !a.detail.length) return "";
    const total = a.detail.reduce((s, e) => s + (Number(e.bytes) || 0), 0);
    return `<details class="delete-list"><summary>${a.detail.length} entries · ${sizeLabel(total)} · open the full list before approving</summary>
      <ul>${a.detail.map((e) => `<li>${esc(e.name)} <span class="note">${sizeLabel(Number(e.bytes) || 0)}</span></li>`).join("")}</ul></details>`;
  }
  function questionHtml(text) {
    const full = String(text ?? "");
    if (full.length <= 240) return cmdText(full);
    const preview = full.replace(/\s+/g, " ").slice(0, 120).trimEnd();
    return `<details class="desk-question"><summary>${esc(preview)}…<span class="desk-question-hint">Read Full Question</span></summary>
      <div class="desk-question-full">${cmdText(full)}</div></details>`;
  }
  function itemHtml(a, it) {
    const k = key(a, it), d = draftOf(k) || {text: "", disp: "", checked: false};
    const shown = d.checked ? "done" : d.disp;      // the one disposition the dropdown shows: a tick reads as done, an untick shows the pick again
    const open = !it.state || it.state === "open";
    const isAction = /^A\d+/i.test(it.tag);
    const card = open && hasOptions(a, it);      // P46-15: an item with parsed options is a card: one button per option, no text, dropdown or checkbox
    const opts = (it.options || []).length && !card ? `<div class="options">options: ${it.options.map(esc).join(" · ")}</div>` : "";
    return `<div class="item ${open ? "" : "closed"}" data-k="${esc(k)}">
      <div class="q"><span class="tag">${esc(it.tag)}</span><div class="txt">${a.approvable ? cmdText(it.text) : questionHtml(it.text)}</div></div>${opts}${detailHtml(a)}
      ${open && a.approvable ? `<div class="reply"><button type="button" class="desk-danger" data-choice="approve">Approve</button><button type="button" data-choice="deny">Deny</button></div><p class="desk-hint">Approve and Deny take effect immediately.</p>`
        : card ? `<div class="reply">${it.options.map((o, i) => `<button type="button" data-option="${i}">${esc(o)}</button>`).join("")}</div><p class="desk-hint">Choosing an option sends it immediately.</p>`
        : open ? `<div class="reply desk-fields"><label class="desk-field desk-reply">Reply<input type="text" data-text placeholder="reply" value="${esc(d.text)}"></label>
        <label class="desk-field desk-disposition">Disposition<select data-disp title="how this closes when you Send; a reply with no pick means done">
          <option value="" disabled ${shown ? "" : "selected"}>choose…</option>${DISPOSITIONS.map((x) => `<option ${shown === x ? "selected" : ""}>${x}</option>`).join("")}</select></label>
        ${isAction ? `<label class="desk-check"><input type="checkbox" data-check ${d.checked ? "checked" : ""} title="done">Mark done</label>` : ""}</div>`
             : `<div class="note">${esc(it.state)}${answerText(it.answer) ? " — " + esc(answerText(it.answer)) : ""}</div>`}
    </div>`;
  }
  function askHead(a, showAge = false) {
    const age = (a.age_s ?? 0) + (Date.now() - stamped) / 1000, late = age > DAY;
    return `<div class="head"><div class="desk-context">${whoHtml(a.from)}<span>${esc(a.arc)}</span><code>${esc(a.file)}</code><span title="${esc(fmtDateTime(a.written_at))}">${esc(fmtDateTime(a.written_at))}</span></div>
      ${showAge ? `<span class="age ${late ? "late" : ""}" title="${late ? "open for more than a day" : ""}">Open · ${ageLabel(age)}${late ? " ⚠" : ""}</span>` : ""}</div>`;
  }
  function paint() {
    if (view !== "open") return;
    const openAsks = asks.filter((a) => a.arc === room.arc && (a.items || []).some((it) => !it.state || it.state === "open"));
    const sorted = [...openAsks].sort((x, y) => (y.age_s ?? 0) - (x.age_s ?? 0));   // oldest first
    const nItems = sorted.reduce((s, a) => s + a.items.filter((it) => !it.state || it.state === "open").length, 0);
    askCount = `${sorted.length} open ask${sorted.length === 1 ? "" : "s"} · ${nItems} item${nItems === 1 ? "" : "s"}`;
    showCount();
    // An empty Desk must read as WORKING-AND-EMPTY. A blank rectangle is indistinguishable from broken.
    if (!sorted.length) {
      list.innerHTML = `<div class="empty">no open questions on this arc</div>`;
      knownAsks = new Set(); body.closest(".panel")?.classList.remove("alert");      // an empty first paint is a baseline: the next ask is an arrival, and no pulse outlives its card
      updateSend(); return;
    }
    // An ask that arrives while the owner is watching must announce itself: the panel header lights and
    // the card pulses. The first paint of the session is not an arrival.
    const ids = new Set(sorted.map((a) => a.id));
    if (knownAsks) for (const id of ids) if (!knownAsks.has(id)) flashUntil.set(id, Date.now() + 8000);
    knownAsks = ids;
    list.innerHTML = sorted.map((a) => `<section class="ask${(flashUntil.get(a.id) || 0) > Date.now() ? " new" : ""}" data-ask="${esc(a.id)}" data-arc="${esc(a.arc)}" data-file="${esc(a.file)}">
      ${askHead(a, true)}${(a.items || []).filter((it) => !it.state || it.state === "open").map((it) => itemHtml(a, it)).join("")}</section>`).join("");
    const live = [...flashUntil.values()].some((t) => t > Date.now());
    body.closest(".panel")?.classList.toggle("alert", live);
    if (live) setTimeout(() => room.whenFree(tick), 8100);
    updateSend();
  }
  // The answered view (phase 14, oc room:124717): read-only, from GET /api/desk/answered, one arc at a time. It fetches
  // on open, on an arc change and on a `desk` event, never on every state tick. Only the newest fetch renders.
  async function paintAnswered() {
    const mine = ++answeredAsk;          // before the every-arc return too, so a fetch still in flight can't land after it
    if (!room.arc) { count.textContent = ""; list.innerHTML = `<div class="empty">Choose an arc to see answered asks</div>`; return; }
    let out;
    try { out = await api.get(`/api/desk/answered?arc=${encodeURIComponent(room.arc)}`); }
    catch (e) { out = e; }
    if (mine !== answeredAsk || view !== "answered") return;
    if (out instanceof Error) { count.textContent = ""; list.innerHTML = `<div class="empty bad">answered asks unreadable: ${esc(out.message)}</div>`; return; }
    count.textContent = `${out.total} answered item${out.total === 1 ? "" : "s"}${out.total > out.answered.length ? ` · newest ${out.answered.length}` : ""}`;
    const groups = [];
    for (const {item, ...a} of out.answered) {
      const last = groups.at(-1);
      if (last && last.ask === a.ask) last.items.push(item);
      else groups.push({...a, items: [item]});
    }
    list.innerHTML = groups.length ? groups.map((a) => `<section class="ask" data-ask="${esc(a.ask)}">${askHead(a)}
      ${a.items.map((it) => `<div class="item answered"><div class="q"><span class="tag">${esc(it.tag)}</span><span class="txt">${cmdText(it.text)}</span></div>
        <div class="answered-by">answered by ${whoHtml(it.answer.by)} · ${esc(it.answer.disposition)} · ${esc(fmtDateTime(it.answer.ts))}</div>
        <div class="answer-text">${esc(it.answer.text || "(no text)")}</div></div>`).join("")}</section>`).join("")
      : `<div class="empty">no answered asks on this arc</div>`;
  }
  function setView(next) {
    view = next;
    body.querySelector(".desk-ask-title").textContent = view === "open" ? "Open Asks" : "Answered Items";
    body.querySelectorAll("[data-view]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.view === view)));
    sendBtn.hidden = view !== "open";
    paintPermissions();
    if (view === "open") paint(); else paintAnswered();
  }
  body.querySelector(".desk-views").addEventListener("click", (e) => { const b = e.target.closest("[data-view]"); if (b) setView(b.dataset.view); });
  scroll.addEventListener("input", onEdit); scroll.addEventListener("change", onEdit);
  // Room state can update several times a second. Replacing the list while the owner is typing destroys
  // the focused input (and its selection), so absorb fresh asks now and render them once focus has
  // genuinely left the Desk. A zero-delay check lets Tab move between Desk controls uninterrupted.
  const busy = () => scroll.contains(document.activeElement);
  const tick = () => { if (busy()) paintPending = true; else paint(); };
  scroll.addEventListener("focusout", () => setTimeout(() => { if (paintPending && !busy()) { paintPending = false; paint(); } }, 0));
  function onEdit(e) {
    const item = e.target.closest(".item"); if (!item) return;
    const k = item.dataset.k, d = draftOf(k) || {text: "", disp: "", checked: false};
    const sel = item.querySelector("[data-disp]");
    if (e.target.matches("[data-text]")) {
      d.text = e.target.value;
      // P45-8: text with no pick shows done in the box before Send; emptying the text takes back only a pick it made itself
      if (sel && d.text && !d.disp && !d.checked) { d.disp = sel.value = "done"; d.auto = true; }
      else if (sel && !d.text && d.auto) { d.disp = sel.value = ""; d.auto = false; }
    }
    if (e.target.matches("[data-disp]")) {      // an explicit pick while ticked replaces the tick: collect() would otherwise keep sending done
      d.disp = e.target.value; d.auto = false;
      if (d.checked) { d.checked = false; const c = item.querySelector("[data-check]"); if (c) c.checked = false; }
    }
    // The tick only SHOWS done: collect() reads `d.checked ? "done" : d.disp`, so unticking falls back to the pick or text-auto done already there.
    if (e.target.matches("[data-check]")) { d.checked = e.target.checked; const s = item.querySelector("[data-disp]"); if (s) s.value = d.checked ? "done" : (d.disp || ""); }
    keep(k, d); updateSend();
  }
  // One click on Approve or Deny answers that item at once; no text and no Send (P45-6). The echo check in post() is the same as Send's.
  // The tap judges the CURRENT asks list, not the painted card: on an ask that is gone, nothing is sent and the result line says so.
  scroll.addEventListener("click", (e) => {
    const b = e.target.closest("[data-choice]"), sec = b && b.closest("[data-ask]"), item = b && b.closest(".item");
    if (!b || !sec || !item) return;
    const a = asks.find((x) => x.ask === sec.dataset.ask || x.id === sec.dataset.ask);
    const it = a && (a.items || []).find((x) => key(a, x) === item.dataset.k);
    if (!a) { result.className = "note bad"; result.textContent = "That request changed; nothing was sent."; paint(); return; }
    if (it && a.approvable) post(new Map([[a, [{tag: it.tag, disposition: b.dataset.choice, text: ""}]]]));
  });
  // One click on an option answers that item at once with the option's own text (P46-15); the echo check in post() is the same as Send's.
  scroll.addEventListener("click", (e) => {
    const b = e.target.closest("[data-option]"), sec = b && b.closest("[data-ask]"), item = b && b.closest(".item");
    if (!b || !sec || !item) return;
    const a = asks.find((x) => x.ask === sec.dataset.ask || x.id === sec.dataset.ask);
    const it = a && (a.items || []).find((x) => key(a, x) === item.dataset.k);
    const text = it && hasOptions(a, it) ? it.options[Number(b.dataset.option)] : undefined;
    if (typeof text === "string") post(new Map([[a, [{tag: it.tag, disposition: "answered", text}]]]));
  });
  const send = () => { const perAsk = collect(); if (perAsk.size) return post(perAsk); };
  async function post(perAsk) {
    const sendingArc = room.arc, sendingVersion = arcVersion;
    sendBtn.disabled = true; result.className = "note"; result.textContent = "sending…";
    const written = [], failed = [];
    for (const [a, answers] of perAsk) {
      if (room.arc !== sendingArc || arcVersion !== sendingVersion) break;
      try {
        // The ask by its log id (Phase 4 row 3). The echo is the answer: events recorded, not a 200.
        const r = await api.post("/api/desk/answer", {ask: a.ask, answers});
        if (!r || !Array.isArray(r.answered) || r.answered.length !== answers.length) throw new Error("the daemon said OK but recorded no answer");
        written.push(`${r.answered.join(", ")}${r.filename ? " + " + r.filename : ""}`);
        answers.forEach((x) => drop(key(a, x)));
      } catch (e) { failed.push(`${a.file}: ${e.message}`); }
    }
    if (room.arc === sendingArc && arcVersion === sendingVersion) {
      result.className = "note " + (failed.length ? "bad" : "ok");
      result.textContent = [written.length ? `recorded ${written.join(", ")}` : "",
        failed.length ? `NOT SENT ${failed.join(" · ")}` : ""].filter(Boolean).join(" · ");
    }
    updateSend(); paint();
  }
  sendBtn.addEventListener("click", send);

  const take = (next) => {
    asks = Array.isArray(next) ? next : []; stamped = Date.now(); clearError(body);   // the newest asks always win
    if (busy()) paintPending = true;
    else { paintPending = false; paint(); }
  };
  room.on("state", (s) => { take(s.desk); if (!permBusy && Date.now() - permAt >= PERM_FLOOR_MS) permissions(); });
  room.on("append", (ev) => { if (String(ev.meta?.event || "").startsWith("approval")) permissions(); });
  room.on("desk", (next) => { take(next); if (view === "answered") paintAnswered(); });
  room.on("arc", () => {
    permissions();
    arcVersion++; knownAsks = null; paintPending = false;
    result.textContent = ""; result.className = "note result";
    if (view === "open") paint(); else paintAnswered();
  });
  room.on("reset", () => { permissionRequest++; permData = null; permError = ""; permissionList.replaceChildren(); asks = []; paint(); knownAsks = null; flashUntil.clear(); showError(body, new Error("daemon restarted: waiting for the Desk"), "stale"); });      // after the paint: the empty one set a baseline, and the asks that return are not arrivals
  room.on("error", (e) => showError(body, e, errorLabel(e, "desk unreadable")));
  setInterval(() => room.whenFree(tick), 30000);   // ages tick; never under a typing or selecting hand
  // A toast's click (P14): bring the ask `id` into view, on its own arc. -> null before the room's state has loaded, true
  // once its card is shown and pulsing, false (with the result line saying so) when no open ask has that id. It never
  // lands on another ask.
  function focusAsk(id) {
    if (!room.state) return null;
    const ask = asks.find((a) => a.id === id);
    if (!ask || !(ask.items || []).some((it) => !it.state || it.state === "open")) {
      result.className = "note result bad"; result.textContent = "That ask is no longer open";
      return false;
    }
    if (ask.arc !== room.arc) room.setArc(ask.arc);
    flashUntil.set(ask.id, Date.now() + 8000);
    if (view !== "open") setView("open"); else paint();
    list.querySelector(`[data-ask="${CSS.escape(ask.id)}"]`)?.scrollIntoView({block: "center"});
    return true;
  }
  permissions();
  return {title: "Decision Desk", pop: "/web/desk.html" + FIX_Q, focusAsk};
}
