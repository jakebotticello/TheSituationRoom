// The one way the board editor changes a board: contract ops through actions.mutate, each remembered with the ops that
// put the content back.
import {apply, CodeboardError} from "../contracts/model.ts";
import type {BlockActions} from "../contracts/renderers.ts";
import type {Block, BoardDocument, Op, Receipt} from "../contracts/types.ts";

export interface Target {
  parent?: string;
  before?: string;
}

/** Only the fields that say something: the contract refuses a field holding nothing. */
export const target = (parent?: string, before?: string): Target => ({...(parent ? {parent} : {}), ...(before ? {before} : {})});

/** Where block `id` sits, searching sections. */
export function locate(blocks: Block[], id: string, parent?: string): (Target & {block: Block}) | undefined {
  for (const [index, block] of blocks.entries()) {
    if (block.id === id) return {block, ...target(parent, blocks[index + 1]?.id)};
    if (block.kind === "section") {
      const found = locate(block.children, id, block.id);
      if (found) return found;
    }
  }
  return undefined;
}

type LensOp = Extract<Op, {op: "put_lens" | "remove_lens"}>;
const lensOf = (document: BoardDocument, op: LensOp) => {
  const id = op.op === "put_lens" ? op.lens.id : op.id;
  return {id, lens: document.lenses.find((held) => held.id === id)};
};
const fields = (op: Extract<Op, {op: "update"}>): string[] => [...Object.keys(op.set), ...(op.unset ?? [])];
const field = (block: Block, key: string): unknown => (block as unknown as Record<string, unknown>)[key];

/** The op that undoes `op`, which `document` accepts. */
function inverse(document: BoardDocument, op: Op): Op {
  if (op.op === "set_title") return {op: "set_title", title: document.title};
  if (op.op === "retarget") return {op: "retarget", target: document.target, pins: document.pins};
  if (op.op === "put_lens" || op.op === "remove_lens") {
    const {id, lens} = lensOf(document, op);
    return lens ? {op: "put_lens", lens} : {op: "remove_lens", id};
  }
  if (op.op === "insert") return {op: "remove", id: op.block.id};
  const {block, ...where} = locate(document.blocks, op.id)!;
  if (op.op === "remove") return {op: "insert", block, ...where};
  if (op.op === "move") return {op: "move", id: op.id, ...where};
  if (op.op === "replace") return {op: "replace", id: op.id, block};
  const keys = fields(op);
  const unset = keys.filter((key) => !(key in block));
  return {
    op: "update", id: op.id,
    set: Object.fromEntries(keys.filter((key) => key in block).map((key) => [key, field(block, key)])),
    ...(unset.length ? {unset} : {}),
  };
}

const sorted = (_key: string, value: unknown): unknown =>
  value && typeof value === "object" && !Array.isArray(value) ? Object.fromEntries(Object.entries(value).sort()) : value;

/** What `document` holds where `ops` reach, key order aside. A moved block counts by its section, not its neighbors. */
function reading(document: BoardDocument, ops: Op[]): string {
  return JSON.stringify(ops.map((op) => {
    if (op.op === "set_title") return document.title;
    if (op.op === "retarget") return [document.target, document.pins];
    if (op.op === "put_lens" || op.op === "remove_lens") return lensOf(document, op).lens ?? null;
    const at = locate(document.blocks, op.op === "insert" ? op.block.id : op.id);
    if (!at) return null;
    if (op.op === "move") return at.parent ?? "";
    return op.op === "update" ? fields(op).map((key) => field(at.block, key) ?? null) : at.block;
  }), sorted);
}

/** The document after `ops` and the ops that take it back. Throws the contract's named refusal. */
export function invert(document: BoardDocument, ops: Op[]): {document: BoardDocument; back: Op[]} {
  const back: Op[] = [];
  for (const op of ops) {
    const next = apply(document, [op]).document;
    back.unshift(inverse(document, op));
    document = next;
  }
  return {document, back};
}

interface Step {
  ops: Op[];
  back: Op[];
  before: string;                                          // the reading `ops` were composed over: what redo needs
  after: string;                                           // and the one they leave: what undo needs
}

interface History {
  done: Step[];
  undone: Step[];
}
type Change = (history: History) => History;

const without = (history: History, step: Step): History =>
  ({done: history.done.filter((held) => held !== step), undone: history.undone.filter((held) => held !== step)});

/** Refusals that sending the same ops again cannot get past. */
const hopeless = (error: unknown): boolean => error instanceof CodeboardError && ["invalid", "not_found"].includes(error.body.error);

export class Writer {
  /** The saved document, as last rendered. */
  saved!: BoardDocument;
  private ahead: BoardDocument | undefined;
  private settled: History = {done: [], undone: []};
  /** What the writes still out will do to the history, in the order they were asked for. A refused one just leaves. */
  private out: Change[] = [];
  private latest?: Promise<Receipt>;
  private mutate: BlockActions["mutate"];

  constructor(mutate: BlockActions["mutate"]) {
    this.mutate = mutate;
  }

  /** What the next op is composed against: the saved document, or ahead of it while writes are out. */
  get document(): BoardDocument {
    return this.out.length ? this.ahead! : this.saved;
  }
  /** The history as it will be if everything out is accepted, so an undo asked for now takes back the latest ask. */
  private get history(): History {
    return this.out.reduce((history, change) => change(history), this.settled);
  }
  get canUndo(): boolean {
    return this.history.done.length > 0;
  }
  get canRedo(): boolean {
    return this.history.undone.length > 0;
  }
  /** The latest write while any is out. It is answered last, and the room refuses it if one before it was refused. */
  get pending(): Promise<Receipt> | undefined {
    return this.out.length ? this.latest : undefined;
  }

  async write(ops: Op[]): Promise<Receipt> {
    const {document, back} = invert(this.document, ops);   // a bad op is refused here, by name, before it is sent
    const step = {ops, back, before: reading(this.document, ops), after: reading(document, ops)};
    return this.send(ops, document, (history) => ({done: [...history.done, step], undone: []}));
  }

  undo(): Promise<void> {
    return this.step(this.history.done.at(-1), "after", "back",
      (history, step) => ({done: without(history, step).done, undone: [...history.undone, step]}));
  }
  redo(): Promise<void> {
    return this.step(this.history.undone.at(-1), "before", "ops",
      (history, step) => ({done: [...history.done, step], undone: without(history, step).undone}));
  }

  private async step(step: Step | undefined, needs: "before" | "after", replay: "ops" | "back",
    move: (history: History, step: Step) => History): Promise<void> {
    if (!step) return;
    const drop = (why: string): Error => {
      this.settled = without(this.settled, step);
      return new Error(`${why}, so this step was dropped from the history`);
    };
    if (reading(this.document, step.ops) !== step[needs]) throw drop("that part of the board has changed since");
    const alone = !this.out.length;                        // stacked on a pending write, a refusal may be that write's
    try {
      await this.send(step[replay], invert(this.document, step[replay]).document, (history) => move(history, step));
    } catch (error) {
      throw alone && hopeless(error) ? drop((error as Error).message) : error;     // otherwise it is still there to try
    }
  }

  /** Sends `ops`, which make `document`. The room sends one at a time and fails whatever was stacked on a failure. */
  private send(ops: Op[], document: BoardDocument, change: Change): Promise<Receipt> {
    const receipt = this.mutate(ops);
    this.latest = receipt;
    this.ahead = document;
    this.out.push(change);
    const leave = (): void => void this.out.splice(this.out.indexOf(change), 1);
    return receipt.then(
      (answer) => {
        leave();
        this.settled = change(this.settled);
        return answer;
      },
      (error) => {
        leave();
        throw error;
      });
  }
}

// Undo history and the clipboard belong to one project's workspace and outlive a switch of view: `actions` is that
// workspace's, one per project. Neither is board content.
const writers = new WeakMap<BlockActions, Map<string, Writer>>();

export function writerFor(actions: BlockActions, boardId: string): Writer {
  const boards = writers.get(actions) ?? new Map<string, Writer>();
  writers.set(actions, boards);
  const writer = boards.get(boardId) ?? new Writer(actions.mutate);
  boards.set(boardId, writer);
  return writer;
}

/** Does this block, or one inside it, carry a drawing's markup and script? */
export const holdsDrawing = (block: Block): boolean =>
  "drawing" in block || (block.kind === "section" && block.children.some(holdsDrawing));

export interface Clip {
  boardId: string;
  imported: boolean;                                       // copied from an imported board: its drawings must not become ours
  block: Block;
  cut: boolean;                                            // pasted on its own board, a cut block moves, ids and all
}
export const clipboard = new WeakMap<BlockActions, Clip>();
