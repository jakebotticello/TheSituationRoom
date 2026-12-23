// The language panel under a synthetic bridge whose answers are checked against the contract: no room, no server.
import {act} from "react";
import {createRoot, type Root} from "react-dom/client";
import {afterEach, describe, expect, it, vi} from "vitest";
import {check} from "../../src/contracts/model.ts";
import type {BlockActions} from "../../src/contracts/renderers.ts";
import type {LanguageAnswer, LanguageServer, SourceRef} from "../../src/contracts/types.ts";
import {surface} from "../../src/languages/index.tsx";

(globalThis as {IS_REACT_ACT_ENVIRONMENT?: boolean}).IS_REACT_ACT_ENVIRONMENT = true;

const rev = {repo: "tsar", commit: "a".repeat(40)};
const source: SourceRef = {path: "room/loader.py", side: "head", startLine: 4, endLine: 6, pin: rev};
const at = {path: "room/loader.py", startLine: 4, startColumn: 7, endLine: 4, endColumn: 11};
const ready: LanguageServer[] = [{language: "python", state: "ready"}, {language: "typescript", state: "unavailable", detail: "not installed"}];

let root: Root | undefined;
afterEach(async () => {
  await act(async () => root?.unmount());
  document.body.replaceChildren();
});

async function show(answers: Partial<Record<string, LanguageAnswer>>, servers = ready, ref: SourceRef | null = source) {
  const asked: any[] = [];
  const bridge = {
    arc: "HARNESS_demo", theme: () => "light" as const, subscribe: () => () => {},
    call: vi.fn(async (call: string, args: any) => {
      if (call === "lsp.status") return {servers};
      asked.push(args);
      expect(check("LspQueryArgs", args)).toEqual([]);
      const answer = answers[args.query]!;
      expect(check("LanguageAnswer", answer)).toEqual([]);
      return answer;
    }) as any,
  };
  const actions = {openSource: vi.fn()} as unknown as BlockActions;
  const place = document.body.appendChild(document.createElement("div"));
  root = createRoot(place);
  const draw = (to: SourceRef | null) =>
    act(async () => root!.render(<surface.Component bridge={bridge} readOnly actions={actions} selection={to ? {ref: to} : undefined} />));
  await draw(ref);
  const press = async (label: string) => {
    const button = [...place.querySelectorAll("button")].find((held) => (held.getAttribute("aria-label") ?? held.textContent) === label);
    await act(async () => button!.click());
  };
  const position = () => [...place.querySelectorAll("input")].map((input) => input.value);
  return {place, actions, asked, bridge, press, draw, position};
}

describe("Language panel", () => {
  it("shows each server's state and asks nothing of a server until a question", async () => {
    const {place, asked} = await show({});
    expect(place.textContent).toContain("python");
    expect(place.textContent).toContain("unavailable: not installed");
    expect(asked).toEqual([]);
  });

  it("lists symbols, asks about one at its position and opens a result at the revision", async () => {
    const {actions, asked, press} = await show({
      symbols: {status: "ok", locations: [], symbols: [{name: "load", kind: "function", location: at}]},
      references: {status: "ok", symbols: [], locations: [{...at, path: "room/main.py", startLine: 9, endLine: 9}]},
    });
    await press("List symbols");
    await press("References of load");
    expect(asked[1]).toEqual({rev, path: source.path, query: "references", line: 4, column: 7});
    await press("room/main.py:9:7");
    expect(actions.openSource).toHaveBeenCalledWith({path: "room/main.py", side: "head", startLine: 9, endLine: 9, pin: rev});
  });

  it("labels a mismatch and shows no locations for it", async () => {
    const {place, press} = await show(
      {definition: {status: "mismatch", locations: [], symbols: [], detail: "the checkout's copy differs"}},
      [{language: "python", state: "ready", mismatch: "you are reading commit aaaa"}],
    );
    expect(place.textContent).toContain("Revision mismatch: you are reading commit aaaa");
    await press("Definition of the position");
    expect(place.querySelector("[role=alert]")!.textContent).toContain("the checkout's copy differs");
    expect(place.querySelector(".cb-lsp-answer")).toBeNull();
  });

  it("keeps an answer across the files it leads to, and puts the position on the place opened", async () => {
    const hit = {path: "room/main.py", startLine: 9, startColumn: 5, endLine: 9, endColumn: 9};
    const there: SourceRef = {...source, path: hit.path, startLine: 9, endLine: 9};
    const {place, press, draw, position} = await show({references: {status: "ok", symbols: [], locations: [hit]}});
    await press("References of the position");
    await press("room/main.py:9:5");
    await draw({...there});                               // what the workspace does with that opening
    expect(place.textContent).toContain("Asked: references at room/loader.py:4:1");
    expect(position()).toEqual(["9", "5"]);
    await draw({...there});                               // the same place again, from a link that names no column
    expect(position()).toEqual(["9", "1"]);
    await press("room/main.py:9:5");
    await draw({...there});
    expect(position()).toEqual(["9", "5"]);
  });

  it("keeps the last server states while they are read again and when that fails", async () => {
    const {place, bridge, press} = await show({}, [{language: "python", state: "ready", mismatch: "you are reading commit aaaa"}]);
    const held = () => {
      expect(place.querySelector("dl")!.textContent).toContain("python");
      expect(place.textContent).toContain("Revision mismatch: you are reading commit aaaa");
    };
    bridge.call.mockImplementationOnce(() => new Promise(() => {}));
    await press("Refresh");
    held();
    bridge.call.mockImplementationOnce(async () => { throw new Error("the room is gone"); });
    await press("Refresh");
    held();
    expect(place.querySelector("[role=alert]")!.textContent).toContain("the room is gone");
  });

  it("names the open file, side and pin before any question, and leaves an earlier question its own file", async () => {
    const {place, asked, press, draw} = await show({hover: {status: "ok", locations: [], symbols: [], hover: "def load"}});
    const named = () => place.querySelector(".cb-lsp header p")?.textContent;
    expect(named()).toBe("room/loader.py · head @ aaaaaaaa");
    expect(asked).toEqual([]);
    await press("Hover of the position");
    await draw({...source, path: "room/main.py"});
    expect(named()).toBe("room/main.py · head @ aaaaaaaa");
    expect(place.textContent).toContain("Asked: hover at room/loader.py:4:1");
    await draw({...source, side: "base", pin: {repo: "tsar", commit: "c".repeat(40)}});
    expect(named()).toBe("room/loader.py · base @ cccccccc");
    await draw({...source, pin: {repo: "tsar", snapshot: "s1"}});
    expect(named()).toBe("room/loader.py · head @ snapshot s1");
    expect(asked).toHaveLength(1);
  });

  it("asks every question of the file and revision now open, and an answer does not outlive its revision", async () => {
    const quiet = {status: "ok" as const, locations: [], symbols: []};
    const {place, asked, press, draw} = await show({symbols: quiet, hover: {...quiet, hover: "def load"}});
    const earlier = {repo: "tsar", commit: "c".repeat(40)};
    await press("Hover of the position");
    expect(asked.at(-1)).toEqual({rev, path: "room/loader.py", query: "hover", line: 4, column: 1});
    expect(place.querySelector(".cb-lsp-answer")).not.toBeNull();
    await draw({...source, path: "room/main.py"});                                 // another file of the same revision
    await press("List symbols");
    await press("Hover of the position");
    expect(asked.slice(-2)).toEqual([
      {rev, path: "room/main.py", query: "symbols"},
      {rev, path: "room/main.py", query: "hover", line: 4, column: 1}]);
    await draw({...source, path: "room/main.py", side: "base", pin: earlier});     // the same file at the other revision
    expect(place.textContent).not.toContain("Asked:");
    expect(place.querySelector(".cb-lsp-answer")).toBeNull();
    await press("List symbols");
    await press("Hover of the position");
    expect(asked.slice(-2)).toEqual([
      {rev: earlier, path: "room/main.py", query: "symbols"},
      {rev: earlier, path: "room/main.py", query: "hover", line: 4, column: 1}]);
  });

  it("asks the room nothing without an opened source link", async () => {
    const {place, bridge} = await show({}, ready, null);
    expect(place.textContent).toContain("Open a source link");
    expect(bridge.call).not.toHaveBeenCalled();
  });
});
