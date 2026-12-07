// What the page that mounts the workspace supplies, and the host bridge built on it (contracts/bridge.ts).
import {ROUTE, type HostBridge, type HostEvent} from "../contracts/bridge.ts";
import {CodeboardError} from "../contracts/model.ts";
import type {ErrorBody} from "../contracts/types.ts";
import {roomTheme, watchTheme} from "./theme.ts";

export interface Chair {
  id: string;
  label: string;
}

export interface HostOptions {
  /** The project on screen now. `events` dispatches "arc" when it changes. */
  context: () => {arc: string; events?: EventTarget};
  /** fetch with the room token added by the page; this bundle never reads the token. */
  send: (path: string, init: RequestInit) => Promise<Response>;
  /** The room's board and activity events. Returns the unsubscribe. */
  watch?: (listener: (event: HostEvent) => void) => () => void;
  openEvent?: (event: string) => void;
  chairs?: () => Chair[];
}

export interface BridgeHandle {
  bridge: HostBridge;
  emit(event: HostEvent): void;
  /** After this, no answer and no event reaches a caller: the project it was made for is gone. */
  dispose(): void;
}

const unavailable = (detail: string): CodeboardError => new CodeboardError({error: "unavailable", detail});

const isError = (value: unknown): value is ErrorBody =>
  typeof (value as ErrorBody)?.error === "string" && typeof (value as ErrorBody)?.detail === "string";

export function createBridge(host: HostOptions, arc: string): BridgeHandle {
  const listeners = new Set<(event: HostEvent) => void>();
  let disposed = false;
  const emit = (event: HostEvent): void => {
    if (!disposed) for (const listener of [...listeners]) listener(event);
  };
  const stops = [watchTheme((theme) => emit({type: "theme", theme})), host.watch?.(emit)];

  async function request(call: string, args: unknown): Promise<unknown> {
    let status: number, ok: boolean, text: string;
    try {
      const response = await host.send(ROUTE, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({call, arc, args})});
      ({status, ok} = response);
      text = await response.text();
    } catch (error) {
      throw unavailable(`cannot reach the room: ${error instanceof Error ? error.message : String(error)}`);
    }
    let data: unknown;
    try {
      data = JSON.parse(text);
    } catch {
      throw unavailable(`${call}: HTTP ${status}: ${text.slice(0, 200) || "(empty body)"}`);
    }
    if (isError(data)) throw new CodeboardError(data);
    if (!ok) throw unavailable(`${call}: HTTP ${status}`);
    return data;
  }

  const bridge: HostBridge = {
    arc,
    theme: roomTheme,
    async call(call, args) {
      const gone = () => unavailable(`${call}: the workspace for ${arc || "this project"} has closed`);
      if (disposed) throw gone();
      try {
        const result = await request(call, args);
        if (disposed) throw gone();
        return result as never;
      } catch (error) {
        throw disposed ? gone() : error;
      }
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => void listeners.delete(listener);
    },
  };

  return {
    bridge,
    emit,
    dispose() {
      disposed = true;
      listeners.clear();
      for (const stop of stops) stop?.();
    },
  };
}
