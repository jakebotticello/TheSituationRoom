// A call stack before and after: the base and head frame trees side by side, each frame marked with what happened to it.
import {useState, type KeyboardEvent} from "react";
import type {BlockProps} from "../../contracts/renderers.ts";
import type {CallStackDiffBlock, Change as Mark, Frame, Id} from "../../contracts/types.ts";
import {findFrame, put} from "./edits.ts";
import {Add, EditPanel, Pick, RefsEdit, Row, Text, type Change} from "./forms.tsx";
import {Detail, Panel, Sources, stepFocus, useSelected} from "./parts.tsx";

const SIDES = [["base", "Base"], ["head", "Head"]] as const;
const MARKS: Mark[] = ["unchanged", "added", "removed", "moved", "changed"];

/** The frames from a root down to `id`, or [] when it is not under these. */
function pathTo(frames: Frame[], id: Id | undefined): Frame[] {
  for (const frame of frames) {
    if (frame.id === id) return [frame];
    const below = pathTo(frame.children ?? [], id);
    if (below.length) return [frame, ...below];
  }
  return [];
}

interface TreeProps {
  frames: Frame[];
  selected: Id | undefined;
  path: Set<Id>;
  closed: Set<Id>;
  fold: (id: Id, close: boolean) => void;
  select: (id: Id) => void;
}

function Tree(props: TreeProps) {
  const {frames, selected, path, closed, fold, select} = props;
  return (
    <ul className="cbt-frames">
      {frames.map((frame) => {
        const parent = !!frame.children?.length;
        const open = parent && !closed.has(frame.id);
        const keys = (event: KeyboardEvent) => {
          if (!parent || (event.key !== "ArrowLeft" && event.key !== "ArrowRight")) return;
          event.preventDefault();
          fold(frame.id, event.key === "ArrowLeft");
        };
        return (
          <li key={frame.id}>
            <div className="cbt-frame-line">
              {parent
                ? <button type="button" className="cbt-fold" aria-expanded={open} aria-label={`${open ? "Collapse" : "Expand"} ${frame.label}`}
                    onClick={() => fold(frame.id, open)}>{open ? "▾" : "▸"}</button>
                : <span className="cbt-fold" />}
              <button type="button" data-cbt-item aria-pressed={frame.id === selected} onClick={() => select(frame.id)} onKeyDown={keys}
                className={path.has(frame.id) ? "cbt-frame cbt-on" : "cbt-frame"}>
                <span>{frame.label}</span> <small className={`cbt-change cbt-${frame.change}`}>{frame.change}</small>
              </button>
            </div>
            {open && <Tree {...props} frames={frame.children!} />}
          </li>
        );
      })}
    </ul>
  );
}

export function StackView(props: BlockProps<CallStackDiffBlock>) {
  const {block, actions} = props;
  const [subId, select] = useSelected(props);
  const [closed, setClosed] = useState<Set<Id>>(new Set());
  const fold = (id: Id, close: boolean) => {
    const next = new Set(closed);
    if (close) next.add(id);
    else next.delete(id);
    setClosed(next);
  };
  const paths = SIDES.map(([side, name]) => ({side, name, path: pathTo(block[side], subId)}));
  const found = paths.find((held) => held.path.length);
  const frame = found?.path.at(-1);
  const lit = new Set(found?.path.map((held) => held.id));
  return (
    <Panel kind="call_stack_diff" title={block.title}>
      <div className="cbt-columns">
        {SIDES.map(([side, name]) => (
          <section key={side} aria-label={`${name} call path`} onKeyDown={stepFocus}>
            <h4>{name}</h4>
            {block[side].length
              ? <Tree frames={block[side]} selected={subId} path={lit} closed={closed} fold={fold} select={select} />
              : <p className="cbt-none">No frames.</p>}
          </section>
        ))}
      </div>
      {found && frame && (
        <Detail title={`${found.name} · ${frame.label} · ${frame.change}`}>
          <p className="cbt-trail">{found.path.map((held) => held.label).join(" → ")}</p>
          <Sources refs={frame.ref ? [frame.ref] : undefined} actions={actions} />
        </Detail>
      )}
    </Panel>
  );
}

function FrameRows({side, frames, change}: {side: "base" | "head"; frames: Frame[]; change: Change<CallStackDiffBlock>}) {
  return (
    <>
      {frames.map((frame, index) => {
        const here = (draft: CallStackDiffBlock) => {
          const [list, at] = findFrame(draft[side], frame.id)!;
          return list[at];
        };
        return (
          <Row key={frame.id} name={`${side} frame ${frame.label}`} index={index} count={frames.length} change={change}
            list={(draft) => findFrame(draft[side], frame.id)![0]}>
            <Text label="Label" value={frame.label} commit={(label) => change((draft) => void (here(draft).label = label))} />
            <Pick label="Change" value={frame.change} options={MARKS} pick={(mark) => change((draft) => void (here(draft).change = mark))} />
            <RefsEdit one refs={frame.ref ? [frame.ref] : []}
              set={(edit) => change((draft) => put(here(draft), "ref", edit(here(draft).ref ? [here(draft).ref!] : [])[0]))} />
            <FrameRows side={side} frames={frame.children ?? []} change={change} />
            <Add what={`frame under ${frame.label}`} add={() => change((draft) => {
              (here(draft).children ??= []).push({id: crypto.randomUUID(), label: "frame", change: "unchanged"});
            })} />
          </Row>
        );
      })}
    </>
  );
}

export function StackEditor(props: BlockProps<CallStackDiffBlock>) {
  return (
    <>
      <StackView {...props} />
      <EditPanel {...props}>
        {(change) => SIDES.map(([side, name]) => (
          <div key={side}>
            <h4>{name}</h4>
            <FrameRows side={side} frames={props.block[side]} change={change} />
            <Add what={`${side} root frame`} add={() => change((draft) => void draft[side].push({id: crypto.randomUUID(), label: "frame", change: "unchanged"}))} />
          </div>
        ))}
      </EditPanel>
    </>
  );
}
