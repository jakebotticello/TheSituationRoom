// The Changes view against a synthetic room that keeps the viewed marks, so a second mount stands for a reload.
import {createRoot, type Root} from "react-dom/client";
import {afterEach, describe, expect, it, vi} from "vitest";
import {surface} from "../../src/changes/index.ts";
import type {HostBridge} from "../../src/contracts/bridge.ts";
import {CodeboardError} from "../../src/contracts/model.ts";
import type {BlockActions} from "../../src/contracts/renderers.ts";
import type {VersionRecord, ViewedMark} from "../../src/contracts/types.ts";
import {head, raw, record, structure} from "./fixture.ts";

function room(structural = true, compared = raw) {
  let marks: ViewedMark[] = [];
  const call = vi.fn(async (name: string, args: any) => {
    if (name === "compare.raw") return compared;
    if (name === "compare.structural") {
      if (!structural) throw new CodeboardError({error: "unavailable", detail: "no semantic runtime"});
      return structure;
    }
    if (name === "viewed.get") return {marks};
    if (name === "viewed.set") {
      marks = args.viewed ? [...marks, ...args.marks] : marks.filter((mark) => !args.marks.some((other: ViewedMark) => other.hunk === mark.hunk && other.path === mark.path));
      return {requestId: args.requestId, event: "room:2", replayed: false, marks};
    }
    if (name === "source.read") return {rev: args.rev, path: args.path, status: "ok", text: "x = 10\ny = 20\nz = 30\n"};
    throw new Error(`unexpected ${name}`);
  });
  const bridge: HostBridge = {arc: "HARNESS_demo", theme: () => "dark", subscribe: () => () => {}, call: call as unknown as HostBridge["call"]};
  return {bridge, call};
}

const actions = () => ({openSource: vi.fn(), ask: vi.fn(), mutate: vi.fn(async () => ({}))}) as unknown as BlockActions;

let roots: Root[] = [];
afterEach(() => {
  for (const root of roots.splice(0)) root.unmount();
  document.body.replaceChildren();
});

function show(bridge: HostBridge, held: BlockActions, shown: VersionRecord | undefined = record) {
  const body = document.body.appendChild(document.createElement("div"));
  const root = createRoot(body);
  roots.push(root);
  root.render(<surface.Component bridge={bridge} record={shown} readOnly={false} actions={held} />);
  const find = <T extends Element>(selector: string, text: string) => vi.waitFor(() => {
    const found = [...body.querySelectorAll<HTMLElement>(selector)].find((item) => item.textContent?.includes(text));
    expect(found, text).toBeTruthy();
    return found as unknown as T;
  });
  const says = (text: string) => vi.waitFor(() => expect(body.textContent).toContain(text));
  return {body, find, says, button: (text: string) => find<HTMLButtonElement>("button", text)};
}

function type(field: HTMLInputElement | HTMLSelectElement, value: string, event: "input" | "change") {
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), "value")!.set!.call(field, value);
  field.dispatchEvent(new Event(event, {bubbles: true}));
}

describe("changes surface", () => {
  it("reconciles lenses with the remainder and keeps what was marked viewed across a reload", async () => {
    const {bridge, call} = room();
    const first = show(bridge, actions());
    await first.says("5 changed lines in 2 files");
    await first.says("structural summary");
    await first.button("Values · 2 lines");
    await first.button("Uncategorized · 3 lines");
    await first.says("Viewed 0 of 5 lines");
    const tick = await first.find<HTMLLabelElement>("label", "File viewed");
    tick.querySelector("input")!.click();
    await first.says("Viewed 5 of 5 lines, 1 of 2 files");
    expect(call).toHaveBeenCalledWith("viewed.set", expect.objectContaining(
      {boardId: "board-1", version: 2, viewed: true, marks: [{path: "app/main.py", hunk: "h1"}]}));
    const again = show(bridge, actions());
    await again.says("Viewed 5 of 5 lines, 1 of 2 files");
  });

  it("ticks only the hunks a filter shows, and says so", async () => {
    const [main, logo] = raw.files;
    const second = {id: "h2", oldStart: 20, oldLines: 1, newStart: 21, newLines: 1, lines: ["-a = 1", "+a = 2"]};
    const {bridge, call} = room(false, {...raw, files: [{...main, hunks: [...main.hunks, second]}, logo]});
    const view = show(bridge, actions());
    await view.says("Viewed 0 of 7 lines");
    (await view.button("Values · 2 lines")).click();
    const tick = await view.find<HTMLLabelElement>("label", "Shown hunks viewed");
    tick.querySelector("input")!.click();
    await view.says("Viewed 5 of 7 lines, 0 of 2 files");
    expect(call).toHaveBeenCalledWith("viewed.set", expect.objectContaining({marks: [{path: "app/main.py", hunk: "h1"}]}));
  });

  it("retries a failed read of the marks, then sends ticks one at a time and re-reads after a failed last one", async () => {
    const {bridge, call} = room(false);
    const answer = call.getMockImplementation()!;
    const writes: Array<(error: Error) => void> = [];
    let reads = 0;
    call.mockImplementation(async (name: string, args: any) => {
      if (name === "viewed.get" && !reads++) throw new Error("the room is restarting");
      if (name === "viewed.set") return new Promise<never>((_, reject) => writes.push(reject));
      return answer(name, args);
    });
    const view = show(bridge, actions());
    await view.says("Viewed marks unavailable");
    (await view.button("Retry")).click();
    await view.says("Viewed 0 of 5 lines");
    const input = (await view.find<HTMLLabelElement>("label", "File viewed")).querySelector("input")!;
    input.click();
    input.click();
    await vi.waitFor(() => expect(writes).toHaveLength(1));
    writes[0](new Error("first refused"));
    await view.says("Not marked: first refused");
    await vi.waitFor(() => expect(writes).toHaveLength(2));
    expect(reads).toBe(2);
    writes[1](new Error("second refused"));
    await view.says("Not marked: second refused");
    await vi.waitFor(() => expect(reads).toBe(3));
  });

  it("expands a labelled summary to the exact pinned source and the raw diff", async () => {
    const {bridge, call} = room();
    const held = actions();
    const view = show(bridge, held);
    await view.says("structural summary: an outline, not the code");
    (await view.button("Exact source")).click();
    await view.says("z = 30");
    expect(call).toHaveBeenCalledWith("source.read", {rev: head, path: "app/main.py", startLine: 2, endLine: 4});
    (await view.button("Diff")).click();
    await view.says("@@ -1,3 +1,4 @@");
    (await view.button("head 2-4")).click();
    expect(held.openSource).toHaveBeenCalledWith({path: "app/main.py", side: "head", startLine: 2, endLine: 4, pin: head});
  });

  it("writes lenses through the board: a new one, then a file added to it", async () => {
    const {bridge} = room();
    const held = actions();
    const view = show(bridge, held);
    await view.says("structural summary");
    type(view.body.querySelector<HTMLSelectElement>("select")!, "art", "change");
    (await view.button("Add file to lens")).click();
    expect(held.mutate).toHaveBeenLastCalledWith([{op: "put_lens", lens: expect.objectContaining({id: "art", paths: ["assets", "app/main.py"]})}]);
    const name = view.body.querySelector<HTMLInputElement>("input[aria-label='New lens name']")!;
    await vi.waitFor(() => expect(name.disabled).toBe(false));
    type(name, "Risky", "input");
    const create = await view.button("Create lens");
    await vi.waitFor(() => expect(create.disabled).toBe(false));
    create.click();
    expect(held.mutate).toHaveBeenLastCalledWith([{op: "put_lens", lens: expect.objectContaining({title: "Risky", paths: [], ranges: []})}]);
  });

  it("falls back to raw lines when the structural reading is unavailable, and says so", async () => {
    const view = show(room(false).bridge, actions());
    await view.says("The structural view is unavailable: no semantic runtime");
    await view.says("+x = 10");
    await view.says("Binary file: there are no lines to show.");
  });

  it("says what it cannot compare instead of comparing nothing", async () => {
    const {bridge, call} = room();
    const headOnly = {...record, document: {...record.document, pins: {head}, lenses: [], target: {kind: "commits" as const, head: head.commit!}}};
    await show(bridge, actions(), headOnly).says("does not pin both a base and a head revision");
    expect(call).not.toHaveBeenCalled();
  });
});
