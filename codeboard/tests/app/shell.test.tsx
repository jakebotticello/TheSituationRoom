// The shell under a synthetic host: no room, no dev server, no feature package.
import {useEffect} from "react";
import {afterEach, describe, expect, it, vi} from "vitest";
import type {HostBridge, HostEvent} from "../../src/contracts/bridge.ts";
import {CodeboardError} from "../../src/contracts/model.ts";
import type {SurfaceProps} from "../../src/contracts/renderers.ts";
import type {BoardDocument, Receipt, SourceRef, VersionRecord} from "../../src/contracts/types.ts";
import {createBridge, type HostOptions} from "../../src/app/host.ts";
import {WorkspaceStore} from "../../src/app/store.ts";
import {roomTheme} from "../../src/app/theme.ts";
import {mount} from "../../src/entry.tsx";
import {createRegistry} from "../../src/registry.ts";
import fixture from "../fixtures/board_v1.json";

const board = fixture as unknown as BoardDocument;
const actor = {kind: "human" as const, id: "jake"};
const record = (version = 1, id = board.id, title = board.title): VersionRecord => ({
  boardId: id, version, previousVersion: version - 1, actor, at: "2026-12-04T00:00:00Z", event: "room:1", document: {...board, id, title},
});
const summary = (id: string, title: string, updatedAt: string) => ({
  id, title, targetKind: "commits" as const, version: 1, updatedAt, updatedBy: actor, unread: false, trashed: false,
  relations: {version: 1, dependsOn: [], children: []},
});
const got = (value: VersionRecord) => ({record: value, latest: value.version, relations: {version: 1, dependsOn: [], children: []}, leases: [], trashed: false});
const receipt = (version: number): Receipt => ({
  requestId: "r", boardId: board.id, version, previousVersion: version - 1, event: "room:2", replayed: false, changed: [], quotes: [], stored: record(version),
});
function deferred<T>() {
  let resolve!: (value: T) => void, reject!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => ((resolve = yes), (reject = no)));
  return {promise, resolve, reject};
}

type Answers = Record<string, (args: any, arc: string) => unknown>;

function fakeHost(answers: Answers) {
  const calls: {call: string; arc: string; args: any}[] = [];
  const events = new EventTarget();
  let arc = "HARNESS_demo", watching = 0;
  const host: HostOptions = {
    context: () => ({arc, events}),
    send: async (_path, init) => {
      const request = JSON.parse(init.body as string);
      calls.push(request);
      return new Response(JSON.stringify(await answers[request.call](request.args, request.arc)));
    },
    watch: () => (watching++, () => void watching--),
  };
  return {
    host, calls, watching: () => watching,
    switchTo(next: string) {
      arc = next;
      events.dispatchEvent(new Event("arc"));
    },
  };
}

function Overview({bridge}: SurfaceProps) {
  useEffect(() => void bridge.call("map.overview", {}).catch(() => {}), [bridge]);
  return <p>overview surface</p>;
}
function Presence({record}: SurfaceProps) {
  return <p>presence of {record?.boardId}</p>;
}
const registry = () => createRegistry({
  "./map/index.tsx": async () => ({surface: {id: "map", title: "Map", Component: Overview}, blocks: []}),
  "./collaboration/index.tsx": async () => ({presence: {id: "presence", title: "Presence", Component: Presence}}),
});

const mounted: {dispose(): void}[] = [];
function start(host: HostOptions) {
  const body = document.body.appendChild(document.createElement("div"));
  const handle: ReturnType<typeof mount> = mount(body, host, registry());
  mounted.push(handle);
  return {body, handle};
}
const shows = (body: HTMLElement, text: string) => vi.waitFor(() => expect(body.textContent).toContain(text));

afterEach(() => {
  mounted.splice(0).forEach((handle) => handle.dispose());
  document.body.replaceChildren();
  delete document.documentElement.dataset.theme;
  window.localStorage.clear();
  vi.useRealTimers();
});

describe("mount", () => {
  it("reads nothing until activated, then shows the repository overview when no board is saved", async () => {
    const fake = fakeHost({"board.list": () => ({boards: []}), "map.overview": () => ({document: board, coverage: {status: "full", notes: []}})});
    const {body, handle} = start(fake.host);
    expect(fake.calls).toEqual([]);
    handle.setActive(true);
    await shows(body, "overview surface");
    await shows(body, "demo · HARNESS_demo");
    expect(body.textContent).toContain("unsaved");
    expect(fake.calls.map((c) => c.call)).toEqual(["board.list", "map.overview"]);
    expect(body.textContent).not.toContain("presence of");       // nobody is on a board that is not saved
  });

  it("mounts presence on a saved board with the Ask pane closed, and drops it while the view is hidden", async () => {
    const fake = fakeHost({"board.list": () => ({boards: [summary(board.id, "Newest", "2026-12-03T00:00:00Z")]}), "board.get": () => got(record())});
    const {body, handle} = start(fake.host);
    handle.setActive(true);
    await shows(body, `presence of ${board.id}`);
    expect(body.querySelector(".cb-inspector")).toBeNull();
    handle.setActive(false);
    await vi.waitFor(() => expect(body.textContent).not.toContain("presence of"));
    handle.setActive(true);
    await shows(body, `presence of ${board.id}`);
  });

  it("opens the most recently updated board and names its target and revision", async () => {
    const fake = fakeHost({
      "board.list": () => ({boards: [summary("old", "Old", "2026-12-01T00:00:00Z"), summary(board.id, "Newest", "2026-12-03T00:00:00Z")]}),
      "board.get": ({boardId}) => got(record(3, boardId)),
    });
    const {body, handle} = start(fake.host);
    handle.setActive(true);
    await shows(body, "Commits aaaaaaaa…bbbbbbbb (main…loader)");
    expect(body.textContent).toContain("v3");
    expect(body.textContent).toContain("The board view is not in this build yet (P52-6).");
  });

  it("opens the board the page asks for, over the one the first read would pick", async () => {
    const fake = fakeHost({
      "board.list": () => ({boards: [summary("newest", "Newest", "2026-12-03T00:00:00Z")]}),
      "board.get": ({boardId}) => got(record(1, boardId, `Title of ${boardId}`)),
    });
    const {body, handle} = start(fake.host);
    await handle.open("asked");
    await shows(body, "Title of asked");
    expect(fake.calls.filter((c) => c.call === "board.get").map((c) => c.args.boardId)).toEqual(["asked"]);
  });

  it("drops an old project's late answer after a project change", async () => {
    const late = deferred<unknown>();
    const fake = fakeHost({
      "board.list": (_args, arc) => ({boards: arc === "HARNESS_demo" ? [summary(board.id, "Old project", "2026-12-01T00:00:00Z")] : []}),
      "board.get": () => late.promise,
      "map.overview": () => ({document: {...board, project: {arc: "OTHER", repo: "other"}}, coverage: {status: "full", notes: []}}),
    });
    const {body, handle} = start(fake.host);
    handle.setActive(true);
    await vi.waitFor(() => expect(fake.calls.some((c) => c.call === "board.get")).toBe(true));
    fake.switchTo("OTHER");
    await shows(body, "other · OTHER");
    late.resolve(got(record(1, board.id, "LATE BOARD")));
    await new Promise((done) => setTimeout(done, 20));
    expect(body.textContent).not.toContain("LATE BOARD");
    expect(fake.watching()).toBe(1);
  });

  it("leaves no host watch, project listener or markup behind across repeated mounts", async () => {
    const fake = fakeHost({"board.list": () => ({boards: []}), "map.overview": () => ({document: board, coverage: {status: "full", notes: []}})});
    for (let round = 0; round < 3; round++) {
      const {body, handle} = start(fake.host);
      handle.setActive(true);
      await shows(body, "overview surface");
      handle.dispose();
      expect(body.childNodes).toHaveLength(0);
    }
    const sent = fake.calls.length;
    fake.switchTo("OTHER");
    await new Promise((done) => setTimeout(done, 20));
    expect(fake.watching()).toBe(0);
    expect(fake.calls).toHaveLength(sent);
  });
});

function fakeBridge(answers: Answers) {
  const calls: {call: string; args: any}[] = [];
  const bridge: HostBridge = {
    arc: "HARNESS_demo", theme: () => "dark", subscribe: () => () => {},
    call: async (call, args) => (calls.push({call, args}), (await answers[call](args, "HARNESS_demo")) as never),
  };
  return {bridge, calls};
}

describe("store", () => {
  const opened = async (answers: Answers) => {
    const fake = fakeBridge({"board.get": () => got(record(1)), "board.list": () => ({boards: []}), ...answers});
    let listener!: (event: HostEvent) => void;
    const store = new WorkspaceStore({...fake.bridge, subscribe: (each) => ((listener = each), () => {})});
    await store.open(board.id);
    const hear = (version: number) => listener({type: "board", boardId: board.id, version});
    return {...fake, store, hear};
  };
  const edit = {op: "set_title" as const, title: "x"};

  it("sends writes one at a time, each expecting the version before it", async () => {
    let version = 1;
    const {store, calls} = await opened({"board.mutate": () => receipt(++version)});
    await Promise.all([store.mutate([edit]), store.mutate([edit])]);
    expect(calls.filter((c) => c.call === "board.mutate").map((c) => c.args.expectedVersion)).toEqual([1, 2]);
    expect(store.state.record?.version).toBe(3);
  });

  it("drops what was asked about once the selection moves to another block", async () => {
    const {store} = await opened({});
    store.actions.ask({blockId: "md1"});
    store.actions.select({blockId: "md1"});
    expect(store.state.ask).toEqual({blockId: "md1"});
    store.set({surface: "board", selection: {blockId: "peek"}});      // as the outline selects
    expect(store.state.ask).toBeUndefined();
  });

  it("does not replay writes composed on top of one that conflicted", async () => {
    const {store, calls} = await opened({
      "board.mutate": () => Promise.reject(new CodeboardError({error: "conflict", detail: "board moved on"})),
    });
    const results = await Promise.allSettled([store.mutate([edit]), store.mutate([edit])]);
    expect(results.map((r) => r.status)).toEqual(["rejected", "rejected"]);
    expect(calls.filter((c) => c.call === "board.mutate")).toHaveLength(1);
    expect(calls.filter((c) => c.call === "board.get")).toHaveLength(2);      // only the sent write reopens
    expect(store.state.notice).toContain("board moved on");
  });

  it("gives the old board no write, lease or reopen while another is on the way", async () => {
    const other = deferred<unknown>(), write = deferred<unknown>();
    const {store, calls} = await opened({
      "board.get": ({boardId}) => (boardId === "other" ? other.promise : got(record(1))),
      "board.mutate": () => write.promise,
    });
    const first = store.mutate([edit]);
    const going = store.open("other");
    await expect(store.mutate([edit])).rejects.toThrow("another board");
    store.actions.focus("md1");
    write.reject(new CodeboardError({error: "conflict", detail: "board moved on"}));
    await expect(first).rejects.toThrow("board moved on");
    expect(store.state.notice).toContain("Not saved");
    other.resolve(got(record(1, "other")));
    await going;
    expect(store.state.record?.boardId).toBe("other");
    expect(calls.filter((c) => c.call === "board.get")).toHaveLength(2);
    expect(calls.some((c) => c.call === "lease.acquire")).toBe(false);
  });

  it("keeps the old board's write chain when the switch fails", async () => {
    const write = deferred<unknown>();
    const answers: unknown[] = [write.promise, receipt(3)];
    const {store, calls} = await opened({
      "board.get": ({boardId}) => (boardId === "gone" ? Promise.reject(new Error("no such board")) : got(record(1))),
      "board.mutate": () => answers.shift(),
    });
    const first = store.mutate([edit]);
    await store.open("gone");
    const second = store.mutate([edit]);
    write.resolve(receipt(2));
    await Promise.all([first, second]);
    expect(calls.filter((c) => c.call === "board.mutate").map((c) => c.args.expectedVersion)).toEqual([1, 2]);
  });

  it("does not let an event on the shown board cancel a board being made", async () => {
    const made = deferred<Receipt>();
    const {store, calls, hear} = await opened({
      "board.get": ({boardId}) => got(record(1, boardId)),
      "target.resolve": () => ({target: {kind: "plan"}, pins: {head: {repo: "demo", commit: "b".repeat(40)}}, report: [], notes: []}),
      "board.create": () => made.promise,
    });
    const creating = store.create({kind: "plan"});
    await vi.waitFor(() => expect(calls.some((c) => c.call === "board.create")).toBe(true));
    hear(2);
    made.resolve({...receipt(1), boardId: "new"});
    await creating;
    expect(store.state.record?.boardId).toBe("new");
  });

  it("fetches another writer's version heard while a write was out, whether it saved or failed", async () => {
    const saved = deferred<unknown>(), failed = deferred<unknown>();
    const answers: unknown[] = [saved.promise, failed.promise];
    let head = 1;
    const {store, hear} = await opened({"board.get": () => got(record(head)), "board.mutate": () => answers.shift()});
    const first = store.mutate([edit]);
    hear((head = 3));
    saved.resolve(receipt(2));
    await first;
    await vi.waitFor(() => expect(store.state.record?.version).toBe(3));
    const second = store.mutate([edit]);
    hear((head = 4));
    failed.reject(new Error("room busy"));
    await expect(second).rejects.toThrow("room busy");
    expect([store.state.record?.version, store.state.notice]).toEqual([4, "Not saved: room busy"]);
  });

  it("drops a same-board answer read before a write that has since landed", async () => {
    const stale = deferred<unknown>();
    let reads = 0;
    const {store} = await opened({"board.get": () => (reads++ ? stale.promise : got(record(1))), "board.mutate": () => receipt(2)});
    const again = store.open(board.id);
    await store.mutate([edit]);
    stale.resolve(got(record(1)));
    await again;
    expect([store.state.record?.version, store.state.latest, store.state.opening]).toEqual([2, 2, false]);
  });

  it("releases the lease when the shown board is reopened at an older version", async () => {
    const {store, calls} = await opened({
      "board.get": ({version}) => ({...got(record(version ?? 3)), latest: 3}),
      "lease.acquire": (args) => ({lease: {...args, holder: actor, expiresAt: new Date(Date.now() + 10_000).toISOString()}}),
      "lease.release": () => ({released: true}),
    });
    store.actions.focus("md1");
    await store.open(board.id, 1);
    expect(calls.at(-1)?.call).toBe("lease.release");
  });

  it("lets only the latest open publish", async () => {
    const slow = deferred<unknown>();
    const {bridge} = fakeBridge({"board.get": ({boardId}) => (boardId === "slow" ? slow.promise : got(record(1, "fast")))});
    const store = new WorkspaceStore(bridge);
    const first = store.open("slow");
    await store.open("fast");
    slow.resolve(got(record(1, "slow")));
    await first;
    expect(store.state.record?.boardId).toBe("fast");
  });

  it("keeps a read overview when it is chosen again, and finishes the first read despite a board event", async () => {
    const list = deferred<unknown>();
    let hear!: (event: {type: "board"; boardId: string; version: number}) => void;
    const {bridge, calls} = fakeBridge({"board.list": () => list.promise, "map.overview": () => ({document: board, coverage: {status: "full", notes: []}})});
    const store = new WorkspaceStore({...bridge, subscribe: (listener) => ((hear = listener), () => {})});
    const started = store.start();
    hear({type: "board", boardId: "other", version: 2});
    list.resolve({boards: []});
    await started;
    expect(store.state.ready).toBe(true);
    expect(calls.filter((c) => c.call === "board.list")).toHaveLength(1);
    await store.bridge.call("map.overview", {});
    await store.open();
    expect(store.state.overview?.document.id).toBe(board.id);
  });

  it("shows Trash and its return on a receipt that keeps the version", async () => {
    const {store} = await opened({"board.trash": () => receipt(1), "board.untrash": () => receipt(1)});
    const args = {requestId: "t", boardId: board.id, expectedVersion: 1};
    await store.bridge.call("board.trash", args);
    expect([store.state.trashed, store.readOnly]).toEqual([true, true]);
    await store.bridge.call("board.untrash", args);
    expect([store.state.trashed, store.readOnly]).toEqual([false, false]);
  });

  it("makes a board about a resolved target and opens it, a review on Changes", async () => {
    const pins = {head: {repo: "demo", commit: "b".repeat(40)}};
    let made!: BoardDocument;
    const {bridge, calls} = fakeBridge({
      "target.resolve": ({request}) => ({target: request.kind === "plan" ? {kind: "plan"} : {kind: "commits", head: "b".repeat(40)}, pins, report: [], notes: []}),
      "board.create": ({document}) => ((made = document), {...receipt(1), boardId: document.id}),
      "board.get": ({boardId}) => got(record(1, boardId, made.title)),
      "board.list": () => ({boards: []}),
    });
    const store = new WorkspaceStore(bridge);
    await store.create({kind: "plan"});
    expect(made).toMatchObject({title: "New plan", project: {arc: "HARNESS_demo", repo: "demo"}, target: {kind: "plan"}, pins, blocks: []});
    expect([store.state.record?.boardId, store.state.surface]).toEqual([made.id, "board"]);
    await store.create({kind: "commits", base: "main", head: "loader"});
    expect([store.state.record?.boardId, store.state.surface]).toEqual([made.id, "changes"]);
    expect(made.title).toBe("Commits bbbbbbbb");
    expect(calls.filter((c) => c.call === "board.create")).toHaveLength(2);
  });

  it("resolves a link's pin from where it sits in the document", async () => {
    const {store} = await opened({});
    const section = store.state.record!.document.blocks.find((b) => b.id === "sec1") as Extract<BoardDocument["blocks"][number], {kind: "section"}>;
    const ref = (id: string): SourceRef => (section.children.find((b) => b.id === id) as {ref: SourceRef}).ref;
    store.openSource(ref("peek2"));
    expect(store.state.selection?.ref?.pin).toEqual({repo: "demo", snapshot: "snap1"});
    store.openSource(ref("peek3"));
    expect(store.state.selection?.ref?.pin).toEqual({repo: "demo", commit: "a".repeat(40)});
    expect(store.state.inspectorOpen).toBe(true);
    store.openSource({path: "x.py", side: "head", startLine: 1, endLine: 1});
    expect(store.state.notice).toContain("names no revision");
  });

  it("renews the focused block's lease and leaves no timer after dispose", async () => {
    vi.useFakeTimers();
    const {store, calls} = await opened({
      "lease.acquire": (args) => ({lease: {...args, holder: actor, expiresAt: new Date(Date.now() + 10_000).toISOString()}}),
      "lease.release": () => ({released: true}),
    });
    store.actions.focus("md1");
    await vi.advanceTimersByTimeAsync(5_000);
    expect(calls.filter((c) => c.call === "lease.acquire")).toHaveLength(2);
    store.dispose();
    expect(calls.at(-1)?.call).toBe("lease.release");
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe("composition and theme", () => {
  const View = () => null;
  it("names an absent slot, a missing export and a doubly claimed kind", async () => {
    const files = createRegistry({
      "./changes/index.ts": async () => ({}),
      "./blocks/basic/index.ts": async () => ({blocks: [{kinds: ["code"], View}]}),
      "./blocks/technical/index.ts": async () => ({blocks: [{kinds: ["code"], View}]}),
    });
    expect(await files.surface("map")).toBeNull();
    await expect(files.surface("changes")).rejects.toThrow("src/changes exports no 'surface'");
    await expect(files.blocks()).rejects.toThrow("two renderers for 'code': src/blocks/basic and src/blocks/technical");
  });

  it("stays dark when the system asks for light and the page pins nothing", () => {
    window.matchMedia = vi.fn(() => ({matches: true})) as never;
    expect(roomTheme()).toBe("dark");
    delete (window as {matchMedia?: unknown}).matchMedia;
  });

  it("paints what the page is stamped with, and tells the workspace when the stamp flips", async () => {
    const handle = createBridge(fakeHost({}).host, "HARNESS_demo");
    const heard: HostEvent[] = [];
    handle.bridge.subscribe((event) => heard.push(event));
    document.documentElement.dataset.theme = "light";
    expect(roomTheme()).toBe("light");
    await vi.waitFor(() => expect(heard).toEqual([{type: "theme", theme: "light"}]));
    document.documentElement.dataset.theme = "dark";
    await vi.waitFor(() => expect(heard.at(-1)).toEqual({type: "theme", theme: "dark"}));
    handle.dispose();
    document.documentElement.dataset.theme = "light";
    await new Promise((resolve) => setTimeout(resolve));
    expect(heard).toHaveLength(2);
  });
});
