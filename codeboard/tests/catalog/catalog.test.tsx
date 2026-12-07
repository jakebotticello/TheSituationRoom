// The catalog against a synthetic bridge: what it lists, and exactly what it sends.
import {act} from "react";
import {createRoot, type Root} from "react-dom/client";
import {afterEach, describe, expect, it, vi} from "vitest";
import {families} from "../../src/catalog/model.ts";
import {surface} from "../../src/catalog/index.tsx";
import type {HostBridge} from "../../src/contracts/bridge.ts";
import {check, CodeboardError} from "../../src/contracts/model.ts";
import type {BlockActions} from "../../src/contracts/renderers.ts";
import type {BoardSummary, Op, Receipt, VersionRecord} from "../../src/contracts/types.ts";
import fixture from "../fixtures/board_v1.json";

(globalThis as {IS_REACT_ACT_ENVIRONMENT?: boolean}).IS_REACT_ACT_ENVIRONMENT = true;

const actor = {kind: "human" as const, id: "jake"};
const record = (version: number): VersionRecord => ({
  boardId: "board-v1", version, previousVersion: version - 1, actor, at: "2026-12-04T08:00:00Z", event: "room:1",
  document: fixture as unknown as VersionRecord["document"],
});
const related = (more: Partial<BoardSummary["relations"]> = {}) => ({version: 2, dependsOn: [], children: [], ...more});
const board = (id: string, title: string, extra: Partial<BoardSummary> = {}): BoardSummary => ({
  id, title, targetKind: "plan", version: 3, updatedAt: "2026-12-04T08:00:00Z", updatedBy: actor, unread: false, trashed: false,
  relations: related(), ...extra,
});
const BOARDS = [
  board("child", "Loader step", {unread: true, relations: related({parent: "board-v1"})}),
  board("board-v1", "Loader plan", {relations: related({children: ["child"]})}),
  board("other", "Cache"),
  board("gone", "Old idea", {trashed: true}),
];

describe("families", () => {
  const shape = (view: "live" | "unread" | "trash", query = "") =>
    families(BOARDS, view, query).map((family) => [family.board.id, ...family.children.map((child) => child.id)]);

  it("nests a plan child under its listed parent and lets it stand alone otherwise", () => {
    expect(shape("live")).toEqual([["board-v1", "child"], ["other"]]);
    expect(shape("unread")).toEqual([["child"]]);
    expect(shape("live", "STEP")).toEqual([["child"]]);
    expect(shape("trash")).toEqual([["gone"]]);
  });
});

let root: Root | undefined;
afterEach(() => {
  act(() => root?.unmount());
  document.body.replaceChildren();
});

type Answers = Record<string, (args: any) => unknown>;

async function show(answers: Answers, version = 3) {
  const sent: {call: string; args: any}[] = [];
  const all: Answers = {"board.list": () => ({boards: BOARDS}), ...answers};
  const bridge = {
    arc: "HARNESS_demo", theme: () => "light" as const, subscribe: () => () => {},
    call: async (call: string, args: any) => {
      expect(check(`${call.split(".").map((part) => part[0].toUpperCase() + part.slice(1)).join("")}Args`, args)).toEqual([]);
      sent.push({call, args});
      return all[call](args);
    },
  } as unknown as HostBridge;
  const actions = {mutate: vi.fn(async (_ops: Op[]) => ({}) as Receipt)} as unknown as BlockActions;
  const open = vi.fn();
  const place = document.body.appendChild(document.createElement("div"));
  root = createRoot(place);
  await act(async () => root!.render(
    <surface.Component bridge={bridge} record={record(version)} readOnly={false} actions={actions} open={open} />,
  ));
  const button = (name: string) => {
    const found = [...place.querySelectorAll("button")].find((held) => held.textContent === name);
    if (!found) throw new Error(`no button '${name}'`);
    return found;
  };
  const press = async (name: string) => act(async () => button(name).click());
  const fill = async (label: string, value: string) => {
    const field = [...place.querySelectorAll("label")].find((held) => held.firstChild?.textContent?.trim() === label)!
      .querySelector<HTMLInputElement | HTMLSelectElement>("input, select, textarea")!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), "value")!.set!.call(field, value);
      field.dispatchEvent(new Event(field.tagName === "SELECT" ? "change" : "input", {bubbles: true}));
    });
  };
  const calls = (name: string) => sent.filter((held) => held.call === name).map((held) => held.args);
  return {place, press, fill, calls, open, actions};
}

describe("Catalog", () => {
  it("creates a board about the resolved target", async () => {
    const pins = {head: {repo: "demo", commit: "b".repeat(40)}};
    const {press, fill, calls, place} = await show({
      "target.resolve": () => ({target: {kind: "commits", head: "b".repeat(40)}, pins, report: [], notes: ["1 untracked file(s) not included"]}),
      "board.create": () => ({}),
    });
    await press("New board");
    await fill("Head", " main ");
    await press("Create board");
    expect(calls("target.resolve")[0].request).toEqual({kind: "commits", head: "main"});
    expect(calls("board.create")[0].document).toMatchObject({project: {arc: "HARNESS_demo", repo: "demo"}, title: "Commits bbbbbbbb", pins, blocks: []});
    expect(place.textContent).toContain("1 untracked file(s) not included");
  });

  it("saves relations from the version it read and shows the room's refusal of a cycle", async () => {
    const {press, fill, calls, place} = await show({
      "board.relate": () => {
        throw new CodeboardError({error: "invalid", detail: "'board-v1' would depend on itself through a cycle"});
      },
    });
    await press("Relations");
    await fill("Child of plan", "other");
    await press("Save relations");
    expect(calls("board.relate")[0]).toMatchObject({boardId: "board-v1", expectedRelationsVersion: 2, parent: "other", dependsOn: []});
    expect(place.textContent).toContain("through a cycle");
    expect(place.textContent).toContain("Child boards");
  });

  it("restores an old version over the latest one and opens the result", async () => {
    const meta = (version: number) => ({version, previousVersion: version - 1, actor, at: "2026-12-04T08:00:00Z", event: "room:1", changed: []});
    const {press, calls, open, place} = await show({
      "board.history": () => ({versions: [meta(3), meta(2), meta(1)]}),
      "board.restore": () => ({}),
    }, 2);
    await press("History");
    const restore = [...place.querySelectorAll(".cb-versions li")][2].querySelectorAll("button")[1];
    await act(async () => restore.click());
    expect(calls("board.restore")[0]).toMatchObject({boardId: "board-v1", expectedVersion: 3, version: 1});
    expect(open).toHaveBeenCalledWith("board-v1");
  });

  it("moves the open board to Trash, and brings one back from the Trash view", async () => {
    const {press, calls} = await show({"board.trash": () => ({})});
    await press("Move to Trash");
    expect(calls("board.trash")[0]).toMatchObject({boardId: "board-v1", expectedVersion: 3});
    expect(calls("board.list").length).toBe(2);
    await press("Trash 1");
    expect(document.body.textContent).toContain("Old idea");
  });

  it("shows what a retarget would break before moving the board", async () => {
    const pins = {head: {repo: "demo", commit: "c".repeat(40)}};
    const ref = {path: "src/loader.py", side: "head" as const, startLine: 1, endLine: 8};
    const {press, fill, calls, actions, place} = await show({
      "target.resolve": () => ({
        target: {kind: "commits", head: "c".repeat(40)}, pins, notes: [],
        report: [{owner: "peek1", ref, status: "moved", suggested: {...ref, startLine: 4, endLine: 11}}],
      }),
    });
    await press("Retarget");
    await fill("Head", "next");
    await press("Check new target");
    expect(calls("target.resolve")[0]).toMatchObject({boardId: "board-v1", version: 3});
    expect(place.textContent).toContain("src/loader.py:1-8 (head, block peek1): moved, now at 4-11");
    expect(actions.mutate).not.toHaveBeenCalled();
    await press("Move board to this target");
    expect(actions.mutate).toHaveBeenCalledWith([{op: "retarget", target: {kind: "commits", head: "c".repeat(40)}, pins}]);
  });
});
