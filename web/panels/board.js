// panels/board.js — §5.4 THE BOARD, one render. built / tobuild / deferred / skipped, one owner per line,
// the denominator on the first line, ASCII `·` bullets by construction, never markdown `-`.
// Input is board.py's own shape ({items:[{id, section, lede, summary, added, moved, home, trigger, reason}]}),
// either one board or a map of several (one per session); each board's `instance` is the owner.
import {room, esc, showError, errorLabel, clearError, FIX_Q} from "/web/room.js";

export const SECTIONS = [["built", "BUILT"], ["tobuild", "TO BUILD"], ["deferred", "DEFERRED"], ["skipped", "SKIPPED"]];

// Find every board.py-shaped board inside whatever /api/state.board is.
function boards(b) {
  if (!b || typeof b !== "object") return [];
  if (Array.isArray(b.items)) return [b];
  if (Array.isArray(b.boards)) return b.boards.filter((x) => x && Array.isArray(x.items));   // the daemon: {dir, error, sections, boards[]}
  if (Array.isArray(b)) return b.filter((x) => x && Array.isArray(x.items));
  return Object.values(b).filter((x) => x && Array.isArray(x.items));
}
export function summary(b, arc = "") {
  let list = boards(b);
  if (arc) list = list.filter((bd) => bd.arc === arc);
  const rows = list.flatMap((bd) => bd.items.map((it) => Object.assign({_owner: bd.instance || bd.seat || ""}, it)));
  return {
    list, rows,
    built: rows.filter((r) => r.section === "built").length,
    open: rows.filter((r) => r.section === "tobuild").length,
    deferred: rows.filter((r) => r.section === "deferred").length,
    skipped: rows.filter((r) => r.section === "skipped").length,
    error: b && typeof b === "object" ? b.error : null,
  };
}
function line(row, owner) {
  const own = row.owner || owner || "—";
  let s = `· ${esc(row.lede)}`;
  if (row.summary) s += ` — ${esc(row.summary)}`;
  s += ` <span class="own">[${esc(own)}]</span>`;
  if (row.section === "deferred") s += `\n<span class="why">home: ${esc(row.home || "?")} · trigger: ${esc(row.trigger || "?")}</span>`;
  if (row.section === "skipped") s += `\n<span class="why">why: ${esc(row.reason || "?")}</span>`;
  return s;
}
export function render(b, arc = "") {
  const all = boards(b), snap = summary(b, arc), {list, rows, built, open} = snap;
  let candidates = all;
  if (!candidates.length) return `<div class="empty">no board (state.board is empty or not board.py-shaped)</div>`;
  if (arc) {
    if (!list.length) return `<div class="empty">no board on ${esc(arc)} — ${candidates.length} board${candidates.length === 1 ? "" : "s"} exist on other arcs</div>`;
  }
  const total = Math.max(1, built + open + snap.deferred + snap.skipped);
  const seg = (kind, n, label) => `<span class="${kind}" style="width:${n / total * 100}%" title="${n} ${label}"></span>`;
  const denom = `<div class="board-meter"><div class="board-numbers"><strong>${built}</strong><span>built</span><strong>${open}</strong><span>to build</span><strong>${snap.deferred}</strong><span>deferred</span></div>
    <div class="board-bar">${seg("built", built, "built")}${seg("open", open, "to build")}${seg("deferred", snap.deferred, "deferred")}${seg("skipped", snap.skipped, "skipped")}</div></div>`;
  return denom + SECTIONS.map(([key, title]) => {
    const rs = rows.filter((r) => r.section === key);
    return `<div class="h">${title} · ${rs.length}</div>` + (rs.length ? rs.map((r) => line(r, r._owner)).join("\n") : `<span class="own">· (none)</span>`);
  }).join("\n");
}

export function mount(body) {
  body.innerHTML = `<div class="scroll"><div class="board"></div></div>`;
  const out = body.querySelector(".board");
  let last = null;
  // Every session on the box writes a board. Scope to the arc the cockpit is looking at, so the
  // denominator is this room's work and not thirteen unrelated sessions added together.
  const take = (b) => {
    last = b; clearError(body);
    const caveat = b && b.error ? `<div class="board-caveat" title="${esc(String(b.error))}">△ ${esc(String(b.error))}</div>` : "";
    out.innerHTML = caveat + render(b, room.arc || "");
  };
  room.on("state", (s) => take(s.board));
  room.on("board", take);
  room.on("arc", () => { if (last) take(last); });
  room.on("reset", () => { out.innerHTML = ""; showError(body, new Error("daemon restarted: waiting for the board"), "stale"); });
  room.on("error", (e) => showError(body, e, errorLabel(e, "board unreadable")));
  return {title: "Board", pop: "/web/board.html" + FIX_Q};
}
