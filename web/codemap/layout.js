// Code map layout: an owned layered left-to-right layout behind an async seam. The engine is replaceable (an ELK worker
// would answer the same call); nothing outside this file knows how positions are found. Deterministic for the same input.
export class LayoutStale extends Error {}

export const METRICS = {gapX: 64, gapY: 28, pad: 40, loop: 36, group: 56};

const byId = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

// Break cycles: a DFS back edge is reversed for layering only (it is still drawn as a return wire).
function acyclic(ids, edges) {
  const adj = new Map(ids.map((id) => [id, []]));
  for (const e of edges) adj.get(e.source).push(e.target);
  for (const list of adj.values()) list.sort(byId);
  const state = new Map(), back = new Set();
  const visit = (start) => {      // iterative so a long chain cannot overflow the stack
    const stack = [[start, 0]];
    state.set(start, 1);
    while (stack.length) {
      const top = stack[stack.length - 1], list = adj.get(top[0]);
      if (top[1] >= list.length) { state.set(top[0], 2); stack.pop(); continue; }
      const next = list[top[1]++];
      if (state.get(next) === 1) back.add(`${top[0]}\u0000${next}`);
      else if (!state.has(next)) { state.set(next, 1); stack.push([next, 0]); }
    }
  };
  for (const id of [...ids].sort(byId)) if (!state.has(id)) visit(id);
  return back;
}

function layers(ids, edges, back) {
  const layer = new Map(ids.map((id) => [id, 0])), inc = new Map(ids.map((id) => [id, []]));
  for (const e of edges) {
    const flip = back.has(`${e.source}\u0000${e.target}`);
    const [s, t] = flip ? [e.target, e.source] : [e.source, e.target];
    if (s !== t) inc.get(t).push(s);
  }
  const done = new Set(), place = (id) => {      // longest path from a source; the graph is acyclic after the flips
    const stack = [id];
    while (stack.length) {
      const at = stack[stack.length - 1];
      if (done.has(at)) { stack.pop(); continue; }
      const pending = inc.get(at).filter((p) => !done.has(p));
      if (pending.length) { stack.push(...pending); continue; }
      layer.set(at, inc.get(at).reduce((m, p) => Math.max(m, layer.get(p) + 1), 0));
      done.add(at); stack.pop();
    }
  };
  for (const id of ids) place(id);
  return layer;
}

// Order each layer by the mean position of its neighbours, a few sweeps down and up (the barycenter heuristic).
function order(columns, edges) {
  const nb = new Map();
  for (const e of edges) { for (const [a, b] of [[e.source, e.target], [e.target, e.source]]) { if (!nb.has(a)) nb.set(a, []); nb.get(a).push(b); } }
  const rank = new Map();
  const index = () => columns.forEach((col) => col.forEach((id, i) => rank.set(id, i)));
  columns.forEach((col) => col.sort(byId));
  index();
  const sweep = (col, from) => {
    const mean = (id) => { const ns = (nb.get(id) || []).filter((n) => from.has(n)); return ns.length ? ns.reduce((s, n) => s + rank.get(n), 0) / ns.length : rank.get(id); };
    col.sort((a, b) => mean(a) - mean(b) || byId(a, b));
    col.forEach((id, i) => rank.set(id, i));
  };
  for (let pass = 0; pass < 4; pass++) {
    for (let i = 1; i < columns.length; i++) sweep(columns[i], new Set(columns[i - 1]));
    for (let i = columns.length - 2; i >= 0; i--) sweep(columns[i], new Set(columns[i + 1]));
  }
}

// Positions for one level. input: {cards: [{id, w, h}], edges: [{source, target}], boundary: [{id, side: "in"|"out", peer, w, h}]}.
// Returns {positions: Map id -> {x, y, w, h}, routes: Map "source>target" -> svg path d, width, height, loose: [ids with no wire]}.
export function layoutNow({cards, edges, boundary = []}) {
  const size = new Map([...cards, ...boundary].map((c) => [c.id, c]));
  const wired = new Set();
  for (const e of edges) { wired.add(e.source); wired.add(e.target); }
  for (const b of boundary) wired.add(b.peer);
  const core = cards.filter((c) => wired.has(c.id)).map((c) => c.id), loose = cards.filter((c) => !wired.has(c.id)).map((c) => c.id);
  const real = edges.filter((e) => e.source !== e.target && size.has(e.source) && size.has(e.target));
  const back = acyclic(core, real), layer = layers(core, real, back);
  const hasIn = boundary.some((b) => b.side === "in"), shift = hasIn ? 1 : 0;
  const depth = core.length ? Math.max(...core.map((id) => layer.get(id))) : -1;
  const columns = Array.from({length: depth + 1 + shift + (boundary.some((b) => b.side === "out") ? 1 : 0)}, () => []);
  for (const id of core) columns[layer.get(id) + shift].push(id);
  // Boundary connectors ride the outer columns, ordered with their peer.
  const peers = boundary.map((b) => ({id: b.id, source: b.side === "in" ? b.id : b.peer, target: b.side === "in" ? b.peer : b.id}));
  for (const b of boundary) columns[b.side === "in" ? 0 : columns.length - 1].push(b.id);
  order(columns, [...real, ...peers]);

  const {gapX, gapY, pad, group} = METRICS, positions = new Map();
  const heights = columns.map((col) => col.reduce((s, id) => s + size.get(id).h, 0) + Math.max(0, col.length - 1) * gapY);
  const tallest = Math.max(0, ...heights);
  let x = pad;
  columns.forEach((col, ci) => {
    const w = Math.max(0, ...col.map((id) => size.get(id).w));
    let y = pad + (tallest - heights[ci]) / 2;
    for (const id of col) { const c = size.get(id); positions.set(id, {x: x + (w - c.w) / 2, y, w: c.w, h: c.h}); y += c.h + gapY; }
    x += w + (col.length ? gapX : 0);
  });
  let width = Math.max(pad * 2, x - gapX + pad), height = pad * 2 + tallest;
  // Cards with no wire sit in a labelled-by-the-caller strip below, not scattered across the canvas.
  if (loose.length) {
    let lx = pad, ly = height + group - pad, row = 0;
    const per = Math.max(1, Math.floor((Math.max(width, 720) - pad * 2) / (Math.max(...loose.map((id) => size.get(id).w)) + gapY)));
    loose.sort(byId).forEach((id, i) => {
      const c = size.get(id);
      if (i && i % per === 0) { lx = pad; ly += row + gapY; row = 0; }
      positions.set(id, {x: lx, y: ly, w: c.w, h: c.h}); lx += c.w + gapY; row = Math.max(row, c.h); width = Math.max(width, lx - gapY + pad);
    });
    height = ly + row + pad;
  }
  return {positions, routes: routes(positions, [...real, ...peers]), width, height, loose};
}

// A forward wire is one smooth curve. A return or same-column wire leaves the source's right side, runs in its own lane above
// the cards, and drops into the target's left side; lanes are staggered so return wires never share a line.
function routes(positions, edges) {
  const out = new Map(), top = Math.min(...[...positions.values()].map((p) => p.y)), r = 8;
  let lane = 0;
  for (const e of edges) {
    const a = positions.get(e.source), b = positions.get(e.target);
    if (!a || !b) continue;
    const key = `${e.source}>${e.target}`;
    if (out.has(key)) continue;
    const x1 = a.x + a.w, y1 = a.y + a.h / 2, x2 = b.x, y2 = b.y + b.h / 2;
    if (x2 > x1 + 8) { const mx = (x1 + x2) / 2; out.set(key, `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`); continue; }
    const ox = x1 + METRICS.loop / 2, ix = x2 - METRICS.loop / 2, ty = Math.max(METRICS.pad / 4, top - METRICS.pad / 2 - 6 * lane++);
    out.set(key, `M${x1},${y1} H${ox - r} Q${ox},${y1} ${ox},${y1 - r} V${ty + r} Q${ox},${ty} ${ox - r},${ty} H${ix + r} Q${ix},${ty} ${ix},${ty + r} V${y2 - r} Q${ix},${y2} ${ix + r},${y2} H${x2}`);
  }
  return out;
}

// The async seam the mount calls. `stale()` is checked before and after the work so a superseded request never publishes.
export function layout(input, {stale = () => false} = {}) {
  return new Promise((resolve, reject) => {
    setTimeout(() => {
      try {
        if (stale()) return reject(new LayoutStale("superseded before layout"));
        const result = layoutNow(input);
        if (stale()) return reject(new LayoutStale("superseded during layout"));
        resolve(result);
      } catch (e) { reject(e); }
    }, 0);
  });
}
