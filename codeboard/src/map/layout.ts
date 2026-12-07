// Box and line placement by ELK, off the main thread. A result is published only while it is still the newest one asked for.
import type { ElkNode } from "elkjs/lib/elk-api.js";
import { type Link, linkLabel, type Shown } from "./projection.ts";

export interface Box { x: number; y: number; width: number; height: number }

/** A drawn link as ELK routed it, in canvas coordinates: its line, and the room kept for its words. */
export interface Route { path: string; label: Box }

export interface Placed { boxes: Map<string, Box>; routes: Map<string, Route> }

const LEAF = { width: 190, height: 52 };
const WORDS = { char: 6, pad: 8, height: 16 };          // a generous size for the 10px words on a line, with their backing

export function graph(shown: Shown[], links: Link[]): ElkNode {
  const root: ElkNode = {
    id: "map-root",
    // a line's words take a layer of their own between two boxes, so the gap on either side of them is small
    layoutOptions: { "elk.algorithm": "layered", "elk.direction": "RIGHT", "elk.hierarchyHandling": "INCLUDE_CHILDREN",
      "elk.spacing.nodeNode": "28", "elk.layered.spacing.nodeNodeBetweenLayers": "24",
      "elk.edgeRouting": "ORTHOGONAL", "elk.json.edgeCoords": "ROOT" },
    children: [],
    edges: [],
  };
  const nodes = new Map<string, ElkNode>();
  for (const { element, open } of shown) {
    const sides = { "elk.portConstraints": "FIXED_SIDE" };
    const node: ElkNode = open
      ? { id: element.id, ports: [], children: [], layoutOptions: { ...sides, "elk.padding": "[top=44,left=16,bottom=16,right=16]" } }
      : { id: element.id, ports: [], ...LEAF, layoutOptions: sides };
    nodes.set(element.id, node);
    ((element.parent && nodes.get(element.parent)) || root).children!.push(node);
  }
  // Every line leaves its source on the right and reaches its target on the left, one that closes a loop included: with no
  // arrowheads, the sides are what say which way it goes.
  const port = (box: string, id: string, side: "EAST" | "WEST"): string => {
    nodes.get(box)!.ports!.push({ id, layoutOptions: { "elk.port.side": side } });
    return id;
  };
  root.edges = links.map((link) => ({ id: link.id,
    sources: [port(link.from, `${link.id}:out`, "EAST")], targets: [port(link.to, `${link.id}:in`, "WEST")],
    labels: [{ text: linkLabel(link), width: linkLabel(link).length * WORDS.char + WORDS.pad, height: WORDS.height,
      layoutOptions: { "elk.edgeLabels.inline": "true" } }] }));
  return root;
}

const box = (at: { x?: number; y?: number; width?: number; height?: number }): Box =>
  ({ x: at.x ?? 0, y: at.y ?? 0, width: at.width ?? LEAF.width, height: at.height ?? LEAF.height });

/** Each box relative to its parent, as the flow canvas places them, and each routed line. */
export function placed(laid: ElkNode): Placed {
  const boxes = new Map<string, Box>();
  const walk = (node: ElkNode): void => {
    for (const child of node.children ?? []) {
      boxes.set(child.id, box(child));
      walk(child);
    }
  };
  walk(laid);
  const routes = new Map<string, Route>();
  for (const edge of laid.edges ?? []) {
    const label = edge.labels?.[0];
    if (!edge.sections?.length || !label) continue;                   // the canvas then draws its own line
    const path = edge.sections.map((section) =>
      `M${[section.startPoint, ...(section.bendPoints ?? []), section.endPoint].map((at) => `${at.x} ${at.y}`).join("L")}`);
    routes.set(edge.id, { path: path.join(""), label: box(label) });
  }
  return { boxes, routes };
}

export interface Layout {
  /** null when a newer request, or dispose, has made this one obsolete. */
  run(shown: Shown[], links: Link[]): Promise<Placed | null>;
  dispose(): void;
}

export interface Engine { layout(graph: ElkNode): Promise<ElkNode>; terminateWorker(): void }

export function createLayout(engine: () => Promise<Engine>): Layout {
  let held: Promise<Engine> | undefined;
  let latest = 0;
  let disposed = false;
  return {
    async run(shown, links) {
      const turn = ++latest;
      const stale = () => disposed || turn !== latest;
      held ??= engine();
      try {
        const elk = await held;
        if (stale()) return null;
        const laid = await elk.layout(graph(shown, links));
        return stale() ? null : placed(laid);
      } catch (error) {
        if (stale()) return null;
        throw error;
      }
    },
    dispose() {
      disposed = true;
      held?.then((elk) => elk.terminateWorker(), () => undefined);
    },
  };
}
