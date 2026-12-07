// Undo restores real content: every op the editor sends has an op that takes it back.
import {describe, expect, it, vi} from "vitest";
import {apply, CodeboardError} from "../../src/contracts/model.ts";
import type {Block, BoardDocument, Op, Receipt} from "../../src/contracts/types.ts";
import {invert, Writer} from "../../src/editor/writer.ts";
import fixture from "../fixtures/board_v1.json";
import cases from "../fixtures/ops_v1.json";

const board = fixture as unknown as BoardDocument;

/** A room of one board: mutate applies the ops, and the writer is shown the result. */
function room() {
  const held = {document: board, sent: [] as Op[][]};
  const writer: Writer = new Writer(async (ops) => {
    held.sent.push(ops);
    held.document = apply(held.document, ops).document;
    writer.saved = held.document;
    return {} as Receipt;
  });
  writer.saved = held.document;
  return {held, writer};
}

/** A room that answers when told to: each ask stays out until it is accepted or refused. */
function slowRoom() {
  const asks: {ops: Op[]; accept(): void; refuse(error: Error): void}[] = [];
  const writer: Writer = new Writer((ops) => new Promise<Receipt>((resolve, reject) => asks.push({
    ops,
    accept: () => {
      writer.saved = apply(writer.saved, ops).document;
      resolve({} as Receipt);
    },
    refuse: reject,
  })));
  writer.saved = board;
  const title = (text: string): Promise<Receipt> => writer.write([{op: "set_title", title: text}]);
  return {asks, writer, title};
}

const invalid = () => new CodeboardError({error: "invalid", detail: "no such block"});

describe("invert", () => {
  for (const row of cases.applied) {
    it(`takes back: ${row.name}`, () => {
      const {document, back} = invert(board, row.ops as unknown as Op[]);
      expect(document).toEqual(apply(board, row.ops as unknown as Op[]).document);
      expect(apply(document, back).document).toEqual(board);
    });
  }
});

describe("Writer", () => {
  it("undoes and redoes a removal with its content", async () => {
    const {held, writer} = room();
    await writer.write([{op: "remove", id: "sec1"}]);
    const removed = held.document;
    await writer.undo();
    expect(held.document).toEqual(board);
    await writer.redo();
    expect(held.document).toEqual(removed);
    expect([writer.canUndo, writer.canRedo]).toEqual([true, false]);
  });

  it("composes a second op against the first while it is still out", async () => {
    const answer: (() => void)[] = [];
    const mutate = vi.fn(() => new Promise<Receipt>((resolve) => answer.push(() => resolve({} as Receipt))));
    const writer = new Writer(mutate);
    writer.saved = board;
    const first = writer.write([{op: "remove", id: "div1"}]);
    expect(writer.document.blocks.map((block) => block.id)).not.toContain("div1");
    await expect(writer.write([{op: "remove", id: "div1"}])).rejects.toThrow("unknown block 'div1'");
    expect(mutate).toHaveBeenCalledTimes(1);
    answer[0]();
    await first;
    expect(writer.document).toBe(board);                   // nothing out: the saved document again
  });

  it("keeps a step that the room refuses to take back", async () => {
    const {asks, writer, title} = slowRoom();
    const written = title("Other");
    asks[0].accept();
    await written;
    const undone = writer.undo();
    asks[1].refuse(new Error("block 'md1' is being edited"));
    await expect(undone).rejects.toThrow("being edited");
    expect([writer.canUndo, writer.canRedo]).toEqual([true, false]);
  });

  it("takes back the latest ask when undo is pressed while it is still out", async () => {
    const {asks, writer, title} = slowRoom();
    const written = title("One");
    expect(writer.canUndo).toBe(true);
    const undone = writer.undo();
    expect(asks[1].ops).toEqual([{op: "set_title", title: board.title}]);
    asks[0].accept();
    asks[1].accept();
    await Promise.all([written, undone]);
    expect([writer.canUndo, writer.canRedo, writer.saved.title]).toEqual([false, true, board.title]);
  });

  it("keeps the order of two undos refused together, whichever answer comes first", async () => {
    const {asks, writer, title} = slowRoom();
    const written = [title("One"), title("Two")];
    asks[0].accept();
    asks[1].accept();
    await Promise.all(written);
    const undos = [writer.undo(), writer.undo()];
    asks[3].refuse(invalid());                             // the stacked one fails with its predecessor's refusal
    asks[2].refuse(new Error("the room is away"));
    await Promise.allSettled(undos);
    void writer.undo();
    expect(asks[4].ops).toEqual([{op: "set_title", title: "One"}]);
  });

  it("drops a step the room can never accept", async () => {
    const {asks, writer, title} = slowRoom();
    const written = title("One");
    asks[0].accept();
    await written;
    const undone = writer.undo();
    asks[1].refuse(invalid());
    await expect(undone).rejects.toThrow("dropped from the history");
    expect([writer.canUndo, writer.canRedo]).toEqual([false, false]);
  });

  it("will not take a step back over another writer's change, a section's children included", async () => {
    const {held, writer} = room();
    const section = board.blocks.find((block) => block.id === "sec1") as Extract<Block, {kind: "section"}>;
    await writer.write([{op: "replace", id: "sec1", block: {...section, title: "Cache"}}]);
    writer.saved = apply(writer.saved, [{op: "insert", parent: "sec1", block: {id: "theirs", kind: "divider"}}]).document;
    await expect(writer.undo()).rejects.toThrow("changed since");
    expect([held.sent.length, writer.canUndo]).toEqual([1, false]);
  });
});
