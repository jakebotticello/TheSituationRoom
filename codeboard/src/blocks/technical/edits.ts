// An edit of a technical block as board ops: change a copy, drop what the change left dangling, send the fields that
// differ. Ids are never rewritten.
import type {Block, Frame, Op, SourceRef} from "../../contracts/types.ts";

/** Removing a subunit takes what pointed at it: a participant its steps, a node its edges, a table its operations,
 *  a field its mentions in operations and foreign references. */
function prune(block: Block): void {
  if (block.kind === "sequence") {
    const known = new Set(block.participants.map((participant) => participant.id));
    block.steps = block.steps.filter((step) => known.has(step.from) && known.has(step.to));
  } else if (block.kind === "flow") {
    const known = new Set(block.nodes.map((node) => node.id));
    block.edges = block.edges.filter((edge) => known.has(edge.from) && known.has(edge.to));
  } else if (block.kind === "database_lens") {
    const owned = new Map(block.tables.map((table) => [table.id, new Set(table.fields.map((field) => field.id))]));
    const all = new Set(block.tables.flatMap((table) => table.fields.map((field) => field.id)));
    for (const field of block.tables.flatMap((table) => table.fields)) {
      if (field.references !== undefined && !all.has(field.references)) delete field.references;
    }
    for (const useCase of block.useCases) {
      useCase.operations = useCase.operations.filter((operation) => owned.has(operation.table));
      for (const operation of useCase.operations) {
        operation.fields = operation.fields.filter((field) => owned.get(operation.table)!.has(field));
      }
    }
  }
}

/** The ops that make `block` what `change` does to a copy of it; [] when nothing differs. */
export function revise<B extends Block>(block: B, change: (draft: B) => void): {ops: Op[]; draft: B} {
  const draft = structuredClone(block);
  change(draft);
  prune(draft);
  const before = block as unknown as Record<string, unknown>, after = draft as unknown as Record<string, unknown>;
  const set: Record<string, unknown> = {};
  const unset: string[] = [];
  for (const key of new Set([...Object.keys(before), ...Object.keys(after)])) {
    if (!(key in after)) unset.push(key);
    else if (JSON.stringify(before[key]) !== JSON.stringify(after[key])) set[key] = after[key];
  }
  const ops: Op[] = Object.keys(set).length || unset.length ? [{op: "update", id: block.id, set, ...(unset.length ? {unset} : {})}] : [];
  return {ops, draft};
}

/** Set an optional field, or remove it when the value is empty: the contract refuses an `undefined`. */
export function put<T extends object, K extends keyof T>(holder: T, key: K, value: T[K] | undefined): void {
  if (value === undefined || value === "" || (Array.isArray(value) && !value.length)) delete holder[key];
  else holder[key] = value;
}

export function shift<T>(list: T[], index: number, by: -1 | 1): void {
  const to = index + by;
  if (index < 0 || index >= list.length || to < 0 || to >= list.length) return;
  [list[index], list[to]] = [list[to], list[index]];
}

/** "12" or "12-30". Anything else becomes NaN, which the contract refuses by field name. */
export function parseLines(text: string): {startLine: number; endLine: number} {
  const found = /^\s*(\d+)\s*(?:-\s*(\d+)\s*)?$/.exec(text);
  return found ? {startLine: Number(found[1]), endLine: Number(found[2] ?? found[1])} : {startLine: NaN, endLine: NaN};
}

/** A re-aimed reference. Its quote vouches for the old lines, so a changed value drops it. Its own pin names a revision
 *  of the side it was made on, so it stays until the side flips. */
export function reaim(ref: SourceRef, patch: Partial<Pick<SourceRef, "path" | "side" | "startLine" | "endLine">>): SourceRef {
  const next = {...ref, ...patch};
  if ((Object.keys(patch) as (keyof typeof patch)[]).some((key) => next[key] !== ref[key])) delete next.quote;
  if (next.side !== ref.side) delete next.pin;
  return next;
}

/** [the list holding frame `id`, its index], searching children. */
export function findFrame(frames: Frame[], id: string): [Frame[], number] | undefined {
  for (const [index, frame] of frames.entries()) {
    if (frame.id === id) return [frames, index];
    const found = frame.children && findFrame(frame.children, id);
    if (found) return found;
  }
  return undefined;
}
