import {describe, expect, it, vi} from "vitest";
import {arrange, layout, NODE, route} from "../../src/blocks/technical/layout.ts";
import {sourceRefs} from "../../src/contracts/model.ts";
import type {CallStackDiffBlock, DatabaseLensBlock, FlowBlock, Op, SequenceBlock, SourceRef} from "../../src/contracts/types.ts";
import {createRegistry} from "../../src/registry.ts";
import {original, show} from "./harness.tsx";

/** a → b, which branches to c and d; c loops back to b. */
const branched: FlowBlock = {
  id: "flow1", kind: "flow",
  nodes: [
    {id: "a", label: "open", type: "start"},
    {id: "b", label: "saved?", type: "decision"},
    {id: "c", label: "load", type: "step", refs: [{path: "src/loader.py", side: "head", startLine: 3, endLine: 4}]},
    {id: "d", label: "create", type: "end"},
  ],
  edges: [
    {id: "ab", from: "a", to: "b"},
    {id: "bc", from: "b", to: "c", label: "yes"},
    {id: "bd", from: "b", to: "d", label: "no"},
    {id: "cb", from: "c", to: "b", label: "retry"},
  ],
};
const branching: Op[] = [{op: "replace", id: "flow1", block: branched}];

/** The host resolves a pin by finding this very object in the document. */
const pinned = (board: Parameters<typeof sourceRefs>[0], ref: SourceRef) => sourceRefs(board).find((source) => source.ref === ref)?.pin;

describe("technical views", () => {
  it("are picked up by the registry under their four kinds", async () => {
    const kinds = await createRegistry().blocks();
    for (const kind of ["sequence", "flow", "call_stack_diff", "database_lens"] as const) expect(kinds.has(kind)).toBe(true);
  });

  it("sequence: draws each type, and a step selected by mouse or keyboard opens its own anchor", async () => {
    const held = show<SequenceBlock>("seq1");
    const steps = held.all("[data-cbt-item]");
    expect(steps.map((step) => step.getAttribute("aria-label"))).toEqual([
      "call from page to room: load", "return from room to page: board", "async from room to room: index",
    ]);
    expect(steps.map((step) => step.className)).toEqual(["cbt-step cbt-call", "cbt-step cbt-return", "cbt-step cbt-async"]);
    await held.click(steps[0]);
    steps[0].focus();
    await held.key(steps[0], "ArrowDown");
    expect(document.activeElement).toBe(steps[1]);
    expect(held.selected.at(-1)).toEqual({blockId: "seq1", subId: "st2"});
    await held.click(held.button("src/loader.py:20 (head)"));
    const ref = held.block().steps[1].refs![0];
    expect(held.opened[0]).toBe(ref);
    expect(pinned(held.board(), held.opened[0])).toEqual({repo: "demo", commit: "d".repeat(40)});
  });

  it("flow: lays a loop out downward with the loop edge marked", () => {
    const plan = layout(branched.nodes, branched.edges);
    expect([...plan.back]).toEqual(["cb"]);
    expect(["a", "b", "c", "d"].map((id) => plan.at.get(id)!.rank)).toEqual([0, 1, 2, 2]);
    expect(plan.at.get("c")!.x).toBeLessThan(plan.at.get("d")!.x);
  });

  it("flow: a row is as tall as its tallest label, and the rows below clear it", () => {
    const flat = layout(branched.nodes, branched.edges), tall = layout(branched.nodes, branched.edges, new Map([["c", 90]]));
    const [c, d] = ["c", "d"].map((id) => tall.at.get(id)!);
    expect(c.height).toBeGreaterThanOrEqual(90);
    expect(d.height).toBe(c.height);                       // the same row
    expect(tall.at.get("b")!.height).toBe(flat.at.get("b")!.height);
    expect(tall.height - flat.height).toBe(c.height - flat.at.get("c")!.height);
  });

  /** Twelve steps in a line, ending in three ways out whose labels met when drawn downward; one edge skips ahead and one loops. */
  const steps = Array.from({length: 12}, (_, index) => `walk${index}`);     // ids are unique across the whole board
  const ways = [["walk-allow", "approve, or Jake overrule"], ["walk-deny", "deny, or unclear answer"], ["walk-late", "time runs out"]];
  const tall: FlowBlock = {
    id: "flow1", kind: "flow",
    nodes: [...steps, ...ways.map(([id]) => id)].map((id, index) => ({id, label: id, type: index ? "step" : "start"})),
    edges: [
      ...steps.slice(1).map((to, index) => ({id: `into-${to}`, from: steps[index], to, label: "otherwise"})),
      ...ways.map(([to, label]) => ({id: `into-${to}`, from: "walk11", to, label})),
      {id: "walk-skip", from: "walk2", to: "walk-deny", label: "capped or adapter deny"},
      {id: "walk-again", from: "walk5", to: "walk1", label: "retry"},
    ],
  };

  it("flow: only a tall, narrow drawing turns into columns, and only in a box wide enough for them", () => {
    const across = arrange(tall.nodes, tall.edges, new Map(), 1900);
    expect(across.lines).toBeDefined();
    expect(across.width).toBeGreaterThan(across.height);
    expect([...across.back]).toEqual(["walk-again"]);
    for (const room of [0, 600]) expect(arrange(tall.nodes, tall.edges, new Map(), room).lines).toBeUndefined();
    expect(arrange(branched.nodes, branched.edges, new Map(), 1900).lines).toBeUndefined();
  });

  it("flow: drawn as columns, no edge label meets another label or a node", () => {
    const plan = arrange(tall.nodes, tall.edges, new Map(), 1900);
    const labels = tall.edges.map((edge) => {
      const {label, anchor} = route(plan, edge), width = 7 * edge.label!.length;
      return {x: label.x - (anchor === "middle" ? width / 2 : 0), y: label.y - 11, width, height: 14};
    });
    const nodes = [...plan.at.values()].map((place) => ({x: place.x, y: place.y, width: NODE.width, height: place.height}));
    const meet = (a: typeof nodes[number], b: typeof a) =>
      a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
    labels.forEach((one, index) => {
      for (const other of [...labels.slice(index + 1), ...nodes]) expect(meet(one, other)).toBe(false);
    });
  });

  it("flow: a wide box draws the tall flow as columns, and the keys walk it as before", async () => {
    const wide = vi.spyOn(Element.prototype, "clientWidth", "get").mockReturnValue(1900);
    try {
      const held = show<FlowBlock>("flow1", {before: [{op: "replace", id: "flow1", block: tall}]});
      const graph = held.body.querySelector<HTMLElement>(".cbt-graph")!;
      expect(parseFloat(graph.style.width)).toBeGreaterThan(parseFloat(graph.style.height));
      await held.click(held.labelled("start: walk0"));
      await held.key(held.labelled("start: walk0"), "ArrowDown");
      expect(held.selected.at(-1)?.subId).toBe("walk1");
    } finally {
      wide.mockRestore();
    }
  });

  it("flow: walks the branches by keyboard and by button, and retraces", async () => {
    const held = show<FlowBlock>("flow1", {before: branching});
    const node = (label: string) => held.labelled(label);
    const at = () => held.selected.at(-1)?.subId;
    await held.click(node("start: open"));
    await held.key(node("start: open"), "ArrowDown");
    expect(at()).toBe("b");
    await held.key(node("decision: saved?"), "ArrowDown");
    expect(at()).toBe("c");
    expect(document.activeElement).toBe(node("step: load"));
    await held.click(held.button("src/loader.py:3-4 (head)"));
    expect(held.opened[0]).toBe(held.block().nodes[2].refs![0]);
    await held.key(node("step: load"), "ArrowRight");
    expect(at()).toBe("d");
    await held.key(node("end: create"), "ArrowUp");
    expect(at()).toBe("b");
    await held.click(held.button("no → create"));
    expect(held.body.querySelector(".cbt-trail")!.textContent).toContain("open → saved? → create");
    expect(held.all(".cbt-edge.cbt-on")).toHaveLength(2);
    await held.click(held.button("Back"));
    expect(at()).toBe("b");
  });

  it("call stacks: shows both trees, lights the selected path, folds by keyboard and opens the frame's anchor", async () => {
    const held = show<CallStackDiffBlock>("csd1");
    const frames = () => held.all("[data-cbt-item]");
    expect(frames().map((frame) => frame.textContent)).toEqual(["main unchanged", "read_all removed", "main unchanged", "load added"]);
    await held.click(frames()[3]);
    expect(held.all(".cbt-frame.cbt-on")).toHaveLength(2);
    expect(held.body.querySelector(".cbt-trail")!.textContent).toBe("main → load");
    await held.click(held.button("src/loader.py:10-24 (head)"));
    expect(held.opened[0]).toBe(held.block().head[0].children![0].ref);
    await held.key(frames()[0], "ArrowLeft");
    expect(frames()).toHaveLength(3);
    await held.key(frames()[0], "ArrowRight");
    expect(frames()).toHaveLength(4);
  });

  it("database: switches use case, marks reads and writes, shows references and opens schema and operation source", async () => {
    const lens = original<DatabaseLensBlock>("db1");
    const second: DatabaseLensBlock = {...lens, useCases: [...lens.useCases,
      {id: "u2", label: "List", operations: [{id: "o3", mode: "read", table: "t2", fields: ["fd2"]}]}]};
    const held = show<DatabaseLensBlock>("db1", {before: [{op: "replace", id: "db1", block: second}]});
    const operations = () => held.all(".cbt-operations button");
    expect(operations().map((one) => one.textContent)).toEqual(["read boards: id", "write versions: version, board_id"]);
    expect(held.body.textContent).toContain("→ boards.id");
    expect(held.all(".cbt-links path")).toHaveLength(1);
    await held.click(operations()[1]);
    expect(held.all(".cbt-column.cbt-on")).toHaveLength(2);
    await held.click(held.button("src/store.py:30-38 (head)"));
    expect(held.opened[0]).toBe(held.block().useCases[0].operations[1].ref);
    await held.click(held.all(".cbt-table-head")[0]);
    await held.click(held.button("src/schema.py:1-4 (head)"));
    expect(held.opened[1]).toBe(held.block().tables[0].schemaRefs![0]);
    await held.click(held.button("List"));
    expect(operations().map((one) => one.textContent)).toEqual(["read versions: version"]);
    await held.click(held.all(".cbt-table-head")[0]);
    expect(operations()).toHaveLength(1);                  // looking at a table keeps the use case
  });

  it("database: the arrow keys walk the operations and the tables, select as they go, and the selection's anchor opens", async () => {
    const held = show<DatabaseLensBlock>("db1");
    const operations = () => held.all<HTMLButtonElement>(".cbt-operations button");
    const heads = () => held.all<HTMLButtonElement>(".cbt-table-head");
    operations()[0].focus();
    await held.key(operations()[0], "ArrowDown");
    expect(document.activeElement).toBe(operations()[1]);
    expect(held.selected.at(-1)).toEqual({blockId: "db1", subId: "o2"});
    await held.click(held.button("src/store.py:30-38 (head)"));
    expect(held.opened[0]).toBe(held.block().useCases[0].operations[1].ref);
    await held.key(operations()[1], "ArrowUp");
    expect(document.activeElement).toBe(operations()[0]);
    expect(held.selected.at(-1)).toEqual({blockId: "db1", subId: "o1"});
    heads()[1].focus();
    await held.key(heads()[1], "ArrowUp");
    expect(document.activeElement).toBe(heads()[0]);
    expect(held.selected.at(-1)).toEqual({blockId: "db1", subId: "t1"});
    await held.click(held.button("src/schema.py:1-4 (head)"));
    expect(held.opened[1]).toBe(held.block().tables[0].schemaRefs![0]);
  });
});
