// Every edit goes through the contract's apply(), which refuses a board that is not well formed.
import {act} from "react";
import {describe, expect, it} from "vitest";
import {shift} from "../../src/blocks/technical/edits.ts";
import type {CallStackDiffBlock, DatabaseLensBlock, FlowBlock, SequenceBlock} from "../../src/contracts/types.ts";
import {original, show} from "./harness.tsx";

const editing = {editing: true};

describe("technical editors", () => {
  it("sequence: edits keep ids, and removing a participant takes its steps", async () => {
    const held = show<SequenceBlock>("seq1", editing);
    await held.enter(held.field("step load", "Label"), "read");
    await held.enter(held.field("step read", "Type"), "async");
    expect(held.block().steps[0]).toMatchObject({id: "st1", label: "read", type: "async"});
    await held.click(held.labelled("Move step read down"));
    expect(held.block().steps.map((step) => step.id)).toEqual(["st2", "st1", "st3"]);
    await held.click(held.labelled("Remove participant page"));
    expect(held.block().participants.map((one) => one.id)).toEqual(["p2"]);
    expect(held.block().steps.map((step) => step.id)).toEqual(["st3"]);
    await held.click(held.button("Add step"));
    expect(held.block().steps).toHaveLength(2);
    expect(held.block().steps[1]).toMatchObject({from: "p2", to: "p2", type: "call"});
  });

  it("source anchors: a re-aimed one loses its quote and keeps its pin, and the last one removed takes the field", async () => {
    const pin = {repo: "demo", commit: "d".repeat(40)};
    const ref = {path: "src/loader.py", side: "head" as const, startLine: 20, endLine: 20, pin, quote: {first: "a", last: "a"}};
    const steps = original<SequenceBlock>("seq1").steps.map((step) => (step.id === "st2" ? {...step, refs: [ref]} : step));
    const held = show<SequenceBlock>("seq1", {...editing, before: [{op: "update", id: "seq1", set: {steps}}]});
    await held.enter(held.field("step board", "Lines"), "21-23");
    expect(held.block().steps[1].refs![0]).toEqual({path: "src/loader.py", side: "head", startLine: 21, endLine: 23, pin});
    await held.click(held.labelled("Remove source src/loader.py:21-23 (head)"));
    expect("refs" in held.block().steps[1]).toBe(false);
    const adding = held.field("step index", "New source path");
    await held.enter(adding, "src/index.py");
    adding.focus();
    await act(async () => adding.blur());                  // leaving after Enter adds nothing more
    expect(held.block().steps[2].refs).toEqual([{path: "src/index.py", side: "head", startLine: 1, endLine: 1}]);
  });

  it("source anchors: the same range retyped keeps the quote, a side flip drops the ref's own pin, and a stale row moves nothing", async () => {
    const quote = {first: "a", last: "a"};
    const ref = {path: "src/loader.py", side: "head" as const, startLine: 20, endLine: 20, pin: {repo: "demo", commit: "d".repeat(40)}, quote};
    const steps = original<SequenceBlock>("seq1").steps.map((step) => (step.id === "st2" ? {...step, refs: [ref]} : step));
    const held = show<SequenceBlock>("seq1", {...editing, before: [{op: "update", id: "seq1", set: {steps}}]});
    await held.enter(held.field("step board", "Lines"), "20");
    expect(held.block().steps[1].refs![0]).toEqual(ref);
    await held.enter(held.field("step board", "Side"), "base");
    expect(held.block().steps[1].refs![0]).toEqual({path: "src/loader.py", side: "base", startLine: 20, endLine: 20});
    const list = [1, 2];
    shift(list, 2, -1);                                    // a row index from before a removal
    shift(list, -1, 1);
    expect(Object.entries(list)).toEqual([["0", 1], ["1", 2]]);
  });

  it("a refused write is named in the block and changes nothing", async () => {
    const held = show<SequenceBlock>("seq1", editing);
    await held.enter(held.field("step load", "Label"), "");
    expect(held.body.querySelector("[role=alert]")!.textContent).toContain("label: is empty");
    expect(held.block().steps[0].label).toBe("load");
  });

  it("a second edit made before the first answers keeps the first", async () => {
    const held = show<SequenceBlock>("seq1", {...editing, hold: true});
    await held.enter(held.field("step load", "Label"), "read");
    await held.enter(held.field("step load", "Type"), "async");
    await held.release();
    expect(held.block().steps[0]).toMatchObject({label: "read", type: "async"});
  });

  it("holds the human lease while focus is in the form", async () => {
    const held = show<SequenceBlock>("seq1", editing);
    const input = held.field("step load", "Label");
    input.focus();
    expect(held.focused).toEqual(["seq1"]);
    held.field("step board", "Label").focus();
    expect(held.focused).not.toContain(null);
    (document.activeElement as HTMLElement).blur();
    expect(held.focused.at(-1)).toBeNull();
  });

  it("flow: removing a node takes its edges, and an emptied title is unset", async () => {
    const held = show<FlowBlock>("flow1", {...editing, before: [{op: "update", id: "flow1", set: {title: "Open"}}]});
    await held.enter(held.field("edge saved? to show", "Label"), "");
    expect("label" in held.block().edges[1]).toBe(false);
    await held.click(held.labelled("Remove node show"));
    expect(held.block().edges.map((edge) => edge.id)).toEqual(["ed1"]);
    const title = [...held.body.querySelectorAll("label")].find((label) => label.textContent === "Title")!.querySelector("input")!;
    await held.enter(title, "");
    expect("title" in held.block()).toBe(false);
  });

  it("call stacks: frames are added, marked and removed at any depth", async () => {
    const held = show<CallStackDiffBlock>("csd1", editing);
    await held.click(held.button("Add frame under read_all"));
    expect(held.block().base[0].children![0].children).toHaveLength(1);
    await held.enter(held.field("base frame frame", "Change"), "moved");
    expect(held.block().base[0].children![0].children![0].change).toBe("moved");
    await held.click(held.labelled("Remove base frame read_all"));
    expect(held.block().base[0].children).toEqual([]);
    expect(held.block().head[0].children![0].id).toBe("f4");
  });

  it("database: removing a field or a table takes what pointed at it", async () => {
    const held = show<DatabaseLensBlock>("db1", editing);
    await held.click(held.labelled("Remove field boards.id"));
    expect("references" in held.block().tables[1].fields[1]).toBe(false);
    expect(held.block().useCases[0].operations[0].fields).toEqual([]);
    await held.enter(held.field("operation 2 of Save", "Table"), "t1");
    expect(held.block().useCases[0].operations[1]).toMatchObject({id: "o2", table: "t1", fields: []});
    await held.click(held.labelled("Remove table boards"));
    expect(held.block().useCases[0].operations).toEqual([]);
    expect(held.block().tables.map((table) => table.id)).toEqual(["t2"]);
  });
});
