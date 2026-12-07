// One software map: the canvas ELK lays out, the keyboard outline and search beside it, and the evidence behind whatever
// is selected. Boxes are not dragged or wired by hand; the map arranges its own projection.
import { useEffect, useMemo, useRef, useState, type FocusEvent, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";
import { Background, BaseEdge, Controls, MiniMap, Position, ReactFlow, ReactFlowProvider, useReactFlow, type Edge, type EdgeProps,
  type Node } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import type { MapElement, MapRelation, SoftwareMapBlock, SourceRef } from "../contracts/types.ts";
import { engine } from "./engine.ts";
import { createLayout, type Layout, type Placed, type Route } from "./layout.ts";
import { ancestors, initiallyOpen, type Link, linkLabel, links, type MapModel, model, reveal, savedOpen, search, type Shown,
  snapshot, visible } from "./projection.ts";
import "./map.css";

export interface MapViewProps {
  elements: MapElement[];
  relations: MapRelation[];
  theme: "light" | "dark";
  selected?: string;
  openRef(ref: SourceRef, element?: MapElement): void;
  select(id: string): void;
  tools?: ReactNode;
  saved?: boolean;                                          // a board's own map, not a discovered overview
  inPage?: boolean;                                         // a block in a scrolling page, not the whole surface
  save?(view: Pick<SoftwareMapBlock, "elements" | "relations">): void;    // offered the view on screen
}

const CHANGE_MARK = { added: "+ ", removed: "− ", moved: "↷ ", changed: "~ ", unchanged: "" } as const;
const title = (element: MapElement): string => `${element.change ? CHANGE_MARK[element.change] : ""}${element.label}`;
const classes = (element: MapElement, open: boolean): string =>
  ["cb-map-node", `cb-map-${element.level}`, `cb-map-${element.provenance}`, element.change && `cb-map-is-${element.change}`,
    element.coverage === "partial" && "cb-map-partial", open && "cb-map-open"].filter(Boolean).join(" ");

function usePlaced(shown: Shown[], drawn: Link[]) {
  const [layout, setLayout] = useState<Layout>();
  const [held, setHeld] = useState<Placed & { of?: Shown[]; fault?: string }>({ boxes: new Map(), routes: new Map() });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const made = createLayout(engine);
    setLayout(made);
    return () => made.dispose();
  }, [attempt]);
  useEffect(() => {
    layout?.run(shown, drawn).then(
      (placed) => placed && setHeld({ ...placed, of: shown }),
      (error) => setHeld((last) => ({ ...last, fault: String(error?.message ?? error) })),
    );
  }, [layout, shown, drawn]);
  const retry = () => {                                     // a fresh engine and worker lay out what is shown now
    setHeld((last) => ({ ...last, fault: undefined }));
    setAttempt((last) => last + 1);
  };
  return { ...held, retry };
}

/** A link along the line the layout routed, its words where the layout kept room for them. */
function Routed({ data, label }: EdgeProps<Edge<{ route: Route }>>) {
  const { path, label: at } = data!.route;
  return <BaseEdge path={path} label={label} labelX={at.x + at.width / 2} labelY={at.y + at.height / 2} />;
}
const EDGE_TYPES = { routed: Routed };

const READABLE = 0.85;                       // the least a map in a page opens at: its 12px words stay about 10px
const SMALL_MAP = { width: 128, height: 80 };

/** A request to bring one node into view: a new object each time it is asked. */
interface Focus { id: string }

function Canvas({ shown, drawn, theme, selected, focus, select, toggle, inPage }: {
  shown: Shown[]; drawn: Link[]; theme: "light" | "dark"; selected?: string; focus?: Focus; select(id: string): void;
  toggle(id: string): void; inPage?: boolean;
}) {
  const { boxes, routes, fault, of, retry } = usePlaced(shown, drawn);
  const flow = useReactFlow();
  const framed = useRef(false);
  const answered = useRef<Focus>(undefined);
  const [held, setHeld] = useState(false);                  // the focus is in the map, so the wheel is the map's
  const nodes: Node[] = shown.filter(({ element }) => boxes.has(element.id)).map(({ element, open }) => {
    const box = boxes.get(element.id)!;
    return { id: element.id, position: { x: box.x, y: box.y }, data: { label: title(element) }, className: classes(element, open),
      // on the node, not in its style: the minimap draws only a node that names its own size
      width: box.width, height: box.height, selected: element.id === selected, sourcePosition: Position.Right,
      targetPosition: Position.Left, ariaLabel: `${element.level} ${element.label}`,
      ...(element.parent && boxes.has(element.parent) ? { parentId: element.parent } : {}) };
  });
  const edges: Edge[] = drawn.filter((link) => boxes.has(link.from) && boxes.has(link.to)).map((link) => {
    const route = routes.get(link.id);
    return { id: link.id, source: link.from, target: link.to, zIndex: 1,
      label: linkLabel(link),
      className: link.from === selected || link.to === selected ? "cb-map-edge-lit" : undefined,
      animated: false,
      ...(route ? { type: "routed", data: { route } } : {}) };
  });
  // A focus is answered once, by a layout of what is shown now that places its node; later layouts leave the view alone.
  // Until one is answered, the first layout frames the whole map.
  useEffect(() => {
    if (focus && focus.id === selected && focus !== answered.current && of === shown && boxes.has(focus.id)) {
      answered.current = focus;
      framed.current = true;
      void flow.fitView({ nodes: [{ id: focus.id }], maxZoom: 1.2, duration: 0 });
    } else if (!framed.current && nodes.length) {
      framed.current = true;
      requestAnimationFrame(() => { if (!answered.current) void flow.fitView(inPage ? { minZoom: READABLE } : undefined); });
    }
  }, [boxes, focus, selected]);
  return (
    <div className="cb-map-canvas" {...(inPage ? {
      tabIndex: -1,
      onPointerDownCapture: (event: PointerEvent<HTMLDivElement>) => {
        if (!event.currentTarget.contains(document.activeElement)) event.currentTarget.focus({ preventScroll: true });
      },
      onFocus: () => setHeld(true),
      onBlur: (event: FocusEvent<HTMLDivElement>) => { if (!event.currentTarget.contains(event.relatedTarget)) setHeld(false); },
    } : {})}>
      {fault && (
        <p className="cb-fault" role="alert">
          The map could not be laid out: {fault} <button type="button" onClick={retry}>Retry</button>
        </p>
      )}
      <ReactFlow nodes={nodes} edges={edges} edgeTypes={EDGE_TYPES} colorMode={theme} minZoom={0.05} nodesDraggable={false} nodesConnectable={false}
        deleteKeyCode={null} onlyRenderVisibleElements onNodeClick={(_, node) => select(node.id)}
        onNodeDoubleClick={(_, node) => toggle(node.id)} zoomOnDoubleClick={false} preventScrolling={!inPage || held}>
        <Background />
        <MiniMap pannable zoomable ariaLabel="Minimap" style={inPage ? SMALL_MAP : undefined} />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}

function Tree({ shown, selected, select, setOpen }: {
  shown: Shown[]; selected?: string; select(id: string): void; setOpen(id: string, open: boolean): void;
}) {
  const keys = (event: KeyboardEvent<HTMLUListElement>) => {
    const items = [...event.currentTarget.querySelectorAll<HTMLButtonElement>("button[data-id]")];
    const at = items.indexOf(event.target as HTMLButtonElement);
    if (at < 0) return;
    const row = shown.find((item) => item.element.id === items[at].dataset.id)!;
    if (event.key === "ArrowDown") items[at + 1]?.focus();
    else if (event.key === "ArrowUp") items[at - 1]?.focus();
    else if (event.key === "ArrowRight" && row.hasChildren) setOpen(row.element.id, true);
    else if (event.key === "ArrowLeft" && row.open) setOpen(row.element.id, false);
    else if (event.key === "ArrowLeft") items.find((item) => item.dataset.id === row.element.parent)?.focus();
    else return;
    event.preventDefault();
  };
  return (
    <ul className="cb-map-tree" role="tree" aria-label="Map outline" onKeyDown={keys}>
      {shown.map(({ element, depth, hasChildren, open }) => (
        <li key={element.id} role="treeitem" aria-level={depth + 1} aria-expanded={hasChildren ? open : undefined}
          aria-selected={element.id === selected} style={{ paddingLeft: `${depth * 0.8}rem` }}>
          {hasChildren
            ? <button type="button" tabIndex={-1} aria-hidden="true" className="cb-map-twist"
                onClick={() => setOpen(element.id, !open)}>{open ? "▾" : "▸"}</button>
            : <span className="cb-map-twist" />}
          <button type="button" data-id={element.id} className={classes(element, false)} onClick={() => select(element.id)}>
            {title(element)}
          </button>
        </li>
      ))}
    </ul>
  );
}

function Evidence({ map, element, select, openRef }: {
  map: MapModel; element: MapElement; select(id: string): void; openRef(ref: SourceRef, element?: MapElement): void;
}) {
  const where = (ref: SourceRef) => `${ref.path}:${ref.startLine}${ref.endLine > ref.startLine ? `-${ref.endLine}` : ""}`;
  const touching = map.relations.filter((relation) => relation.from === element.id || relation.to === element.id);
  return (
    <section className="cb-map-evidence" aria-label="Selected element">
      <h3>{element.label}</h3>
      <p>{[element.level, element.technology, element.provenance, element.change,
        element.coverage && `${element.coverage} coverage`].filter(Boolean).join(" · ")}</p>
      {element.description && <p>{element.description}</p>}
      {element.refs?.map((ref) => (
        <button key={where(ref)} type="button" onClick={() => openRef(ref, element)}>Open {where(ref)}</button>
      ))}
      {touching.length > 0 && (
        <ul>
          {touching.slice(0, 100).map((relation) => {
            const out = relation.from === element.id;
            const other = map.elements.get(out ? relation.to : relation.from);
            return (
              <li key={relation.id}>
                <span>{out ? "→" : "←"} {relation.label ?? "related"} </span>
                <button type="button" onClick={() => other && select(other.id)}>{other?.label}</button>
                <span> · {relation.provenance}</span>
                {relation.refs?.map((ref) => (
                  <button key={where(ref)} type="button" onClick={() => openRef(ref)}>{where(ref)}</button>
                ))}
              </li>
            );
          })}
          {touching.length > 100 && <li>{touching.length - 100} more relations not listed</li>}
        </ul>
      )}
    </section>
  );
}

export function MapView({ elements, relations, theme, selected, openRef, select, tools, saved, inPage, save }: MapViewProps) {
  const map = useMemo(() => model(elements, relations), [elements, relations]);
  const [open, setOpenSet] = useState(() => (saved ? savedOpen : initiallyOpen)(map));
  const [query, setQuery] = useState("");
  const frame = useRef<HTMLDivElement>(null);
  const [filled, setFilled] = useState(false);              // fullscreen was refused, so the map covers the window itself
  const enlarge = () => {
    if (document.fullscreenElement) void document.exitFullscreen();
    else if (filled) setFilled(false);
    else frame.current?.requestFullscreen?.()?.catch(() => setFilled(true));
  };
  const shown = useMemo(() => visible(map, open), [map, open]);
  const drawn = useMemo(() => links(map, open), [map, open]);
  const found = useMemo(() => search(map, query), [map, query]);
  const element = selected ? map.elements.get(selected) : undefined;
  const setOpen = (id: string, wanted: boolean) => setOpenSet((last) => {
    const next = new Set(last);
    if (wanted) next.add(id);
    else next.delete(id);
    return next;
  });
  const [focus, setFocus] = useState<Focus>();
  const go = (id: string) => {                               // a pick asks again, even for the node already selected
    setOpenSet((last) => reveal(map, last, id));
    setFocus({ id });
    select(id);
  };
  useEffect(() => {                                          // a selection made elsewhere is brought into view
    if (selected && ancestors(map, selected).some((id) => !open.has(id))) setOpenSet((last) => reveal(map, last, selected));
    setFocus((last) => (!selected ? undefined : last?.id === selected ? last : { id: selected }));
  }, [selected]);
  return (
    <div className={filled ? "cb-map cb-map-filled" : "cb-map"} ref={frame}
      onKeyDown={(event) => { if (filled && event.key === "Escape") setFilled(false); }}>
      <div className="cb-map-bar">
        <input type="search" value={query} placeholder="Find in the map" aria-label="Find in the map"
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => { if (event.key === "Enter" && found[0]) go(found[0].id); }} />
        <button type="button" onClick={() => setOpenSet(initiallyOpen(map))}>Collapse</button>
        <button type="button" aria-pressed={filled || undefined} onClick={enlarge}>Fullscreen</button>
        {save && <button type="button" onClick={() => save(snapshot(map, open))}>Save as board</button>}
        {tools}
      </div>
      <div className="cb-map-body">
        <div className="cb-map-side">
          {query.trim() ? (
            <ul className="cb-map-tree" aria-label="Search results">
              {found.map((item) => (
                <li key={item.id}>
                  <button type="button" onClick={() => go(item.id)}>
                    {item.label} <small>{item.refs?.[0]?.path ?? item.level}</small>
                  </button>
                </li>
              ))}
              {!found.length && <li>Nothing matches.</li>}
            </ul>
          ) : <Tree shown={shown} selected={selected} select={select} setOpen={setOpen} />}
        </div>
        <ReactFlowProvider>
          <Canvas shown={shown} drawn={drawn} theme={theme} selected={selected} focus={focus} select={select} inPage={inPage}
            toggle={(id) => map.children.has(id) && setOpen(id, !open.has(id))} />
        </ReactFlowProvider>
        {element && <Evidence map={map} element={element} select={go} openRef={openRef} />}
      </div>
    </div>
  );
}
