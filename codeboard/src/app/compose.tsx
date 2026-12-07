// Putting registered feature components on screen: loading, absence and failure are painted where the feature would be,
// and one feature's crash leaves the rest of the workspace standing.
import {Component, createContext, useContext, useEffect, useState, type ReactNode} from "react";
import type {BlockModule, BlockProps} from "../contracts/renderers.ts";
import type {Block} from "../contracts/types.ts";
import {createRegistry, SLOTS, type Registry, type Slot, type SlotName} from "../registry.ts";

export const RegistryContext = createContext<Registry>(createRegistry());

type Loaded<T> = {state: "loading"} | {state: "ready"; value: T} | {state: "failed"; detail: string};

function useLoaded<T>(load: () => Promise<T>, key: unknown): Loaded<T> {
  const [held, setHeld] = useState<{key: unknown; loaded: Loaded<T>}>({key, loaded: {state: "loading"}});
  useEffect(() => {
    let current = true;
    load().then(
      (value) => current && setHeld({key, loaded: {state: "ready", value}}),
      (error) => current && setHeld({key, loaded: {state: "failed", detail: String(error?.message ?? error)}}),
    );
    return () => void (current = false);
  }, [key]);
  return held.key === key ? held.loaded : {state: "loading"};
}

export class Guard extends Component<{what: string; children: ReactNode}, {error: Error | null}> {
  state = {error: null as Error | null};
  static getDerivedStateFromError(error: Error) {
    return {error};
  }
  render() {
    if (!this.state.error) return this.props.children;
    return <p className="cb-fault" role="alert">{this.props.what} failed: {this.state.error.message}</p>;
  }
}

export function Feature<N extends SlotName>({name, children, fallback}: {
  name: N;
  children: (slot: Slot<N>) => ReactNode;
  fallback?: ReactNode;                                    // shown while the owning package is not in this build
}) {
  const registry = useContext(RegistryContext);
  const loaded = useLoaded(() => registry.surface(name), name);
  if (loaded.state === "loading") return <p className="cb-note">Loading…</p>;
  if (loaded.state === "failed") return <p className="cb-fault" role="alert">The {name} view did not load: {loaded.detail}</p>;
  if (!loaded.value) return <>{fallback ?? <p className="cb-note">The {name} view is not in this build yet ({SLOTS[name].owner}).</p>}</>;
  return <Guard what={`The ${name} view`}>{children(loaded.value)}</Guard>;
}

/** One block through whichever package registered its kind. The board editor and any other surface render blocks here. */
export function BlockHost({editing, ...props}: BlockProps<Block> & {editing?: boolean}) {
  const registry = useContext(RegistryContext);
  const loaded = useLoaded(() => registry.blocks(), "blocks");
  const kind = props.block.kind;
  if (loaded.state === "loading") return <p className="cb-note">Loading…</p>;
  if (loaded.state === "failed") return <p className="cb-fault" role="alert">Block renderers did not load: {loaded.detail}</p>;
  const module: BlockModule | undefined = loaded.value.get(kind);
  if (!module) return <p className="cb-note">No renderer for a {kind} block in this build.</p>;
  const Render = editing && !props.readOnly && module.Editor ? module.Editor : module.View;
  return <Guard what={`The ${kind} block`}><Render {...props} /></Guard>;
}
