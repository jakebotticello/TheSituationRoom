// panels/away.js — SINCE YOU LAST CHECKED, on this device (P13-5; oc room:119527 on cxs2 room:119300/119515).
// One list of the four things that want the owner after an absence: new Desk asks, red tests, build board moves and chair
// failures, each line opening its panel. GET /api/away derives them from the room log and state (room/away.py). The page
// keeps only the marker, per arc on this device: the watermark {rowid, at} of the last answer rendered here. It moves
// when the owner opens this view and the answer has rendered, never on a timer or a tab hide; the badge only reads.
import {room, store, esc, api, fmtDateTime, showError, clearError} from "/web/room.js";

const KINDS = [["desk", "New Desk Asks"], ["tests", "Red Tests"], ["board", "Build Board Moves"], ["failures", "Chair Failures"]];
const AUTO_SHOW_MS = 30 * 60 * 1000;   // back after this long with something new: the view opens itself
const BADGE_MS = 60 * 1000;
const STATE_MS = 15 * 1000;            // the room's `state` events refresh the badge at most this often (P54-13)

const markKey = (arc) => `away.${arc}`;
const total = (out) => out.kinds ? KINDS.reduce((n, [k]) => n + out.kinds[k].count, 0) : 0;
const active = () => document.body.dataset.view === "away";

export function mount(body) {
  body.innerHTML = `<p class="note" data-away-note></p><div class="scroll away" data-away-list></div>`;
  const list = body.querySelector("[data-away-list]"), note = body.querySelector("[data-away-note]");
  const badge = document.getElementById("navAwayCount");
  let opens = 0, reads = 0, count = 0, waiting = false, hiddenAt = document.hidden ? Date.now() : null, chain = null, again = false, lastRead = 0;

  function get(arc) {
    const mark = store.get(markKey(arc), null);
    return api.get(`/api/away?arc=${encodeURIComponent(arc)}` + (mark ? `&since=${mark.rowid}&at=${encodeURIComponent(mark.at)}` : ""));
  }
  function paintBadge(n) { count = n; if (badge) badge.textContent = n ? String(n) : ""; }

  // The badge. A device with no marker yet starts one here: nothing before its first look is "since it last checked".
  // An open() that starts meanwhile wins: its answer is newer and moved the marker.
  async function readBadge() {
    const arc = room.arc, mine = ++reads, opened = opens;
    if (!arc) { paintBadge(0); return; }
    try {
      const out = await get(arc);
      if (mine !== reads || opened !== opens || arc !== room.arc) return;
      if (!store.get(markKey(arc), null)) store.set(markKey(arc), out.watermark);
      paintBadge(total(out));
    } catch (_) { /* the badge stays; opening the view shows the error */ }
  }
  // P54-13: one badge read in flight, never a stack. The answer can take seconds (room/db.py span's scans), so a read asked for while one is
  // out (the arc, the visibility, the 60 s timer) sets `again` and gets the same promise: exactly one follow-up read runs when the first lands,
  // for whatever the arc is by then, so a stale old-arc answer is never the last word. The room's `state` events, about one per 2 s, read at
  // most once per STATE_MS. open() is the owner's own look and stays outside this: it may overlap one background read.
  function refresh() {
    if (chain) { again = true; return chain; }
    chain = (async () => {
      try { do { again = false; lastRead = Date.now(); await readBadge(); } while (again); }
      finally { chain = null; }
    })();
    return chain;
  }

  async function open() {
    const arc = room.arc, mine = ++opens;
    waiting = arc == null;
    if (waiting) { list.innerHTML = `<div class="empty">waiting for the room…</div>`; return; }
    if (!arc) { note.textContent = ""; list.innerHTML = `<div class="empty">Choose one project to see what changed there.</div>`; return; }
    list.innerHTML = `<div class="empty">reading…</div>`;
    let out;
    try { out = await get(arc); } catch (e) { if (mine === opens) showError(body, e, "since-last-check unreadable"); return; }
    if (mine !== opens || arc !== room.arc || !active()) return;   // P54-13b: the owner left the view while it read: no render, no marker move
    clearError(body);
    render(out);
    store.set(markKey(arc), out.watermark);   // rendered, so only now does the marker move (cxs2 room:119515)
    paintBadge(0);
  }

  function render(out) {
    note.textContent = out.since
      ? `Since you last checked on this device, ${fmtDateTime(out.since.at)}. Covers Desk asks, red tests, build board moves and chair failures only.`
      : "";
    if (!out.kinds) { list.innerHTML = `<div class="empty">First check on this device: changes count from now.</div>`; return; }
    if (!total(out)) { list.innerHTML = `<div class="empty">Nothing new in these four since you last checked.</div>`; return; }
    list.innerHTML = KINDS.map(([kind, title]) => {
      const {count: n, lines} = out.kinds[kind];
      if (!n) return "";
      const rest = n - lines.length;
      return `<section class="away-kind" data-away-kind="${kind}"><h3>${esc(title)} <b>${n}</b></h3>` +
        lines.map((l) => `<div class="away-line" role="button" tabindex="0" data-go="${esc(l.go)}" title="${esc(l.id)}">` +
          `<span class="away-when">${esc(fmtDateTime(l.ts))}</span> ${esc(l.text)}</div>`).join("") +
        (rest > 0 ? `<div class="note" data-away-rest>+${rest} more</div>` : "") + `</section>`;
    }).join("");
  }

  room.on("state", () => { if (waiting && active()) open(); else if (Date.now() - lastRead >= STATE_MS) refresh(); });
  room.on("arc", () => { if (active()) open(); else refresh(); });
  document.addEventListener("visibilitychange", async () => {
    if (document.hidden) { hiddenAt = Date.now(); return; }
    const gone = hiddenAt != null && Date.now() - hiddenAt >= AUTO_SHOW_MS;
    hiddenAt = null;
    await refresh();
    if (gone && count && !active()) document.querySelector('.nav-item[data-go="away"]')?.click();
  });
  setInterval(refresh, BADGE_MS);
  return {title: "Updates", open};
}
