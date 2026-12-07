// panels/huddle.js — the cockpit centre's Huddle tab: a group chat between the owner and the chairs they tick.
// It is the Orchestrator pane with more chairs in it (oc#196, owner room:148575): chair.js's split, divider and bubbles.
// This file holds only the Huddle's own parts: the tick row, the members, the composer to "huddle" and the merged
// Activity lane. Every chair shows as its seat label in its Settings role colour (owner room:148715, 148746, 148807).
// Members live in the daemon (POST /api/huddle {arc, members}); this page holds nothing it has not seen echoed.
import {room, api, esc, fmtTime, showError, clearError, FIX_Q} from "/web/room.js";
import {followTail} from "/web/panel.js";
import {splitLayout, bindDivider, bubble} from "/web/panels/chair.js";
import {roleColor} from "/web/panels/tiles.js";
import {roomTicksHtml, partialsText, threadsHtml, turnLabel, MARKER} from "/web/panels/huddle-cross.js";

const GONE = new Set(["vacant", "ended", "retired"]);
export const liveChairs = (roster, arc) => (roster || [])
  .filter((r) => r.instance && r.arc === arc && !GONE.has(String(r.state || r.status || "").toLowerCase()))
  .map((r) => r.chair || r.instance);

// A chair as the Roster card shows it: its seat label and its role's colour (tiles.roleColor: this workspace's swatch,
// else Settings > Roles). A chair no longer on the roster keeps its id and the default colour.
export function seatOf(chair, arc, ws = {}) {
  const r = (room.state?.roster || []).find((x) => (x.chair || x.instance) === chair && x.arc === arc);
  return {label: r?.seat_label || chair, color: roleColor(ws, r?.role || r?.seat || "")};
}

// The centre header's Orchestrator | Huddle tabs replace the pane's title line (owner room:148477), and ↗ pops out
// whichever tab is open. "Orchestrator" is chair.js's content untouched; room.css hides the rest of the body while the
// Huddle is on. The Huddle mounts on its first open and then keeps running.
export function centerTabs(body, header, opts = {}) {
  const tabs = document.createElement("div"), host = document.createElement("div"), pop = header.querySelector("a.pop");
  const first = pop?.getAttribute("href");      // index.html keeps data-pop-orchestrator current as the OC binds
  const pops = {get orchestrator() { return pop?.dataset.popOrchestrator || first; }, huddle: `/web/huddle.html${FIX_Q}`};
  tabs.className = "center-tabs"; tabs.setAttribute("role", "tablist");
  const ocLabel = () => opts.ocLabel?.() || "Orchestrator";
  tabs.innerHTML = `<button type="button" role="tab" data-center-tab="orchestrator" aria-selected="true"><span data-tab-label>Orchestrator</span></button>`
    + `<button type="button" role="tab" data-center-tab="huddle" aria-selected="false">Huddle</button>`;
  host.className = "huddle"; host.hidden = true;
  header.prepend(tabs); body.append(host);
  let mounted = null;
  // oc#207: each tab counts the Conversation messages that arrive while the other tab is open (never Activity, never the owner's
  // own), and opening it clears the count. Counted here, not in the panels, so the Huddle's lazy mount can't miss any.
  const unread = {orchestrator: 0, huddle: 0}, counted = new Set(), badges = {};
  for (const b of tabs.children) {
    const badge = document.createElement("span");
    badge.className = "tab-badge"; badge.hidden = true; b.append(badge); badges[b.dataset.centerTab] = badge;
  }
  const paintBadge = (name) => {
    badges[name].hidden = !unread[name]; badges[name].textContent = unread[name] || "";
    badges[name].setAttribute("aria-label", `${unread[name]} unread`);
  };
  room.on("append", (ev) => {
    if (ev.from === "jake" || counted.has(ev.id)) return;
    const name = ev.meta?.huddle === true ? (ev.arc === room.arc ? "huddle" : null) : (opts.isOrchestratorMessage?.(ev) ? "orchestrator" : null);
    if (!name || name === (body.dataset.centerTab || "orchestrator")) return;
    counted.add(ev.id); unread[name]++; paintBadge(name);
  });
  tabs.addEventListener("click", (e) => {
    const tab = e.target.closest("[data-center-tab]"); if (!tab) return;
    body.dataset.centerTab = tab.dataset.centerTab;
    unread[tab.dataset.centerTab] = 0; paintBadge(tab.dataset.centerTab);
    for (const b of tabs.children) b.setAttribute("aria-selected", String(b === tab));
    if (pop) { pop.dataset.popTab = tab.dataset.centerTab; pop.href = pops[tab.dataset.centerTab]; }
    host.hidden = tab.dataset.centerTab !== "huddle";
    if (!host.hidden && !mounted) mounted = mount(host, opts);
  });
  // The label follows the window: the cockpit learns which room it is after the tabs are built.
  return {relabel: () => { tabs.querySelector("[data-tab-label]").textContent = ocLabel(); }};
}

// opts.ws(): the cockpit's workspace, for the Roster's own swatches. A popped-out Huddle has none and uses Settings'.
// opts.steward() / opts.rooms() (the Steward window only, orch#140 S3): whether this is the Steward's room, and the active rooms whose OC
// the message may also reach. A popped-out Huddle has neither and stays the arc's own group chat.
export function mount(host, opts = {}) {
  const ws = opts.ws || (() => ({}));
  host.classList.add("huddle");   // its own window (huddle.html) mounts straight into a panel body
  host.innerHTML = `<div class="huddle-ticks" data-ticks></div><div class="huddle-ticks huddle-rooms" data-xrooms hidden></div>`
    + `<div class="huddle-xthreads" data-xthreads hidden></div>` + splitLayout(`<div class="row chair-composer" data-say>
      <textarea rows="2" data-msg placeholder="message the huddle…"></textarea>
      <div class="composer-bar"><span class="note result"></span><div class="composer-right"><button data-send>Send</button></div></div>
    </div>`);
  host.querySelector("[data-chair-state]").remove();   // the Orchestrator's one-chair state dot; the Huddle has many chairs
  bindDivider(host);
  const ticks = host.querySelector("[data-ticks]"), feed = host.querySelector("[data-conversation]"), count = host.querySelector("[data-conversation-count]");
  const msgEl = host.querySelector("[data-msg]"), sendBtn = host.querySelector("[data-send]"), result = host.querySelector(".result");
  const activityEl = host.querySelector("[data-activity]");
  const xrooms = host.querySelector("[data-xrooms]"), xthreads = host.querySelector("[data-xthreads]");
  const tail = followTail(feed, host.querySelector(".jump"));
  let arc = room.arc, members = [], events = [], sending = false, activity = null, loadId = 0, tickSig = "";
  const xticked = new Set();                 // the rooms ticked for the next message: this page only, never saved
  let xsig = "", xload = 0, xtimer = null;
  const seat = (chair) => seatOf(chair, arc, ws());

  // The owner's bubble is plain and on the right (owner room:148775); a chair's carries its seat name, time and stripe.
  function line(ev) {
    // The stored body opens with the one-line "[huddle with …: reply with to=\"huddle\"]" prefix every member's copy carries.
    const text = String(ev.body || ev.subject || "").replace(/^\[huddle with [^\]\n]*\]\n?/, "").replace(MARKER, "");
    if (ev.from === "jake") return bubble(ev, {head: "", text});
    const s = ev.meta?.huddle_cross ? {label: turnLabel(ev.from), color: roleColor(ws(), "OC")} : seat(ev.from);      // a cross-room reply: "oc · website"
    const d = bubble(ev, {head: `<span class="t"><b class="huddle-who">${esc(s.label)}</b><i>|</i>${esc(fmtTime(ev.ts))}</span>`, text});
    d.style.setProperty("--c", s.color);
    return d;
  }
  const paintCount = () => { count.textContent = String(events.length); };
  function paintFeed() {
    feed.replaceChildren(...events.map(line));
    if (!events.length) feed.innerHTML = `<div class="empty">no huddle messages yet</div>`;
    paintCount(); tail.repainted();
  }
  const note = (text, bad) => { result.className = `note result${bad ? " bad" : ""}`; result.textContent = text; };
  // A room ticked alone is a recipient: the message goes through the cross-room route with no local chair ticked.
  const canSend = () => members.length > 0 || xticked.size > 0;
  const paintSend = () => { sendBtn.disabled = msgEl.disabled = sending || !canSend(); msgEl.placeholder = canSend() ? "message the huddle…" : "tick at least one chair to message the huddle"; };
  const inSteward = () => !!opts.steward?.();
  // The rooms row: shown in the Steward window only, from the active rooms; a room that is no longer active drops out of the ticks.
  function paintRooms() {
    const on = inSteward(), rooms = on ? (opts.rooms?.() || []) : [];
    for (const id of [...xticked]) if (!rooms.some((r) => r.id === id)) xticked.delete(id);
    xrooms.hidden = xthreads.hidden = !on;
    const sig = JSON.stringify([on, rooms.map((r) => [r.id, r.display_name]), [...xticked]]);
    if (sig !== xsig) { xsig = sig; xrooms.innerHTML = on ? roomTicksHtml(rooms, xticked) : ""; if (on) loadThreads(); }
    paintSend();
  }
  async function loadThreads() {
    if (!inSteward() || !arc) return;
    const id = ++xload;
    try {
      const r = await api.get(`/api/huddle/cross?arc=${encodeURIComponent(arc)}`);
      if (id !== xload) return;
      xthreads.innerHTML = threadsHtml(r.sends, opts.rooms?.() || []);
    } catch (e) { if (id === xload) xthreads.innerHTML = `<div class="empty">cross-room messages unreadable: ${esc(e.message)}</div>`; }
  }
  const soonThreads = () => { clearTimeout(xtimer); xtimer = setTimeout(loadThreads, 300); };
  xrooms.addEventListener("change", (e) => {
    const box = e.target.closest("[data-xroom]"); if (!box) return;
    box.checked ? xticked.add(box.value) : xticked.delete(box.value);
    xsig = ""; paintRooms();
  });
  function add(ev) {
    if (events.some((x) => x.id === ev.id)) return;
    events.push(ev);
    feed.querySelector(".empty")?.remove();
    feed.appendChild(line(ev)); tail.added(1); paintCount();
  }
  // A seat's label or colour can arrive after the feed was drawn (a popped-out page mounts before its first state), so a
  // change to any of them redraws the ticks and the feed together.
  function paintTicks() {
    const chairs = liveChairs(room.state?.roster, arc);
    // A saved member whose seat is on this arc's roster but not live (vacant) stays in the list, so it can be unticked.
    const known = new Set((room.state?.roster || []).filter((r) => r.arc === arc).map((r) => r.chair || r.instance));
    const rows = [...chairs, ...members.filter((m) => known.has(m) && !chairs.includes(m))].map((chair) => ({chair, ...seat(chair)}));
    const sig = JSON.stringify([arc, members, rows]);
    if (sig === tickSig) return;
    tickSig = sig;
    ticks.replaceChildren(...rows.map((r) => {
      const l = document.createElement("label");
      l.className = "huddle-tick"; l.style.setProperty("--c", r.color);
      l.innerHTML = `<input type="checkbox" value="${esc(r.chair)}"${members.includes(r.chair) ? " checked" : ""}> ${esc(r.label)}`;
      return l;
    }));
    if (!rows.length) ticks.innerHTML = `<span class="note">no live chairs on ${esc(arc || "this arc")}</span>`;
    paintFeed();
  }
  const setMembers = (list) => { members = list; paintTicks(); paintSend(); activity?.setMembers(members.slice()); };
  async function load() {
    const id = ++loadId; arc = room.arc;
    if (!arc) return;
    try {
      const r = await api.get(`/api/huddle?arc=${encodeURIComponent(arc)}`);
      if (id !== loadId) return;
      clearError(host);
      events = (r.events || []).slice(); tickSig = "";
      setMembers(r.members || []);
    } catch (e) { if (id === loadId) showError(host, e, "huddle unreadable"); }
  }
  ticks.addEventListener("change", async () => {
    // A member with no tick row (a vacant seat) rides along; the daemon drops a stored name whose seat is gone and refuses a new tick that is no seat (oc#206), so a save carries no dead ID.
    const shown = new Set([...ticks.querySelectorAll("input")].map((i) => i.value)), before = members;
    const want = [...members.filter((m) => !shown.has(m)), ...[...ticks.querySelectorAll("input:checked")].map((i) => i.value)];
    try {
      const out = await api.post("/api/huddle", {arc, members: want});
      if (!Array.isArray(out?.members)) throw new Error("the daemon said OK but its answer has no members; the tick was not saved");
      clearError(host); setMembers(out.members);
    } catch (e) { showError(host, e, "huddle members not saved"); setMembers(before); }
  });
  async function send() {
    const text = msgEl.value.trim();
    if (sending || !text || !canSend()) return;
    sending = true; paintSend(); note("sending…");
    try {
      if (xticked.size) {
        // One message to the Steward OC, the ticked chairs and each ticked room's OC. The rows are the answer: a 200 alone says
        // nothing about any room, so a room is only ever shown in the state its own row carries.
        const out = await api.post("/api/huddle/cross", {body: text, rooms: [...xticked]});
        if (!Array.isArray(out?.rooms) || !out.id) throw new Error("the daemon said OK but its answer has no room rows; do not assume any room got it");
        msgEl.value = "";
        note(partialsText(out.rooms, opts.rooms?.() || []), out.rooms.some((r) => r.state !== "queued"));
        loadThreads();
        return;
      }
      const out = await api.post("/api/say", {chair: "huddle", arc, body: text});
      if (!out || out.seq == null) throw new Error("the daemon said OK but its answer has no seq; do not assume the huddle got it");
      msgEl.value = ""; note(`say #${out.seq} → ${[].concat(out.to || []).join(", ")}`);
    } catch (e) { note(`NOT SENT: ${e.message}`, true); }
    finally { sending = false; paintSend(); }
  }
  sendBtn.addEventListener("click", send);
  msgEl.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } });
  room.on("append", (ev) => { if (ev.meta?.huddle && ev.arc === arc) add(ev); });
  // A reply is a letter that opens with the daemon's marker; the daemon decides whose it is, so only a re-read follows it.
  room.on("append", (ev) => { if (ev.meta?.via === "switchboard" && /^\[huddle h-/.test(ev.body || "")) soonThreads(); });
  room.on("steward-rooms", paintRooms);      // index.html's own rooms list, after it has set the current room and the active rooms
  room.on("roster", paintTicks);
  // setArc emits only "arc", so the switch is followed there too, or send() would post to the old arc's chairs. The old
  // arc's members and feed go first, so nothing of theirs can be ticked onto or sent to the new arc before load() answers.
  const followArc = () => { if (room.arc === arc) return false; arc = room.arc; events = []; xticked.clear(); xsig = ""; setMembers([]); paintRooms(); mountActivity(); load(); return true; };
  room.on("arc", followArc);
  room.on("state", () => { if (!followArc()) paintTicks(); paintRooms(); });
  // Another window's tick: the daemon publishes every saved list, so this one never posts a stale one over it.
  room.on("huddle", (m) => { if (m?.arc === arc && Array.isArray(m.members)) setMembers(m.members); });
  room.on("reset", load);

  // The lane is mounted lazily so this tab still works, and says so, while that file is absent or fails.
  // It is bound to one arc, so an arc switch remounts it.
  function mountActivity() {
    activity?.destroy(); activity = null; activityEl.replaceChildren();
    import("/web/panels/huddle-activity.js").then((m) => { activity = m.mountHuddleActivity(activityEl, {arc, members: members.slice(), seat}); })
      .catch((e) => { activityEl.innerHTML = `<div class="empty">activity lane unavailable: ${esc(e.message)}</div>`; });
  }
  paintSend(); paintRooms(); mountActivity(); load();
  return {title: "Huddle", destroy() { activity?.destroy(); clearTimeout(xtimer); }, reload() { load(); loadThreads(); }};
}
