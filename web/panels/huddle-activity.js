// panels/huddle-activity.js — the Huddle's left lane (oc g162, room:147002). The ticked chairs' live activity, merged
// by time, each line striped with its chair's seat colour. It reads each chair's transcript the way chair.js does
// (GET /api/chair/<chair>/transcript, opened at the tail) and draws only what chair.js would put in its Activity lane.
// A chair with no transcript (a Codex chair, or one the daemon can't map) gets one line saying so.
//
//   mountHuddleActivity(el, {arc, members, seat}) -> {setMembers(chairs), destroy()}
//
// `el` is the scrolling container huddle.js owns; this file draws only inside it. huddle.js owns the ticks and calls
// setMembers(chairIds) on every change (oc room:147058). seat(chair) -> {label, color} is huddle.js's seatOf, so a
// line names and colours its chair as the tick row and the bubbles do.
import {room, api, esc, chairColor} from "/web/room.js";
import {followTail} from "/web/panel.js";
import {renderLine, transcriptLane} from "/web/panels/chair.js";

const POLL_MS = 2000;
const TAIL = 200;       // how far back a chair's lane opens, as chair.js
const MAX_LINES = 600;  // the merged lane keeps the newest this many

// A transcript line's time in ms: the daemon's `ts` or the vendor's `timestamp`. None: now, so it lands at the end.
export function lineTime(raw) {
  let ln = raw;
  if (typeof raw === "string") try { ln = JSON.parse(raw); } catch (_) { return Date.now(); }
  const t = Date.parse(ln?.ts || ln?.timestamp || "");
  return Number.isFinite(t) ? t : Date.now();
}

export function mountHuddleActivity(el, {arc, members = [], seat = (chair) => ({label: chair, color: chairColor(chair)})} = {}) {
  const tail = followTail(el);
  const lanes = new Map();      // chair -> {cursor, opened, inflight, done}
  let timer = null;

  // Insert after the last line at or before `t`: a late page from one chair lands among the others by time.
  function place(node, t) {
    node.dataset.t = String(t);
    let after = el.lastElementChild;
    while (after && Number(after.dataset.t) > t) after = after.previousElementSibling;
    after ? after.after(node) : el.prepend(node);
  }
  function add(chair, nodes, t) {
    const empty = el.querySelector(":scope > .empty"); if (empty) empty.remove();
    const {label, color} = seat(chair);
    for (const node of nodes) {
      node.dataset.chair = chair;
      node.style.borderLeft = `3px solid ${color}`;
      node.style.paddingLeft = "6px";
      node.title = label;
      place(node, t);
    }
    while (el.children.length > MAX_LINES) el.firstElementChild.remove();
    tail.added(nodes.length);
  }
  function note(chair, text) {
    const d = document.createElement("div");
    d.className = "ln sys";
    d.innerHTML = `<b>${esc(seat(chair).label)}</b> · ${esc(text)}`;
    add(chair, [d], Date.now());
  }
  function paintEmpty() {
    if (el.querySelector(":scope > :not(.empty)")) return;
    el.innerHTML = `<div class="empty">${lanes.size ? "no activity yet" : "tick chairs to see their activity"}</div>`;
  }

  async function poll(chair) {
    const lane = lanes.get(chair);
    if (!lane || lane.inflight || lane.done) return;
    lane.inflight = true;
    try {
      const r = await api.get(`/api/chair/${encodeURIComponent(chair)}/transcript?since=${lane.cursor}&limit=${TAIL}${arc ? `&arc=${encodeURIComponent(arc)}` : ""}`);
      if (lanes.get(chair) !== lane) return;                    // unticked while the read was out
      if (!lane.opened) {
        lane.opened = true;
        const start = Math.max(0, (r.total || 0) - TAIL);         // open at the tail, as chair.js does
        if (start > (r.cursor || 0)) { lane.cursor = start; lane.inflight = false; return await poll(chair); }
      }
      for (const raw of r.lines || []) {
        if (transcriptLane(raw) !== "activity") continue;
        const nodes = renderLine(raw);
        if (nodes.length) add(chair, nodes, lineTime(raw));
      }
      const before = lane.cursor;
      if (r.cursor != null) lane.cursor = r.cursor;
      if (lane.cursor > before && ((r.total != null && lane.cursor < r.total) || (r.lines || []).length >= TAIL)) {
        lane.inflight = false; return await poll(chair);
      }
    } catch (e) {
      if (lanes.get(chair) !== lane) return;
      lane.done = true;                                         // said once; untick and tick it to read again
      note(chair, `no activity stream: ${String(e.message || e).slice(0, 120)}`);
    } finally { lane.inflight = false; }
  }

  function setMembers(chairs) {
    const want = new Set(chairs || []);
    for (const chair of [...lanes.keys()]) {
      if (want.has(chair)) continue;
      lanes.delete(chair);
      for (const node of el.querySelectorAll(`:scope > [data-chair="${CSS.escape(chair)}"]`)) node.remove();
    }
    for (const chair of want) {
      if (lanes.has(chair)) continue;
      const row = (room.state?.roster || []).find((r) => (r.chair || r.instance) === chair && r.origin === "room");
      const lane = {cursor: 0, opened: false, inflight: false, done: false};
      lanes.set(chair, lane);
      if (row?.vendor === "codex") { lane.done = true; note(chair, "no activity stream: a Codex chair has no transcript"); }
      else poll(chair);
    }
    paintEmpty();
  }

  setMembers(members);
  const tick = () => { for (const chair of lanes.keys()) poll(chair); };   // one function, so a held tick replaces itself
  timer = setInterval(() => room.whenFree(tick), POLL_MS);
  return {
    setMembers,
    destroy() { clearInterval(timer); timer = null; lanes.clear(); el.replaceChildren(); },
  };
}
