// Projects: the Steward's own page inside this console (P21-67 D). Rooms are created, configured, started, stopped and
// unregistered by the machine-level Steward, never by a room, so this panel only frames its page; the Steward origin comes
// from this room's GET /api/rooms, never a literal. The page's requests carry its own origin, so the Steward's machine gate is unchanged.
import {esc, room} from "/web/room.js";
import {cockpitAppearance, followTheme, themedSrc} from "/web/panels/theme_frame.js";

// One page of the Steward framed in a panel: `path` is the page under the Steward origin ("" is its Projects page at the root).
export function frameSteward(body, title, path = "", {active = true} = {}) {
  body.innerHTML = `<div class="projects-frame"><p class="note" data-status>Loading the Steward's ${esc(title)} page…</p></div>`;
  const host = body.firstElementChild, status = host.querySelector("[data-status]");
  let shown = "", stopTheme = null, latest = null, activated = active, disposed = false;
  function render() {
    if (disposed || !activated || !latest) return;
    if (latest.error) {
      if (!shown) status.textContent = `The Steward's address is unreadable: ${latest.error.message}`;
      return;
    }
    paint(latest.out);
  }
  function paint(out) {
    if (!out?.steward) return;
    const src = path && out.steward.startsWith("http") ? out.steward.replace(/\/?$/, "/") + path : out.steward;
    if (src === shown) return;
    shown = src;
    stopTheme?.(); stopTheme = null;
    host.innerHTML = `<iframe class="projects-iframe" title="${esc(title)}" src="${esc(themedSrc(src, cockpitAppearance(document.documentElement)))}"></iframe>`;
    if (/^https?:\/\//i.test(src)) stopTheme = followTheme(host.firstElementChild, new URL(src).origin);   // the page follows later toggles without a reload
  }
  const onRooms = (event) => { latest = {out: event.detail}; render(); };
  const onError = (event) => { latest = {error: event.detail}; render(); };
  room.addEventListener("rooms", onRooms);
  room.addEventListener("rooms-error", onError);
  if (room.rooms) onRooms({detail: room.rooms}); else room.refetchRooms().catch((error) => { if (!disposed) onError({detail: error}); });
  return {title, setActive(value) { if (!disposed && value) { activated = true; render(); } }, dispose() {
    if (disposed) return;
    disposed = true; latest = null;
    stopTheme?.();
    room.removeEventListener("rooms", onRooms);
    room.removeEventListener("rooms-error", onError);
  }};
}

export const mount = (body, opts) => frameSteward(body, "Projects", "", opts);
