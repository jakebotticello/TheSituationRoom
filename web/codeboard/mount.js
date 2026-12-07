// web/codeboard/mount.js — the page's side of the Code Map workspace (P52-14). It loads the built bundle on first mount and
// gives it the host it asks for (codeboard/src/app/host.ts). The bundle never reads the room token: `send` adds it here.
import {room, token, showError} from "/web/room.js";
import {seatsOf} from "/web/panels/tiles.js";

const BUNDLE = "/web/codeboard/assets/codeboard.js";

// redirect: "error": a redirect rejects the fetch, so X-Room-Token never travels to another origin (as room.js sendPost).
const send = (path, init) => fetch(path, {...init, headers: {...init.headers, "X-Room-Token": token()}, redirect: "error"});

// Who a board question may go to: the arc's room chairs with someone in them. A relay row is not a chair the room asks.
const chairs = () => seatsOf(room.chairsOn(room.arc), room.arc).filter((r) => r.origin === "room")
  .map((r) => ({id: r.chair, label: r.display_name || r.seat_label || r.chair}));

// The room logs each board write as a system event naming the board and its version (room/codeboard_store.py); the bundle
// reloads on those. Presence is never logged, so no activity event comes from here.
function watch(listener) {
  const heard = ({detail: ev}) => {
    if (ev.arc === room.arc && String(ev.meta?.event || "").startsWith("codeboard_") && ev.meta.boardId)
      listener({type: "board", boardId: ev.meta.boardId, version: ev.meta.version});
  };
  room.addEventListener("append", heard);
  return () => room.removeEventListener("append", heard);
}

// The bundle is imported on demand: a static import of a missing or broken build would stop every module on the page.
export function mount(body, {load = () => import(BUNDLE)} = {}) {
  let workspace = null, active = false, disposed = false;
  load().then((bundle) => {
    if (disposed) return;
    workspace = bundle.mount(body, {context: () => ({arc: room.arc || "", events: room}), send, chairs, watch});
    workspace.setActive(active);
  }).catch((e) => { if (!disposed) showError(body, e, "the Code Map workspace did not load"); });
  return {
    setActive(on) { active = on; workspace?.setActive(on); },
    dispose() { disposed = true; workspace?.dispose(); },
  };
}
