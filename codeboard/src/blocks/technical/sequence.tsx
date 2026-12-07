// A sequence diagram: one lifeline per participant, one row per step, the wire drawn by the step's type.
import type {BlockProps} from "../../contracts/renderers.ts";
import type {SequenceBlock, SequenceStep} from "../../contracts/types.ts";
import {put} from "./edits.ts";
import {Add, EditPanel, Pick, RefsEdit, Row, Text} from "./forms.tsx";
import {Detail, Panel, Sources, stepFocus, useSelected} from "./parts.tsx";

const TYPES: SequenceStep["type"][] = ["call", "return", "async", "note"];

/** call: solid, filled head. return: dashed, open head. async: solid, open head. note: a bar with no direction. */
function Wire({type, from, to, lanes}: {type: SequenceStep["type"]; from: number; to: number; lanes: number[]}) {
  const head = type === "call" ? "cbt-head cbt-filled" : "cbt-head";
  return (
    <svg className="cbt-arrow" width="100%" height="24" aria-hidden="true">
      {lanes.map((at) => <line key={at} className="cbt-lifeline" x1={`${at}%`} x2={`${at}%`} y1="0" y2="24" />)}
      {type === "note" ? (
        <>
          <line className="cbt-note-bar" x1={`${from}%`} x2={`${to}%`} y1="12" y2="12" />
          <svg x={`${from}%`} overflow="visible"><circle className="cbt-note-dot" cx="0" cy="12" r="5" /></svg>
          <svg x={`${to}%`} overflow="visible"><circle className="cbt-note-dot" cx="0" cy="12" r="5" /></svg>
        </>
      ) : from === to ? (
        <svg x={`${from}%`} overflow="visible">
          <path className="cbt-wire" d="M0 5h28v13H3" />
          <path className={head} d="M10 13L2 18L10 23" />
        </svg>
      ) : (
        <>
          <line className="cbt-wire" x1={`${from}%`} x2={`${to}%`} y1="14" y2="14" />
          <svg x={`${to}%`} overflow="visible"><path className={head} d={to > from ? "M-9 9L-1 14L-9 19" : "M9 9L1 14L9 19"} /></svg>
        </>
      )}
    </svg>
  );
}

export function SequenceView(props: BlockProps<SequenceBlock>) {
  const {block, actions} = props;
  const [subId, select] = useSelected(props);
  const {participants, steps} = block;
  const middle = (index: number) => ((index + 0.5) / participants.length) * 100;
  const lanes = participants.map((_, index) => middle(index));
  const at = (id: string) => middle(participants.findIndex((participant) => participant.id === id));
  const name = (id: string) => participants.find((participant) => participant.id === id)?.label ?? id;
  const selected = steps.find((step) => step.id === subId);
  return (
    <Panel kind="sequence" title={block.title}>
      <div className="cbt-scroll">
        <div style={{minWidth: `${participants.length * 5.5}rem`}}>
          <div className="cbt-lanes" style={{gridTemplateColumns: `repeat(${participants.length || 1}, minmax(0, 1fr))`}}>
            {participants.map((participant) => <strong key={participant.id}>{participant.label}</strong>)}
          </div>
          <ol className="cbt-steps" onKeyDown={stepFocus}>
            {steps.map((step) => (
              <li key={step.id}>
                <button type="button" data-cbt-item aria-pressed={step.id === subId} className={`cbt-step cbt-${step.type}`}
                  aria-label={`${step.type} from ${name(step.from)} to ${name(step.to)}: ${step.label}`} onClick={() => select(step.id)}>
                  <span><small className="cbt-tag">{step.type}</small> {step.label}</span>
                  <Wire type={step.type} from={at(step.from)} to={at(step.to)} lanes={lanes} />
                </button>
              </li>
            ))}
          </ol>
        </div>
      </div>
      {selected && (
        <Detail title={`${selected.label} · ${selected.type}, ${name(selected.from)} → ${name(selected.to)}`}>
          <Sources refs={selected.refs} actions={actions} />
        </Detail>
      )}
    </Panel>
  );
}

export function SequenceEditor(props: BlockProps<SequenceBlock>) {
  const {participants, steps} = props.block;
  const lanes = participants.map((participant): [string, string] => [participant.id, participant.label]);
  return (
    <>
      <SequenceView {...props} />
      <EditPanel {...props}>
        {(change) => (
          <>
            {participants.map((participant, index) => (
              <Row key={participant.id} name={`participant ${participant.label}`} index={index} count={participants.length}
                change={change} list={(draft) => draft.participants}>
                <Text label="Label" value={participant.label} commit={(label) => change((draft) => void (draft.participants[index].label = label))} />
              </Row>
            ))}
            <Add what="participant" add={() => change((draft) => void draft.participants.push({id: crypto.randomUUID(), label: "participant"}))} />
            {steps.map((step, index) => (
              <Row key={step.id} name={`step ${step.label}`} index={index} count={steps.length} change={change} list={(draft) => draft.steps}>
                <Text label="Label" value={step.label} commit={(label) => change((draft) => void (draft.steps[index].label = label))} />
                <Pick label="Type" value={step.type} options={TYPES} pick={(type) => change((draft) => void (draft.steps[index].type = type))} />
                <Pick label="From" value={step.from} options={lanes} pick={(from) => change((draft) => void (draft.steps[index].from = from))} />
                <Pick label="To" value={step.to} options={lanes} pick={(to) => change((draft) => void (draft.steps[index].to = to))} />
                <RefsEdit refs={step.refs} set={(edit) => change((draft) => put(draft.steps[index], "refs", edit(draft.steps[index].refs ?? [])))} />
              </Row>
            ))}
            <Add what="step" disabled={!participants.length} add={() => change((draft) => void draft.steps.push({
              id: crypto.randomUUID(), from: draft.participants[0].id, to: (draft.participants[1] ?? draft.participants[0]).id,
              type: "call", label: "step",
            }))} />
          </>
        )}
      </EditPanel>
    </>
  );
}
