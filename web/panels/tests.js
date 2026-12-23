// panels/tests.js — THE TEST BOARD. One card per test suite: Passed, Failed or Unreadable on its LAST run.
// Rows are the files room.testrun and web/tools/testboard.mjs write, selected from /api/state.tests_by_arc
// for the current arc (the legacy /api/state.tests still serves the room's own arc). Sections: Room, Web, then
// any other the daemon sends. The name is the file stem (`bridge`, `spawn`), never a docstring. A row the daemon
// could not read arrives with `error` and reads Unreadable with its reason: a suite must never vanish from the board.
import {api, room, esc, ageLabel, fmtDateTime, showError, errorLabel, clearError, FIX_Q} from "/web/room.js";

export const LABELS = new Map([["room", "Room"], ["web", "Web"]]);
const ABSENT = Symbol("no state.tests");   // an older daemon: say so, never show it as "no results"
const failed = (r) => r.ok !== true || !!r.error;
// The one count of what needs the owner's eye: a red that has not been dismissed. The board's summary, the dashboard's Test Board card and
// the Tests menu badge all use it, so a dismissed result leaves all three together (P54-1, orch#571).
export const needsAttention = (r) => failed(r) && !r.dismissed;
const outcome = (r) => r.error ? "Unreadable" : r.ok === true ? "Passed" : "Failed";
const nameOf = (r) => String(r.label || r.suite || "?");
const stem = (file) => String(file || "").replace(/\.json$/, "");

export function mount(body) {
  body.classList.add("tests-panel");
  body.innerHTML = `<div class="toolbar"><span class="note">Latest result per suite</span><ul class="summary" data-sum></ul></div><div class="scroll tests"></div>`;
  const list = body.querySelector(".tests"), sum = body.querySelector("[data-sum]");
  let snapshot = null;
  const ownArc = () => snapshot?.room_arc;
  // P54-1: Dismiss (with a required reason) and Undo, the owner's alone: POST /api/tests/dismiss. Nothing here runs a test.
  // The one open reason box belongs to the project and the result it was opened on, and posts that arc and sig whatever
  // the board shows by then, so the daemon refuses a newer result instead of dismissing it.
  let form = null;            // {arc, section, file, sig, text, busy, error}
  let held = false;           // a state paint is waiting for focus to leave the reason form
  let want = null;            // data-fk of the control a Board action sends focus to, once a paint has it
  const opened = new Set();   // data-open keys of the disclosures the owner has open

  function selectedRows() {
    if (snapshot == null) return null;
    if (room.arc === ownArc()) return snapshot.tests === undefined ? ABSENT : snapshot.tests;
    if (!snapshot.tests_by_arc || typeof snapshot.tests_by_arc !== "object") return ABSENT;
    return snapshot.tests_by_arc[room.arc] ?? [];
  }

  const formFor = (arc, r) => !!form && form.arc === arc && form.file === r.file;
  // A card with its reason box open stays where it is until the box closes, whatever a push says meanwhile.
  const isDismissed = (arc, r) => !!r.dismissed && !formFor(arc, r);

  function paint() {
    held = false;
    const had = list.contains(document.activeElement) ? document.activeElement : null;
    const caret = had?.matches("[data-why]") ? [had.selectionStart, had.selectionEnd, had.selectionDirection] : null;
    const arc = room.arc || "";
    const rows = selectedRows();
    if (rows == null) { clearError(body); sum.innerHTML = ""; list.innerHTML = `<div class="empty">waiting for the room…</div>`; return; }
    if (rows === ABSENT) {
      clearError(body);
      list.innerHTML = `<div class="empty">the daemon does not serve the test board for ${esc(arc)} yet</div>`;
      sum.innerHTML = ""; return;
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
      sum.innerHTML = ""; return;
    }
    const now = Date.now();
    const bySection = new Map([...LABELS.keys()].map((s) => [s, []]));
    for (const r of rows) {
      const sec = r.section || String(r.suite || "").split(".")[0] || "other";
      if (!bySection.has(sec)) bySection.set(sec, []);
      bySection.get(sec).push(r);
    }
    list.innerHTML = [...bySection].map(([sec, rs]) => {
      rs.sort((a, b) => (failed(b) - failed(a)) || nameOf(a).localeCompare(nameOf(b)));
      const label = LABELS.get(sec) || sec, group = `${arc}|group|${sec}`;
      const grid = (some) => some.length ? `<div class="tgrid">${some.map((r) => card(arc, r, now)).join("")}</div>` : "";
      const gone = rs.filter((r) => isDismissed(arc, r));
      return `<section class="tsec" data-section="${esc(sec)}"><h4>${esc(label)}</h4>${grid(rs.filter((r) => !isDismissed(arc, r)))}`
        + (gone.length ? `<details class="gone" data-open="${esc(group)}"${opened.has(group) ? " open" : ""}><summary data-fk="${esc(group)}">Dismissed Results (${gone.length})</summary>${grid(gone)}</details>` : "")
        + (rs.length ? "" : `<p class="empty">No ${esc(label)} suites have reported a result.</p>`) + `</section>`;
    }).join("");
    const count = (n, word, cls = "") => `<li class="${cls}"><strong>${n}</strong> ${word}</li>`;
    const red = rows.filter((r) => failed(r) && !isDismissed(arc, r)).length;
    const stale = rows.filter((r) => r.stale).length, dismissed = rows.filter((r) => isDismissed(arc, r)).length;
    sum.innerHTML = count(rows.length, rows.length === 1 ? "suite" : "suites") + count(red, "need attention", red ? "bad" : "")
      + (stale ? count(stale, "stale", "stale") : "") + (dismissed ? count(dismissed, "dismissed") : "");
    refocus(had?.dataset.fk, caret);
  }

  // Focus goes back to the Board control that had it, or where a Board action sent it; never from elsewhere on the page.
  function refocus(had, caret) {
    if (document.activeElement && document.activeElement !== document.body) { want = null; return; }
    const find = (fk) => fk && [...list.querySelectorAll("[data-fk]")].find((el) => el.dataset.fk === fk);
    const next = find(want);
    if (next) want = null;
    const el = next || find(had);
    el?.focus({preventScroll: true});
    if (caret && el?.matches("[data-why]")) el.setSelectionRange(...caret);
  }

  function card(arc, r, now) {
    const key = `${arc}|${r.file || r.suite}`, dis = isDismissed(arc, r);
    const status = dis ? "Dismissed" : outcome(r);
    const ran = Date.parse(r.ran_at || ""), dirty = r.dirty ? "+" : "";
    const facts = [["Suite", r.suite], ["Run", Number.isNaN(ran) ? "" : fmtDateTime(r.ran_at)],
      ["Revision", r.revision && r.revision + dirty], ["Stale Reason", r.stale], ["Result", dis && outcome(r)]];
    return `<article class="trow ${failed(r) ? "bad" : "ok"}${dis ? " dismissed" : ""}">`
      + `<h5 class="lbl">${esc(nameOf(r))}</h5>`
      + `<div class="result"><span class="status ${status.toLowerCase()}">${status}</span>`
      + (r.stale ? `<span class="stale" title="${esc(r.stale)}">Stale</span>` : "")
      + (r.error ? "" : `<span class="cnt">${esc(r.passed ?? "?")}/${esc(r.total ?? "?")} passed</span>`) + `</div>`
      + `<p class="run-line">${Number.isNaN(ran) ? "Run time unavailable" : ageLabel((now - ran) / 1000)}`
      + (r.revision ? ` · <code class="rev">${esc(String(r.revision).slice(0, 8))}${dirty}</code>` : "") + `</p>`
      + `<details data-open="${esc(key)}"${opened.has(key) ? " open" : ""}><summary data-fk="${esc(key)}|details">${r.error ? "Read Error" : "Run Details"}</summary>`
      + (r.error ? `<p class="read-error">${esc(r.error)}</p>` : "")
      + `<dl>${facts.filter(([, v]) => v).map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("")}</dl></details>`
      + (dis ? `<p class="why">dismissed: ${esc(r.dismissed.why || "")}</p>` : "")
      + controls(arc, key, r, dis) + `</article>`;
  }

  function controls(arc, key, r, dis) {
    if (formFor(arc, r)) {
      const off = form.busy ? " disabled" : "";
      return `<form data-reason><label>Reason for dismissal<input type="text" data-why data-fk="${esc(key)}|why" maxlength="200" value="${esc(form.text)}"${off}></label>`
        + (form.error ? `<p class="refused" role="alert">${esc(form.error)}</p>` : "")
        + `<div class="tctl"><button type="submit" data-fk="${esc(key)}|send"${off}>${form.busy ? "Dismissing…" : "Dismiss result"}</button>`
        + `<button type="button" class="quiet" data-cancel="${esc(key)}" data-fk="${esc(key)}|cancel"${off}>Cancel</button></div></form>`;
    }
    if (!dis && (!failed(r) || !r.file || !r.sig)) return "";
    const data = dis ? `data-undo="${esc(stem(r.file))}"` : `data-open-dismiss="${esc(r.file)}"`;
    return `<div class="tctl"><button type="button" class="quiet" ${data} data-sig="${esc(r.sig || "")}" data-fk="${esc(key)}|${dis ? "undo" : "dismiss"}"`
      + ` aria-label="${dis ? "Undo dismissal for" : "Dismiss"} ${esc(nameOf(r))}">${dis ? "Undo" : "Dismiss…"}</button></div>`;
  }

  async function post(arc, req) {
    const out = await api.post("/api/tests/dismiss", {arc, ...req});
    // canon §0.4: the echo names what the daemon stored; a reply that is not this project's and suite's dismiss/undo,
    // with the reason sent, is no success
    if (!out || !out.event || out.arc !== arc || out.suite !== req.suite || out.sig !== req.sig || out.action !== (req.undo ? "undo" : "dismiss")
        || (!req.undo && out.why !== req.why)) throw new Error("the daemon's reply does not match what was pressed");
    // Show the confirmed word on that result now; the next published state replaces it. A newer result and another
    // project are left alone.
    const rows = arc === ownArc() ? snapshot?.tests : snapshot?.tests_by_arc?.[arc];
    const row = Array.isArray(rows) && rows.find((r) => r.file === `${req.suite}.json` && r.sig === req.sig);
    if (row) row.dismissed = req.undo ? undefined : {by: "jake", why: req.why, event: out.event};
  }
  // A late reply changes only the box that sent it.
  async function dismiss(sent) {
    const key = `${sent.arc}|${sent.file}`;
    try { await post(sent.arc, {suite: stem(sent.file), sig: sent.sig, why: sent.text.trim()}); }
    catch (e) {
      if (form !== sent) { showError(body, e, errorLabel(e)); return; }
      sent.busy = false; sent.error = e.message; want = `${key}|why`; paint(); return;
    }
    if (form === sent) { form = null; opened.add(`${sent.arc}|group|${sent.section}`); want = `${key}|undo`; }
    paint();
  }
  async function undo(arc, suite, sig, back) {
    try { await post(arc, {suite, sig, undo: true}); want = back; paint(); }
    catch (e) { paint(); showError(body, e, errorLabel(e)); }   // paint clears the card's error line, so the failure shows after it
  }

  list.addEventListener("click", (ev) => {
    const t = ev.target.closest("button"); if (!t) return;
    const arc = room.arc || "";
    if (t.dataset.openDismiss) {
      form = {arc, section: t.closest("[data-section]").dataset.section, file: t.dataset.openDismiss, sig: t.dataset.sig, text: "", busy: false, error: ""};
      want = `${arc}|${form.file}|why`; paint();
    } else if (t.dataset.cancel) { want = `${t.dataset.cancel}|dismiss`; form = null; paint(); }
    else if (t.dataset.undo) undo(arc, t.dataset.undo, t.dataset.sig, t.dataset.fk.replace(/undo$/, "dismiss"));
  });
  list.addEventListener("submit", (ev) => {
    ev.preventDefault();
    if (!form || form.busy) return;
    if (!form.text.trim()) { form.error = "a reason is required"; want = `${form.arc}|${form.file}|why`; paint(); return; }
    form.busy = true; form.error = ""; paint(); dismiss(form);
  });
  list.addEventListener("input", (ev) => { if (form && ev.target.matches("[data-why]")) form.text = ev.target.value; });
  list.addEventListener("toggle", (ev) => {
    const d = ev.target;
    if (d.isConnected && d.dataset.open) d.open ? opened.add(d.dataset.open) : opened.delete(d.dataset.open);
  }, true);
  // His own next click or key outranks where an earlier action meant to send focus.
  for (const type of ["pointerdown", "keydown"]) list.addEventListener(type, () => { want = null; }, true);

  // While focus is in the reason form, room updates and age ticks wait (the Desk's rule), so the box and the
  // selection under his cursor are never replaced. Focus moving to another Board control leaves them for the next update.
  const typing = () => list.contains(document.activeElement?.closest("[data-reason]") ?? null);
  const refresh = () => { if (typing()) held = true; else paint(); };
  list.addEventListener("focusout", (ev) => {
    if (held && !list.contains(ev.relatedTarget)) setTimeout(() => { if (held && !typing()) paint(); }, 0);
  });

  room.on("state", (s) => { snapshot = s; refresh(); });
  room.on("tests", () => { if (room.arc === ownArc()) refresh(); });
  room.on("arc", paint);
  room.on("reset", () => { snapshot = null; paint(); });
  room.on("error", (e) => showError(body, e, errorLabel(e)));
  const tick = () => { const rows = selectedRows(); if (Array.isArray(rows) && rows.length) refresh(); };
  setInterval(() => room.whenFree(tick), 30000);   // ages tick
  paint();
  return {title: "Tests", pop: "/web/tests.html" + FIX_Q};
}
