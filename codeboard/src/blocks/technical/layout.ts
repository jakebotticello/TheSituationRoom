// Where a flow's nodes sit: ranks by longest path from the start, ignoring the edges that close a loop. Ranks are rows
// drawn downward, with loops routed round the right-hand side; a tall, narrow flow draws them as columns instead.
import type {FlowEdge, FlowNode, Id} from "../../contracts/types.ts";

export const NODE = {width: 160, height: 44};              // height is the least a node takes
const AROUND = 16;                                         // padding and border above and below a node's words
const GAP = {x: 28, y: 52};
const LOOP = 56;                                           // room at the right for edges going back up
const SHORT = 480;                                         // a downward drawing this short stays downward
const TALL = 2;                                            // as does one no taller than this many times its width
const SPILL = 2;                                           // columns may run this many boxes wide, scrolled sideways
// Drawn as columns, every edge leaves by its own port and carries its label on a flat run beside it.
const PORT = 16;                                           // least distance between ports, so stacked labels stay apart
const CHAR = 7;                                            // a generous width for one character of an edge label
const TURN = 40;                                           // after the flat run, room to bend toward the target
const LANE = 20;                                           // each loop's own line under the columns

type Point = {x: number; y: number};
interface Line {path: string; end: Point; label: Point; anchor: "start" | "middle"}

export interface Layout {
  at: Map<Id, {x: number; y: number; height: number; rank: number}>;
  back: Set<Id>;                                           // edge ids that close a loop
  width: number;
  height: number;
  lines?: Map<Id, Line>;                                   // every edge's line, when ranks are columns
}

function ranked(nodes: FlowNode[], edges: FlowEdge[]) {
  const out = new Map<Id, FlowEdge[]>(nodes.map((node) => [node.id, []]));
  for (const edge of edges) out.get(edge.from)!.push(edge);
  const back = new Set<Id>();
  const order: Id[] = [];                                  // finished last = earliest
  const state = new Map<Id, "open" | "done">();
  const visit = (id: Id): void => {
    state.set(id, "open");
    // Walked backwards so that, once reversed, the first branch lands leftmost.
    for (const edge of [...out.get(id)!].reverse()) {
      const seen = state.get(edge.to);
      if (seen === "open") back.add(edge.id);
      else if (!seen) visit(edge.to);
    }
    state.set(id, "done");
    order.push(id);
  };
  // Start nodes are walked first, so a loop is closed by the edge that comes back toward the start.
  const roots = [...nodes.filter((node) => node.type === "start"), ...nodes.filter((node) => node.type !== "start")];
  for (const node of roots) if (!state.has(node.id)) visit(node.id);
  order.reverse();

  const rank = new Map<Id, number>(nodes.map((node) => [node.id, 0]));
  for (const id of order) {
    for (const edge of out.get(id)!) if (!back.has(edge.id)) rank.set(edge.to, Math.max(rank.get(edge.to)!, rank.get(id)! + 1));
  }
  const rows: Id[][] = [];
  for (const id of order) (rows[rank.get(id)!] ??= []).push(id);
  return {out, back, rows};
}

/** `words`: how tall each node's label measured. A row is as tall as its tallest label. */
export function layout(nodes: FlowNode[], edges: FlowEdge[], words: Map<Id, number> = new Map()): Layout {
  const {back, rows} = ranked(nodes, edges);
  const widest = Math.max(1, ...rows.map((row) => row.length));
  const inner = widest * (NODE.width + GAP.x) - GAP.x;
  const at: Layout["at"] = new Map();
  let y = 0;
  rows.forEach((row, rank) => {
    const left = (inner - (row.length * (NODE.width + GAP.x) - GAP.x)) / 2;
    const height = Math.max(NODE.height, ...row.map((id) => (words.get(id) ?? 0) + AROUND));
    row.forEach((id, index) => at.set(id, {x: left + index * (NODE.width + GAP.x), y, height, rank}));
    y += height + GAP.y;
  });
  return {at, back, width: inner + (back.size ? LOOP : 0), height: Math.max(0, y - GAP.y)};
}

/** Ranks as columns. A label sits on its edge's own flat run, between its node's top and bottom and short of the next
 *  column, so labels meet neither each other nor a node. A loop and its label take a lane under everything. */
function columns(nodes: FlowNode[], edges: FlowEdge[], words: Map<Id, number>): Layout {
  const {out, back, rows} = ranked(nodes, edges);
  const leaving = new Map([...out].map(([id, all]) => [id, all.filter((edge) => !back.has(edge.id))]));
  const tall = (id: Id) => Math.max(NODE.height, (words.get(id) ?? 0) + AROUND, (leaving.get(id)!.length + 1) * PORT);
  const stacks = rows.map((column) => column.reduce((sum, id) => sum + tall(id) + GAP.x, -GAP.x));
  const inner = Math.max(...stacks);
  const runs = rows.map((column) =>
    12 + CHAR * Math.max(0, ...column.flatMap((id) => leaving.get(id)!.map((edge) => edge.label?.length ?? 0))));
  const at: Layout["at"] = new Map();
  let x = 0, width = 0;
  rows.forEach((column, rank) => {
    let y = (inner - stacks[rank]) / 2;
    for (const id of column) {
      at.set(id, {x, y, height: tall(id), rank});
      y += tall(id) + GAP.x;
    }
    width = x + NODE.width;
    x = width + runs[rank] + TURN;
  });
  const middle = (id: Id) => at.get(id)!.y + at.get(id)!.height / 2;
  const lines = new Map<Id, Line>();
  for (const [id, group] of leaving) {
    const from = at.get(id)!;
    // Ports in the order of the targets, so edges do not cross as they leave.
    [...group].sort((one, other) => middle(one.to) - middle(other.to)).forEach((edge, index) => {
      const a = {x: from.x + NODE.width, y: from.y + from.height * (index + 1) / (group.length + 1)};
      const bend = a.x + runs[from.rank], end = {x: at.get(edge.to)!.x, y: middle(edge.to)};
      const path = `M${a.x} ${a.y}H${bend}C${bend + TURN / 2} ${a.y} ${end.x - TURN / 2} ${end.y} ${end.x} ${end.y}`;
      lines.set(edge.id, {path, end, label: {x: a.x + 6, y: a.y - 4}, anchor: "start"});
    });
  }
  edges.filter((edge) => back.has(edge.id)).forEach((edge, index) => {
    const from = at.get(edge.from)!, to = at.get(edge.to)!, lane = inner + (index + 1) * LANE;
    const a = {x: from.x + NODE.width * 0.7, y: from.y + from.height}, end = {x: to.x + NODE.width * 0.3, y: to.y + to.height};
    const path = `M${a.x} ${a.y}V${lane}H${end.x}V${end.y}`;
    lines.set(edge.id, {path, end, label: {x: (a.x + end.x) / 2, y: lane - 4}, anchor: "middle"});
  });
  return {at, back, width, height: inner + back.size * LANE, lines};
}

/** Downward at full size, unless that is tall and narrow and the columns fit well enough in `room`, the width of the
 *  box the drawing sits in (0 until measured). */
export function arrange(nodes: FlowNode[], edges: FlowEdge[], words: Map<Id, number>, room: number): Layout {
  const down = layout(nodes, edges, words);
  if (down.height <= SHORT || down.height <= TALL * down.width) return down;
  const across = columns(nodes, edges, words);
  return across.width <= SPILL * room ? across : down;
}

/** The drawn line of one edge, where it arrives and where its label sits. */
export function route(plan: Layout, edge: FlowEdge): Line {
  const across = plan.lines?.get(edge.id);
  if (across) return across;
  const from = plan.at.get(edge.from)!, to = plan.at.get(edge.to)!;
  const curve = (a: Point, c1: Point, c2: Point, end: Point, label: Point): Line =>
    ({path: `M${a.x} ${a.y}C${c1.x} ${c1.y} ${c2.x} ${c2.y} ${end.x} ${end.y}`, end, label, anchor: "middle"});
  if (plan.back.has(edge.id)) {
    const a = {x: from.x + NODE.width, y: from.y + from.height * 0.7}, end = {x: to.x + NODE.width, y: to.y + to.height * 0.3};
    const out = Math.max(a.x, end.x) + LOOP * 0.75;
    return curve(a, {x: out, y: a.y}, {x: out, y: end.y}, end, {x: out - 6, y: (a.y + end.y) / 2});
  }
  const a = {x: from.x + NODE.width / 2, y: from.y + from.height}, end = {x: to.x + NODE.width / 2, y: to.y};
  const bend = GAP.y / 2;
  return curve(a, {x: a.x, y: a.y + bend}, {x: end.x, y: end.y - bend}, end, {x: (a.x + end.x) / 2, y: (a.y + end.y) / 2});
}
