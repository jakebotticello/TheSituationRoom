// Playback. The clock and the position are the host's; the drawing is only told. Nothing starts by itself.
import {useEffect, useState} from "react";
import type {BlockProps} from "../../contracts/renderers.ts";
import type {AnimationBlock, ClipBlock, DiagramBlock, Id, SourceRef} from "../../contracts/types.ts";
import {Pick} from "../technical/forms.tsx";
import {Detail, Panel, Sources, stepFocus, useSelected} from "../technical/parts.tsx";
import {Stage} from "./frame.tsx";

type Interactive = DiagramBlock | AnimationBlock | ClipBlock;

const DWELL_MS = 1200;                                     // how long playback rests on each animation state

/** The block's own reference object for an anchor id: that is how the host finds an inherited pin. */
const cited = (block: Interactive, id: Id | undefined): SourceRef[] =>
  block.anchors.filter((anchor) => anchor.id === id).map((anchor) => anchor.ref);

function Scenarios({labels, at, pick}: {labels: string[]; at: number; pick: (index: number) => void}) {
  if (labels.length < 2) return null;
  return <Pick label="Scenario" value={String(at)} options={labels.map((label, index) => [String(index), label] as [string, string])}
    pick={(value) => pick(Number(value))} />;
}

interface Item {id: Id; label: string; note?: string; anchor?: Id}
interface Run {id?: Id; label: string; items: Item[]}

/** A diagram's steps or an animation's states: one position in a list, which a scenario may visit twice. */
function Stepped({props, runs, kind, playable}: {
  props: BlockProps<DiagramBlock> | BlockProps<AnimationBlock>; runs: Run[]; kind: "step" | "state"; playable?: boolean;
}) {
  const {block, actions} = props;
  const [subId, select] = useSelected(props);
  const [chosen, setChosen] = useState(0);
  const [position, setPosition] = useState(0);
  const [playing, setPlaying] = useState(false);

  // A selection made elsewhere leads: to the run that holds it, and to its place there.
  const holds = (run: Run | undefined) => !!run?.items.some((item) => item.id === subId);
  const found = runs.findIndex(holds);
  const runAt = holds(runs[chosen]) ? chosen : found >= 0 ? found : Math.max(0, Math.min(chosen, runs.length - 1));
  const run = runs[runAt];
  const items = run?.items ?? [];
  const named = items.findIndex((item) => item.id === subId);
  const at = items[position]?.id === subId || named < 0 ? Math.max(0, Math.min(position, items.length - 1)) : named;
  const item = items[at];

  const go = (index: number) => {
    setChosen(runAt);
    setPosition(index);
    select(items[index].id);
  };
  useEffect(() => {
    if (!playing) return;
    if (at >= items.length - 1) return setPlaying(false);
    const timer = setTimeout(() => go(at + 1), DWELL_MS);
    return () => clearTimeout(timer);
  }, [playing, at, runAt, items.length]);

  const stopAt = (index: number) => {
    setPlaying(false);
    go(index);
  };

  return (
    <Panel kind="interactive" title={block.title}>
      <Scenarios labels={runs.map((one) => one.label)} at={runAt} pick={(index) => {
        setPlaying(false);
        setChosen(index);
        setPosition(0);
        const first = runs[index].items[0];
        if (first) select(first.id);
      }} />
      <Stage board={props.board} block={block.id} drawing={block.drawing} anchors={block.anchors} title={block.title ?? `${block.kind} drawing`}
        state={{scenario: run?.id, [kind]: item?.id, playing}}
        pick={(anchor) => {
          setPlaying(false);
          actions.openSource(anchor.ref);
        }} />
      {item && (
        <>
          <div className="cbi-controls">
            <button type="button" disabled={at === 0} onClick={() => stopAt(at - 1)}>Previous</button>
            {playable && (
              <button type="button" disabled={items.length < 2} onClick={() => {
                if (!playing && at === items.length - 1) go(0);
                setPlaying(!playing);
              }}>{playing ? "Pause" : "Play"}</button>
            )}
            <button type="button" disabled={at === items.length - 1} onClick={() => stopAt(at + 1)}>Next</button>
            <span>{at + 1} of {items.length}</span>
          </div>
          <ol className="cbi-items" aria-label={`${kind}s`} onKeyDown={stepFocus}>
            {items.map((one, index) => (
              <li key={index}>
                <button type="button" data-cbt-item aria-current={index === at ? "step" : undefined}
                  onClick={() => stopAt(index)}>{one.label}</button>
              </li>
            ))}
          </ol>
          <Detail title={item.label}>
            {item.note && <p>{item.note}</p>}
            <Sources refs={cited(block, item.anchor)} actions={actions} />
          </Detail>
        </>
      )}
      <Sources refs={block.anchors.map((anchor) => anchor.ref)} actions={actions} label="All anchors" />
    </Panel>
  );
}

export function DiagramView(props: BlockProps<DiagramBlock>) {
  const runs = props.block.scenarios.map((scenario) => ({id: scenario.id, label: scenario.label, items: scenario.steps}));
  return <Stepped props={props} runs={runs} kind="step" />;
}

export function AnimationView(props: BlockProps<AnimationBlock>) {
  const {states, scenarios} = props.block;
  const runs: Run[] = scenarios.length
    ? scenarios.map((scenario) => ({
      id: scenario.id, label: scenario.label, items: scenario.states.flatMap((id) => states.filter((state) => state.id === id)),
    }))
    : [{label: "All states", items: states}];
  return <Stepped props={props} runs={runs} kind="state" playable />;
}

const seconds = (ms: number): string => `${(ms / 1000).toFixed(1)} s`;

export function ClipView(props: BlockProps<ClipBlock>) {
  const {block, actions} = props;
  const [subId, select] = useSelected(props);
  const [chosen, setChosen] = useState(0);
  const [time, setTime] = useState(0);
  const [playing, setPlaying] = useState(false);
  const timeMs = Math.min(Math.round(time), block.durationMs);
  const scenario = block.scenarios[chosen] ?? block.scenarios[0];

  const markers = [...block.markers].sort((a, b) => a.atMs - b.atMs);
  const named = markers.find((marker) => marker.id === subId);
  // The picked marker wins a tie; otherwise the last one the clock has passed.
  const marker = named && Math.min(named.atMs, block.durationMs) === timeMs ? named : markers.findLast((one) => one.atMs <= timeMs);

  const seek = (ms: number) => {
    setPlaying(false);
    setTime(Math.max(0, Math.min(ms, block.durationMs)));
  };
  useEffect(() => {
    if (named) seek(named.atMs);
  }, [named?.id]);

  useEffect(() => {
    if (!playing) return;
    let last: number | undefined;
    let frame = requestAnimationFrame(function tick(now) {
      const passed = last === undefined ? 0 : now - last;
      last = now;
      setTime((held) => Math.min(held + passed, block.durationMs));
      frame = requestAnimationFrame(tick);
    });
    return () => cancelAnimationFrame(frame);
  }, [playing, block.durationMs]);
  useEffect(() => {
    if (playing && time >= block.durationMs) setPlaying(false);
  }, [playing, time, block.durationMs]);

  return (
    <Panel kind="interactive" title={block.title}>
      <Scenarios labels={block.scenarios.map((one) => one.label)} at={chosen} pick={(index) => {
        setChosen(index);
        seek(0);
      }} />
      <Stage board={props.board} block={block.id} drawing={block.drawing} anchors={block.anchors} title={block.title ?? "clip drawing"}
        state={{scenario: scenario?.id, marker: marker?.id, timeMs, durationMs: block.durationMs, playing}}
        pick={(anchor) => {
          setPlaying(false);
          actions.openSource(anchor.ref);
        }} />
      <div className="cbi-controls">
        <button type="button" onClick={() => {
          if (!playing && timeMs >= block.durationMs) setTime(0);
          setPlaying(!playing);
        }}>{playing ? "Pause" : "Play"}</button>
        <input type="range" aria-label="Time" min={0} max={block.durationMs} value={timeMs}
          aria-valuetext={seconds(timeMs)} onChange={(event) => seek(Number(event.target.value))} />
        <span>{seconds(timeMs)} of {seconds(block.durationMs)}</span>
      </div>
      {!!markers.length && (
        <ol className="cbi-items" aria-label="markers" onKeyDown={stepFocus}>
          {markers.map((one) => (
            <li key={one.id}>
              <button type="button" data-cbt-item aria-current={one.id === marker?.id ? "step" : undefined}
                onClick={() => {
                  seek(one.atMs);
                  select(one.id);
                }}>{one.label} ({seconds(one.atMs)})</button>
            </li>
          ))}
        </ol>
      )}
      {marker && (
        <Detail title={marker.label}>
          <Sources refs={cited(block, marker.anchor)} actions={actions} />
        </Detail>
      )}
      <Sources refs={block.anchors.map((anchor) => anchor.ref)} actions={actions} label="All anchors" />
    </Panel>
  );
}
