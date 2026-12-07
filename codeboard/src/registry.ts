// The one composition point. A feature package ships `src/<dir>/index.ts(x)` and is picked up by its path; nobody
// edits this file to add one. Each loads on first use.
//   surfaces: editor, map, changes, source, catalog, collaboration, languages  export const surface
//             collaboration also                                               export const presence
//   blocks:  blocks/basic, blocks/technical, blocks/interactive, map           export const blocks: BlockModule[]
import type {ComponentType} from "react";
import type {BlockModule, SurfaceModule, SurfaceProps} from "./contracts/renderers.ts";
import type {AskContext, Block, Id} from "./contracts/types.ts";
import type {Chair} from "./app/host.ts";

/** The catalog also opens boards. */
export interface CatalogProps extends SurfaceProps {
  open(boardId?: Id, version?: number): void;              // no id: the unsaved repository overview
}

/** The collaboration panel also receives what was asked about, and who can be asked. */
export interface CollaborationProps extends SurfaceProps {
  ask?: AskContext;
  chairs: Chair[];
}

interface Surfaces {
  board: SurfaceProps;
  map: SurfaceProps;
  changes: SurfaceProps;
  source: SurfaceProps;
  catalog: CatalogProps;
  collaboration: CollaborationProps;
  languages: SurfaceProps;
  presence: SurfaceProps;
}

export type SlotName = keyof Surfaces;
export type Slot<N extends SlotName> = Omit<SurfaceModule, "Component"> & {Component: ComponentType<Surfaces[N]>};

/** `named`: the export that fills the slot, where it is not `surface`. */
export const SLOTS: Record<SlotName, {dir: string; owner: string; named?: "presence"}> = {
  board: {dir: "editor", owner: "P52-6"},
  map: {dir: "map", owner: "P52-8"},
  changes: {dir: "changes", owner: "P52-9"},
  source: {dir: "source", owner: "P52-9"},
  catalog: {dir: "catalog", owner: "P52-12"},
  collaboration: {dir: "collaboration", owner: "P52-10"},
  languages: {dir: "languages", owner: "P52-13"},
  presence: {dir: "collaboration", owner: "P52-10", named: "presence"},
};
const BLOCK_DIRS = ["blocks/basic", "blocks/technical", "blocks/interactive", "map"];

export interface FeatureExports {
  surface?: SurfaceModule;
  presence?: SurfaceModule;
  blocks?: BlockModule[];
}
export type FeatureFiles = Record<string, () => Promise<FeatureExports>>;

export interface Registry {
  /** null while the package that owns the slot is not in this build. */
  surface<N extends SlotName>(name: N): Promise<Slot<N> | null>;
  blocks(): Promise<Map<Block["kind"], BlockModule>>;
}

// Every feature index that exists; SLOTS and BLOCK_DIRS say which of them is asked for what.
const BUILT = import.meta.glob<FeatureExports>(["./*/index.{ts,tsx}", "./blocks/*/index.{ts,tsx}"]);

export function createRegistry(files: FeatureFiles = BUILT): Registry {
  const cache = new Map<string, Promise<unknown>>();
  function once<T>(key: string, load: () => Promise<T>): Promise<T> {
    let held = cache.get(key) as Promise<T> | undefined;
    if (!held) {
      held = load();
      cache.set(key, held);
      held.catch(() => cache.delete(key));                 // a chunk that failed to load is asked for again
    }
    return held;
  }
  const file = (dir: string) => files[`./${dir}/index.ts`] ?? files[`./${dir}/index.tsx`];

  return {
    surface<N extends SlotName>(name: N) {
      return once(`surface ${name}`, async () => {
        const {dir, named = "surface"} = SLOTS[name];
        const load = file(dir);
        if (!load) return null;
        const found = (await load())[named];
        if (!found) throw new Error(`src/${dir} exports no '${named}'`);
        return found as unknown as Slot<N>;
      });
    },
    blocks() {
      return once("blocks", async () => {
        const kinds = new Map<Block["kind"], BlockModule>();
        const from = new Map<Block["kind"], string>();
        for (const dir of BLOCK_DIRS) {
          const load = file(dir);
          if (!load) continue;
          const {blocks} = await load();
          if (!blocks) throw new Error(`src/${dir} exports no 'blocks'`);
          for (const module of blocks) {
            for (const kind of module.kinds) {
              if (kinds.has(kind)) throw new Error(`two renderers for '${kind}': src/${from.get(kind)} and src/${dir}`);
              kinds.set(kind, module);
              from.set(kind, dir);
            }
          }
        }
        return kinds;
      });
    },
  };
}
