// The host bridge: how the workspace reaches the room. P52-5 implements it, P52-14 serves the route, and each service
// answers its own calls through handlers() (room/codeboard_model.py, dispatch). Chair tools use the same call names.
import type { CallName, Calls } from "./types.ts";

export const ROUTE = "/api/codeboard";                     // POST a RouteRequest; the answer is a result or an ErrorBody
export const BODY_MAX = 256 * 1024;                        // its body's bytes, files apart (room/config.py BODY_MAX_BYTES)

export interface RouteRequest<N extends CallName = CallName> {
  call: N;
  arc: string;
  args: Calls[N]["args"];
}

export type Theme = "light" | "dark";

export type HostEvent =
  | { type: "board"; boardId: string; version: number }
  | { type: "activity"; boardId: string }
  | { type: "theme"; theme: Theme }
  | { type: "project"; arc: string };

export interface HostBridge {
  arc: string;
  theme(): Theme;
  /** Resolves with the result; rejects with CodeboardError carrying the room's ErrorBody. */
  call<N extends CallName>(call: N, args: Calls[N]["args"]): Promise<Calls[N]["result"]>;
  /** Returns the unsubscribe. */
  subscribe(listener: (event: HostEvent) => void): () => void;
}
