// What a software map shows for a given set of open elements: the visible boxes, the relations rolled up to them, search,
// a comparison laid over the elements, and the authored edits. Pure: no React, no layout, no bridge.
import type { Change, CodeUnit, MapElement, MapRelation, Pins, SoftwareMapBlock, StructuralComparison } from "../contracts/types.ts";

export interface MapModel {
  elements: Map<string, MapElement>;
  children: Map<string | undefined, MapElement[]>;
  relations: MapRelation[];
}

export function model(elements: MapElement[], relations: MapRelation[]): MapModel {
  const byId = new Map(elements.map((element) => [element.id, element]));
  const children = new Map<string | undefined, MapElement[]>();
  for (const element of elements) {
    const parent = element.parent && byId.has(element.parent) ? element.parent : undefined;
    const held = children.get(parent);
    if (held) held.push(element);
    else children.set(parent, [element]);
  }
  return { elements: byId, children, relations };
}

/** The ids above `id`, outermost first. */
export function ancestors(map: MapModel, id: string): string[] {
  const above: string[] = [];
  for (let at = map.elements.get(id)?.parent; at && map.elements.has(at); at = map.elements.get(at)!.parent) above.unshift(at);
  return above;
}

/** The first view: a lone root opens, so its parts are on screen. */
export function initiallyOpen(map: MapModel): Set<string> {
  const roots = (map.children.get(undefined) ?? []).filter((element) => map.children.has(element.id));
  return new Set(roots.length === 1 ? [roots[0].id] : []);
}

export function reveal(map: MapModel, open: ReadonlySet<string>, id: string): Set<string> {
  return new Set([...open, ...ancestors(map, id)]);
}

export interface Shown { element: MapElement; depth: number; hasChildren: boolean; open: boolean }

/** Every element on screen, parents before their children. */
export function visible(map: MapModel, open: ReadonlySet<string>): Shown[] {
  const out: Shown[] = [];
  const walk = (parent: string | undefined, depth: number): void => {
    for (const element of map.children.get(parent) ?? []) {
      const hasChildren = map.children.has(element.id);
      const expanded = hasChildren && open.has(element.id);
      out.push({ element, depth, hasChildren, open: expanded });
      if (expanded) walk(element.id, depth + 1);
    }
  };
  walk(undefined, 0);
  return out;
}

/** The element that stands for `id` on screen: itself, or the outermost closed element above it. */
export function standIn(map: MapModel, open: ReadonlySet<string>, id: string): string {
  return ancestors(map, id).find((above) => !open.has(above)) ?? id;
}

export interface Link { id: string; from: string; to: string; labels: string[]; relations: MapRelation[] }

/** The relations between what is on screen. One inside a closed box, or between a box and its own contents, draws nothing. */
export function links(map: MapModel, open: ReadonlySet<string>): Link[] {
  const out = new Map<string, Link>();
  for (const relation of map.relations) {
    if (!map.elements.has(relation.from) || !map.elements.has(relation.to)) continue;
    const from = standIn(map, open, relation.from);
    const to = standIn(map, open, relation.to);
    if (from === to || ancestors(map, from).includes(to) || ancestors(map, to).includes(from)) continue;
    const id = `${from}>${to}`;
    let link = out.get(id);
    if (!link) out.set(id, link = { id, from, to, labels: [], relations: [] });
    link.relations.push(relation);
    const label = relation.label ?? "related";
    if (!link.labels.includes(label)) link.labels.push(label);
  }
  return [...out.values()];
}

/** What a drawn link says: each label once, and how many relations it stands for. */
export const linkLabel = (link: Link): string =>
  link.relations.length > 1 ? `${link.labels.join(", ")} ×${link.relations.length}` : link.labels[0];

const SAMPLES = 5;                                          // the code links a saved relation keeps of those it stands for

/** The view on screen as a map of its own: every shown element, in view or not, and one relation per drawn link, between
 *  shown ends, under its first relation's id. */
export function snapshot(map: MapModel, open: ReadonlySet<string>): Content {
  const relations = links(map, open).map((link): MapRelation => {
    const cited = new Map(link.relations.flatMap((relation) => relation.refs ?? []).map((ref) => [JSON.stringify(ref), ref]));
    const { id, provenance } = link.relations[0];
    return { id, from: link.from, to: link.to, provenance, label: linkLabel(link),
      ...(cited.size ? { refs: [...cited.values()].slice(0, SAMPLES) } : {}) };
  });
  return { elements: visible(map, open).map((row) => row.element), relations };
}

const discovered = (elements: MapElement[]): boolean => elements.some((element) => element.provenance === "discovered");

/** How a saved map first opens. One holding discovered elements was saved from a view, where whatever it holds the
 *  contents of was open; any other opens as a first view does. */
export function savedOpen(map: MapModel): Set<string> {
  if (!discovered([...map.elements.values()])) return initiallyOpen(map);
  return new Set([...map.children.keys()].filter((id): id is string => id !== undefined));
}

/** Said of a saved map that holds discovered elements: the revision its code links resolve to. The author's claim, as
 *  the rest of a board is. */
export function discoveredAt(block: Pick<SoftwareMapBlock, "elements" | "pins">, pins: Pins): string | undefined {
  const head = block.pins?.head ?? pins.head;
  if (!head || !discovered(block.elements)) return undefined;
  return `Discovered at ${head.commit?.slice(0, 8) ?? `snapshot ${head.snapshot}`}`;
}

export function search(map: MapModel, query: string, limit = 50): MapElement[] {
  const wanted = query.trim().toLowerCase();
  if (!wanted) return [];
  const found: Array<[number, MapElement]> = [];
  for (const element of map.elements.values()) {
    const label = element.label.toLowerCase();
    const rank = label === wanted ? 0 : label.startsWith(wanted) ? 1 : label.includes(wanted) ? 2
      : [element.description, ...(element.refs ?? []).map((ref) => ref.path)].some((text) => text?.toLowerCase().includes(wanted)) ? 3 : -1;
    if (rank >= 0) found.push([rank, element]);
  }
  return found.sort((a, b) => a[0] - b[0] || a[1].label.localeCompare(b[1].label)).slice(0, limit).map(([, element]) => element);
}

/** The map with a comparison laid over it: matching elements say how they changed, what the head no longer holds is added
 *  back as removed, and everything above a change reads as changed. */
export function overlay(elements: MapElement[], comparison: StructuralComparison): MapElement[] {
  const next = new Map(elements.map((element) => [element.id, { ...element }]));
  const files = new Map<string, MapElement>();
  const code = new Map<string, MapElement[]>();                 // by path
  for (const element of next.values()) {
    const path = element.refs?.[0]?.path;
    if (!path) continue;
    if (element.level !== "code") files.set(path, element);
    else code.set(path, [...(code.get(path) ?? []), element]);
  }
  const touched = new Set<MapElement>();
  const mark = (element: MapElement, change: Change): void => {
    element.change = change;
    touched.add(element);
  };
  let ghosts = 0;
  const ghost = (label: string, level: MapElement["level"], parent: string | undefined, ref: CodeUnit["base"]): MapElement => {
    const element: MapElement = { id: `gone-${ghosts++}`, label, level, provenance: "discovered",
      ...(parent ? { parent } : {}), ...(ref ? { refs: [ref], ...(ref.pin ? { pins: { [ref.side]: ref.pin } } : {}) } : {}) };
    next.set(element.id, element);
    mark(element, "removed");
    return element;
  };
  const root = elements.find((element) => !element.parent && element.level === "system")?.id;

  for (const file of comparison.files) {
    const gone = file.status === "deleted";
    if (!gone && !file.hunks.length && !file.units.length) continue;
    let held = files.get(file.path) ?? (file.oldPath ? files.get(file.oldPath) : undefined);
    if (held) mark(held, gone ? "removed" : "changed");
    else if (gone) held = ghost(file.path, "component", root, file.units.find((unit) => unit.base)?.base);
    else continue;                                  // a file the map does not show, and the head still holds
    const under = held.refs?.[0]?.path ?? file.path;   // a renamed file may still be held under its old path
    const place = (units: CodeUnit[], parent: MapElement): void => {
      for (const unit of units) {
        if (unit.kind === "other") continue;
        const here = unit.head?.path === file.path ? unit.head : undefined;
        let element = here && code.get(under)?.find((item) => item.refs![0].startLine === here.startLine && item.label === unit.name);
        if (element) mark(element, unit.change);
        else if (unit.change === "removed" || (unit.change === "moved" && !here)) {
          element = ghost(unit.name, "code", parent.id, unit.base);
        }
        place(unit.children ?? [], element ?? parent);
      }
    };
    place(file.units, held);
  }
  for (const element of touched) {
    for (let at = element.parent; at; at = next.get(at)?.parent) {
      const above = next.get(at);
      if (!above || (above.change && above.change !== "unchanged")) break;
      above.change = "changed";
    }
  }
  return [...next.values()];
}

// ---- authored edits: each returns the block's new elements and relations ----

type Content = Pick<SoftwareMapBlock, "elements" | "relations">;

export function addElement(block: Content, element: Omit<MapElement, "provenance">): Content {
  return { elements: [...block.elements, { ...element, provenance: "authored" }], relations: block.relations };
}

export function addRelation(block: Content, relation: Omit<MapRelation, "provenance">): Content {
  return { elements: block.elements, relations: [...block.relations, { ...relation, provenance: "authored" }] };
}

export function renameElement(block: Content, id: string, label: string): Content {
  return { elements: block.elements.map((element) => (element.id === id ? { ...element, label } : element)), relations: block.relations };
}

/** The element and everything inside it, with every relation that touched any of them. */
export function removeElement(block: Content, id: string): Content {
  const map = model(block.elements, block.relations);
  const gone = new Set([id]);
  const waiting = [id];
  while (waiting.length) {
    for (const child of map.children.get(waiting.pop()!) ?? []) {
      gone.add(child.id);
      waiting.push(child.id);
    }
  }
  return { elements: block.elements.filter((element) => !gone.has(element.id)),
    relations: block.relations.filter((relation) => !gone.has(relation.from) && !gone.has(relation.to)) };
}
