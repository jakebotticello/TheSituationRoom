// Active Rooms (orch#140 S1): the Steward window's left pane, one card per room that is up, in place of the Roster. The views are pure
// (the GET /api/rooms list in, escaped HTML out) so node can test them; index.html mounts them. A card opens that room's cockpit in
// the Steward window's centre (S2 narrows it to the OC pane once the brief names the OC).
import {themedSrc} from "./theme_frame.js";

const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));

// The same filter as the room picker: a room that is up (the Steward's own room is this one), hidden ones only when asked for.
export const activeRooms = (rooms, currentId, showHidden = false) =>
  (rooms || []).filter((r) => r.id !== currentId && r.status?.up && (!r.hidden || showHidden));

// The masthead room picker's rows: the current room always, other rooms by the same filter, and never the Steward (owner room:632003:
// it is reached from the side menu). The Steward window has no picker at all, so its rows are none and the page hides the select.
export const pickerRooms = (rooms, currentId, showHidden = false) => currentId === "steward" ? [] :
  (rooms || []).filter((r) => r.id !== "steward" && (r.id === currentId || (r.status?.up && (!r.hidden || showHidden))));

// The Steward window's own palette (orch#158): room.css keys on <html data-window="steward">. Set for the Steward room's identity, cleared
// for every other, so a window that moves to another room never keeps it.
export function setWindowPalette(root, currentId) {
  if (currentId === "steward") root.dataset.window = "steward"; else delete root.dataset.window;
}

// A registered room's origin, only from a whole-number port: what a card navigates the window to and what the OC overlay frames.
export const roomOrigin = (room) => Number.isInteger(room?.port) && room.port > 0 && room.port < 65536 ? `http://127.0.0.1:${room.port}` : null;

// One row per room: the card (opens the room's window) and, beside it rather than inside it (a button never holds a button), Open OC.
export function cardHtml(room) {
  const name = room.display_name || room.id;
  return `<div class="room-card-row"><button type="button" class="room-card" data-room="${esc(room.id)}" aria-label="Open ${esc(name)}">`
    + `<span class="room-card-name">${esc(name)}</span>`
    + `<span class="room-card-arc">${esc(room.arc || room.id)}</span>`
    + `<span class="room-card-foot"><span class="room-card-up">up</span>`
    + `${room.hidden ? '<span class="room-card-hidden">hidden</span>' : ""}</span></button>`
    + `<button type="button" class="room-card-oc" data-open-oc="${esc(room.id)}" aria-label="Open ${esc(name)} OC">Open OC</button></div>`;
}

export function listHtml(rooms, currentId, showHidden = false) {
  const shown = activeRooms(rooms, currentId, showHidden);
  const body = shown.length ? `<div class="room-cards">${shown.map(cardHtml).join("")}</div>`
    : `<p class="note">No other room is up.</p>`;
  return `<div class="overview-head"><div><strong>Steward</strong><h2>Active Rooms</h2></div><span class="note">${shown.length}</span></div>`
    + `<div class="team-scroll">${body}</div>`;
}

// Open OC (orch#159): the room's own page, framed, with ?agent=<pane>&embed=1. That page opens its own agent modal (Activity + Conversation,
// Screen) on its own origin, token and stream; the Steward passes only the origin and the pane. `oc` ({chair, pane}, from POST /api/steward/oc):
// the pane is the OC's one live session, because a chair name can match several rows. Without a pane or an origin there is no frame at all,
// and `note` says why, so a room page that ignored ?agent= is never what a failed Open OC shows.
export function frameHtml(room, oc = null, note = "") {
  const name = room.display_name || room.id;
  const origin = roomOrigin(room);
  const ok = origin && oc?.chair && oc?.pane;
  const bar = `<div class="room-frame-bar"><button type="button" class="quiet" data-room-back aria-label="Close">×</button>`
    + `<strong>${esc(name)}</strong>${ok ? `<span class="note">OC · ${esc(oc.chair)}</span>` : ""}`
    + `${ok ? "" : `<span class="note" data-oc-note>OC unavailable${note ? ` (${esc(note)})` : ""}</span>`}</div>`;
  return bar + (ok ? `<iframe class="room-frame" title="${esc(name)} OC" src="${esc(`${origin}/?agent=${encodeURIComponent(oc.pane)}&embed=1`)}"></iframe>` : "");
}

// The Steward card (orch#217): in the Steward window it takes the Build Board's ribbon slot, one button per Steward page card. Each opens the
// switchboard's own /steward page framed with ?card=<id>, so the page's views and /api/steward/* calls run unchanged on the switchboard's
// origin, which is the only one its machine routes accept. This module holds no copy of them. steward.html's card ids pin this list.
export const STEWARD_CARDS = [["steward-seat", "Steward Seat"], ["steward-restart", "Restart the Steward"], ["steward-settings", "Steward Settings"], ["settings-card", "Switchboard Flags"],
                              ["agent-card", "Steward Agent"], ["rooms-card", "Rooms"], ["telegram-queue", "Telegram Queue"]];
export const stewardCardsHtml = () => `<span class="telemetry-heading"><span class="telemetry-kicker">Stew Commands</span></span>`
  + `<span class="steward-card-buttons">${STEWARD_CARDS.map(([id, label]) => `<button type="button" data-steward-card="${id}">${esc(label)}</button>`).join("")}</span>`;

// The switchboard's origin comes from GET /api/rooms ("steward"); only a loopback origin with a whole port is framed.
// A restart in flight outlives this page: the cockpit reloads itself on the Steward's new boot, so the frame reports the submitted op and
// the cockpit keeps it in sessionStorage under RESTART_KEY, then reopens the restart card on it after the reload. Only plain ids count.
export const RESTART_KEY = "steward.restart";
const plainId = (id) => typeof id === "string" && /^[\w.-]{1,64}$/.test(id);
export const restartOp = (value) => plainId(value?.op_id) && plainId(value?.old_boot_id) ? {op_id: value.op_id, old_boot_id: value.old_boot_id} : null;
// A message from the framed page: "restart-op" keeps the op, "restart-done" for that same op marks it done. A done op stays until the owner
// dismisses the result (dismissRestartResult): the verdict and the cockpit's boot reload race, and a reload that came after the verdict must
// still reopen it. Anything else changes nothing.
export function restartMessage(storage, data) {
  const op = restartOp(data?.op);
  if (data?.steward === "restart-op" && op) storage.setItem(RESTART_KEY, JSON.stringify(op));
  else if (data?.steward === "restart-done" && pendingRestartOp(storage)?.op_id === data.op_id) storage.setItem(RESTART_KEY, JSON.stringify({...pendingRestartOp(storage), done: true}));
}
export function dismissRestartResult(storage) { try { if (JSON.parse(storage.getItem(RESTART_KEY))?.done === true) storage.removeItem(RESTART_KEY); } catch (_) { /* unreadable: the next pending read says none */ } }
export function pendingRestartOp(storage) { try { return restartOp(JSON.parse(storage.getItem(RESTART_KEY))); } catch (_) { return null; } }

export function stewardCardFrameHtml(origin, id, op = null, appearance = null, parentOrigin = null) {
  const label = STEWARD_CARDS.find(([card]) => card === id)?.[1];
  const bar = `<div class="room-frame-bar"><button type="button" class="quiet" data-room-back aria-label="Close">×</button><strong>${esc(label || id)}</strong>`;
  if (!label || !/^http:\/\/127\.0\.0\.1:[0-9]{1,5}\/?$/.test(origin || ""))
    return bar + `<span class="note" data-steward-card-note>The Steward page's address is unreadable.</span></div>`;
  const src = `${origin.replace(/\/$/, "")}/steward?card=${encodeURIComponent(id)}${id === "steward-restart" && restartOp(op) ? `&op=${encodeURIComponent(op.op_id)}&old=${encodeURIComponent(op.old_boot_id)}` : ""}`;
  return bar + `</div><iframe class="room-frame" title="${esc(label)}" src="${esc(appearance && parentOrigin ? themedSrc(src, appearance, parentOrigin) : src)}"></iframe>`;
}

// The bar while the OC is being asked for: no frame yet, so nothing loads twice.
export function openingHtml(room) {
  return `<div class="room-frame-bar"><button type="button" class="quiet" data-room-back aria-label="Close">×</button>`
    + `<strong>${esc(room.display_name || room.id)}</strong><span class="note">opening…</span></div>`;
}

// The Steward window's right pane (orch#161): the owner's terminal, a frame of the page the SAME daemon serves under the localhost name, which is a
// different origin from this 127.0.0.1 cockpit, so nothing here can read it or reach its token. Only a whole port number is followed.
export const terminalHtml = (port) => /^[0-9]{1,5}$/.test(String(port))
  ? `<iframe class="terminal-frame" title="Terminal" src="http://localhost:${port}/terminal" allow="clipboard-read; clipboard-write"></iframe>`
  : `<p class="note">The terminal address is unreadable.</p>`;
