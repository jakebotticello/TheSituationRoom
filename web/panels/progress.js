// panels/progress.js — the Progress tab of the Control grid's signal card (P36-32; owner room:818314).
// A title and 1 to 10 rings the arc's OC sets with the progress tool. Each ring is current over goal: the blue arc is the
// completed share and the purple the rest (the Project Card's done and in-progress circle colors), a white tick crosses the ring at
// the split with the percentage beside it, and the label sits under the ring. Read-only: GET /api/progress is the only call.
// The room computes the shown percentage (0 to 100, whole number); the arc, the tick and the number all read that one `pct`.
// lists.js owns which tab shows; this module owns the data and returns the markup.
import {api, esc, room} from "/web/room.js";

const st = {data: null, arc: null, stamp: 0, error: "", repaint: () => {}, active: () => false};
// The dial is a square svg (ring, tick, fraction line) drawn in a 100-unit box, with the numbers as text over it at one fixed size
// per card, so the ring takes the cell minus only the margin the percentage text needs. TEXT_R is the percentage's distance from the
// center, in dial percent; the text sits outside the ring and the tick.
const CENTER = 50, RING_R = 45, TICK_IN = 36, TICK_OUT = 53, TEXT_R = 54, LINE_W = 62, CHAR_W = 0.58;

// Wire the card: `repaint` redraws it, `active` says whether this tab is the one showing.
export function init(repaint, active) {
  Object.assign(st, {repaint, active});
  room.on("arc", () => { ++st.stamp; Object.assign(st, {data: null, arc: room.arc, error: ""}); if (st.active()) refresh(); });
  room.on("append", (e) => { if (e.meta?.event === "progress" && st.active()) refresh(); });
  if (st.active()) refresh();
}

// One read. An answer that isn't for the arc and request that asked is dropped, so A never repaints B.
export async function refresh() {
  const arc = room.arc || "", mine = ++st.stamp;
  try {
    const out = await api.get("/api/progress?arc=" + encodeURIComponent(arc));
    if (mine !== st.stamp || arc !== (room.arc || "")) return;
    st.data = out.progress; st.arc = arc; st.error = "";
  } catch (e) {
    if (mine !== st.stamp) return;
    st.error = e.message;
  }
  st.repaint();
}

// In the ring a whole number prints exactly; a fraction keeps six significant digits (0.009 stays 0.009). The tooltip keeps the stored value whole.
const num = (n) => (Number.isInteger(Number(n)) ? String(Number(n)) : String(+Number(n).toPrecision(6)));
// One row through ten rings (owner room:838985): the dials shrink to the card's width rather than wrap. Past DENSE rings the percentage sits
// above its ring instead of beside the tick, so a ring needs no side margin for it and the dial keeps the cell.
const DENSE = 4;

// One ring. Current, Goal and the percentage share one size (the card's --fs, shrunk together for a long number), so they always match.
export function ring(r, dense = false) {
  const pct = r.pct, turn = (pct / 100) * 2 * Math.PI, s = Math.sin(turn), c = Math.cos(turn);
  const at = (rad) => [(CENTER + rad * s).toFixed(2), (CENTER - rad * c).toFixed(2)];
  const [x1, y1] = at(TICK_IN), [x2, y2] = at(TICK_OUT);
  const where = s > 0.3 ? "translate(0,-50%)" : s < -0.3 ? "translate(-100%,-50%)" : c >= 0 ? "translate(-50%,-100%)" : "translate(-50%,0)";
  const pctAt = dense ? `left:50%;top:${CENTER - TEXT_R}%;transform:translate(-50%,-100%)` : `left:${(CENTER + TEXT_R * s).toFixed(2)}%;top:${(CENTER - TEXT_R * c).toFixed(2)}%;transform:${where}`;
  const tip = `${r.label}: ${Number(r.current)} of ${Number(r.goal)}${r.over ? ` (over; shown as ${pct}%)` : ""}`;
  const dash = `pathLength="100" transform="rotate(-90 ${CENTER} ${CENTER})"`;
  return `<div class="progress-ring${Number(r.goal) === 0 ? " empty" : ""}" title="${esc(tip)}"><div class="progress-stage"><div class="progress-dial" role="img" aria-label="${esc(tip)}">` +
    `<svg viewBox="0 0 100 100"><circle class="progress-undone" cx="${CENTER}" cy="${CENTER}" r="${RING_R}" ${dash}/>` +
    `<circle class="progress-done" cx="${CENTER}" cy="${CENTER}" r="${RING_R}" ${dash} stroke-dasharray="${pct} 100"/>` +
    `<line class="progress-tick" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}"/>` +
    `</svg><span class="progress-bar"></span>` +
    `<span class="progress-num cur">${esc(num(r.current))}</span><span class="progress-num goal">${esc(num(r.goal))}</span>` +
    `<span class="progress-num pct" style="${pctAt}">${pct}%</span>` +
    `</div></div><span class="progress-label">${esc(r.label)}</span></div>`;
}

export function body() {
  const err = st.error ? `<p class="lists-error" role="alert">${esc(st.error)}</p>` : "";
  const card = st.arc === (room.arc || "") ? st.data : null;       // the old arc's card is never drawn under a new arc while its GET is out
  if (!card) return `<div class="progress-card"><p class="empty-mini">No progress yet. The orchestrator sets it here.</p>${err}</div>`;
  const longest = Math.max(...card.rings.flatMap((r) => [num(r.current).length, num(r.goal).length]));
  const dense = card.rings.length > DENSE;
  const fs = dense ? 12 : 20;                                            // px; the side margin holds a 3-character percentage at this size
  const mx = dense ? 6 : Math.round(fs * 1.9 + 6), my = fs + 2;
  return `<div class="progress-card${dense ? " dense" : ""}"><strong class="progress-title" title="${esc(card.title)}">${esc(card.title)}</strong>` +
    `<div class="progress-grid" data-fs="${fs}" style="--cols:${card.rings.length};--fs:${fs}px;--mx:${mx}px;--my:${my}px;--len:${longest};--cw:${CHAR_W};--lw:${LINE_W}">` +
    `${card.rings.map((r) => ring(r, dense)).join("")}</div>${err}</div>`;
}

// From ZIGZAG rings up the set is a zigzag (owner room:842151, cxconsole's design room:842238): rings alternate upper and lower along the
// card, the lower ones dropped by exactly half a dial, so neighbours interlock and the set spans the card edge to edge. The dial is the
// smaller of two limits, so a taller card grows the rings: the height (1.5 dials plus the percent above and a label row) and near-touch
// (neighbour centres at least dial + NEAR apart). Fewer rings stay one row.
const ZIGZAG = 8, NEAR = 6, LABEL_H = 26, EDGE = 2, PCT_PX = 12;
export function layout(W, H, n, pctRoom) {
  const limit = Math.floor((H - pctRoom - LABEL_H) / 1.5);
  for (let D = limit; D >= 40; D--) {
    const p = (W - 2 * EDGE - D) / (n - 1);
    if (Math.hypot(p, D / 2) >= D + NEAR) return {D, p, dy: D / 2, nf: Math.min(20, Math.max(12, Math.round(D * 0.143)))};
  }
  return null;
}

// Size the dense set to the card it is in: called after every paint and every resize of the card (index.html fitControl and the grip drag).
export function fitRings(root) {
  const grid = root.querySelector(".progress-grid");
  if (!grid) return;
  if (!grid.fitWatch) (grid.fitWatch = new ResizeObserver(() => apply(grid))).observe(grid);       // the card's size changes without a repaint (a drag, a stored size)
  apply(grid);
}
function apply(grid) {
  grid.classList.remove("zigzag"); grid.style.setProperty("--fs", grid.dataset.fs + "px");
  const rings = Array.from(grid.children);
  for (const r of rings) { r.removeAttribute("style"); r.querySelector(".progress-label").removeAttribute("style"); }
  const n = rings.length, W = grid.clientWidth, H = grid.clientHeight;
  if (n < ZIGZAG || !W || !H) return;
  const my = parseFloat(grid.style.getPropertyValue("--my")), L = layout(W, H, n, my);
  if (!L) return;
  grid.classList.add("zigzag");
  grid.style.setProperty("--D", L.D + "px"); grid.style.setProperty("--fs", L.nf + "px"); grid.style.setProperty("--pf", PCT_PX + "px");
  const notch = Math.floor(2 * L.p - L.D - 6);                                  // an upper label sits in the gap between the lower rings beside it
  rings.forEach((r, i) => {
    const cx = EDGE + L.D / 2 + i * L.p, low = i % 2, side = 2 * Math.min(cx, W - cx);
    r.style.cssText = `left:${cx - L.D / 2}px;top:${low * L.dy}px;width:${L.D}px;height:${my + L.D + LABEL_H}px`;
    r.querySelector(".progress-label").style.cssText = `width:${Math.max(40, Math.min(notch, side))}px;max-width:none`;
  });
}
