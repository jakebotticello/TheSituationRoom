// layout.js — cockpit v2's frame (p7 §14.1): three regions, left | center | right, sized by FRACTION.
//
// 🔴 Never pixels. v1 hardcoded 1380 + 980 + 640 px columns with 260 px floors in an overflow-x strip, so
// it fit only near 4096 CSS px and at 2954 it overflowed (cxw's QC #1, `from_cxw_to_oc_17.md`). Every size
// here is a share of what the window has, so a layout saved on the 49" still fits a 1920 screen, and the
// body never scrolls sideways. Below NARROW px the regions become tabs instead of shrinking past use.
//
// A WORKSPACE is saved per arc AND per monitor (p7 §14.1, occ's amend): the owner drives a 49" ultrawide with a
// 37" above it, and one layout for both means re-dragging on every launch. The monitor is read from
// `screen` (size, position, DPR), which needs no permission prompt.
import {store} from "/web/room.js";

export const NARROW = 1080;
export const MIN_REGION = 0.12;
const MIN_ITEM = 0.08;   // no slider can squeeze a region or a panel out of existence

export const DEFAULT = {
  cols: [0.40, 0.20, 0.40],
  right: {order: ["stream", "desk", "broadcast", "roster", "board", "tests"],
          fr: {stream: 3, desk: 1.4, broadcast: 1, roster: 1.2, board: 1, tests: 0.8}},
  tiles: {fr: {}, pick: {}},
  ui: {scale: 1, feed: 1},
  colors: {},
  pin: "",
  tab: "center",
  collapsed: {left: false, center: false, right: false},   // P39: a pane folded to its rail; cols keep the width to restore
};
// P54-2: a monitor with no saved workspace and a window under SMALL_WIDTH starts with a wider center. 40/20/40 leaves the OC conversation
// about 20% of the shell (217 px at 1280), too narrow for its title and composer. 30/33/37 (measured on the fixtures page: center 358 px and right
// 402 px at 1280, 293 and 328 at 1081) keeps the Control pane's four tabs whole at 1280. A saved workspace keeps its own split.
export const SMALL_WIDTH = 1700;
export const SMALL_COLS = [0.30, 0.33, 0.37];
export const RAIL = {left: 144, center: 28, right: 124};    // px a folded pane keeps: its title rail plus the 96px summary column
const PANES = ["left", "center", "right"];

export function monitorKey(s = globalThis.screen, dpr = globalThis.devicePixelRatio) {
  const left = s.availLeft ?? s.left ?? 0, top = s.availTop ?? s.top ?? 0;
  return `${s.width}x${s.height}@${left},${top}x${Number(dpr || 1).toFixed(2)}`;
}
export const workspaceKey = (arc, mon = monitorKey()) => `ws.${arc || "*"}.${mon}`;

// A saved workspace is merged over the default, so a key added later never reads as undefined.
export function loadWorkspace(key) {
  const raw = store.get(key, null), saved = raw || {};
  const ws = structuredClone(DEFAULT);
  if (raw == null && globalThis.innerWidth < SMALL_WIDTH) ws.cols = [...SMALL_COLS];
  for (const k of Object.keys(ws)) if (saved[k] != null) ws[k] = typeof ws[k] === "object" && !Array.isArray(ws[k]) ? {...ws[k], ...saved[k]} : saved[k];
  if (!Array.isArray(ws.cols) || ws.cols.length !== 3 || ws.cols.some((f) => !Number.isFinite(f) || !(f > 0))) ws.cols = [...DEFAULT.cols];
  else ws.cols = normalise(ws.cols, MIN_REGION);
  for (const p of PANES) ws.collapsed[p] = ws.collapsed[p] === true;       // a saved value that is not a boolean reads as open
  return ws;
}
// The Steward window's own workspace (P38-1): thirds. The left third holds Active Rooms and the Push Broker column side by side (the column never
// collapses and has no gutter of its own); the centre and the masthead take a third each. A first load keeps the room's saved scale, pin and tiles
// but never its old 40/20/40 split. After that the Steward's own saved split wins, except the one a user never chose: a saved split still at the
// old default (0.20/0.40/0.40, within 0.01) moves to thirds.
export const STEW_COLS = [1 / 3, 1 / 3, 1 / 3];
const OLD_STEW_COLS = [0.20, 0.40, 0.40];
export const stewKey = (key) => key + ".stew";
export function loadStewWorkspace(key) {
  const own = store.get(stewKey(key), null);
  const ws = loadWorkspace(own ? stewKey(key) : key);
  if (!own || ws.cols.every((f, i) => Math.abs(f - OLD_STEW_COLS[i]) < 0.01)) ws.cols = [...STEW_COLS];
  return ws;
}
let saveT = null;
export function saveWorkspace(key, ws) { clearTimeout(saveT); saveT = setTimeout(() => store.set(key, ws), 250); }

// Shares that sum to 1, each at least `min`: what a slider may produce, and what a saved file is forced into.
export function normalise(fracs, min) {
  if (!Array.isArray(fracs) || !fracs.length || fracs.some((f) => !Number.isFinite(f) || !(f > 0))) {
    throw new TypeError("shares must be a non-empty array of positive finite numbers");
  }
  if (!Number.isFinite(min) || min < 0 || min * fracs.length > 1) {
    throw new RangeError("minimum share must fit within the whole");
  }

  // Water-fill: pin every undersized share to the floor, then divide what remains among the others
  // in their original proportions. Unlike clamp-then-renormalise, this cannot push a pinned share
  // back below the floor, and a layout already satisfying the contract is left unchanged.
  const out = Array(fracs.length).fill(0);
  let open = fracs.map((_, i) => i), remaining = 1;
  while (open.length) {
    const sum = open.reduce((total, i) => total + fracs[i], 0);
    const low = open.filter((i) => fracs[i] / sum * remaining < min);
    if (!low.length) {
      for (const i of open) out[i] = fracs[i] / sum * remaining;
      break;
    }
    for (const i of low) out[i] = min;
    remaining -= min * low.length;
    const pinned = new Set(low);
    open = open.filter((i) => !pinned.has(i));
  }

  // Put floating-point drift on the largest share; floors remain floors and the total is exactly one.
  const largest = out.indexOf(Math.max(...out));
  out[largest] += 1 - out.reduce((total, share) => total + share, 0);
  return out;
}

// One divider between two neighbours. It moves share from one to the other and nothing else, so the
// total never changes and nothing off-screen can grow. `get()`/`set(a, b)` read and write the pair.
function divider(axis, container, get, set, total, done, spanPx = null) {
  const g = document.createElement("div");
  g.className = "gutter " + axis;
  g.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    try { g.setPointerCapture(e.pointerId); } catch (_) {}   // capture keeps move and up coming once the pointer leaves this 10px gutter; if it throws, the drag stops at the gutter's edge
    g.classList.add("drag");
    document.body.classList.add("resizing"); if (axis === "h") document.body.classList.add("row");
    const start = axis === "v" ? e.clientX : e.clientY;
    const span = Math.max(1, spanPx ? spanPx() : axis === "v" ? container.clientWidth : container.clientHeight);
    const [a0, b0] = get(), pair = a0 + b0, lo = pair * 0.1, tot = total();
    const move = (ev) => {
      // pixels moved, as a share of the container, in the same units as the shares themselves
      const d = ((axis === "v" ? ev.clientX : ev.clientY) - start) / span * tot;
      const a = Math.min(pair - lo, Math.max(lo, a0 + d));
      set(a, pair - a);
    };
    let live = true;
    const up = () => {
      if (!live) return;                       // pointerup, pointercancel and lostpointercapture can all arrive for one drag
      live = false;
      for (const t of ["pointermove", "pointerup", "pointercancel", "lostpointercapture"]) g.removeEventListener(t, t === "pointermove" ? move : up);
      g.classList.remove("drag"); document.body.classList.remove("resizing", "row");
      done();
    };
    g.addEventListener("pointermove", move); g.addEventListener("pointerup", up);
    g.addEventListener("pointercancel", up); g.addEventListener("lostpointercapture", up);
  });
  return g;
}

// The three regions. `ws.cols` are fractions; the grid uses them as fr with a 0 floor, so the grid can
// never be wider than the window. Returns {left, center, right} elements.
//
// P39: each pane has a toggle (a sibling of its region in the same grid cell, so a caller's replaceChildren on the region keeps it).
// A folded pane takes RAIL[name] px; its content stays mounted at its old width, only hidden (room.css), so a draft, a scroll place
// and a selected tab survive. `ws.cols` is never touched by a fold. `label(name)` names the pane for the toggle; `root.paintPanes()`
// re-reads it; `strip(name)` is the text on the folded rail (default: the label). Below NARROW the tabs rule and css hides the toggles.
export function regions(root, ws, onChange, label = (name) => name, strip = label) {
  root.replaceChildren();
  root.className = "regions";
  ws.collapsed ||= {};
  const els = {}, toggles = {}, gutters = [];
  const folded = (name) => ws.collapsed[name] === true && !root.classList.contains("no-fold");     // the Steward window offers no fold (index.html), whatever was saved
  const apply = () => {
    // fr factors that sum to under 1 claim only that fraction of the free space, so the open shares are divided by their own sum: a folded pane's
    // share is not left as a blank strip, and a pixel is the same number of shares everywhere (the drag's span and total below rely on it).
    const tracks = [], openSum = PANES.reduce((s, p, k) => s + (folded(p) ? 0 : ws.cols[k]), 0) || 1;
    PANES.forEach((name, i) => {
      if (i) tracks.push(folded(PANES[i - 1]) || folded(name) ? "0px" : "8px");
      tracks.push(folded(name) ? `${RAIL[name]}px` : `minmax(0, ${ws.cols[i] / openSum}fr)`);
    });
    root.style.gridTemplateColumns = tracks.join(" ");
    gutters.forEach((g, i) => { g.style.display = folded(PANES[i]) || folded(PANES[i + 1]) ? "none" : ""; });
    // --pane-w is the width a folded pane's mounted content keeps. A fold click measures the pane as it stood (below); a pane first drawn
    // folded gets its share of the whole row, an approximation, and a hidden dashboard (clientWidth 0) writes nothing so no 0px is ever stored.
    const sum = ws.cols.reduce((s, f) => s + f, 0), open = root.clientWidth - 16;
    PANES.forEach((name, i) => {
      els[name].classList.toggle("folded", folded(name));
      if (open > 0 && !els[name].style.getPropertyValue("--pane-w")) els[name].style.setProperty("--pane-w", `${Math.round(open * ws.cols[i] / sum)}px`);
    });
  };
  const paintPanes = () => {
    for (const name of PANES) {
      const t = toggles[name], text = label(name), fold = folded(name);
      t.classList.toggle("folded", fold);
      t.setAttribute("aria-expanded", String(!fold));
      t.setAttribute("aria-label", `${fold ? "Expand" : "Collapse"} ${text}`);
      t.title = `${fold ? "Expand" : "Collapse"} ${text}`;
      t.querySelector(".pane-glyph").classList.toggle("flip", (name === "right") === fold);      // img/chevron.svg points right; it flips to point to where the pane goes when it folds, and back when it is folded
      t.querySelector(".pane-name").textContent = strip(name);     // the folded rail's words (spec §6: the Orchestrator's strip names its feeds)
    }
  };
  PANES.forEach((name, i) => {
    if (i) {
      const [a, b] = [i - 1, i];
      // A folded pane is a fixed px track, so the fr shares span only the OPEN panes' width: the drag's px per share and the share total follow that.
      const g = divider("v", root, () => [ws.cols[a], ws.cols[b]], (x, y) => { ws.cols[a] = x; ws.cols[b] = y; apply(); },
                        () => PANES.reduce((s, p, k) => s + (folded(p) ? 0 : ws.cols[k]), 0),
                        () => { ws.cols = normalise(ws.cols, MIN_REGION); apply(); onChange(); },
                        () => root.clientWidth - PANES.reduce((s, p) => s + (folded(p) ? RAIL[p] : 0), 0) - 8 * gutters.filter((x) => x.style.display !== "none").length);
      g.style.gridColumn = String(2 * i); g.style.gridRow = "1";
      gutters.push(g); root.appendChild(g);
    }
    const r = document.createElement("div");
    r.className = "region"; r.dataset.region = name;
    r.style.gridColumn = String(2 * i + 1); r.style.gridRow = "1";
    root.appendChild(r); els[name] = r;
    const t = document.createElement("button");
    t.type = "button"; t.className = "pane-toggle"; t.dataset.pane = name;
    t.style.gridColumn = String(2 * i + 1); t.style.gridRow = "1";
    t.innerHTML = '<span class="pane-glyph" aria-hidden="true"></span><span class="pane-name"></span>';
    t.addEventListener("click", () => {
      const w = Math.round(els[name].getBoundingClientRect().width);
      if (!folded(name) && w > 0) els[name].style.setProperty("--pane-w", `${w}px`);       // the width it is leaving, for its hidden content
      ws.collapsed[name] = !folded(name); apply(); paintPanes(); onChange();
    });
    root.appendChild(t); toggles[name] = t;
  });
  root.paintPanes = () => { apply(); paintPanes(); };      // the caller flips "no-fold" for a window that offers none, then calls this
  apply(); paintPanes();
  return els;
}

// A vertical stack of items with a divider between each pair. `fr[name]` is each item's share. Items may
// be reordered by dragging their header onto another item in the same stack (`reorder` true).
export function stack(container, names, elOf, fr, onChange, reorder = false) {
  container.replaceChildren();
  container.classList.add("stack");
  const live = names.filter((n) => elOf(n));
  const apply = () => { for (const n of live) elOf(n).style.flex = `${fr[n] || 1} 1 0`; };
  live.forEach((n, i) => {
    if (i) {
      const [a, b] = [live[i - 1], live[i]];
      container.appendChild(divider("h", container, () => [fr[a] || 1, fr[b] || 1], (x, y) => { fr[a] = x; fr[b] = y; apply(); },
                                    () => live.reduce((s, k) => s + (fr[k] || 1), 0),
                                    () => { const sum = live.reduce((s, k) => s + (fr[k] || 1), 0);
                                            for (const k of live) fr[k] = Math.max(MIN_ITEM * sum, fr[k] || 1); apply(); onChange(); }));
    }
    const el = elOf(n);
    el.style.minHeight = "0";
    container.appendChild(el);
    if (reorder && !el.dataset.reorder) {
      el.dataset.reorder = "1";
      const head = el.querySelector(":scope > header");
      if (head) { head.draggable = true; head.addEventListener("dragstart", (e) => { e.dataTransfer.setData("text/x-room-panel", n); }); }
      el.addEventListener("dragover", (e) => { if (e.dataTransfer.types.includes("text/x-room-panel")) { e.preventDefault(); el.classList.add("over"); } });
      el.addEventListener("dragleave", () => el.classList.remove("over"));
      el.addEventListener("drop", (e) => {
        el.classList.remove("over");
        const from = e.dataTransfer.getData("text/x-room-panel");
        if (!from || from === el.dataset.panel) return;
        e.preventDefault();
        onChange({move: from, before: el.dataset.panel});
      });
    }
  });
  apply();
}
