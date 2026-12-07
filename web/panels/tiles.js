// Cockpit v2 left rail: one card per ROLE, with that role's seats as compact tabs. The selected seat's
// transcript/feed fills the card; ↗ opens its full shoulder-surf and message box.
import {room, esc, store, FIX_Q, fmtTime} from "/web/room.js";
import * as chairPanel from "/web/panels/chair.js";
import {handoffLabel, mergeRows} from "/web/panels/roster.js";
import {rowKey as keyOf} from "/web/panel.js";
import {contextView, meterHtml} from "/web/panels/context-view.mjs";

const ROLE_ORDER = ["ENG", "REV", "QCA", "OC", "CC", "CX"];
const ROLE_COLOR = {OC: "#8fb8ff", ENG: "#5b9cff", REV: "#9ab5d8", QCA: "#c6d7ee", CC: "#5b9cff", CX: "#9ab5d8"};
// This workspace's own swatch, else room.toml's [roles.<ROLE>] color (Settings > Roles, oc#40 slice 2), else the default.
export const roleColor = (ws, role) => (ws.colors || {})[role] || room.state?.config?.roles?.[role]?.color
  || ROLE_COLOR[role] || "#87a7ce";
// A chair survives handoffs; a session does not. Keep selection on the logical room identity, then
// resolve that identity to the current session whenever the roster repaints.
// Rows should carry arc. During the brief pre-state edge where they do not, the viewer's active arc
// is a display/pin fallback only. Resolution of a live occupant must require the row's own arc so an
// arc-less relay twin cannot impersonate the room chair.
export const chairIdentity = (row) => row ? {arc: row.arc || room.arc || "", chair: row.chair || row.instance || ""} : null;
export const chairKey = (row) => { const id = chairIdentity(row); return `${id?.arc || ""}\u0001${id?.chair || ""}`; };
export const matchesChairIdentity = (row, identity) => !!(row?.arc && identity?.arc
  && row.arc === identity.arc && (row.chair || row.instance || "") === identity.chair);

export function seatView(row) {
  const id = row.instance || row.chair || "unknown seat", state = row.activity || row.state || row.status || "unknown";
  let stateText = state;
  if (state === "idle" && row.last_active_at) {
    const at = fmtTime(row.last_active_at);
    if (at !== "—") stateText = `idle since ${at}`;
  }
  const handoff = handoffLabel(row);
  if (handoff) stateText += ` · ${handoff}`;
  return {id, state, stateText, role: row.label || row.role || row.seat || id, task: row.task?.text || "No current task"};
}

const hasOccupant = (row) => {
  const state = row.activity || row.state || row.status || "unknown";
  return row.presence !== "vacant" && !["vacant", "stopped", "retired", "detached", "handing-off"].includes(state);
};

export function isInRoom(row) {
  // Older daemons conflated `walk = false` with "test chair". A role holder (oc, occ) is a real seat even when
  // retired from the current walk denominator; only the role-less c1/x1 probes stay hidden by that reason.
  const hidden = row.hidden && !(row.hidden_why === "a test chair" && row.role);
  return !hidden && hasOccupant(row);
}

export function seatsOf(roster, arc, exclude, showAll = false) {
  const rows = mergeRows(roster).filter((r) => r.instance && (r.role || r.seat)
    && (r.declared || r.origin === "room" || r.presence === "relay")
    && (!arc || r.arc === arc) && !(exclude && r.session_id === exclude)
    // "Show all" may reveal a hidden current occupant, but it must never resurrect a vacant or
    // removed chair. A handoff successor will arrive as the same logical chair on a later repaint.
    && hasOccupant(r) && (showAll || isInRoom(r)));
  const rank = (role) => { const i = ROLE_ORDER.indexOf(role); return i < 0 ? 99 : i; };
  return rows.sort((a, b) => rank(a.role || a.seat) - rank(b.role || b.seat)
    || (a.role || a.seat).localeCompare(b.role || b.seat) || a.instance.localeCompare(b.instance));
}

export function mount(container, ctx) {
  const cards = new Map(), favs = () => store.get("role.favs", []);
  const controls = document.createElement("div");
  controls.className = "tiles-control";
  controls.innerHTML = `<span data-hidden-count></span><button class="quiet" type="button" data-show-all></button>`;
  controls.querySelector("[data-show-all]").addEventListener("click", () => {
    ctx.ws.tiles.showAll = !ctx.ws.tiles.showAll; ctx.save(); paint();
  });

  function paintColor(el, role) {
    const c = roleColor(ctx.ws, role);
    el.style.setProperty("--role", c);
    document.documentElement.style.setProperty(`--role-${role}`, c);
  }
  function paintFavs() {
    let dl = document.getElementById("role-favs");
    if (!dl) { dl = document.createElement("datalist"); dl.id = "role-favs"; document.body.appendChild(dl); }
    dl.innerHTML = [...new Set([...favs(), ...Object.values(ROLE_COLOR)])].map((c) => `<option value="${esc(c)}">`).join("");
  }
  function card(role) {
    const el = document.createElement("section");
    el.className = "panel tile"; el.dataset.panel = "role:" + role; el.dataset.role = role;
    el.setAttribute("aria-label", `${role} role seats`);
    el.innerHTML = `<header class="tile-head"><span class="role-id"><span class="role-label">role</span><h2>${esc(role)}</h2></span>
      <span class="spacer"></span><span class="tile-tools"><input type="color" class="swatch" aria-label="${esc(role)} colour"
        title="${esc(role)} colour (saved per workspace)" list="role-favs"><a class="pop" target="_blank"
        aria-label="open selected ${esc(role)} seat" title="open this seat's full shoulder-surf">↗</a></span>
      <span class="seat-tabs" role="tablist" aria-label="${esc(role)} seats"></span></header><div class="body"></div>`;
    const sw = el.querySelector(".swatch");
    sw.value = roleColor(ctx.ws, role);
    sw.addEventListener("input", () => { ctx.ws.colors[role] = sw.value; paintColor(el, role); ctx.save(); });
    sw.addEventListener("change", () => { store.set("role.favs", [sw.value, ...favs().filter((c) => c !== sw.value)].slice(0, 8)); paintFavs(); });
    const info = chairPanel.mount(el.querySelector(".body"), {compact: true, chair: "", events: ""});
    const out = {el, info, role, rows: [], key: "", paneKey: ""};
    el.querySelector(".seat-tabs").addEventListener("click", (e) => {
      const b = e.target.closest("[data-seat-key]");
      if (!b) return;
      ctx.ws.tiles.pick[role] = b.dataset.seatKey; ctx.save(); select(out);
    });
    paintColor(el, role);
    return out;
  }
  function select(t) {
    const wanted = ctx.ws.tiles.pick[t.role];
    const row = t.rows.find((r) => chairKey(r) === wanted) || t.rows[0];
    if (!row) return;
    const key = chairKey(row), paneKey = keyOf(row), view = seatView(row);
    ctx.ws.tiles.pick[t.role] = key;
    t.el.dataset.state = view.state; t.el.dataset.seat = row.instance;
    t.el.querySelectorAll("[data-seat-key]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.seatKey === key)));
    t.key = key;
    if (t.paneKey !== paneKey) { t.paneKey = paneKey; t.info.setChair(paneKey, row.instance); }
    t.el.querySelector("a.pop").href = `/web/chair.html?chair=${encodeURIComponent(paneKey)}&label=${encodeURIComponent(row.instance)}${FIX_Q ? "&fixtures=1" : ""}`;
  }
  function paintTabs(t) {
    t.el.querySelector(".seat-tabs").innerHTML = t.rows.map((row) => {
      const v = seatView(row), c = contextView(row), key = chairKey(row);
      return `<button type="button" class="seat-tab" role="tab" data-seat-key="${esc(key)}" title="${esc(v.id + " · " + v.stateText + " · " + v.task)}">
        <span class="dot ${esc(v.state)}"></span><strong>${esc(v.id)}</strong><small class="tab-state ${esc(v.state)}">${esc(v.stateText)}</small><span class="tab-task">${esc(v.task)}</span>
        ${meterHtml(c, {unit: "headroom", unknown: "context unknown"})}</button>`;
    }).join("");
    select(t);
  }
  // G97: paint() runs on every roster push and state refetch. A pass whose rendered inputs are the same as the last one's does nothing:
  // rebuilding every tab and re-reading the container's height after those writes forced a layout each time (Steward trace 11-5:
  // 6.3 s of self time and 16.8 s of native layout in 60 s). A resize, or a changed set of role cards, still re-measures.
  let lastSig = "", lastRoles = null;
  function paint(force = false) {
    force = force === true;                                   // room.on hands its payload as the first argument
    const all = seatsOf(room.state?.roster || [], ctx.arc(), ctx.exclude(), true);
    const seats = seatsOf(room.state?.roster || [], ctx.arc(), ctx.exclude(), !!ctx.ws.tiles.showAll);
    const hidden = all.length - seats.length;
    const sig = JSON.stringify([ctx.arc(), ctx.exclude(), !!ctx.ws.tiles.showAll, hidden,
      seats.map((row) => { const role = row.role || row.seat || "OTHER";
        return [chairKey(row), keyOf(row), row.instance, role, roleColor(ctx.ws, role), seatView(row), contextView(row)]; }),
      [...new Set(seats.map((row) => row.role || row.seat || "OTHER"))].map((role) => ctx.ws.tiles.pick[role] || "")]);
    if (!force && sig === lastSig) return;
    lastSig = sig;
    controls.querySelector("[data-hidden-count]").textContent = hidden ? `${hidden} inactive hidden` : "";
    controls.querySelector("[data-show-all]").textContent = ctx.ws.tiles.showAll ? "hide inactive" : "show all";
    controls.querySelector("[data-show-all]").hidden = !hidden && !ctx.ws.tiles.showAll;
    const groups = new Map();
    for (const row of seats) {
      const role = row.role || row.seat || "OTHER";
      if (!groups.has(role)) groups.set(role, []);
      groups.get(role).push(row);
    }
    for (const [role, t] of cards) if (!groups.has(role)) { t.info.stop(); t.el.remove(); cards.delete(role); }
    const roles = [...groups.keys()];
    for (const role of roles) {
      const t = cards.get(role) || (cards.set(role, card(role)), cards.get(role));
      t.rows = groups.get(role); paintColor(t.el, role); paintTabs(t);
    }
    const rolesKey = roles.join("\u0001") + (roles.length ? "" : "\u0002" + ctx.arc());
    if (force || rolesKey !== lastRoles) {                    // the card set, or the window size, moved: re-measure and re-attach
      lastRoles = rolesKey;
      const cardRows = Math.ceil(roles.length / 2), available = container.clientHeight - 25 - Math.max(0, cardRows - 1) * 16;
      container.classList.toggle("short-cards", !!cardRows && available / cardRows <= 90);
      container.replaceChildren(controls, ...roles.map((role) => cards.get(role).el));
      if (!roles.length) {
        const d = document.createElement("div"); d.className = "empty";
        d.textContent = `no active seats on ${ctx.arc() || "any arc"} besides the center`;
        container.appendChild(d);
      }
    }
  }
  paintFavs(); room.on("state", () => paint()); room.on("roster", () => paint()); addEventListener("resize", () => paint(true));
  return {title: "Roles", paint};
}
