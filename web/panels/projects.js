// Projects: the Steward's own page inside this console (P21-67 D). Rooms are created, configured, started, stopped and
// unregistered by the machine-level Steward, never by a room, so this panel only frames its page; the Steward origin comes
// from this room's GET /api/rooms, never a literal. The page's requests carry its own origin, so the Steward's machine gate is unchanged.
import {esc, room} from "/web/room.js";

// One page of the Steward framed in a panel: `path` is the page under the Steward origin ("" is its Projects page at the root).
export function frameSteward(body, title, path = "") {
  body.innerHTML = `<div class="projects-frame"><p class="note" data-status>Loading the Steward's ${esc(title)} page…</p></div>`;
  const host = body.firstElementChild, status = host.querySelector("[data-status]");
  let shown = "";
  function paint(out) {
    if (!out?.steward) return;
    const src = path && out.steward.startsWith("http") ? out.steward.replace(/\/?$/, "/") + path : out.steward;
    if (src === shown) return;
    shown = src;
    host.innerHTML = `<iframe class="projects-iframe" title="${esc(title)}" src="${esc(src)}"></iframe>`;
  }
  const onRooms = (event) => paint(event.detail);
  const onError = (event) => { if (!shown) status.textContent = `The Steward's address is unreadable: ${event.detail.message}`; };
  room.addEventListener("rooms", onRooms);
  room.addEventListener("rooms-error", onError);
  if (room.rooms) paint(room.rooms); else room.refetchRooms().catch(() => {});
  return {title, dispose() {
    room.removeEventListener("rooms", onRooms);
    room.removeEventListener("rooms-error", onError);
  }};
}

export const mount = (body) => frameSteward(body, "Projects");
