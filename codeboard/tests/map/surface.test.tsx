// The Map view against a synthetic bridge: the outline, the evidence, the way into source and the minimap. jsdom has no
// Worker, so a stand-in answers for the layout engine; it places nothing and every box takes the layout's default size.
import { createRoot } from "react-dom/client";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { HostBridge } from "../../src/contracts/bridge.ts";
import { check } from "../../src/contracts/model.ts";
import type { BlockActions } from "../../src/contracts/renderers.ts";
import type { BoardCreateArgs, MapOverviewResult, Rev, SoftwareMapBlock, VersionRecord } from "../../src/contracts/types.ts";
import { surface } from "../../src/map/index.ts";

const gate = vi.hoisted(() => ({ layout: Promise.resolve(), made: 0, ended: 0 }));    // layout: replaced to hold or fail one
vi.mock("../../src/map/engine.ts", () => ({
  engine: async () => {
    gate.made += 1;
    return { layout: async (graph: unknown) => { await gate.layout; return graph; }, terminateWorker: () => { gate.ended += 1; } };
  },
}));

// jsdom has no viewport to measure, so what the map asks to bring into view is recorded, with whether it had placed it yet
const centred = vi.hoisted(() => [] as { id: string; placed: boolean }[]);
vi.mock("@xyflow/react", async (original) => {
  const real = await original<typeof import("@xyflow/react")>();
  return { ...real, useReactFlow: () => {
    const flow = real.useReactFlow();
    return { ...flow, fitView: (options?: Parameters<typeof flow.fitView>[0]) => {
      const id = options?.nodes?.[0]?.id;
      if (id) centred.push({ id, placed: !!flow.getNode(id) });
      return flow.fitView(options);
    } };
  } };
});

const head: Rev = { repo: "demo", commit: "b".repeat(40) };
const ref = { path: "app/main.py", side: "head" as const, startLine: 1, endLine: 4 };
const answer: MapOverviewResult = {
  coverage: { status: "partial", notes: ["1 files listed without a parser"] },
  document: {
    schema: 1, id: "overview-1", project: { arc: "HARNESS_demo", repo: "demo" }, title: "Overview", target: { kind: "plan" },
    pins: { head }, lenses: [],
    blocks: [{ id: "map", kind: "software_map", relations: [], elements: [
      { id: "system", label: "demo", level: "system", provenance: "discovered" },
      { id: "d1", label: "app", level: "container", provenance: "discovered", parent: "system" },
      { id: "f1", label: "main.py", level: "component", provenance: "discovered", parent: "d1", refs: [ref] },
    ] }],
  },
};

beforeAll(() => {
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
});
afterEach(() => document.body.replaceChildren());

describe("map surface", () => {
  it("opens on the discovered overview and walks by keyboard down to pinned source", async () => {
    expect(check("MapOverviewResult", answer)).toEqual([]);
    const bridge: HostBridge = { arc: "HARNESS_demo", theme: () => "dark", subscribe: () => () => {},
      call: vi.fn(async () => answer) as unknown as HostBridge["call"] };
    const actions = { openSource: vi.fn(), select: vi.fn() } as unknown as BlockActions;
    const body = document.body.appendChild(document.createElement("div"));
    const root = createRoot(body);
    root.render(<surface.Component bridge={bridge} readOnly={false} actions={actions} />);
    const button = (text: string) => vi.waitFor(() => {
      const found = [...body.querySelectorAll("button")].find((item) => item.textContent === text);
      expect(found, text).toBeTruthy();
      return found!;
    });
    const app = await button("app");
    expect(body.textContent).toContain("Partial coverage");
    expect(body.textContent).not.toContain("main.py");
    app.focus();
    app.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }));
    (await button("main.py")).click();
    (await button("Open app/main.py:1-4")).click();
    expect(actions.openSource).toHaveBeenCalledWith({ ...ref, pin: head });
    expect(actions.select).toHaveBeenCalledWith({ blockId: "map", subId: "f1" });
    expect(bridge.call).toHaveBeenCalledExactlyOnceWith("map.overview", {});
    root.unmount();
  });

  it("gives the minimap a box for every laid-out node", async () => {
    const bridge: HostBridge = { arc: "HARNESS_demo", theme: () => "dark", subscribe: () => () => {},
      call: vi.fn(async () => answer) as unknown as HostBridge["call"] };
    const actions = { openSource: vi.fn(), select: vi.fn() } as unknown as BlockActions;
    const body = document.body.appendChild(document.createElement("div"));
    const root = createRoot(body);
    root.render(<surface.Component bridge={bridge} readOnly={false} actions={actions} />);
    // the first view: the lone root, open, and the one container in it
    await vi.waitFor(() => expect(body.querySelectorAll("rect.react-flow__minimap-node")).toHaveLength(2));
    root.unmount();
  });

  const mounted = (reply: MapOverviewResult, record?: VersionRecord) => {
    const call = vi.fn(async (name: string) => (name === "map.overview" ? reply : {}));
    const bridge: HostBridge = { arc: "HARNESS_demo", theme: () => "dark", subscribe: () => () => {},
      call: call as unknown as HostBridge["call"] };
    const actions = { openSource: vi.fn(), select: vi.fn() } as unknown as BlockActions;
    const body = document.body.appendChild(document.createElement("div"));
    const root = createRoot(body);
    const render = (subId?: string) => root.render(<surface.Component bridge={bridge} record={record} readOnly={false}
      actions={actions} selection={subId ? { blockId: "map", subId } : undefined} />);
    render();
    const press = (text: string) => vi.waitFor(() => {
      const found = [...body.querySelectorAll("button")].find((item) => item.textContent === text);
      expect(found, text).toBeTruthy();
      found!.click();
    });
    return { call, body, root, press, render };
  };

  it("centers a search pick once its node is placed, again on a repeat pick, and not on a later layout", async () => {
    centred.length = 0;
    const view = mounted(answer);
    const boxes = (count: number) =>
      vi.waitFor(() => expect(view.body.querySelectorAll("rect.react-flow__minimap-node")).toHaveLength(count));
    const find = (query: string) => {
      const input = view.body.querySelector<HTMLInputElement>('input[type="search"]')!;
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, query);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    };
    const pick = () => vi.waitFor(() => view.body.querySelector<HTMLButtonElement>('[aria-label="Search results"] button')!.click());
    await boxes(2);                                                   // main.py is inside the closed folder
    find("main");
    await pick();
    await vi.waitFor(() => expect(centred).toEqual([{ id: "f1", placed: true }]));
    await pick();
    await vi.waitFor(() => expect(centred).toHaveLength(2));
    await view.press("Collapse");
    await boxes(2);
    find("");
    await view.press("▸");
    await boxes(3);
    expect(centred).toHaveLength(2);
    // a newer selection that arrives in the same render as the layout a pick waited for: the pick is not answered
    await view.press("Collapse");
    await boxes(2);
    let land!: () => void;
    gate.layout = new Promise<void>((resolve) => { land = resolve; });
    find("main");
    await pick();
    land();
    for (let turn = 0; turn < 20; turn++) await null;
    view.render("d1");
    await vi.waitFor(() => expect(centred.slice(2).map((item) => item.id)).toContain("d1"));
    expect(centred.slice(2).map((item) => item.id)).toEqual(["d1"]);
    view.root.unmount();
  });

  it("offers a retry after a layout fault, which draws with a fresh engine and reads nothing again", async () => {
    gate.layout = Promise.reject(new Error("the layout worker failed"));
    gate.layout.catch(() => {});
    const view = mounted(answer);
    await vi.waitFor(() => expect(view.body.querySelector('[role="alert"]')?.textContent)
      .toContain("The map could not be laid out: the layout worker failed"));
    const [made, ended] = [gate.made, gate.ended];
    gate.layout = Promise.resolve();
    await view.press("Retry");
    await vi.waitFor(() => expect(view.body.querySelectorAll("rect.react-flow__minimap-node")).toHaveLength(2));
    expect(view.body.textContent).not.toContain("could not be laid out");
    expect([gate.made - made, gate.ended - ended]).toEqual([1, 1]);
    expect(view.call).toHaveBeenCalledExactlyOnceWith("map.overview", {});
    view.root.unmount();
  });

  it("saves the view on screen as a pinned map, which reopens as saved and can be browsed deeper", async () => {
    const first = mounted(answer);
    await first.press("Save as board");
    await vi.waitFor(() => expect(first.body.textContent).toContain("Saved as a board."));
    const [name, args] = first.call.mock.calls[1] as unknown as [string, BoardCreateArgs];
    expect(name).toBe("board.create");
    expect(check("BoardCreateArgs", args)).toEqual([]);
    const [block] = args.document.blocks as SoftwareMapBlock[];
    expect([args.document.pins, block.pins, block.elements.map((item) => item.id)])
      .toEqual([{ head }, { head }, ["system", "d1"]]);
    first.root.unmount();

    const record: VersionRecord = { boardId: args.document.id, version: 1, previousVersion: 0,
      actor: { kind: "human", id: "jake" }, at: "2026-12-04T00:00:00Z", event: "room:1", document: args.document };
    const again = mounted(answer, record);
    await vi.waitFor(() => expect(again.body.textContent).toContain("Discovered at bbbbbbbb"));
    expect(again.body.textContent).toContain("app");
    expect(again.call).not.toHaveBeenCalled();
    await again.press("Browse deeper at bbbbbbbb");
    await vi.waitFor(() => expect(again.call).toHaveBeenCalledExactlyOnceWith("map.overview", { rev: head }));
    await again.press("Back to the saved map");
    await vi.waitFor(() => expect(again.body.textContent).toContain("Discovered at bbbbbbbb"));
    again.root.unmount();
  });

  it("refuses a view too big for the room by its counts, and sends nothing", async () => {
    const wide = structuredClone(answer);
    (wide.document.blocks[0] as SoftwareMapBlock).elements[1].description = "é".repeat(140_000);     // two bytes each
    const view = mounted(wide);
    await view.press("Save as board");
    await vi.waitFor(() => expect(view.body.textContent).toMatch(/Not saved: this view holds 2 elements and 0 relations, \d+ KB.*Narrow the view/));
    expect(view.call).toHaveBeenCalledExactlyOnceWith("map.overview", {});
    view.root.unmount();
  });
});
