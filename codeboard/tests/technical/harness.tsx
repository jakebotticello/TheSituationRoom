// One technical block of the shared fixture on screen, with a host that applies its ops through the contract.
import {act} from "react";
import {createRoot} from "react-dom/client";
import {afterEach} from "vitest";
import {blocks} from "../../src/blocks/technical/index.tsx";
import {apply} from "../../src/contracts/model.ts";
import type {BlockActions, BlockModule, Selection} from "../../src/contracts/renderers.ts";
import type {Block, BoardDocument, Op, Receipt, SourceRef} from "../../src/contracts/types.ts";
import fixture from "../fixtures/board_v1.json";

(globalThis as {IS_REACT_ACT_ENVIRONMENT?: boolean}).IS_REACT_ACT_ENVIRONMENT = true;

const mounted: (() => void)[] = [];
afterEach(() => {
  mounted.splice(0).forEach((unmount) => unmount());
  document.body.replaceChildren();
});

export interface Options {
  editing?: boolean;
  before?: Op[];                                           // applied to the fixture first
  hold?: boolean;                                          // writes wait for release()
  modules?: BlockModule[];                                 // another package's blocks
  origin?: BoardDocument["origin"];                        // as an import marks a board
}

/** A copy of one of the fixture's blocks, to build a variation from. */
export const original = <B extends Block>(id: string): B =>
  structuredClone((fixture as unknown as BoardDocument).blocks.find((block) => block.id === id) as B);

export function show<B extends Block>(id: string, options: Options = {}) {
  let board = structuredClone(fixture) as unknown as BoardDocument;
  if (options.origin) board.origin = options.origin;
  if (options.before) board = apply(board, options.before).document;
  const opened: SourceRef[] = [], selected: Selection[] = [], sent: Op[][] = [], focused: (string | null)[] = [];
  const waiting: (() => void)[] = [];
  const body = document.body.appendChild(document.createElement("div"));
  const root = createRoot(body);
  const block = () => board.blocks.find((held) => held.id === id) as B;
  const write = (ops: Op[]) => {
    board = apply(board, ops).document;
    draw();
    return {} as Receipt;
  };
  const actions: BlockActions = {
    openSource: (ref) => void opened.push(ref),
    openEvent: () => {},
    mutate: (ops) => {
      sent.push(ops);
      if (!options.hold) return new Promise((done) => done(write(ops)));
      return new Promise((done, refuse) => waiting.push(() => {
        try {
          done(write(ops));
        } catch (error) {
          refuse(error);
        }
      }));
    },
    ask: () => {},
    select: (selection) => void selected.push(selection),
    focus: (blockId) => void focused.push(blockId),
    loadAsset: () => Promise.reject(new Error("no assets here")),
  };
  function draw() {
    const held = block();
    const module = (options.modules ?? blocks).find((one) => one.kinds.includes(held.kind))!;
    const Render = options.editing ? module.Editor! : module.View;
    root.render(<Render block={held} board={board} readOnly={!options.editing} actions={actions} />);
  }
  act(() => draw());
  mounted.push(() => act(() => root.unmount()));

  const all = <E extends Element = HTMLElement>(css: string) => [...body.querySelectorAll<E>(css)];
  const must = <T,>(found: T | undefined | null, what: string): T => {
    if (!found) throw new Error(`nothing shows ${what}`);
    return found;
  };
  const labelled = (label: string) => must(all(`[aria-label="${label}"]`)[0], label);
  const button = (text: string) => must(all<HTMLButtonElement>("button").find((one) => one.textContent?.trim() === text), text);
  const click = (element: HTMLElement) => act(async () => element.click());
  const key = (element: Element, name: string) =>
    act(async () => void element.dispatchEvent(new KeyboardEvent("keydown", {key: name, bubbles: true, cancelable: true})));
  /** The control called `label` in the row whose legend is `row`. */
  const field = (row: string, label: string) => {
    const set = must(all("fieldset").find((one) => one.querySelector(":scope > legend")?.textContent === row), row);
    const named = [...set.querySelectorAll("label")].find((one) => one.querySelector("span")?.textContent === label);
    return must(named?.querySelector<HTMLInputElement | HTMLSelectElement>("input, select"), `${row} / ${label}`);
  };
  /** Type or choose, then commit the way the control does: Enter for text, change for a choice. */
  const enter = async (element: HTMLInputElement | HTMLSelectElement, value: string) => {
    const kind = element instanceof HTMLSelectElement ? HTMLSelectElement : HTMLInputElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(kind.prototype, "value")!.set!.call(element, value);
      element.dispatchEvent(new Event(kind === HTMLSelectElement ? "change" : "input", {bubbles: true}));
    });
    if (kind === HTMLInputElement) await key(element, "Enter");
  };
  const release = () => act(async () => waiting.splice(0).forEach((go) => go()));

  return {body, block, board: () => board, opened, selected, sent, focused, all, labelled, button, click, key, field, enter, release};
}
