// The real engine and ELK's own api over a stand-in worker. The api hears only the worker's messages, so a worker that
// fails or never answers has to end in a fault all the same.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { engine } from "../../src/map/engine.ts";
import { createLayout } from "../../src/map/layout.ts";

let worker: Standin;
class Standin extends EventTarget {
  onmessage?: (answer: { data: unknown }) => void;
  asked: { id: number; graph?: unknown }[] = [];
  ended = false;
  constructor() { super(); worker = this; }
  postMessage(message: { id: number; graph?: unknown }) { this.asked.push(message); }
  terminate() { this.ended = true; }
  answer() { const { id, graph } = this.asked.at(-1)!; this.onmessage!({ data: { id, data: graph } }); }
}

/** What has become of a layout so far: nothing yet, its result, or its fault. */
function watch(asked: Promise<unknown>) {
  const seen: { laid?: unknown; fault?: string } = {};
  asked.then((laid) => { seen.laid = laid; }, (error: Error) => { seen.fault = error.message; });
  return seen;
}
const settle = (ms = 0) => vi.advanceTimersByTimeAsync(ms);

beforeEach(() => { vi.stubGlobal("Worker", Standin); vi.useFakeTimers(); });
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

describe("map layout engine", () => {
  it("returns what the worker laid out and leaves no deadline running", async () => {
    const elk = await engine();
    const seen = watch(elk.layout({ id: "g" }));
    worker.answer();
    await settle();
    expect(seen).toEqual({ laid: { id: "g" } });
    expect([vi.getTimerCount(), worker.ended]).toEqual([0, false]);
  });

  it.each([["error", "the layout worker failed"], ["messageerror", "the layout worker sent an unreadable message"]])(
    "turns a worker %s into one fault for everything asked of it", async (type, fault) => {
      const elk = await engine();
      const waiting = [watch(elk.layout({ id: "a" })), watch(elk.layout({ id: "b" }))];
      worker.dispatchEvent(new Event(type));
      await settle();
      expect(waiting).toEqual([{ fault }, { fault }]);
      const posted = worker.asked.length;
      const later = watch(elk.layout({ id: "c" }));
      await settle();
      expect([later, worker.asked.length, worker.ended, vi.getTimerCount()]).toEqual([{ fault }, posted, true, 0]);
    });

  it("gives a worker that never answers thirty seconds", async () => {
    const elk = await engine();
    const seen = watch(elk.layout({ id: "g" }));
    await settle(29_999);
    expect(seen).toEqual({});
    await settle(1);
    const fault = "the layout worker did not answer within 30 seconds";
    expect(seen).toEqual({ fault });
    const later = watch(elk.layout({ id: "h" }));
    await settle();
    expect([later, worker.ended, vi.getTimerCount()]).toEqual([{ fault }, true, 0]);
  });

  it("publishes nothing, and keeps nothing running, once the map is closed", async () => {
    const elk = await engine();
    const layout = createLayout(async () => elk);
    const seen = watch(layout.run([], []));
    await settle();
    layout.dispose();
    await settle();
    expect(seen).toEqual({ laid: null });
    expect([worker.ended, vi.getTimerCount()]).toEqual([true, 0]);
  });
});
