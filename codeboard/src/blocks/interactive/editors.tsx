// Editing a drawing, its anchors and what the player walks. The frame, rows and fields are the technical blocks'.
import type {ReactNode} from "react";
import type {BlockProps} from "../../contracts/renderers.ts";
import type {AnimationBlock, ClipBlock, DiagramBlock, Id} from "../../contracts/types.ts";
import {put} from "../technical/edits.ts";
import {Add, EditPanel, Pick, RefsEdit, Row, Text, type Change} from "../technical/forms.tsx";
import {AnimationView, ClipView, DiagramView} from "./player.tsx";

type Interactive = DiagramBlock | AnimationBlock | ClipBlock;

/** A removed anchor or state takes the mentions of it. */
function prune(block: Interactive): void {
  const anchors = new Set(block.anchors.map((anchor) => anchor.id));
  const pointing: {anchor?: Id}[] = block.kind === "diagram" ? block.scenarios.flatMap((scenario) => scenario.steps)
    : block.kind === "animation" ? block.states : block.markers;
  for (const holder of pointing) {
    if (holder.anchor !== undefined && !anchors.has(holder.anchor)) delete holder.anchor;
  }
  if (block.kind === "animation") {
    const states = new Set(block.states.map((state) => state.id));
    for (const scenario of block.scenarios) scenario.states = scenario.states.filter((id) => states.has(id));
  }
}

/** Source text, one board version per visit to the field. */
function Code({label, value, commit}: {label: string; value: string; commit: (value: string) => void}) {
  return (
    <label className="cbt-field cbi-code">
      <span>{label}</span>
      <textarea key={value} defaultValue={value} rows={4} spellCheck={false}
        onBlur={(event) => event.target.value !== value && commit(event.target.value)} />
    </label>
  );
}

function AnchorPick({block, value, pick}: {block: Interactive; value: Id | undefined; pick: (anchor: Id) => void}) {
  const options: [string, string][] = block.anchors.map((anchor) => [anchor.id, `${anchor.id} (${anchor.ref.path}:${anchor.ref.startLine})`]);
  return <Pick label="Anchor" value={value ?? ""} options={[["", "none"], ...options]} pick={pick} />;
}

const whole = (text: string): number => (/^\s*\d+\s*$/.test(text) ? Number(text) : NaN);  // NaN: the contract names the field

function Editing<B extends Interactive>({props, children}: {props: BlockProps<B>; children: (change: Change<B>) => ReactNode}) {
  const {block} = props;
  return (
    <EditPanel {...props}>
      {(send) => {
        const change: Change<B> = (edit) => send((draft) => {
          edit(draft);
          prune(draft);
        });
        return (
          <>
            <Code label="Markup" value={block.drawing.markup} commit={(markup) => change((draft) => void (draft.drawing.markup = markup))} />
            <Code label="Style" value={block.drawing.style ?? ""} commit={(style) => change((draft) => put(draft.drawing, "style", style))} />
            <Code label="Script" value={block.drawing.script ?? ""} commit={(script) => change((draft) => put(draft.drawing, "script", script))} />
            {block.anchors.map((anchor, index) => (
              <Row key={anchor.id} name={`anchor ${anchor.id}`} index={index} count={block.anchors.length} change={change}
                list={(draft) => draft.anchors}>
                <RefsEdit one refs={[anchor.ref]} set={(edit) => change((draft) => {
                  const [ref] = edit([draft.anchors[index].ref]);
                  if (ref) draft.anchors[index].ref = ref;
                  else draft.anchors.splice(index, 1);
                })} />
              </Row>
            ))}
            <fieldset className="cbt-row">
              <legend>new anchor</legend>
              <RefsEdit set={(edit) => change((draft) => {
                for (const ref of edit([])) draft.anchors.push({id: `anchor-${crypto.randomUUID().slice(0, 8)}`, ref});
              })} />
            </fieldset>
            {children(change)}
          </>
        );
      }}
    </EditPanel>
  );
}

export function DiagramEditor(props: BlockProps<DiagramBlock>) {
  const {block} = props;
  return (
    <>
      <DiagramView {...props} />
      <Editing props={props}>
        {(change) => (
          <>
            {block.scenarios.map((scenario, index) => (
              <Row key={scenario.id} name={`scenario ${scenario.label}`} index={index} count={block.scenarios.length} change={change}
                list={(draft) => draft.scenarios}>
                <Text label="Label" value={scenario.label} commit={(label) => change((draft) => void (draft.scenarios[index].label = label))} />
                {scenario.steps.map((step, at) => (
                  <Row key={step.id} name={`step ${step.label}`} index={at} count={scenario.steps.length} change={change}
                    list={(draft) => draft.scenarios[index].steps}>
                    <Text label="Label" value={step.label}
                      commit={(label) => change((draft) => void (draft.scenarios[index].steps[at].label = label))} />
                    <Text label="Note" value={step.note ?? ""}
                      commit={(note) => change((draft) => put(draft.scenarios[index].steps[at], "note", note))} />
                    <AnchorPick block={block} value={step.anchor}
                      pick={(anchor) => change((draft) => put(draft.scenarios[index].steps[at], "anchor", anchor))} />
                  </Row>
                ))}
                <Add what={`step to ${scenario.label}`}
                  add={() => change((draft) => void draft.scenarios[index].steps.push({id: crypto.randomUUID(), label: "step"}))} />
              </Row>
            ))}
            <Add what="scenario" add={() => change((draft) => void draft.scenarios.push({id: crypto.randomUUID(), label: "scenario", steps: []}))} />
          </>
        )}
      </Editing>
    </>
  );
}

export function AnimationEditor(props: BlockProps<AnimationBlock>) {
  const {block} = props;
  const choices: [string, string][] = block.states.map((state) => [state.id, state.label]);
  return (
    <>
      <AnimationView {...props} />
      <Editing props={props}>
        {(change) => (
          <>
            {block.states.map((state, index) => (
              <Row key={state.id} name={`state ${state.label}`} index={index} count={block.states.length} change={change}
                list={(draft) => draft.states}>
                <Text label="Label" value={state.label} commit={(label) => change((draft) => void (draft.states[index].label = label))} />
                <AnchorPick block={block} value={state.anchor} pick={(anchor) => change((draft) => put(draft.states[index], "anchor", anchor))} />
              </Row>
            ))}
            <Add what="state" add={() => change((draft) => void draft.states.push({id: crypto.randomUUID(), label: "state"}))} />
            {block.scenarios.map((scenario, index) => (
              <Row key={scenario.id} name={`scenario ${scenario.label}`} index={index} count={block.scenarios.length} change={change}
                list={(draft) => draft.scenarios}>
                <Text label="Label" value={scenario.label} commit={(label) => change((draft) => void (draft.scenarios[index].label = label))} />
                {scenario.states.map((id, at) => (
                  <Row key={at} name={`${scenario.label} position ${at + 1}`} index={at} count={scenario.states.length} change={change}
                    list={(draft) => draft.scenarios[index].states}>
                    <Pick label="State" value={id} options={choices}
                      pick={(next) => change((draft) => void (draft.scenarios[index].states[at] = next))} />
                  </Row>
                ))}
                <Add what={`position to ${scenario.label}`} disabled={!block.states.length}
                  add={() => change((draft) => void draft.scenarios[index].states.push(draft.states[0].id))} />
              </Row>
            ))}
            <Add what="scenario" add={() => change((draft) => void draft.scenarios.push({id: crypto.randomUUID(), label: "scenario", states: []}))} />
          </>
        )}
      </Editing>
    </>
  );
}

export function ClipEditor(props: BlockProps<ClipBlock>) {
  const {block} = props;
  return (
    <>
      <ClipView {...props} />
      <Editing props={props}>
        {(change) => (
          <>
            <Text label="Duration (ms)" value={String(block.durationMs)}
              commit={(text) => change((draft) => void (draft.durationMs = whole(text)))} />
            {block.markers.map((marker, index) => (
              <Row key={marker.id} name={`marker ${marker.label}`} index={index} count={block.markers.length} change={change}
                list={(draft) => draft.markers}>
                <Text label="Label" value={marker.label} commit={(label) => change((draft) => void (draft.markers[index].label = label))} />
                <Text label="At (ms)" value={String(marker.atMs)}
                  commit={(text) => change((draft) => void (draft.markers[index].atMs = whole(text)))} />
                <AnchorPick block={block} value={marker.anchor} pick={(anchor) => change((draft) => put(draft.markers[index], "anchor", anchor))} />
              </Row>
            ))}
            <Add what="marker" add={() => change((draft) => void draft.markers.push({id: crypto.randomUUID(), label: "marker", atMs: 0}))} />
            {block.scenarios.map((scenario, index) => (
              <Row key={scenario.id} name={`scenario ${scenario.label}`} index={index} count={block.scenarios.length} change={change}
                list={(draft) => draft.scenarios}>
                <Text label="Label" value={scenario.label} commit={(label) => change((draft) => void (draft.scenarios[index].label = label))} />
              </Row>
            ))}
            <Add what="scenario" add={() => change((draft) => void draft.scenarios.push({id: crypto.randomUUID(), label: "scenario"}))} />
          </>
        )}
      </Editing>
    </>
  );
}
