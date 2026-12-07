// panels/tests.js — THE TEST BOARD. Every test suite, one line each, green or red on its LAST run.
// Rows are the files room.testrun and web/tools/testboard.mjs write, selected from /api/state.tests_by_arc
// for the current arc (the legacy /api/state.tests still serves the room's own arc). Sections: room, web.
// The label is the file stem (`bridge`, `spawn`), never a docstring. A row the daemon could not read
// arrives with `error` and shows RED with its reason: a suite must never vanish from the board.
import {room, esc, ageLabel, fmtDateTime, showError, errorLabel, clearError, FIX_Q} from "/web/room.js";

const SECTIONS = ["room", "web"];
const ABSENT = Symbol("no state.tests");   // an older daemon: say so, never show it as "no results"

export function mount(body) {
  body.innerHTML = `<div class="toolbar"><span class="note" data-sum></span></div><div class="scroll tests"></div>`;
  const list = body.querySelector(".tests"), sum = body.querySelector("[data-sum]");
  let snapshot = null;
  const ownArc = () => snapshot?.room_arc;

  function selectedRows() {
    if (snapshot == null) return null;
    if (room.arc === ownArc()) return snapshot.tests === undefined ? ABSENT : snapshot.tests;
    if (!snapshot.tests_by_arc || typeof snapshot.tests_by_arc !== "object") return ABSENT;
    return snapshot.tests_by_arc[room.arc] ?? [];
  }

  function paint() {
    const arc = room.arc || "";
    const rows = selectedRows();
    if (rows == null) { clearError(body); sum.textContent = ""; list.innerHTML = `<div class="empty">waiting for the room…</div>`; return; }
    if (rows === ABSENT) {
      clearError(body);
      list.innerHTML = `<div class="empty">the daemon does not serve the test board for ${esc(arc)} yet</div>`;
      sum.textContent = ""; return;
    }
    if (!Array.isArray(rows)) {
      showError(body, new Error("state.tests is not a list — the daemon's test board shape changed"), "test board unreadable");
      return;
    }
    clearError(body);
    if (!rows.length) {
      list.innerHTML = arc === ownArc()
        ? `<div class="empty">no test results yet — run <code>python -m room.testrun</code></div>`
        : `<div class="empty">No test runs on ${esc(arc)}</div>`;
      sum.textContent = ""; return;
    }
    const now = Date.now();
    const bySection = new Map(SECTIONS.map((s) => [s, []]));
    for (const r of rows) {
      const sec = r.section || String(r.suite || "").split(".")[0] || "other";
      if (!bySection.has(sec)) bySection.set(sec, []);
      bySection.get(sec).push(r);
    }
    list.innerHTML = [...bySection].filter(([, rs]) => rs.length).map(([sec, rs]) => {
      rs.sort((a, b) => (a.ok === b.ok ? 0 : a.ok ? 1 : -1) || String(a.label || a.suite).localeCompare(String(b.label || b.suite)));
      return `<section class="tsec"><h4>${esc(sec)}</h4>` + rs.map((r) => {
        const ok = r.ok === true && !r.error;
        const ran = Date.parse(r.ran_at || "");
        const age = Number.isNaN(ran) ? "—" : ageLabel((now - ran) / 1000);
        const count = r.error ? esc(r.error) : `${esc(r.passed ?? "?")}/${esc(r.total ?? "?")}`;
        // P10-7: which revision the result is of. `stale` (the daemon's reason) means it is not a clean run of main at its HEAD.
        const rev = r.revision ? ` · <span class="rev">${esc(String(r.revision).slice(0, 8))}${r.dirty ? "+" : ""}</span>` : "";
        const tag = r.stale ? ` · <span class="stale" title="${esc(r.stale)}">stale</span>` : "";
        return `<div class="trow ${ok ? "ok" : "bad"}${r.stale ? " stale-row" : ""}" title="${esc(r.suite || "")}${r.ran_at ? " · ran " + esc(fmtDateTime(r.ran_at)) : ""}${r.stale ? " · stale: " + esc(r.stale) : ""}">`
          + `<span class="dot">${ok ? "🟢" : "🔴"}</span><span class="lbl">${esc(r.label || r.suite || "?")}</span>`
          + `<span class="cnt">${count}</span><span class="age">${age}${rev}${tag}</span></div>`;
      }).join("") + `</section>`;
    }).join("");
    const red = rows.filter((r) => !(r.ok === true && !r.error)).length, stale = rows.filter((r) => r.stale).length;
    sum.className = "note " + (red ? "bad" : "ok");
    sum.textContent = `${rows.length} suites · ${red ? red + " red" : "all green"}${stale ? " · " + stale + " stale" : ""}`;
  }
  room.on("state", (s) => { snapshot = s; paint(); });
  room.on("tests", () => { if (room.arc === ownArc()) paint(); });
  room.on("arc", paint);
  room.on("reset", () => { snapshot = null; paint(); });
  room.on("error", (e) => showError(body, e, errorLabel(e)));
  const tick = () => { const rows = selectedRows(); if (Array.isArray(rows) && rows.length) paint(); };
  setInterval(() => room.whenFree(tick), 30000);   // ages tick
  paint();
  return {title: "Tests", pop: "/web/tests.html" + FIX_Q};
}
