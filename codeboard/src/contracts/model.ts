// The TypeScript reader of the board contract: the same schema, rules and problem words as room/codeboard_model.py,
// which says what the x- keys mean. Plain erasable TypeScript, so Node runs it as it stands.
import schema from "./schema.json" with { type: "json" };
import type { Block, BoardDocument, ErrorBody, Op, Pins, Rev, SourceRef } from "./types.ts";

type Node = Record<string, any>;
type Slot = [any, string | number];
interface Declared { path: string; kind: string; id: string; scope: number; slot: Slot }
interface Source { owner: string; path: string; ref: SourceRef; pin: Rev | undefined }
interface Found { ids: Declared[]; refs: Declared[]; sources: Source[]; lenses: Array<[string, Node]>; scopes: number }
interface At { found?: Found; scope: number; owner: string; pins: Pins[] }

const DEFS = schema.$defs as unknown as Record<string, Node>;
export const CALLS = schema["x-calls"] as Record<string, { write: boolean; args: string; result: string }>;
export const BLOCK_KINDS = Object.keys(DEFS.Block.discriminator.mapping) as Array<Block["kind"]>;
const LIMIT = 40;
const LINK = /\]\(cb:([^)\s]*)\)/g;

export class CodeboardError extends Error {
  body: ErrorBody;
  constructor(body: ErrorBody) {
    super(body.detail);
    this.name = "CodeboardError";
    this.body = body;
  }
}

function invalid(problems: string[]): CodeboardError {
  return new CodeboardError({ error: "invalid", detail: problems[0], problems: problems.slice(0, LIMIT) });
}

const nothing = (): Found => ({ ids: [], refs: [], sources: [], lenses: [], scopes: 0 });
const outside = (found?: Found): At => ({ found, scope: 0, owner: "", pins: [] });
const has = (value: object, key: string): boolean => Object.hasOwn(value, key);
const named = (ref: string): string => ref.slice(ref.lastIndexOf("/") + 1);

function show(value: unknown): string {
  const text = typeof value === "string" ? value : JSON.stringify(value);
  return `'${[...text].slice(0, 60).join("")}'`;
}

const badPath = (path: string): boolean =>
  path.includes("\\") || path.includes(":") || path.split("/").some((part) => part === "" || part === "." || part === "..");

function isType(value: unknown, type: string): boolean {
  if (type === "integer") return Number.isInteger(value);
  if (type === "array") return Array.isArray(value);
  if (type === "object") return typeof value === "object" && value !== null && !Array.isArray(value);
  return typeof value === type;
}

class Walk {
  problems: string[] = [];
  found: Found | undefined;                                // of the last whole board walked

  say(path: string, what: string): void {
    this.problems.push(`${path}: ${what}`);
  }

  node(node: Node, value: any, path: string, at: At, slot?: Slot): void {
    if (node.$ref) {
      const before = this.problems.length;
      this.node(DEFS[named(node.$ref)], value, path, at, slot);
      if (at.found && this.problems.length === before) {
        if (node["x-id"]) at.found.ids.push({ path, kind: node["x-id"], id: value, scope: at.scope, slot: slot! });
        if (node["x-ref"]) at.found.refs.push({ path, kind: node["x-ref"], id: value, scope: at.scope, slot: slot! });
      }
    } else if (node.anyOf) {                               // only ever "that, or null"
      if (value !== null) this.node(node.anyOf[0], value, path, at, slot);
    } else if (node.discriminator) {
      this.union(node.discriminator, value, path, at, slot);
    } else if (!isType(value, node.type)) {
      this.say(path, `expected ${node.type}`);
    } else if (node.type === "object") {
      this.object(node, value, path, at);
    } else if (node.type === "array") {
      this.array(node, value, path, at);
    } else {
      this.scalar(node, value, path, at, slot);
    }
  }

  union(how: Node, value: any, path: string, at: At, slot?: Slot): void {
    const key: string = how.propertyName;
    if (!isType(value, "object")) this.say(path, "expected object");
    else if (!has(value, key)) this.say(path, `missing field '${key}'`);
    else if (typeof value[key] !== "string" || !has(how.mapping, value[key])) {
      this.say(`${path}.${key}`, `unknown ${key} ${show(value[key])}`);
    } else this.node({ $ref: how.mapping[value[key]] }, value, path, at, slot);
  }

  scalar(node: Node, value: any, path: string, at: At, slot?: Slot): void {
    if ("const" in node && value !== node.const) this.say(path, `expected ${node.const}`);
    else if (node.enum && !node.enum.includes(value)) this.say(path, `unknown value ${show(value)}`);
    else if ("minLength" in node && value.length < node.minLength) this.say(path, "is empty");
    else if (node.pattern && !new RegExp(node.pattern).test(value)) this.say(path, `not a valid ${node.title}`);
    else if (node.format === "repo-path" && badPath(value)) this.say(path, "not a project-relative path");
    else if ("minimum" in node && value < node.minimum) this.say(path, `is below ${node.minimum}`);
    else if (node["x-links"] && at.found) {
      for (const link of value.matchAll(LINK)) {
        at.found.refs.push({ path, kind: "anchor", id: link[1], scope: at.scope, slot: slot! });
      }
    }
  }

  array(node: Node, value: any[], path: string, at: At): void {
    const before = this.problems.length;
    value.forEach((item, index) => this.node(node.items, item, `${path}[${index}]`, at, [value, index]));
    const key: string | undefined = node["x-acyclic"];
    if (!key || this.problems.length !== before) return;
    const above = new Map<string, string>(value.map((item) => [item.id, item[key]]));
    for (const item of value) {
      const seen = new Set<string>();
      let here: string = item.id;
      while (above.has(here) && !seen.has(here)) {
        seen.add(here);
        here = above.get(here)!;
      }
      if (here === item.id) {
        this.say(path, `${key} cycle at '${here}'`);
        return;
      }
    }
  }

  object(node: Node, value: Node, path: string, at: At): void {
    if (!node.properties) return;
    const before = this.problems.length;
    const whole = Boolean(node["x-document"]);
    if (whole) {
      this.found = nothing();
      at = outside(this.found);
    }
    if (at.found) {
      if (node["x-scope"]) at = { ...at, scope: ++at.found.scopes, owner: value.id };
      if (has(value, "pins") && isType(value.pins, "object")) at = { ...at, pins: [...at.pins, value.pins as Pins] };
    }
    for (const key of Object.keys(value)) if (!has(node.properties, key)) this.say(path, `unknown field ${show(key)}`);
    for (const key of node.required) if (!has(value, key)) this.say(path, `missing field '${key}'`);
    for (const [key, child] of Object.entries<Node>(node.properties)) {
      if (has(value, key)) this.node(child, value[key], `${path}.${key}`, at, [value, key]);
    }
    if (this.problems.length !== before) return;
    const one: string[] | undefined = node["x-oneKey"];
    if (one && one.filter((key) => has(value, key)).length !== 1) this.say(path, `needs exactly one of ${one.join("|")}`);
    if (node["x-order"]) {
      const [low, high] = node["x-order"];
      if (value[high] < value[low]) this.say(path, `${high} is before ${low}`);
    }
    if (at.found) {
      if (node["x-source"]) {
        const ref = value as unknown as SourceRef;
        const held = at.pins.findLast((pins) => pins[ref.side]);
        at.found.sources.push({ owner: at.owner, path, ref, pin: ref.pin ?? held?.[ref.side] });
      }
      if (node["x-lensFields"]) at.found.lenses.push([path, value]);
    }
    if (whole && this.problems.length === before) this.board(at.found!, value, path);
  }

  board(found: Found, document: Node, path: string): void {
    const declared = new Set<string>();
    const seen = new Set<string>();
    const keyed = (item: Declared): string => `${item.scope} ${item.kind} ${item.id}`;
    for (const item of found.ids) {
      if (seen.has(item.id)) this.say(item.path, `duplicate id '${item.id}'`);
      seen.add(item.id);
      declared.add(keyed(item));
    }
    for (const item of found.refs) {
      if (!declared.has(keyed(item))) this.say(item.path, `unknown ${item.kind} ${show(item.id)}`);
    }
    for (const source of found.sources) {
      if (!source.pin) this.say(source.path, `no pin for side '${source.ref.side}'`);
    }
    for (const [where, block] of found.lenses) {
      const owned = new Map<string, Set<string>>(
        block.tables.map((table: Node) => [table.id, new Set(table.fields.map((field: Node) => field.id))]));
      block.useCases.forEach((useCase: Node, u: number) => useCase.operations.forEach((operation: Node, o: number) => {
        for (const field of operation.fields) {
          if (owned.has(operation.table) && !owned.get(operation.table)!.has(field)) {
            this.say(`${where}.useCases[${u}].operations[${o}]`, `field '${field}' is not in table '${operation.table}'`);
          }
        }
      }));
    }
    const target = document.target;
    const sides: Record<string, string[]> = { snapshot: ["head"], commits: ["base", "head"], pr: ["base", "head"] };
    for (const side of sides[target.kind] ?? []) {
      const [key, want] = target.kind === "snapshot" ? ["snapshot", "snapshot"] : ["commit", side];
      const pin = document.pins[side];
      if (!has(target, want)) {                            // a head-only commits target
        if (pin !== undefined) this.say(`${path}.pins.${side}`, `the target has no ${want}`);
      } else if (pin?.[key] !== target[want]) this.say(`${path}.pins.${side}`, `must pin the target's ${want}`);
    }
  }
}

/** The first problems of `value` as the def `name`, each led by its path; [] when it is well formed. */
export function check(name: string, value: unknown, label: string = name): string[] {
  const walk = new Walk();
  walk.node({ $ref: `#/$defs/${name}` }, value, label, outside());
  return walk.problems.slice(0, LIMIT);
}

function required(name: string, value: unknown, label: string): void {
  const problems = check(name, value, label);
  if (problems.length) throw invalid(problems);
}

export function readBoard(value: unknown): BoardDocument {
  required("BoardDocument", value, "board");
  return value as BoardDocument;
}

/** Every source reference of a well-formed board, in document order, with the revision it resolves to. `ref` is the
 *  document's own object, so a renderer's reference can be looked up by identity. */
export function sourceRefs(document: BoardDocument): Source[] {
  const walk = new Walk();
  walk.node({ $ref: "#/$defs/BoardDocument" }, document, "board", outside());
  if (walk.problems.length) throw invalid(walk.problems);
  return walk.found!.sources;
}

/** A copy of `block` with an id from newId() for it and everything declared inside it; refs follow. */
export function copyBlock<B extends Block>(block: B, newId: () => string): B {
  required("Block", block, "block");
  const copy = structuredClone(block);
  const found = nothing();
  new Walk().node({ $ref: "#/$defs/Block" }, copy, "block", outside(found));
  const keyed = (item: Declared): string => `${item.scope} ${item.kind} ${item.id}`;
  const renamed = new Map<string, string>(found.ids.map((item) => [keyed(item), newId()]));
  for (const item of found.ids) item.slot[0][item.slot[1]] = renamed.get(keyed(item));
  for (const item of found.refs) {
    const next = renamed.get(keyed(item));
    if (next === undefined) continue;
    const [holder, key] = item.slot;
    if (holder[key] === item.id) holder[key] = next;
    else holder[key] = holder[key].replaceAll(`](cb:${item.id})`, `](cb:${next})`);       // a link inside text
  }
  return copy;
}

/** [the list holding block `id`, its index], searching sections. */
function find(blocks: Block[], id: string): [Block[], number] | undefined {
  for (const [index, block] of blocks.entries()) {
    if (block.id === id) return [blocks, index];
    if (block.kind === "section") {
      const found = find(block.children, id);
      if (found) return found;
    }
  }
  return undefined;
}

function refuse(where: string, what: string): never {
  throw invalid([`${where}: ${what}`]);
}

function need(document: BoardDocument, id: string, where: string): [Block[], number] {
  return find(document.blocks, id) ?? refuse(where, `unknown block '${id}'`);
}

function place(document: BoardDocument, op: { parent?: string; before?: string }, block: Block, where: string): void {
  let into = document.blocks;
  if (op.parent !== undefined) {
    const [holder, index] = need(document, op.parent, `${where}.parent`);
    const parent = holder[index];
    if (parent.kind !== "section") refuse(`${where}.parent`, `'${op.parent}' is not a section`);
    into = parent.children;
  }
  if (op.before === undefined) {
    into.push(block);
    return;
  }
  const index = into.findIndex((other) => other.id === op.before);
  if (index < 0) refuse(`${where}.before`, `no block '${op.before}' there`);
  into.splice(index, 0, block);
}

/** Edit `document` by one well-formed op; the id it changed. */
function applyOne(document: BoardDocument, op: Op, where: string): string {
  if (op.op === "set_title") {
    document.title = op.title;
    return document.id;
  }
  if (op.op === "retarget") {
    document.target = op.target;
    document.pins = op.pins;
    return document.id;
  }
  if (op.op === "put_lens" || op.op === "remove_lens") {
    const id = op.op === "put_lens" ? op.lens.id : op.id;
    const index = document.lenses.findIndex((lens) => lens.id === id);
    if (op.op === "remove_lens") {
      if (index < 0) refuse(`${where}.id`, `unknown lens '${id}'`);
      document.lenses.splice(index, 1);
    } else if (index < 0) document.lenses.push(op.lens);
    else document.lenses[index] = op.lens;
    return id;
  }
  if (op.op === "insert") {
    place(document, op, op.block, where);
    return op.block.id;
  }
  const [holder, index] = need(document, op.id, `${where}.id`);
  const block = holder[index];
  if (op.op === "remove") {
    holder.splice(index, 1);
  } else if (op.op === "replace") {
    if (op.block.id !== op.id) refuse(`${where}.block.id`, `must stay '${op.id}'`);
    holder[index] = op.block;
  } else if (op.op === "update") {
    const unset = op.unset ?? [];
    for (const key of [...Object.keys(op.set), ...unset]) {
      if (key === "id" || key === "kind") refuse(where, `'${key}' cannot change`);
    }
    Object.assign(block, op.set);
    for (const key of unset) {
      if (!has(block, key)) refuse(`${where}.unset`, `no field ${show(key)}`);
      delete (block as unknown as Node)[key];
    }
  } else {                                                 // move: the same block, ids and all
    if (op.parent !== undefined && find([block], op.parent)) refuse(where, "a block cannot move into itself");
    holder.splice(index, 1);
    place(document, op, block, where);
  }
  return op.id;
}

/** The edited document and the ids changed. All the ops or none: the result must still be a well-formed board. */
export function apply(document: BoardDocument, ops: Op[]): { document: BoardDocument; changed: string[] } {
  const next = structuredClone(readBoard(document));
  const changed: string[] = [];
  structuredClone(ops).forEach((op, index) => {
    required("Op", op, `ops[${index}]`);
    const id = applyOne(next, op, `ops[${index}]`);
    if (!changed.includes(id)) changed.push(id);
  });
  return { document: readBoard(next), changed };
}
