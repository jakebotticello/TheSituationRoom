// The ELK engine with its worker, loaded on the map's first layout. ELK's api hears only the worker's messages, so a
// worker that fails or never answers is turned into a fault here. The first one ends the engine, and every layout asked of
// it, waiting or still to come, fails the same way.
import type { ElkNode } from "elkjs/lib/elk-api.js";
import workerUrl from "elkjs/lib/elk-worker.min.js?url";
import type { Engine } from "./layout.ts";

const DEADLINE = 30_000;

export async function engine(): Promise<Engine> {
  const { default: Elk } = await import("elkjs/lib/elk-api.js");
  let worker!: Worker;
  const elk = new Elk({ workerFactory: () => (worker = new Worker(workerUrl)) });
  const ended = new AbortController();
  const end = (why: string) => {
    if (ended.signal.aborted) return;
    elk.terminateWorker();
    ended.abort(new Error(why));
  };
  worker.addEventListener("error", () => end("the layout worker failed"), { signal: ended.signal });
  worker.addEventListener("messageerror", () => end("the layout worker sent an unreadable message"), { signal: ended.signal });
  return {
    layout: (graph: ElkNode) => new Promise<ElkNode>((resolve, reject) => {
      if (ended.signal.aborted) return reject(ended.signal.reason);
      const deadline = setTimeout(() => end("the layout worker did not answer within 30 seconds"), DEADLINE);
      const settle = () => {
        clearTimeout(deadline);
        ended.signal.removeEventListener("abort", lost);
      };
      const lost = () => { settle(); reject(ended.signal.reason); };
      ended.signal.addEventListener("abort", lost);
      elk.layout(graph).then((laid) => { settle(); resolve(laid); }, (error) => { settle(); reject(error); });
    }),
    terminateWorker: () => end("the map was closed"),
  };
}
