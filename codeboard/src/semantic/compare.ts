// The structural comparison of two parsed sides of a file against its raw hunks: which definitions were added, removed,
// changed or moved, which hunks each one touches, and the changed lines no definition holds. Pure: no I/O, no parser.
//
//   compareFile(file) -> { units, loose }    loose: the added and removed definitions, for matching across files
//   crossMoves(loose) -> patches             the same definition removed in one place and added in another is moved
import type { CodeUnit, Hunk, Rev, SourceRef } from "../contracts/types.ts";
import type { Def } from "./extract.ts";

export const SUMMARY_LINES = 40;                           // an added definition this long gets a structural summary
const SHAPE_TOKENS = 12;                                   // a smaller body is too common to match under another name

export interface FileSides {
  path: string;
  oldPath?: string;
  pins: { base: Rev; head: Rev };
  hunks: Hunk[];
  base: Def[];                                             // [] for an added file
  head: Def[];                                             // [] for a deleted one
  summaryLines?: number;
}

export interface Loose { path: string; side: "base" | "head"; def: Def; unit: CodeUnit; ref: SourceRef }

export interface Move { path: string; id: string; base: SourceRef; head: SourceRef }

interface Changed { id: string; old: Map<number, string>; new: Map<number, string>; runs: Run[] }
interface Run { old: Array<[number, string]>; new: Array<[number, string]> }
interface Flat { def: Def; parent: Flat | undefined }

function changedLines(hunk: Hunk): Changed {
  const out: Changed = { id: hunk.id, old: new Map(), new: new Map(), runs: [] };
  let oldLine = hunk.oldStart;
  let newLine = hunk.newStart;
  let run: Run | undefined;
  for (const line of hunk.lines) {
    const mark = line[0];
    if (mark === "\\") continue;
    if (mark !== "-" && mark !== "+") {
      run = undefined;
      oldLine += 1;
      newLine += 1;
      continue;
    }
    if (!run) out.runs.push(run = { old: [], new: [] });
    const text = line.slice(1);
    if (mark === "-") {
      run.old.push([oldLine, text]);
      out.old.set(oldLine++, text);
    } else {
      run.new.push([newLine, text]);
      out.new.set(newLine++, text);
    }
  }
  return out;
}

function flatten(defs: Def[], parent: Flat | undefined, out: Flat[]): Flat[] {
  for (const def of defs) {
    const flat = { def, parent };
    out.push(flat);
    flatten(def.children, flat, out);
  }
  return out;
}

/** The indexes of one longest increasing run of `values`: the items that kept their order. */
function steady(values: number[]): Set<number> {
  const tails: number[] = [];
  const back: number[] = [];
  values.forEach((value, index) => {
    let low = 0;
    let high = tails.length;
    while (low < high) {
      const middle = (low + high) >> 1;
      if (values[tails[middle]] < value) low = middle + 1;
      else high = middle;
    }
    back[index] = low ? tails[low - 1] : -1;
    tails[low] = index;
  });
  const kept = new Set<number>();
  for (let at = tails.length ? tails[tails.length - 1] : -1; at >= 0; at = back[at]) kept.add(at);
  return kept;
}

export const sameBody = (a: Def, b: Def): boolean =>
  a.kind === b.kind && a.shape === b.shape && (a.name === b.name || (a.kind !== "section" && a.size >= SHAPE_TOKENS));

interface Matches { fromHead: Map<Def, Def>; relocated: Set<Def> }

/** Head definition -> its base definition: first by qualified name, then by an identical body elsewhere in the file. */
function match(base: Flat[], head: Flat[]): Matches {
  const fromHead = new Map<Def, Def>();
  const taken = new Set<Def>();
  const pair = (before: Def, after: Def): void => {
    fromHead.set(after, before);
    taken.add(before);
  };
  const byName = new Map(base.map((item) => [`${item.def.kind} ${item.def.qual}`, item.def]));
  for (const item of head) {
    const before = byName.get(`${item.def.kind} ${item.def.qual}`);
    if (before) pair(before, item.def);
  }
  const byShape = new Map<string, Def[]>();
  for (const item of base) {
    if (!taken.has(item.def)) byShape.set(item.def.shape, [...(byShape.get(item.def.shape) ?? []), item.def]);
  }
  for (const item of head) {
    if (fromHead.has(item.def)) continue;
    const before = byShape.get(item.def.shape)?.find((other) => !taken.has(other) && sameBody(other, item.def));
    if (before) pair(before, item.def);
  }
  const baseParent = new Map(base.map((item) => [item.def, item.parent?.def]));
  const relocated = new Set<Def>();
  const siblings = new Map<Def | undefined, Array<[Def, Def]>>();
  for (const item of head) {
    const before = fromHead.get(item.def);
    if (!before) continue;
    const parent = item.parent?.def;
    const was = baseParent.get(before);
    if ((parent ? fromHead.get(parent) : undefined) !== was || Boolean(parent) !== Boolean(was)) relocated.add(item.def);
    else siblings.set(parent, [...(siblings.get(parent) ?? []), [before, item.def]]);
  }
  for (const pairs of siblings.values()) {
    pairs.sort((a, b) => a[0].start - b[0].start);
    const kept = steady(pairs.map(([, after]) => after.start));
    pairs.forEach(([, after], index) => { if (!kept.has(index)) relocated.add(after); });
  }
  return { fromHead, relocated };
}

export function compareFile(file: FileSides): { units: CodeUnit[]; loose: Loose[] } {
  const basePath = file.oldPath ?? file.path;
  const summaryLines = file.summaryLines ?? SUMMARY_LINES;
  const changed = file.hunks.map(changedLines);
  const flatBase = flatten(file.base, undefined, []);
  const flatHead = flatten(file.head, undefined, []);
  const { fromHead, relocated } = match(flatBase, flatHead);
  const matched = new Set(fromHead.values());
  const loose: Loose[] = [];

  const ref = (side: "base" | "head", def: Def): SourceRef =>
    ({ path: side === "base" ? basePath : file.path, side, startLine: def.start, endLine: def.end, pin: file.pins[side] });
  const within = (lines: Map<number, string>, def: Def | undefined): boolean =>
    Boolean(def) && [...lines.keys()].some((line) => line >= def!.start && line <= def!.end);
  const touching = (before: Def | undefined, after: Def | undefined): string[] =>
    changed.filter((hunk) => within(hunk.old, before) || within(hunk.new, after)).map((hunk) => hunk.id);

  const finish = (unit: CodeUnit, children: CodeUnit[], calls: string[]): CodeUnit | undefined => {
    if (unit.change === "unchanged" && !unit.hunks.length && !children.length) return undefined;
    if (calls.length) unit.calls = calls;
    if (children.length) unit.children = children;
    return unit;
  };
  const present = (units: Array<CodeUnit | undefined>): CodeUnit[] => units.filter((unit): unit is CodeUnit => Boolean(unit));

  const removed = (def: Def): CodeUnit => {
    const unit: CodeUnit = { id: `${basePath}#base:${def.qual}`, kind: def.kind, name: def.name, change: "removed",
      hunks: touching(def, undefined), base: ref("base", def) };
    loose.push({ path: file.path, side: "base", def, unit, ref: unit.base! });
    return finish(unit, present(def.children.filter((item) => !matched.has(item)).map(removed)), def.calls)!;
  };

  // base definitions that are gone, listed under their parent's surviving counterpart when there is one
  const survivor = new Map([...fromHead].map(([after, before]) => [before, after]));
  const orphans = new Map<Def | undefined, Def[]>();
  for (const item of flatBase) {
    if (matched.has(item.def)) continue;
    const parent = item.parent?.def;
    if (parent && !matched.has(parent)) continue;          // its removed parent lists it
    const under = parent && survivor.get(parent);
    orphans.set(under, [...(orphans.get(under) ?? []), item.def]);
  }

  const walk = (def: Def): CodeUnit | undefined => {
    const before = fromHead.get(def);
    const children = present([...def.children.map(walk), ...(orphans.get(def) ?? []).map(removed)]);
    let change: CodeUnit["change"] = "added";
    if (before) {
      if (before.shape !== def.shape) change = "changed";
      else if (before.name !== def.name) change = relocated.has(def) ? "moved" : "changed";
      else change = relocated.has(def) ? "moved" : "unchanged";
    }
    const unit: CodeUnit = { id: `${file.path}#${def.qual}`, kind: def.kind, name: def.name, change,
      hunks: touching(before, def), head: ref("head", def), ...(before ? { base: ref("base", before) } : {}) };
    if (change === "added") {
      loose.push({ path: file.path, side: "head", def, unit, ref: unit.head! });
      if (def.outline.length && def.end - def.start + 1 >= summaryLines) {
        unit.summary = { label: "structural summary", text: def.outline.join("\n") };
      }
    }
    return finish(unit, children, def.calls);
  };

  const units = present([...file.head.map(walk), ...(orphans.get(undefined) ?? []).map(removed)]);
  units.push(...outside(file, changed, basePath));
  return { units, loose };
}

/** Changed, non-blank lines that no definition holds, one unit per contiguous stretch, labeled as such. */
function outside(file: FileSides, changed: Changed[], basePath: string): CodeUnit[] {
  const stretches = (lines: Array<[number, string]>, defs: Def[]): Array<[number, number]> => {
    const out: Array<[number, number]> = [];
    let open = false;
    for (const [line, text] of lines) {
      const free = text.trim() !== "" && !defs.some((def) => line >= def.start && line <= def.end);
      if (free && open) out[out.length - 1][1] = line;
      else if (free) out.push([line, line]);
      open = free;
    }
    return out;
  };
  const units: CodeUnit[] = [];
  for (const hunk of changed) {
    let index = 0;
    for (const run of hunk.runs) {
      const olds = stretches(run.old, file.base);
      const news = stretches(run.new, file.head);
      for (let at = 0; at < Math.max(olds.length, news.length); at += 1) {
        const old = olds[at];
        const now = news[at];
        const lines = now ?? old;
        const unit: CodeUnit = { id: `${file.path}#outside:${hunk.id}:${index++}`, kind: "other",
          name: `outside definitions, line${lines[0] === lines[1] ? ` ${lines[0]}` : `s ${lines[0]}-${lines[1]}`}`,
          change: old && now ? "changed" : now ? "added" : "removed", hunks: [hunk.id] };
        if (old) unit.base = { path: basePath, side: "base", startLine: old[0], endLine: old[1], pin: file.pins.base };
        if (now) unit.head = { path: file.path, side: "head", startLine: now[0], endLine: now[1], pin: file.pins.head };
        units.push(unit);
      }
    }
  }
  return units;
}

/** A definition removed in one place whose identical body is added in another has moved: both ends say so and carry
 *  both references. The units are edited in place; the answer names what changed. */
export function crossMoves(loose: Loose[]): Move[] {
  const gone = new Map<string, Loose[]>();
  for (const item of loose) {
    if (item.side === "base") gone.set(item.def.shape, [...(gone.get(item.def.shape) ?? []), item]);
  }
  const moves: Move[] = [];
  const used = new Set<CodeUnit>();
  const move = (from: Loose, to: Loose): void => {
    for (const end of [from, to]) {
      used.add(end.unit);
      end.unit.change = "moved";
      end.unit.base = from.ref;
      end.unit.head = to.ref;
      delete end.unit.summary;
      moves.push({ path: end.path, id: end.unit.id, base: from.ref, head: to.ref });
    }
  };
  for (const item of [...loose].sort((a, b) => b.def.size - a.def.size)) {     // a whole class pairs before its methods
    if (item.side !== "head" || used.has(item.unit)) continue;
    const from = gone.get(item.def.shape)?.find((other) => !used.has(other.unit) && sameBody(other.def, item.def));
    if (from) move(from, item);
  }
  return moves;
}
