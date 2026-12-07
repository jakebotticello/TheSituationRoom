// The workspace state for ONE project. A project change disposes the store and builds another, so nothing in flight for
// the old project has anywhere to publish; a board change is guarded by `generation`.
import type {HostBridge, HostEvent, Theme} from "../contracts/bridge.ts";
import {CodeboardError, sourceRefs} from "../contracts/model.ts";
import type {BlockActions, Selection} from "../contracts/renderers.ts";
import type {
  AskContext, BoardDocument, BoardSummary, CallName, Calls, Id, MapOverviewResult, Op, Receipt, SourceRef, TargetRequest, VersionRecord,
} from "../contracts/types.ts";
import {describeTarget} from "./describe.ts";

export type CenterSurface = "board" | "map" | "changes";

export interface WorkspaceState {
  boards: BoardSummary[] | null;                           // null until the first board.list answers
  record: VersionRecord | undefined;                       // absent: the unsaved repository overview
  overview: MapOverviewResult | undefined;                 // the last overview a surface read while no board is open
  latest: number;
  trashed: boolean;
  opening: boolean;
  ready: boolean;                                          // what to show first is settled; surfaces mount only then
  surface: CenterSurface;
  selection: Selection | undefined;
  inspectorOpen: boolean;
  askOpen: boolean;
  active: boolean;                                         // false while the page shows something else
  ask: AskContext | undefined;
  notice: string | undefined;
  theme: Theme;
}

export interface StoreOptions {
  openEvent?: (event: string) => void;
  newId?: () => string;
  storage?: Pick<Storage, "getItem" | "setItem">;
}

const RECEIPT_CALLS: ReadonlySet<CallName> = new Set(["board.create", "board.mutate", "board.restore", "board.trash", "board.untrash"]);

const message = (error: unknown): string => (error instanceof Error ? error.message : String(error));
const refusal = (error: "forbidden" | "unavailable" | "conflict", detail: string) => new CodeboardError({error, detail});

export class WorkspaceStore {
  state: WorkspaceState;
  /** The bridge surfaces get: the host's, with the shell watching the answers that change what it shows. */
  readonly bridge: HostBridge;
  readonly actions: BlockActions;

  private listeners = new Set<() => void>();
  private disposed = false;
  private started = false;
  private generation = 0;
  private listing = 0;
  private leaving = false;                                 // the newest navigation goes to another board, or makes one
  private queue: {tail: Promise<number>; size: number; heard: number} | null = null;   // heard: events it held back
  private lease: {boardId: Id; blockId: Id} | null = null;
  private leaseTurn = 0;
  private leaseTimer: ReturnType<typeof setTimeout> | undefined;
  private unsubscribe: () => void;
  private newId: () => string;

  constructor(private host: HostBridge, private options: StoreOptions = {}) {
    this.newId = options.newId ?? (() => crypto.randomUUID());
    this.state = {
      boards: null, record: undefined, overview: undefined, latest: 0, trashed: false, opening: false, ready: false, surface: "map",
      selection: undefined, inspectorOpen: false, askOpen: false, active: true, ask: undefined, notice: undefined, theme: host.theme(),
    };
    this.bridge = {
      arc: host.arc,
      theme: () => host.theme(),
      subscribe: (listener) => host.subscribe(listener),
      call: async (call, args) => {
        const generation = this.generation;
        const result = await host.call(call, args);
        this.observe(call, result, generation);
        return result;
      },
    };
    this.actions = {
      openSource: (ref) => this.openSource(ref),
      openEvent: (event) => (this.options.openEvent ? this.options.openEvent(event) : this.set({notice: `${event} cannot be opened here`})),
      mutate: (ops) => this.mutate(ops),
      ask: (context) => this.set({ask: context, askOpen: true}),
      select: (selection) => this.set({selection}),
      focus: (blockId) => this.focus(blockId),
      loadAsset: (assetId) => this.bridge.call("asset.get", {assetId}),
    };
    this.unsubscribe = host.subscribe((event) => this.hear(event));
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  };
  snapshot = (): WorkspaceState => this.state;

  get readOnly(): boolean {
    const {record, latest, trashed} = this.state;
    return !!record && (trashed || record.version < latest);
  }

  get document(): BoardDocument | undefined {
    return this.state.record?.document ?? this.state.overview?.document;
  }

  /** While another board is on the way, the one still shown takes no new write or lease and is not reopened over it. */
  private get departing(): boolean {
    return this.leaving && this.state.opening;
  }

  set(patch: Partial<WorkspaceState>): void {
    if (this.disposed) return;
    const moved = patch.selection && patch.selection.blockId !== this.state.selection?.blockId;
    if (moved && patch.selection?.blockId !== this.state.ask?.blockId) patch = {ask: undefined, ...patch};   // what was asked about does not follow
    this.state = {...this.state, ...patch};
    for (const listener of [...this.listeners]) listener();
  }

  /** The first activation: the catalog, then the board last open here, else the newest, else the repository overview. */
  async start(): Promise<void> {
    if (this.started || this.disposed) return;
    this.started = true;
    const generation = this.generation;
    const boards = await this.refresh();
    if (!boards) {
      this.started = false;                                // the next activation tries again
      return;
    }
    if (generation !== this.generation) return;            // something was opened while the list was read
    const live = boards.filter((board) => !board.trashed);
    const last = this.options.storage?.getItem(this.lastKey);
    const pick = live.find((board) => board.id === last) ?? [...live].sort((a, b) => b.updatedAt.localeCompare(a.updatedAt))[0];
    if (pick) await this.open(pick.id);
    else this.set({ready: true});
  }

  async refresh(): Promise<BoardSummary[] | null> {
    const turn = ++this.listing;
    try {
      const {boards} = await this.host.call("board.list", {includeTrashed: true});
      if (turn !== this.listing || this.disposed) return null;
      this.set({boards});
      return boards;
    } catch (error) {
      if (turn === this.listing) this.set({notice: `The board list could not be read: ${message(error)}`});
      return null;
    }
  }

  /** A new board about `request`: the plan, commits, a pull request or the working files. A review opens on Changes. */
  async create(request: TargetRequest): Promise<void> {
    if (this.disposed) return;
    const generation = ++this.generation;                  // an explicit choice: the first read opens nothing over it
    this.leaving = true;
    this.set({opening: true, notice: undefined});
    try {
      const {target, pins, notes} = await this.host.call("target.resolve", {requestId: this.newId(), request});
      if (generation !== this.generation) return;
      const repo = (pins.head ?? pins.base)?.repo;
      if (!repo) throw refusal("unavailable", "the target names no repository");
      const title = target.kind === "plan" ? "New plan" : describeTarget(target);
      const document: BoardDocument = {schema: 1, id: this.newId(), project: {arc: this.host.arc, repo}, title, target, pins, blocks: [], lenses: []};
      const receipt = await this.host.call("board.create", {requestId: this.newId(), document});
      if (generation !== this.generation) return;
      void this.refresh();
      const opened = this.open(receipt.boardId, undefined, target.kind === "plan" ? "board" : "changes");
      const mine = this.generation;
      await opened;
      if (notes.length && mine === this.generation) this.set({notice: notes.join(" · ")});
    } catch (error) {
      if (generation === this.generation) this.set({opening: false, ready: true, notice: `The board could not be created: ${message(error)}`});
    }
  }

  /** `boardId` absent shows the unsaved repository overview. */
  async open(boardId?: Id, version?: number, surface: CenterSurface = "board"): Promise<void> {
    if (this.disposed) return;
    const {record, ready, opening} = this.state;
    if (boardId === undefined && !record && ready && !opening) {
      this.set({surface: "map"});                          // already here: what the map has read stays
      return;
    }
    const generation = ++this.generation;
    const same = boardId !== undefined && boardId === this.state.record?.boardId;
    this.leaving = !same;
    if (!same) this.focus(null);
    if (boardId === undefined) {
      this.queue = null;
      this.set({record: undefined, overview: undefined, latest: 0, trashed: false, opening: false, ready: true, surface: "map", selection: undefined, ask: undefined, notice: undefined});
      return;
    }
    this.set({opening: true, notice: undefined, ...(same ? {} : {selection: undefined, ask: undefined})});
    try {
      const got = await this.host.call("board.get", version === undefined ? {boardId} : {boardId, version});
      if (generation !== this.generation) return;
      if (same && version === undefined && got.latest < this.state.latest) {
        this.set({opening: false});                        // read before a write whose receipt is already shown
        return;
      }
      this.options.storage?.setItem(this.lastKey, boardId);
      if (!same) this.queue = null;                        // only now: a failed switch keeps the old board's chain
      this.set({
        record: got.record, overview: undefined, latest: got.latest, trashed: got.trashed, opening: false, ready: true,
        ...(same ? {} : {surface}),
      });
      if (this.readOnly) this.focus(null);
    } catch (error) {
      if (generation === this.generation) this.set({opening: false, ready: true, notice: `The board could not be opened: ${message(error)}`});
    }
  }

  /** Writes are sent one at a time. One queued behind another expects that write's version; if that write fails, the
   *  ones composed on top of it fail too rather than being replayed onto a document their author never saw. */
  mutate(ops: Op[]): Promise<Receipt> {
    const record = this.state.record;
    if (!record) return Promise.reject(refusal("unavailable", "there is no saved board to change"));
    if (this.departing) return Promise.reject(refusal("unavailable", "another board is being opened"));
    if (this.readOnly) return Promise.reject(refusal("forbidden", "this version is read-only"));
    const queue = (this.queue ??= {tail: Promise.resolve(record.version), size: 0, heard: 0});
    queue.size++;
    let tried = false;
    const sent = queue.tail.then((expectedVersion) => {
      tried = true;
      return this.bridge.call("board.mutate", {requestId: this.newId(), boardId: record.boardId, expectedVersion, ops});
    });
    queue.tail = sent.then((receipt) => receipt.version);
    queue.tail.then(() => {
      if (--queue.size > 0 || this.queue !== queue) return;
      this.queue = null;
      // A version newer than our receipts is another writer's.
      if (queue.heard > this.state.latest) this.hear({type: "board", boardId: record.boardId, version: queue.heard});
    }, () => {
      if (this.queue === queue) this.queue = null;
    });
    return sent.catch(async (error) => {
      if (!tried || this.state.record?.boardId !== record.boardId) throw error;     // untried: the failed one reports
      const stale = (error instanceof CodeboardError && error.body.error === "conflict") || queue.heard > this.state.latest;
      if (stale && !this.departing) {
        await this.open(record.boardId);
        if (this.departing || this.state.record?.boardId !== record.boardId) throw error;    // the user has moved on
      }
      this.set({notice: `Not saved: ${message(error)}`});
      throw error;
    });
  }

  openSource(ref: SourceRef): void {
    const document = this.document;
    let pin = ref.pin;
    try {
      pin = (document && sourceRefs(document).find((source) => source.ref === ref)?.pin) ?? pin;
    } catch (error) {
      this.set({notice: `The source link could not be resolved: ${message(error)}`});
      return;
    }
    if (!pin) {
      this.set({notice: `${ref.path}: this link names no revision, so it cannot be opened`});
      return;
    }
    this.set({selection: {...this.state.selection, ref: {...ref, pin}}, inspectorOpen: true});
  }

  /** The human edit lease follows the focused block and is renewed at half its life. */
  focus(blockId: Id | null): void {
    const boardId = this.state.record?.boardId;
    const next = blockId && boardId && !this.readOnly && !this.departing ? {boardId, blockId} : null;
    if (next?.boardId === this.lease?.boardId && next?.blockId === this.lease?.blockId) return;
    const turn = ++this.leaseTurn;
    clearTimeout(this.leaseTimer);
    if (this.lease) this.release(this.lease);
    this.lease = next;
    if (next) void this.acquire(next, turn);
  }

  private async acquire(lease: {boardId: Id; blockId: Id}, turn: number): Promise<void> {
    try {
      const {lease: held} = await this.host.call("lease.acquire", lease);
      if (turn !== this.leaseTurn) {
        if (this.lease?.blockId !== lease.blockId) this.release(lease);      // focus left while it was being taken
        return;
      }
      const wait = Math.max(1000, (Date.parse(held.expiresAt) - Date.now()) / 2);
      this.leaseTimer = setTimeout(() => void this.acquire(lease, turn), wait);
    } catch (error) {
      if (turn !== this.leaseTurn) return;
      this.lease = null;
      this.set({notice: `This block is not held for you: ${message(error)}`});
    }
  }

  private release(lease: {boardId: Id; blockId: Id}): void {
    // A failed release is not worth a notice: the lease expires on its own.
    this.host.call("lease.release", lease).catch(() => {});
  }

  private get lastKey(): string {
    return `codeboard:last:${this.host.arc}`;
  }

  private observe<N extends CallName>(call: N, result: Calls[N]["result"], generation: number): void {
    if (this.disposed) return;
    if (call === "map.overview") {
      if (generation === this.generation && !this.state.record) this.set({overview: result as MapOverviewResult});
      return;
    }
    const receipt = call === "transfer.import" ? (result as Calls["transfer.import"]["result"]).receipt : RECEIPT_CALLS.has(call) ? (result as Receipt) : null;
    if (!receipt) return;
    const record = this.state.record;
    if ((call === "board.create" || call === "transfer.import") && generation === this.generation) {
      void this.open(receipt.boardId);
    } else if (record?.boardId === receipt.boardId) {
      if (call === "board.trash" || call === "board.untrash") {            // Trash keeps the version
        if (call === "board.trash") this.focus(null);
        this.set({trashed: call === "board.trash"});
      } else if (receipt.version > record.version) {
        const following = record.version >= this.state.latest;             // a historical view stays where it is
        this.set({latest: Math.max(this.state.latest, receipt.version), ...(following ? {record: receipt.stored} : {})});
      }
    }
    void this.refresh();
  }

  private hear(event: HostEvent): void {
    if (event.type === "theme") this.set({theme: event.theme});
    if (event.type !== "board" || !this.state.ready) return;          // the first read is fresh anyway; do not supersede it
    void this.refresh();
    const record = this.state.record;
    if (record?.boardId !== event.boardId || event.version <= this.state.latest) return;
    if (record.version < this.state.latest) this.set({latest: event.version});
    else if (this.queue) this.queue.heard = Math.max(this.queue.heard, event.version);      // judged when it settles
    else if (!this.departing) void this.open(event.boardId);
  }

  dispose(): void {
    if (this.disposed) return;
    this.focus(null);
    this.disposed = true;
    this.generation++;
    this.unsubscribe();
    this.listeners.clear();
  }
}
