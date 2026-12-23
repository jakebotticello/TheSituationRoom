// The player, the bridge and the editors, on the shared fixture's diagram, animation and clip. jsdom runs no script in
// the frame and enforces no policy: isolation is proved in a browser, not here.
import {createContext, runInContext} from "node:vm";
import {act} from "react";
import {afterEach, describe, expect, it, vi} from "vitest";
import {blocks as modules} from "../../src/blocks/interactive/index.tsx";
import {anchorNamed, drawingDocument, STAGE_POLICY, stageDocument} from "../../src/blocks/interactive/stage.ts";
import {readBoard} from "../../src/contracts/model.ts";
import type {AnimationBlock, ClipBlock, DiagramBlock} from "../../src/contracts/types.ts";
import {show, type Options} from "../technical/harness.tsx";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const open = <B extends DiagramBlock | AnimationBlock | ClipBlock>(id: string, options: Options = {}) => {
  const held = show<B>(id, {...options, modules});
  const frame = () => held.all<HTMLIFrameElement>("iframe.cbi-stage")[0];
  const current = () => held.all("[aria-current]")[0]?.textContent;
  const told = () => {
    const posted = vi.spyOn(frame().contentWindow!, "postMessage").mockImplementation(() => {});
    return () => posted.mock.lastCall?.[0] as Record<string, unknown>;
  };
  const say = (data: unknown, source: Window | null = frame().contentWindow) =>
    act(async () => void window.dispatchEvent(new MessageEvent("message", {data, source})));
  return {...held, frame, current, told, say};
};

describe("the stage documents", () => {
  const drawing = {markup: '<p title="a &amp; b">&quot;</p>', style: "p{}", script: "let a = 1 && 2;"};

  it("frame the drawing script-only inside our own document, both under the closed policy", () => {
    const outer = new DOMParser().parseFromString(stageDocument(drawing), "text/html");
    const inner = outer.querySelector("iframe")!;
    expect(inner.getAttribute("sandbox")).toBe("allow-scripts");
    expect(inner.getAttribute("srcdoc")).toBe(drawingDocument(drawing));
    for (const document of [outer, new DOMParser().parseFromString(inner.getAttribute("srcdoc")!, "text/html")]) {
      expect(document.head.querySelector('meta[http-equiv="Content-Security-Policy"]')!.getAttribute("content")).toBe(STAGE_POLICY);
    }
  });

  it("leave the drawing's script every name of its own", () => {
    const inner = new DOMParser().parseFromString(drawingDocument({markup: "", script: "function paint() {} let held;"}), "text/html");
    const [runtime, author] = [...inner.scripts].map((script) => script.textContent!);
    const realm = createContext({addEventListener: () => {}});
    runInContext("let taken;", realm);
    expect(() => runInContext("let taken;", realm)).toThrow("already been declared");
    runInContext(runtime, realm);
    expect(() => runInContext(author, realm)).not.toThrow();
  });

  it("keep a closing tag written in the drawing's script or style inside that element", () => {
    const script = 'document.body.innerHTML = "<script></SCRIPT>";', style = 'p::after{content:"</style>"}';
    const inner = new DOMParser().parseFromString(drawingDocument({markup: "<p></p>", script, style}), "text/html");
    expect([...inner.scripts].at(-1)!.textContent).toBe(script.replace("</", "<\\/"));
    expect([...inner.querySelectorAll("style")].at(-1)!.textContent).toBe(style.replace("</", "<\\/"));
  });

  it("hear only {anchor} naming a declared anchor", () => {
    const anchors = [{id: "a1", ref: {path: "a.py", side: "head" as const, startLine: 1, endLine: 1}}];
    expect(anchorNamed({anchor: "a1"}, anchors)).toBe(anchors[0]);
    for (const refused of [{anchor: "a2"}, {anchor: "a1", call: "board.read"}, {ref: anchors[0].ref}, "a1", null]) {
      expect(anchorNamed(refused, anchors)).toBeUndefined();
    }
  });
});

describe("playback", () => {
  it("diagram: steps through a scenario, and a step opens the block's own source reference", async () => {
    const held = open<DiagramBlock>("dg1");
    expect(held.frame().getAttribute("sandbox")).toBe("allow-scripts");
    const message = held.told();
    await held.click(held.button("src/loader.py:10 (head)"));
    expect(held.opened[0]).toBe(held.block().anchors[0].ref);
    await held.click(held.button("Next"));
    expect(held.current()).toBe("draw");
    expect(held.body.textContent).toContain("no source");
    expect(message()).toEqual({scenario: "sc1", step: "ss2", playing: false, theme: "dark", reducedMotion: false});
    expect(held.selected.at(-1)).toEqual({blockId: "dg1", subId: "ss2"});
  });

  it("the frame is heard on a declared anchor only, and no other window is heard at all", async () => {
    const held = open<DiagramBlock>("dg1");
    await held.say({anchor: "a2"}, window);
    await held.say({anchor: "a2"}, null);
    await held.say({anchor: "nope"});
    expect(held.opened).toEqual([]);
    await held.say({anchor: "a2"});
    expect(held.opened).toEqual([held.block().anchors[0].ref]);
  });

  it("the drawing is told the theme the page is stamped with, and told again when it flips", async () => {
    const held = open<DiagramBlock>("dg1");
    const message = held.told();
    for (const theme of ["light", "dark"]) {
      await act(async () => void (document.documentElement.dataset.theme = theme));
      await vi.waitFor(() => expect(message()).toMatchObject({theme}));
    }
    delete document.documentElement.dataset.theme;
  });

  it("animation: nothing starts by itself; play walks the states once and stops", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("matchMedia", (query: string) => ({matches: query.includes("reduced-motion"), addEventListener() {}, removeEventListener() {}}));
    const held = open<AnimationBlock>("an1");
    const message = held.told();
    await act(async () => void vi.advanceTimersByTime(5000));
    expect(held.current()).toBe("empty");
    await held.click(held.button("Play"));
    expect(message()).toMatchObject({scenario: "sc2", state: "s1", playing: true, reducedMotion: true});
    await act(async () => void vi.advanceTimersByTime(1200));
    expect(held.current()).toBe("full");
    expect(message()).toMatchObject({state: "s2", playing: false});
    expect(held.button("Play")).toBeTruthy();
  });

  it("clip: seeks by marker and by bar, plays to the end and stops", async () => {
    vi.useFakeTimers();
    const held = open<ClipBlock>("cl1");
    const message = held.told();
    await held.click(held.button("settled (2.5 s)"));
    expect(message()).toMatchObject({scenario: "sc3", marker: "mk2", timeMs: 2500, durationMs: 4000, playing: false});
    await held.click(held.button("start (0.0 s)"));
    await held.click(held.button("src/loader.py:22-24 (head)"));
    expect(held.opened[0]).toBe(held.block().anchors[0].ref);
    await held.click(held.button("Play"));
    await act(async () => void vi.advanceTimersByTime(1000));
    expect(message().timeMs).toBeGreaterThan(800);
    expect(message().timeMs).toBeLessThanOrEqual(1000);
    await act(async () => void vi.advanceTimersByTime(4000));
    expect(message()).toMatchObject({timeMs: 4000, playing: false});
    const bar = held.labelled("Time") as HTMLInputElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(bar, "100");
      bar.dispatchEvent(new Event("input", {bubbles: true}));
    });
    expect(message()).toMatchObject({marker: "mk1", timeMs: 100});
  });
});

describe("a drawing from outside this room", () => {
  /** The fixture's board as an import marks it. */
  const outside: Options = {origin: "imported"};

  it("is not framed at all, markup included, and the player's own parts still work", async () => {
    const held = open<DiagramBlock>("dg1", outside);
    expect(held.all("iframe")).toEqual([]);
    expect(held.body.innerHTML).not.toContain("circle");
    expect(held.body.textContent).toContain("Drawing from outside this room");
    await held.click(held.button("Next"));
    expect(held.current()).toBe("draw");
  });

  it("offers nothing that frames it, for every drawing kind", () => {
    for (const id of ["dg1", "an1", "cl1"]) {
      const held = open<DiagramBlock | AnimationBlock | ClipBlock>(id, outside);
      expect(held.all("iframe"), id).toEqual([]);
      expect(held.body.textContent, id).toContain("Imported and shared drawings are not run.");
      expect(held.all<HTMLButtonElement>("button").map((one) => one.textContent?.trim()), id).not.toContain("Enable");
      expect(held.all(".cbi-outside button"), id).toEqual([]);
    }
  });

  it("puts none of the drawing's own text in the page", () => {
    const hostile = {markup: '<img src=x onerror="alert(1)"><circle id="mark-tag">', style: "body{background:url(//mark-style.test/x)}",
      script: "fetch('//mark-script.test/')"};
    const held = open<DiagramBlock>("dg1", {...outside, before: [{op: "update", id: "dg1", set: {drawing: hostile}}]});
    for (const mark of ["mark-tag", "mark-style", "mark-script", "onerror"]) expect(held.body.innerHTML).not.toContain(mark);
    expect(held.all("img, script, style, iframe")).toEqual([]);
  });

  it("stays unframed when the board is read back from storage", () => {
    const reopened = readBoard(JSON.parse(JSON.stringify(show<DiagramBlock>("dg1", {...outside, modules}).board())));
    expect(reopened.origin).toBe("imported");
    const again = open<DiagramBlock>("dg1", {origin: reopened.origin});
    expect(again.all("iframe")).toEqual([]);
  });

  it("a board drawn here is framed with nothing to press", () => {
    const held = open<ClipBlock>("cl1");
    expect(held.all("iframe")).toHaveLength(1);
    expect(held.body.textContent).not.toContain("outside this room");
  });
});

describe("interactive editors", () => {
  const editing = {editing: true};
  /** The board as it would be read back from storage. */
  const reopened = (held: {board(): unknown}) => readBoard(JSON.parse(JSON.stringify(held.board())));

  it("diagram: a new drawing and step are saved, and removing an anchor takes its mentions", async () => {
    const held = open<DiagramBlock>("dg1", editing);
    const markup = held.all<HTMLTextAreaElement>("textarea")[0];
    await act(async () => {
      markup.focus();
      markup.value = '<svg><circle data-step="ss1"/></svg>';
      markup.blur();
    });
    await held.click(held.button("Add step to Cold open"));
    await held.click(held.labelled("Remove anchor a2"));
    expect(held.block().drawing.markup).toBe('<svg><circle data-step="ss1"/></svg>');
    expect(held.block().anchors).toEqual([]);
    expect(held.block().scenarios[0].steps).toHaveLength(3);
    expect("anchor" in held.block().scenarios[0].steps[0]).toBe(false);
    expect(() => reopened(held)).not.toThrow();
  });

  it("animation: a removed state leaves every scenario", async () => {
    const held = open<AnimationBlock>("an1", editing);
    await held.click(held.button("Add position to Fill"));
    expect(held.block().scenarios[0].states).toEqual(["s1", "s2", "s1"]);
    await held.click(held.labelled("Remove state empty"));
    expect(held.block().scenarios[0].states).toEqual(["s2"]);
    expect(() => reopened(held)).not.toThrow();
  });

  it("clip: markers and duration are edited, and a new anchor can be pointed at", async () => {
    const held = open<ClipBlock>("cl1", editing);
    await held.enter(held.field("new anchor", "New source path"), "src/clock.py");
    const added = held.block().anchors[1];
    expect(added.ref).toEqual({path: "src/clock.py", side: "head", startLine: 1, endLine: 1});
    await held.enter(held.field("marker settled", "Anchor"), added.id);
    await held.enter(held.field("marker settled", "At (ms)"), "3000");
    expect(held.block().markers[1]).toEqual({id: "mk2", label: "settled", atMs: 3000, anchor: added.id});
    const duration = held.all("label").find((label) => label.textContent === "Duration (ms)")!;
    await held.enter(duration.querySelector("input")!, "soon");
    expect(held.body.textContent).toContain("Not saved");
    expect(held.block().durationMs).toBe(4000);
    expect(() => reopened(held)).not.toThrow();
  });
});
