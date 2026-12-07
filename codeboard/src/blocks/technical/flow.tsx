// A flow with branches and loops. Selecting a node offers each way out of it; the way taken is lit and can be retraced.
import {useLayoutEffect, useRef, useState, type KeyboardEvent} from "react";
import type {BlockProps} from "../../contracts/renderers.ts";
import type {FlowBlock, FlowNode, Id} from "../../contracts/types.ts";
import {put} from "./edits.ts";
import {Add, EditPanel, Pick, RefsEdit, Row, Text} from "./forms.tsx";
import {arrange, NODE, route} from "./layout.ts";
import {Detail, Panel, Sources, useSelected} from "./parts.tsx";

const TYPES: FlowNode["type"][] = ["start", "step", "decision", "end"];

/** How tall each node's words are as drawn and how wide the box around the drawing is, read again when either
 *  changes: a hidden board measures nothing until shown. */
function useMeasures(nodes: FlowNode[]) {
  const box = useRef<HTMLDivElement>(null);
  const spans = useRef(new Map<Id, HTMLElement>());
  const [room, setRoom] = useState(0);
  const [heights, setHeights] = useState(new Map<Id, number>());
  useLayoutEffect(() => {
    const measure = () => {
      setRoom(box.current!.clientWidth);
      setHeights((last) => {
        const next = new Map([...spans.current].map(([id, span]) => [id, span.offsetHeight]));
        return next.size === last.size && [...next].every(([id, height]) => last.get(id) === height) ? last : next;
      });
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(measure);
    for (const element of [box.current!, ...spans.current.values()]) watch.observe(element);
    return () => watch.disconnect();
  }, [nodes]);
  return {box, spans, room, heights};
}

export function FlowView(props: BlockProps<FlowBlock>) {
  const {block, actions} = props;
  const {nodes, edges} = block;
  const [subId, select] = useSelected(props);
  const [trail, setTrail] = useState<Id[]>([]);
  const buttons = useRef(new Map<Id, HTMLButtonElement>());
  const {box, spans, room, heights} = useMeasures(nodes);
  const plan = arrange(nodes, edges, heights, room);
  const lines = edges.map((edge) => ({edge, line: route(plan, edge)}));
  const selected = nodes.find((node) => node.id === subId);
  // A selection that did not come from walking here starts a new walk.
  const path = trail.at(-1) === subId ? trail : subId ? [subId] : [];
  const branches = edges.filter((edge) => edge.from === subId);
  const label = (id: Id) => nodes.find((node) => node.id === id)?.label ?? id;
  const walked = (from: Id, to: Id) => path.some((id, index) => id === from && path[index + 1] === to);

  const go = (next: Id[]) => {
    const id = next.at(-1)!;
    setTrail(next);
    select(id);
    buttons.current.get(id)?.focus();
  };
  const follow = (id: Id) => go([...path, id]);
  const retrace = () => void (path.length > 1 && go(path.slice(0, -1)));
  const pick = (id: Id) => {
    if (id === subId) return;
    if (branches.some((edge) => edge.to === id)) follow(id);
    else go([id]);
  };
  /** Down takes the first branch, Up retraces, Left and Right try the other branches of the step before. */
  const keys = (event: KeyboardEvent) => {
    if (!selected || !["ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight"].includes(event.key)) return;
    event.preventDefault();
    if (event.key === "ArrowDown") return void (branches[0] && follow(branches[0].to));
    if (event.key === "ArrowUp") return retrace();
    const before = path.at(-2);
    const siblings = edges.filter((edge) => edge.from === before).map((edge) => edge.to);
    const next = siblings[siblings.indexOf(selected.id) + (event.key === "ArrowRight" ? 1 : -1)];
    if (next) go([...path.slice(0, -1), next]);
  };

  return (
    <Panel kind="flow" title={block.title}>
      <div className="cbt-scroll" ref={box}>
        <div className="cbt-graph" style={{width: plan.width, height: plan.height}} onKeyDown={keys}>
          <svg width={plan.width} height={plan.height} aria-hidden="true">
            {lines.map(({edge, line}) => (
              <g key={edge.id} className={walked(edge.from, edge.to) ? "cbt-edge cbt-on" : "cbt-edge"}>
                <path d={line.path} />
                <circle cx={line.end.x} cy={line.end.y} r="3.5" />
              </g>
            ))}
            {/* After every line, so that no line is struck through a label. */}
            {lines.map(({edge, line}) => edge.label &&
              <text key={edge.id} className="cbt-label" x={line.label.x} y={line.label.y} textAnchor={line.anchor}>{edge.label}</text>)}
          </svg>
          {nodes.map((node) => {
            const place = plan.at.get(node.id)!;
            return (
              <button key={node.id} type="button" aria-pressed={node.id === subId} aria-label={`${node.type}: ${node.label}`}
                className={`cbt-node cbt-${node.type}${path.includes(node.id) ? " cbt-on" : ""}`}
                style={{left: place.x, top: place.y, width: NODE.width, height: place.height}}
                ref={(element) => void (element ? buttons.current.set(node.id, element) : buttons.current.delete(node.id))}
                onClick={() => pick(node.id)}>
                <span ref={(element) => void (element ? spans.current.set(node.id, element) : spans.current.delete(node.id))}>
                  {node.label}
                </span>
              </button>
            );
          })}
        </div>
      </div>
      {selected && (
        <Detail title={`${selected.label} · ${selected.type}`}>
          {path.length > 1 && <p className="cbt-trail">{path.map(label).join(" → ")} <button type="button" onClick={retrace}>Back</button></p>}
          {branches.length > 0 && (
            <div className="cbt-branches" role="group" aria-label="Branches">
              {branches.map((edge) => (
                <button key={edge.id} type="button" onClick={() => follow(edge.to)}>
                  {edge.label ? `${edge.label} → ` : "→ "}{label(edge.to)}
                </button>
              ))}
            </div>
          )}
          <Sources refs={selected.refs} actions={actions} />
        </Detail>
      )}
    </Panel>
  );
}

export function FlowEditor(props: BlockProps<FlowBlock>) {
  const {nodes, edges} = props.block;
  const ends = nodes.map((node): [string, string] => [node.id, node.label]);
  const label = (id: Id) => nodes.find((node) => node.id === id)?.label ?? id;
  return (
    <>
      <FlowView {...props} />
      <EditPanel {...props}>
        {(change) => (
          <>
            {nodes.map((node, index) => (
              <Row key={node.id} name={`node ${node.label}`} index={index} count={nodes.length} change={change} list={(draft) => draft.nodes}>
                <Text label="Label" value={node.label} commit={(next) => change((draft) => void (draft.nodes[index].label = next))} />
                <Pick label="Type" value={node.type} options={TYPES} pick={(type) => change((draft) => void (draft.nodes[index].type = type))} />
                <RefsEdit refs={node.refs} set={(edit) => change((draft) => put(draft.nodes[index], "refs", edit(draft.nodes[index].refs ?? [])))} />
              </Row>
            ))}
            <Add what="node" add={() => change((draft) => void draft.nodes.push({id: crypto.randomUUID(), label: "step", type: "step"}))} />
            {edges.map((edge, index) => (
              <Row key={edge.id} name={`edge ${label(edge.from)} to ${label(edge.to)}`} index={index} count={edges.length}
                change={change} list={(draft) => draft.edges}>
                <Pick label="From" value={edge.from} options={ends} pick={(from) => change((draft) => void (draft.edges[index].from = from))} />
                <Pick label="To" value={edge.to} options={ends} pick={(to) => change((draft) => void (draft.edges[index].to = to))} />
                <Text label="Label" value={edge.label ?? ""} commit={(next) => change((draft) => put(draft.edges[index], "label", next))} />
              </Row>
            ))}
            <Add what="edge" disabled={!nodes.length} add={() => change((draft) => void draft.edges.push({
              id: crypto.randomUUID(), from: draft.nodes[0].id, to: (draft.nodes[1] ?? draft.nodes[0]).id,
            }))} />
          </>
        )}
      </EditPanel>
    </>
  );
}
