// panels/card-size.mjs — P22-20 (orch#54): the owner's own size for each Control card. Display only, per browser and per arc, kept in
// localStorage through room.js's `store`. A card's size is two grid spans: columns of the 12-column control grid, rows of 8px.
// A card with no stored size keeps the CSS default (--cs/--rs in room.css); a stored value is clamped on read so a bad one cannot hide a card.
export const LIMITS = {c: [3, 12], r: [6, 60]};
export const GAP = 8;                                    // the control grid's gap and row unit, px (room.css .control-grid)

const clamp = (v, [lo, hi]) => Math.min(hi, Math.max(lo, Math.round(v)));
const keyOf = (arc) => "control.sizes." + (arc || "");

export function load(store, arc) {
  const raw = store.get(keyOf(arc), {}), out = {};
  if (raw && typeof raw === "object") {
    for (const [id, v] of Object.entries(raw)) {
      if (v && Number.isFinite(v.c) && Number.isFinite(v.r)) out[id] = {c: clamp(v.c, LIMITS.c), r: clamp(v.r, LIMITS.r)};
    }
  }
  return out;
}

export const save = (store, arc, sizes) => store.set(keyOf(arc), sizes);

// The attributes a card's opening tag carries: its key, and its size when the owner set one.
export const attrs = (sizes, id) => ` data-card="${id}"` + (sizes[id] ? ` style="--cs:${sizes[id].c};--rs:${sizes[id].r}"` : "");

export const GRIP = '<i class="card-grip" data-resize title="Drag to resize · double-click to reset"></i>';

// The last card's default height is the room left under it, so it never runs past the grid's visible area (the grid scrolls, and a
// card cut by that scroll shows less than its content was sized for). Under MIN_FIT rows it stops shrinking (a card too small to read
// is worse than a scroll), so a window short enough to leave less room than that scrolls the grid. Sets --fit (rows) on `card`, or
// removes it when the owner stored a size.
const MIN_FIT = 12;
export function fit(grid, card, stored) {
  if (!grid || !card) return;
  if (stored) { card.style.removeProperty("--fit"); return; }
  const top = card.getBoundingClientRect().top - grid.getBoundingClientRect().top + grid.scrollTop;
  card.style.setProperty("--fit", Math.max(MIN_FIT, Math.floor((grid.clientHeight - top + GAP) / (2 * GAP))));
}

// The spans after dragging (dx, dy) px from `start` ({c, r}); `gridWidth` is the grid's content width in px.
export function dragged(start, dx, dy, gridWidth) {
  const colPitch = (gridWidth - 11 * GAP) / 12 + GAP, rowPitch = 2 * GAP;       // one 8px row plus its gap
  return {c: clamp(start.c + dx / colPitch, LIMITS.c), r: clamp(start.r + dy / rowPitch, LIMITS.r)};
}
