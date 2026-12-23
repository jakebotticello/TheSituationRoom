// The shared-snapshot viewer on the fixture board: it draws from the payload alone.
import {act} from "react";
import {createRoot, type Root} from "react-dom/client";
import {afterEach, describe, expect, it, vi} from "vitest";
import {sourceRefs} from "../../src/contracts/model.ts";
import type {BoardDocument} from "../../src/contracts/types.ts";
import {excerptFor, followSystem, SharedBoard, type Snapshot} from "../../src/transfer/viewer.tsx";
import fixture from "../fixtures/board_v1.json";

(globalThis as {IS_REACT_ACT_ENVIRONMENT?: boolean}).IS_REACT_ACT_ENVIRONMENT = true;

const document_ = fixture as unknown as BoardDocument;
const peek = sourceRefs(document_).find((found) => found.owner === "peek1")!;
const snapshot: Snapshot = {
  boardVersion: 4, savedAt: "2026-12-04T08:00:00Z", document: document_, assets: [], missing: ["image in 'img1'"],
  excerpts: [{pin: peek.pin!, path: peek.ref.path, startLine: peek.ref.startLine, endLine: peek.ref.endLine, lines: ["frozen line"]}],
};

let root: Root | undefined;
afterEach(() => act(() => root?.unmount()));

describe("shared snapshot", () => {
  it("finds a reference's frozen excerpt through its resolved pin, and none for another range", () => {
    expect(excerptFor(snapshot, peek.ref)?.lines).toEqual(["frozen line"]);
    expect(excerptFor(snapshot, {...peek.ref, endLine: peek.ref.endLine + 1, pin: peek.pin!})).toBeUndefined();
  });

  it("draws the board read-only and opens a source link from the excerpt", async () => {
    const place = document.body.appendChild(document.createElement("div"));
    root = createRoot(place);
    vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });     // the map block's canvas
    await act(async () => root!.render(<SharedBoard snapshot={snapshot} />));
    await vi.waitFor(async () => {                           // every block package loads on first use, the map's included
      await act(async () => {});
      expect(place.textContent).toContain("One writer, no cache.");
    }, {timeout: 15_000});
    expect(place.textContent).toContain("Shared snapshot · v4");
    expect(place.textContent).toContain("1 resources are missing");
    expect(place.querySelector(".cb-controls, .cb-title")).toBeNull();
    expect(place.querySelector("iframe")).toBeNull();                             // nobody opening a share drew it
    await vi.waitFor(() => expect(place.textContent).toContain("Drawing from outside this room"));
    expect(place.textContent).toContain("Imported and shared drawings are not run.");
    expect([...place.querySelectorAll("button")].map((one) => one.textContent?.trim())).not.toContain("Enable");
    expect(document_.origin).toBeUndefined();
    await act(async () => place.querySelector<HTMLButtonElement>('[data-block="peek1"] .cb-source')!.click());
    expect(place.querySelector(".cb-excerpt pre")!.textContent).toBe("frozen line");
  });

  it("stamps its page from the system's colour scheme, repaints when that changes, and lets go", async () => {
    const heard = new Set<() => void>();
    const system = {
      matches: true,
      addEventListener: (_: string, listener: () => void) => void heard.add(listener),
      removeEventListener: (_: string, listener: () => void) => void heard.delete(listener),
    };
    vi.stubGlobal("matchMedia", (query: string) => (query.includes("light") ? system : {matches: false, addEventListener() {}, removeEventListener() {}}));
    vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
    expect(document.documentElement.dataset.theme).toBeUndefined();               // importing the viewer with no #share stamps nothing
    const stop = followSystem();
    const place = document.body.appendChild(document.createElement("div"));
    root = createRoot(place);
    await act(async () => root!.render(<SharedBoard snapshot={snapshot} />));
    const painted = (theme: string) => vi.waitFor(async () => {
      await act(async () => {});
      expect(place.querySelector(".cb-root")!.getAttribute("data-cb-theme")).toBe(theme);
      expect(place.querySelector(".react-flow")!.classList.contains(theme)).toBe(true);
    }, {timeout: 15_000});
    await painted("light");
    system.matches = false;
    await act(async () => heard.forEach((listener) => listener()));
    await painted("dark");
    stop();
    expect(heard.size).toBe(0);
    delete document.documentElement.dataset.theme;
    vi.unstubAllGlobals();
  });
});
