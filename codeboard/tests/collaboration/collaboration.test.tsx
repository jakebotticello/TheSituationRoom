// The Ask pane against a synthetic bridge that holds every call and answer to the contract.
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { presence, surface } from "../../src/collaboration/index.tsx";
import type { HostBridge } from "../../src/contracts/bridge.ts";
import { check } from "../../src/contracts/model.ts";
import type { BlockActions } from "../../src/contracts/renderers.ts";
import type { AskContext, Discussion, VersionRecord } from "../../src/contracts/types.ts";
import fixture from "../fixtures/board_v1.json";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const record = {
  boardId: "board-v1", version: 2, previousVersion: 1, actor: { kind: "human", id: "jake" }, at: "2026-12-04T08:00:00Z",
  event: "room:1", document: fixture,
} as unknown as VersionRecord;
const pin = { repo: "demo", commit: "b".repeat(40) };
const ref = { path: "app/main.py", side: "head" as const, startLine: 3, endLine: 4, pin };
const asked: Discussion = {
  id: "d1", boardId: "board-v1", version: 1, to: "engi1", event: "room:7", text: "Why this loader?",
  at: "2026-12-04T08:01:00Z", context: { blockId: "peek", ref },
  replies: [{ event: "room:9", from: "engi1", text: "It streams.", at: "2026-12-04T08:02:00Z" }],
};
const lists = {
  "activity.list": {
    activities: [{ boardId: "board-v1", actor: { kind: "chair", id: "engi2" }, surface: "board", blockId: "md1",
      at: "2026-12-04T08:00:00Z", expiresAt: "2026-12-04T08:01:00Z" }],
    edits: ["code1", "peek2", "m2"].map((blockId) => (                    // titled, untitled in a section, not shown here
      { blockId, actor: { kind: "chair", id: "engi2" }, version: 2, at: "2026-12-04T08:00:00Z" })),
  },
  "ask.list": { discussions: [asked, { ...asked, id: "d0", event: "room:5", context: {}, replies: [] }] },
};

let root: Root | undefined;
afterEach(async () => {
  await act(async () => root?.unmount());
  document.body.replaceChildren();
});

async function show(options: { ask?: AskContext; saved?: boolean; fail?: number; hold?: Promise<void>; slot?: typeof surface | typeof presence } = {}) {
  const Slot = (options.slot ?? surface).Component as typeof surface.Component;
  let failures = options.fail ?? 0;
  const sent: Array<Record<string, unknown>> = [];
  const call = vi.fn(async (name: string, args: Record<string, unknown>) => {
    const shape = name.split(".").map((part) => part[0].toUpperCase() + part.slice(1)).join("");
    expect(check(`${shape}Args`, args), name).toEqual([]);
    if (name !== "ask.send") {
      const answer = lists[name as keyof typeof lists];
      expect(check(`${shape}Result`, answer), name).toEqual([]);
      return answer;
    }
    sent.push(args);
    await options.hold;
    if (failures-- > 0) throw new Error("cannot reach the room");
    return { requestId: args.requestId, event: "room:11", replayed: false, destination: args.to,
      discussion: { ...asked, id: "d2", event: "room:12" } };
  });
  const bridge = { arc: "HARNESS_demo", theme: () => "dark" as const, subscribe: () => () => {},
    call: call as unknown as HostBridge["call"] };
  const actions = { select: vi.fn(), openSource: vi.fn(), openEvent: vi.fn() } as unknown as BlockActions;
  const place = document.body.appendChild(document.createElement("div"));
  root = createRoot(place);
  const open = (ids = ["engi1"]) => act(async () => root!.render(<Slot bridge={bridge} record={options.saved === false ? undefined : record}
    readOnly={false} actions={actions} ask={options.ask} chairs={ids.map((id) => ({ id, label: id }))} />));
  const close = () => act(async () => root!.render(null));
  await open();
  const button = (text: string) => [...place.querySelectorAll("button")].find((item) => item.textContent === text)!;
  const press = (text: string) => act(async () => button(text).click());
  const type = (value: string) => act(async () => {
    const box = place.querySelector("textarea")!;
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(box, value);
    box.dispatchEvent(new Event("input", { bubbles: true }));
  });
  const failNext = () => { failures = 1; };
  return { place, actions, call, sent, button, press, type, open, close, failNext };
}

describe("collaboration surface", () => {
  it("shows who is here and marks what was edited, without the Ask pane", async () => {
    const { place, actions, call, button, press } = await show({ slot: presence });
    expect(place.querySelector("style")!.textContent).toContain('.cb-block[data-block="m2"]');
    for (const [words, blockId] of [["engi2 · board · Plan", "md1"], ["Sketch · engi2 · v2", "code1"],
      ["code peek · engi2 · v2", "peek2"], ["m2 · engi2 · v2", "m2"]]) {
      expect(button(words), words).toBeDefined();
      await press(words);
      expect(actions.select).toHaveBeenLastCalledWith({ blockId });
    }
    expect(call.mock.calls.map(([name]) => name)).toEqual(["activity.list"]);
  });

  it("reopens a discussion on its pinned lines and leaves presence to its own slot", async () => {
    const { place, actions, call, press } = await show();
    expect(place.textContent).toContain("It streams.");
    expect(place.textContent).not.toContain("engi2");
    expect(call.mock.calls.map(([name]) => name)).toEqual(["ask.list"]);
    await press("block peek · app/main.py:3-4 · v1");
    expect(actions.select).toHaveBeenCalledWith({ blockId: "peek", ref });
    expect(actions.openSource).toHaveBeenCalledWith(ref);
    await press("engi1");
    expect(actions.openEvent).toHaveBeenCalledWith("room:9");
  });

  it("sends the selected context to the chosen chair, and a retry is the same question", async () => {
    const context = { blockId: "peek", ref };
    const { place, sent, press, type } = await show({ ask: context, fail: 1 });
    expect(place.textContent).toContain("Ask about block peek · app/main.py:3-4 (v2)");
    await type("Why?");
    await press("Send question");
    expect(place.textContent).toContain("Not sent: cannot reach the room");
    await press("Send question");
    expect(sent).toHaveLength(2);
    expect(sent[1]).toEqual(sent[0]);
    expect(sent[0]).toMatchObject({ boardId: "board-v1", version: 2, to: "engi1", text: "Why?", context });
    expect(place.textContent).toContain("Sent to engi1 as room:12");
    expect(place.querySelector("textarea")!.value).toBe("");
  });

  it("keeps words typed while a question is on its way", async () => {
    let release!: () => void;
    const { place, press, type } = await show({ hold: new Promise<void>((done) => { release = done; }) });
    await type("Why?");
    await press("Send question");
    await type("And how?");
    await act(async () => release());
    expect(place.textContent).toContain("Sent to engi1 as room:12");
    expect(place.querySelector("textarea")!.value).toBe("And how?");
  });

  it("keeps an unsent question and its retry id while the pane is closed", async () => {
    const { place, sent, press, type, open, close } = await show({ fail: 1 });
    await type("Why?");
    await press("Send question");
    await close();
    await open();
    expect(place.querySelector("textarea")!.value).toBe("Why?");
    await press("Send question");
    expect(sent[1]).toEqual(sent[0]);
    expect(place.querySelector("textarea")!.value).toBe("");
  });

  it("clears the words of a send that lands after the pane was reopened", async () => {
    let release!: () => void;
    const { place, press, type, open, close } = await show({ hold: new Promise<void>((done) => { release = done; }) });
    await type("Why?");
    await press("Send question");
    await close();
    await open();
    await act(async () => release());
    expect(place.querySelector("textarea")!.value).toBe("");
  });

  it("never turns a started question toward another chair", async () => {
    const { place, sent, button, type, open } = await show();
    await open(["engi1", "engi2"]);
    await type("Why?");
    await open(["engi2"]);
    expect(place.querySelector("select")!.value).toBe("");
    expect(button("Send question").disabled).toBe(true);
    expect(sent).toHaveLength(0);
  });

  it("drops the earlier receipt when the next send fails", async () => {
    const { place, press, type, failNext } = await show();
    await type("Why?");
    await press("Send question");
    expect(place.textContent).toContain("Sent to engi1");
    failNext();
    await type("And how?");
    await press("Send question");
    expect(place.textContent).toContain("Not sent");
    expect(place.textContent).not.toContain("Sent to engi1");
  });

  it("leaves the selection alone when a question about the whole board is reopened", async () => {
    const { actions, press } = await show();
    await press("the whole board · v1");
    expect(actions.select).not.toHaveBeenCalled();
  });

  it("asks nothing about a board that is not saved", async () => {
    const { place } = await show({ saved: false });
    expect(place.textContent).toBe("Save a board to ask about it.");
  });
});
