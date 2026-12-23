// The source inspector against a synthetic room. jsdom cannot run Monaco, so the reader is stood in for; what it was
// given is what is checked.
import {createRoot, type Root} from "react-dom/client";
import {afterEach, describe, expect, it, vi} from "vitest";
import {WorkspaceStore} from "../../src/app/store.ts";
import type {HostBridge} from "../../src/contracts/bridge.ts";
import type {BlockActions, SurfaceModule, SurfaceProps} from "../../src/contracts/renderers.ts";
import type {SourceRef} from "../../src/contracts/types.ts";
import {surface as languages} from "../../src/languages/index.tsx";
import {surface} from "../../src/source/index.ts";
import {base, head, record} from "../changes/fixture.ts";

const reader = vi.hoisted(() => ({shown: [] as any[], revealed: [] as any[], disposed: 0, line: 2, selection: [2, 3]}));
vi.mock("../../src/source/monaco.ts", () => ({
  createViewer: (_host: HTMLElement, shown: any) => {
    reader.shown.push(shown);
    return {
      setTheme() {}, cursor: () => ({line: reader.line, column: 1}), selected: () => reader.selection,
      reveal: (lines: any) => void reader.revealed.push(lines), dispose: () => void reader.disposed++,
    };
  },
}));

function room() {
  const call = vi.fn(async (name: string, args: any) => {
    if (name === "source.read") {
      if (args.path.endsWith(".png")) return {rev: args.rev, path: args.path, status: "binary"};
      if (args.path.endsWith("empty.py")) return {rev: args.rev, path: args.path, status: "ok", text: "", totalLines: 0};
      return {rev: args.rev, path: args.path, status: "ok", text: "a\nb\nc\n", totalLines: 3, language: "python"};
    }
    if (name === "source.tree") return {rev: args.rev, truncated: false, entries: [{path: "logo.png", type: "file"}]};
    if (name === "source.search") return {rev: args.rev, truncated: false, matches: [{path: "app/util.py", line: 3, text: "c"}]};
    if (name === "lsp.status") return {servers: [{language: "python", state: "ready"}]};
    if (name === "lsp.query") return {status: "unavailable", locations: [], symbols: [], detail: "no Python server is installed"};
    throw new Error(`unexpected ${name}`);
  });
  const bridge: HostBridge = {arc: "HARNESS_demo", theme: () => "dark", subscribe: () => () => {}, call: call as unknown as HostBridge["call"]};
  return {bridge, call};
}

let root: Root;
afterEach(() => {
  root.unmount();
  document.body.replaceChildren();
  reader.shown.length = 0;
  reader.revealed.length = 0;
  Object.assign(reader, {line: 2, selection: [2, 3]});
});

/** `beside` is a second surface drawn from the same selection, as the workspace draws the panels beside the pane. */
function show(bridge: HostBridge, selection?: SurfaceProps["selection"], beside?: SurfaceModule) {
  const body = document.body.appendChild(document.createElement("div"));
  const store = new WorkspaceStore(bridge);   // the workspace's own openSource: a move comes back as it does there
  const openSource = (to: SourceRef) => { store.openSource(to); follow(store.snapshot().selection); };
  const actions = {ask: vi.fn(), openSource} as unknown as BlockActions;
  const draw = (to: SurfaceProps["selection"]) => (
    <>
      <surface.Component bridge={bridge} record={record} readOnly={false} selection={to} actions={actions} />
      {beside && <beside.Component bridge={bridge} record={record} readOnly={false} selection={to} actions={actions} />}
    </>
  );
  root = createRoot(body);
  root.render(draw(selection));
  const says = (text: string) => vi.waitFor(() => expect(body.textContent).toContain(text));
  const button = (text: string) => vi.waitFor(() => {
    const found = [...body.querySelectorAll("button")].find((item) => item.textContent === text && !item.disabled);
    expect(found, text).toBeTruthy();
    return found!;
  });
  const follow = (to: SurfaceProps["selection"]) => root.render(draw(to));
  const moved = () => store.snapshot().selection?.ref;    // what the other surfaces are on
  const search = async (text: string, hit: string) => {   // the browser's own search box, then the match that starts with `hit`
    (await button("Files and search")).click();
    const box = await vi.waitFor(() => {
      const found = body.querySelector<HTMLInputElement>('input[aria-label="Search this revision"]');
      expect(found).toBeTruthy();
      return found!;
    });
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(box, text);
    box.dispatchEvent(new Event("input", {bubbles: true}));
    (await button("Search")).click();
    (await vi.waitFor(() => {
      const found = [...body.querySelectorAll<HTMLButtonElement>(".cb-browse .cb-list button")].find((item) => item.textContent?.startsWith(hit));
      expect(found, hit).toBeTruthy();
      return found!;
    })).click();
  };
  return {body, actions, says, button, follow, moved, search};
}

const ref = {path: "app/main.py", side: "head" as const, startLine: 2, endLine: 3, pin: head, quote: {first: "b", last: "c"}};

describe("source inspector", () => {
  it("reads the cited lines at their pin, asks about a selection and switches sides without carrying the lines over", async () => {
    const {bridge, call} = room();
    const view = show(bridge, {ref});
    (await view.button("Ask about the selected lines")).click();
    expect(call).toHaveBeenCalledWith("source.read", {rev: head, path: "app/main.py"});
    expect(reader.shown.at(-1)).toMatchObject({text: "a\nb\nc\n", lines: [2, 3]});
    expect(view.body.textContent).not.toContain("not the ones the link quoted");
    expect(view.actions.ask).toHaveBeenCalledWith({ref: {path: "app/main.py", side: "head", startLine: 2, endLine: 3, pin: head}, comparison: {base, head}});
    (await view.button("base")).click();
    await vi.waitFor(() => expect(call).toHaveBeenCalledWith("source.read", {rev: base, path: "app/main.py"}));
    await vi.waitFor(() => expect(reader.shown).toHaveLength(2));
    expect(reader.shown[1].lines).toBeUndefined();
    expect(view.moved()).toMatchObject({path: "app/main.py", side: "base", pin: base, startLine: 1, endLine: 1});
    expect(view.body.textContent).not.toContain("· lines");
    (await view.button("head")).click();                      // back on the link's side: its lines and quote again
    await vi.waitFor(() => expect(reader.shown).toHaveLength(3));
    expect(reader.shown[2].lines).toEqual([2, 3]);
    expect(view.moved()).toMatchObject({side: "head", pin: head, startLine: 2, endLine: 3, quote: ref.quote});
  });

  it("moves the workspace to a file opened from the list, claiming lines only for a link that cites them", async () => {
    const view = show(room().bridge, {ref});
    (await view.button("Files and search")).click();
    (await view.button("logo.png")).click();
    await view.says("A binary file.");
    expect(view.moved()).toMatchObject({path: "logo.png", side: "head", pin: head, startLine: 1, endLine: 1});
    expect(view.body.textContent).not.toContain("· lines");
    view.follow({ref: {path: "logo.png", side: "head", startLine: 1, endLine: 1, pin: head}});    // from outside it cites line 1
    await view.says("· lines 1-1");
  });

  it("moves the workspace to a search match, on the line the match is on", async () => {
    const {bridge, call} = room();
    const view = show(bridge, {ref});
    await view.search("c", "app/util.py:3");
    await vi.waitFor(() => expect(view.moved()).toMatchObject({path: "app/util.py", side: "head", pin: head, startLine: 3, endLine: 3}));
    expect(call).toHaveBeenCalledWith("source.search", {rev: head, query: "c"});
    await view.says("· lines 3-3");
  });

  it("keeps the language panel on the file, side and revision the pane is on, whichever way the pane moves", async () => {
    const view = show(room().bridge, {ref}, languages);
    const named = () => view.body.querySelector(".cb-lsp header p")?.textContent;
    const says = (text: string) => vi.waitFor(() => expect(named()).toBe(text));
    await says(`app/main.py · head @ ${head.commit!.slice(0, 8)}`);
    (await view.button("Files and search")).click();
    (await view.button("logo.png")).click();                                      // from the file list
    await says(`logo.png · head @ ${head.commit!.slice(0, 8)}`);
    await view.search("c", "app/util.py:3");                                      // from a search match
    await says(`app/util.py · head @ ${head.commit!.slice(0, 8)}`);
    (await view.button("base")).click();                                          // across to the base
    await says(`app/util.py · base @ ${base.commit!.slice(0, 8)}`);
    (await view.button("head")).click();                                          // and back
    await says(`app/util.py · head @ ${head.commit!.slice(0, 8)}`);
  });

  it("warns when the pinned lines are not what the link quoted, and names an unavailable language service", async () => {
    const view = show(room().bridge, {ref: {...ref, quote: {first: "z", last: "c"}}});
    await view.says("not the ones the link quoted");
    (await view.button("Definition")).click();
    await view.says("Definition: unavailable. no Python server is installed");
  });

  it("reveals every link to the file on screen in place, keeping what was looked up", async () => {
    const {bridge, call} = room();
    const view = show(bridge, {ref});
    (await view.button("Definition")).click();
    await view.says("Definition: unavailable");
    view.follow({ref: {...ref, startLine: 1, endLine: 1, quote: undefined}});
    await vi.waitFor(() => expect(reader.revealed.at(-1)).toEqual([1, 1]));
    const before = reader.revealed.length;
    view.follow({ref: {...ref, startLine: 1, endLine: 1, quote: undefined}});    // the same target, followed again
    await vi.waitFor(() => expect(reader.revealed.length).toBe(before + 1));
    expect(view.body.textContent).toContain("Definition: unavailable");
    expect(reader.shown).toHaveLength(1);
    expect(call.mock.calls.filter(([name]) => name === "source.read")).toHaveLength(1);
  });

  it("never asks about a line the room's file does not have", async () => {
    const {bridge, call} = room();
    const view = show(bridge, {ref});
    Object.assign(reader, {line: 4, selection: [3, 4]});     // the empty line a reader shows after the final newline
    (await view.button("Ask about the selected lines")).click();
    expect(view.actions.ask).toHaveBeenCalledWith(expect.objectContaining({ref: expect.objectContaining({startLine: 3, endLine: 3})}));
    (await view.button("Hover")).click();
    expect(call).toHaveBeenCalledWith("lsp.query", {rev: head, path: "app/main.py", query: "hover", line: 3, column: 1});
    view.follow({ref: {path: "app/empty.py", side: "head", startLine: 1, endLine: 1, pin: head}});
    await vi.waitFor(() => expect(reader.shown).toHaveLength(2));
    await view.button("Symbols");
    const disabled = [...view.body.querySelectorAll("button")].filter((item) => item.disabled).map((item) => item.textContent);
    expect(disabled).toEqual(["Ask about the selected lines", "Definition", "References", "Hover"]);
  });

  it("browses beside a source at that source's own revision and says which", async () => {
    const {bridge, call} = room();
    const view = show(bridge, {ref: {path: "app/main.py", side: "base", startLine: 1, endLine: 1, pin: base}});
    (await view.button("Files and search")).click();
    await view.says(`Browsing base @ ${base.commit!.slice(0, 8)}`);
    expect(call).toHaveBeenCalledWith("source.tree", {rev: base});
    expect(view.body.querySelector("select")).toBeNull();
  });

  it("browses the pinned revision with nothing selected and only names a binary file", async () => {
    const {bridge, call} = room();
    const view = show(bridge);
    (await view.button("logo.png")).click();
    await view.says("A binary file. It is not rendered or run.");
    expect(call).toHaveBeenCalledWith("source.tree", {rev: head});
    expect(reader.shown).toEqual([]);
  });
});
