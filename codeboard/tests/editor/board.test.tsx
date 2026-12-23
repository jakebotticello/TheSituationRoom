// The Board surface on the fixture board, through the workspace's own block registry.
import {act} from "react";
import {createRoot, type Root} from "react-dom/client";
import {afterEach, beforeEach, describe, expect, it, vi} from "vitest";
import {apply, copyBlock} from "../../src/contracts/model.ts";
import type {BlockActions} from "../../src/contracts/renderers.ts";
import type {Block, BoardDocument, Op, Receipt, VersionRecord} from "../../src/contracts/types.ts";
import {surface} from "../../src/editor/index.tsx";
import fixture from "../fixtures/board_v1.json";

(globalThis as {IS_REACT_ACT_ENVIRONMENT?: boolean}).IS_REACT_ACT_ENVIRONMENT = true;

const record = {
  boardId: "board-v1", version: 1, previousVersion: 0, actor: {kind: "human", id: "jake"}, at: "2026-12-04T08:00:00Z",
  event: "room:1", document: fixture,
} as unknown as VersionRecord;

let root: Root | undefined;
afterEach(() => act(() => root?.unmount()));

async function show(readOnly = false, editing = true) {
  const sent: Op[][] = [];
  const actions: BlockActions = {
    mutate: vi.fn(async (ops: Op[]) => {
      apply(record.document, ops);                         // the contract accepts everything the editor sends
      sent.push(ops);
      return {} as Receipt;
    }),
    openSource: vi.fn(), openEvent: vi.fn(), ask: vi.fn(), select: vi.fn(), focus: vi.fn(),
    loadAsset: vi.fn(async () => ({asset: {id: "asset1", sha256: "1".repeat(64), size: 1, mediaType: "image/png", name: "dot.png"}, base64: "AA=="})),
  };
  const place = document.body.appendChild(document.createElement("div"));
  root = createRoot(place);
  const bridge = {arc: "HARNESS_demo", theme: () => "light" as const, subscribe: () => () => {}, call: vi.fn()};
  const render = (shown: VersionRecord) =>
    act(async () => root!.render(<surface.Component bridge={bridge} record={shown} readOnly={readOnly} actions={actions} />));
  await render(record);
  await vi.waitFor(async () => {                           // the block packages load on first use
    await act(async () => {});
    expect(place.textContent).toContain("One writer, no cache.");
  }, {timeout: 4_000});                                    // the first load transforms them cold
  const block =(id: string) => place.querySelector<HTMLElement>(`[data-block="${id}"]`)!;
  const bar = async (name: string) => {
    const button = [...place.querySelectorAll<HTMLButtonElement>(".cb-bar button")].find((held) => held.textContent === name)!;
    await act(async () => button.click());
  };
  if (editing && !readOnly) await bar("Edit");
  const press = async (id: string, title: string) => {
    const button = block(id).querySelector<HTMLButtonElement>(`:scope > .cb-controls [aria-label="${title}"]`)!;
    await act(async () => button.click());
  };
  /** A change in a block's text that has not been saved: the toolbar leaves focus where it was. */
  const edit = async (id: string, tool: string) => {
    await act(async () => block(id).querySelector<HTMLButtonElement>(`.cb-tools [aria-label="${tool}"]`)!.click());
  };
  const key = async (id: string, init: KeyboardEventInit) => {
    await act(async () => void block(id).querySelector(".ProseMirror")!.dispatchEvent(new KeyboardEvent("keydown", {bubbles: true, ...init})));
  };
  return {place, actions, sent, block, bar, press, render, edit, key};
}

describe("Board surface", () => {
  it("opens for reading: no editor, no lease, and only Copy and Ask on a block", async () => {
    const {place, actions, sent, block, bar} = await show(false, false);
    expect(place.querySelector('.cb-adder, .cb-tools, .cb-title, .ProseMirror[contenteditable="true"]')).toBeNull();
    expect([...block("md1").querySelectorAll(":scope > .cb-controls button")].map((held) => held.textContent)).toEqual(["Copy", "Ask"]);
    await act(async () => block("md1").focus());
    expect(actions.focus).not.toHaveBeenCalledWith("md1");
    await bar("Edit");
    expect(place.querySelector('.ProseMirror[contenteditable="true"]')).not.toBeNull();
    await bar("Done");
    expect(place.querySelector('.cb-adder, .ProseMirror[contenteditable="true"]')).toBeNull();
    expect(sent).toEqual([]);
  });

  it("outlines only what the board heads, and goes to a step", async () => {
    const {place, actions} = await show(false, false);
    const steps = [...place.querySelectorAll<HTMLButtonElement>(".cb-steps button")];
    expect(steps.map((held) => held.textContent)).toEqual(["Plan", "Store", "Pieces"]);
    await act(async () => steps[1].click());
    expect(actions.select).toHaveBeenCalledWith({blockId: "sec1"});
  });

  it("gives a lone text and every drawing the row, and neighbors a column each", async () => {
    const {block} = await show(false, false);
    expect(["md1", "code1", "div1", "peek1", "map1"].map((id) => block(id).dataset.wide)).toEqual([undefined, undefined, "true", "true", "true"]);
  });

  it("stays in Edit while a refused change is on screen", async () => {
    const {actions, place, edit, key, bar} = await show();
    vi.mocked(actions.mutate).mockRejectedValue(new Error("no"));
    await edit("md1", "Heading");
    await key("md1", {key: "s", ctrlKey: true});
    await bar("Done");
    expect(place.querySelector('.ProseMirror[contenteditable="true"]')).not.toBeNull();
    expect(place.textContent).toContain("save or discard it first");
  });

  it("keeps a typed change on screen when its save is refused after Done", async () => {
    const {actions, place, block, bar} = await show();
    let refuse!: (error: Error) => void;
    vi.mocked(actions.mutate).mockImplementation(() => new Promise<Receipt>((_taken, fail) => void (refuse = fail)));
    const field = () => block("peek1").querySelector<HTMLInputElement>(".cb-edit input")!;
    const named = (name: string) => [...place.querySelectorAll<HTMLButtonElement>(".cb-bar button")].find((held) => held.textContent === name);
    await act(async () => {
      field().focus();
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field(), "After");
      field().dispatchEvent(new Event("input", {bubbles: true}));
    });
    await act(async () => named("Done")!.focus());         // leaving the field starts the save
    expect(actions.mutate).toHaveBeenCalledTimes(1);
    await bar("Done");                                     // while it is still out
    await act(async () => refuse(new Error("the room said no")));
    expect.soft(place.textContent).toContain("the room said no");
    if (named("Edit")) await bar("Edit");
    expect.soft(field().value).toBe("After");
  });

  it("renders the basic families, with a section's children each in its own frame", async () => {
    const {place, block} = await show();
    expect(block("sec1").querySelector('[data-block="peek2"]')).not.toBeNull();
    expect(place.querySelector(".cb-task input[type=checkbox]")).not.toBeNull();
    expect(place.querySelector(".cb-prose table")).not.toBeNull();
    expect(place.textContent).toContain("src/loader.py:1-8");
  });

  it("opens the document's own source reference", async () => {
    const {actions, block} = await show();
    await act(async () => block("peek1").querySelector<HTMLButtonElement>(".cb-source")!.click());
    expect(vi.mocked(actions.openSource).mock.calls[0][0]).toBe((record.document.blocks[3] as {ref: unknown}).ref);
  });

  it("moves a block keeping its id, and copies it under new ids", async () => {
    const {sent, press} = await show();
    await press("md1", "Move down");
    await press("md1", "Copy");
    await press("div1", "Paste above");
    expect(sent[0]).toEqual([{op: "move", id: "md1", before: "div1"}]);
    const [pasted] = sent[1] as unknown as [{op: "insert"; before: string; block: {id: string; anchors: {id: string}[]; text: string}}];
    expect([pasted.op, pasted.before]).toEqual(["insert", "div1"]);
    expect(pasted.block.id).not.toBe("md1");
    expect(pasted.block.text).toContain(`](cb:${pasted.block.anchors[0].id})`);
  });

  it("pastes a cut block as a move", async () => {
    const {sent, press} = await show();
    await press("peek1", "Cut");
    expect(sent).toEqual([]);                              // nothing is removed until it has somewhere to go
    await press("call1", "Paste above");
    expect(sent).toEqual([[{op: "move", id: "peek1", parent: "sec1", before: "call1"}]]);
  });

  describe("a block copied from an imported board", () => {
    const outside = (document: BoardDocument) => ({...record, document: {...document, origin: "imported"}}) as unknown as VersionRecord;
    // The fixture with one more section holding a copy of its diagram: a drawing one level down.
    const base = fixture as unknown as BoardDocument;
    const drawn = copyBlock(base.blocks.find((held) => held.id === "dg1")!, () => crypto.randomUUID());
    const nested = apply(base, [{op: "insert", block: {id: "secD", kind: "section", title: "Drawn", children: [drawn]}}]).document;
    const inserted = (sent: Op[][]) => sent.flat().filter((op) => op.op === "insert");
    beforeEach(() => void vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} }));     // the map block's canvas
    afterEach(() => void vi.unstubAllGlobals());

    /** Copy `id` while the imported board is open, then open the board drawn here and paste above md1. */
    async function carry(id: string, from: BoardDocument, to: VersionRecord = record) {
      const shown = await show();
      await shown.render(outside(from));
      await shown.press(id, "Copy");
      await shown.render(to);
      const frames = shown.place.querySelectorAll("iframe").length;
      await shown.press("md1", "Paste above");
      return {...shown, frames};
    }

    it("is refused when it is a drawing, before anything is written", async () => {
      const {sent, place, frames} = await carry("dg1", base);
      expect(sent).toEqual([]);
      expect(place.textContent).toContain("can't be pasted into a board drawn here");
      expect(place.querySelectorAll("iframe")).toHaveLength(frames);
    });

    it("is refused when a drawing is inside the section copied", async () => {
      const {sent, place} = await carry("secD", nested);
      expect(sent).toEqual([]);
      expect(place.textContent).toContain("can't be pasted into a board drawn here");
    });

    it("still pastes when it holds no drawing", async () => {
      const {sent} = await carry("md1", base);
      expect(inserted(sent)).toHaveLength(1);
    });

    it("still pastes a drawing between boards drawn here", async () => {
      const {sent, press} = await show();
      await press("dg1", "Copy");
      await press("md1", "Paste above");
      expect(inserted(sent)).toHaveLength(1);
      expect((inserted(sent)[0] as unknown as {block: Block}).block.kind).toBe("diagram");
    });
  });

  it("asks for the lease on the innermost focused block", async () => {
    const {actions, block} = await show();
    await act(async () => block("peek2").focus());
    expect(vi.mocked(actions.focus).mock.calls.at(-1)).toEqual(["peek2"]);
    await act(async () => block("peek2").blur());
    expect(vi.mocked(actions.focus).mock.calls.at(-1)).toEqual([null]);
  });

  it("saves unsaved text when its block is remounted under another section", async () => {
    const {sent, render, edit} = await show();
    await edit("md1", "Heading");
    expect(sent).toEqual([]);
    await render({...record, version: 2, document: apply(record.document, [{op: "move", id: "md1", parent: "sec1"}]).document});
    expect(sent).toMatchObject([[{op: "update", id: "md1", set: {text: expect.stringContaining("## Plan")}}]]);
  });

  it("writes nothing from a board that has been replaced by another", async () => {
    const {sent, render, edit} = await show();
    await edit("md1", "Heading");
    await render({...record, boardId: "board-other"});
    expect(sent).toEqual([]);
  });

  it("does not send a save again while it is still out", async () => {
    const {actions, edit, key} = await show();
    vi.mocked(actions.mutate).mockImplementation(() => new Promise<Receipt>(() => {}));
    await edit("md1", "Heading");
    await key("md1", {key: "s", ctrlKey: true});
    await key("md1", {key: "s", ctrlKey: true});
    expect(actions.mutate).toHaveBeenCalledTimes(1);
  });

  it("offers no editing on a read-only version", async () => {
    const {place} = await show(true);
    expect(place.querySelector(".cb-controls, .cb-adder, .cb-history")).toBeNull();
    expect(place.querySelector('.ProseMirror[contenteditable="true"]')).toBeNull();
    expect(place.textContent).toContain("One writer, no cache.");
  });
});
