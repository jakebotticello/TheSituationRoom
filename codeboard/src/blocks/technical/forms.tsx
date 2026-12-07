// The structured editing controls. Text commits on blur or Enter, so a word is one board version, not one per key.
import {useEffect, useRef, useState, type ReactNode} from "react";
import type {BlockProps} from "../../contracts/renderers.ts";
import type {Block, SourceRef} from "../../contracts/types.ts";
import {parseLines, put, reaim, revise, shift} from "./edits.ts";
import {describeRef} from "./parts.tsx";

export type Change<B> = (change: (draft: B) => void) => void;

/** The editing frame under a view: the title, the block's own rows, the refusal if a write is turned down, and the
 *  human edit lease while the keyboard or pointer is in here. */
export function EditPanel<B extends Block & {title?: string}>({block, actions, children}: BlockProps<B> & {
  children: (change: Change<B>) => ReactNode;
}) {
  const current = useRef(block);
  current.current = block;
  // The last draft still on its way. A second edit builds on it, or it would write the first one's old values back.
  const sent = useRef<B | null>(null);
  const [error, setError] = useState<string>();
  const inside = useRef(false);
  useEffect(() => () => void (inside.current && actions.focus(null)), []);

  const change: Change<B> = (edit) => {
    const {ops, draft} = revise(sent.current ?? current.current, edit);
    if (!ops.length) return;
    sent.current = draft;
    setError(undefined);
    actions.mutate(ops).then(
      () => void (sent.current === draft && (sent.current = null)),
      (refused) => {
        sent.current = null;
        setError(String(refused?.message ?? refused));
      },
    );
  };

  return (
    <details className="cbt-edit"
      onFocus={() => {
        inside.current = true;
        actions.focus(block.id);
      }}
      onBlur={(event) => {
        if (event.currentTarget.contains(event.relatedTarget)) return;
        inside.current = false;
        actions.focus(null);
      }}>
      <summary>Edit {block.kind.replaceAll("_", " ")}</summary>
      {error && <p className="cb-fault" role="alert">Not saved: {error}</p>}
      <Text label="Title" value={block.title ?? ""} commit={(title) => change((draft) => put(draft as {title?: string}, "title", title))} />
      {children(change)}
    </details>
  );
}

export function Text({label, value, commit, adds}: {
  label: string; value: string; commit: (value: string) => void;
  adds?: boolean;                                          // each commit makes something new: empty the field
}) {
  const [draft, setDraft] = useState(value);
  const [from, setFrom] = useState(value);
  if (from !== value) {                                    // the board moved under the field
    setFrom(value);
    setDraft(value);
  }
  const done = () => {
    if (draft === value) return;
    if (adds) setDraft(value);                             // or leaving the field after Enter would add it twice
    commit(draft);
  };
  return (
    <label className="cbt-field">
      <span>{label}</span>
      <input value={draft} onChange={(event) => setDraft(event.target.value)} onBlur={done}
        onKeyDown={(event) => {
          if (event.key === "Enter") done();
          else if (event.key === "Escape" && draft !== value) {
            event.preventDefault();
            setDraft(value);
          }
        }} />
    </label>
  );
}

export function Pick<T extends string>({label, value, options, pick}: {
  label: string; value: T; options: ReadonlyArray<T | [T, string]>; pick: (value: T) => void;
}) {
  return (
    <label className="cbt-field">
      <span>{label}</span>
      <select value={value} onChange={(event) => pick(event.target.value as T)}>
        {options.map((option) => {
          const [id, name] = typeof option === "string" ? [option, option] : option;
          return <option key={id} value={id}>{name}</option>;
        })}
      </select>
    </label>
  );
}

export function Add({what, add, disabled}: {what: string; add: () => void; disabled?: boolean}) {
  return <button type="button" className="cbt-add" disabled={disabled} onClick={add}>Add {what}</button>;
}

/** One subunit's row. `list` answers, in the draft, the list this row's subunit sits in at `index`. */
export function Row<B>({name, index, count, change, list, children}: {
  name: string; index: number; count: number; change: Change<B>; list: (draft: B) => unknown[]; children: ReactNode;
}) {
  return (
    <fieldset className="cbt-row">
      <legend>{name}</legend>
      {children}
      <span className="cbt-row-tools">
        <button type="button" aria-label={`Move ${name} up`} disabled={index === 0}
          onClick={() => change((draft) => shift(list(draft), index, -1))}>↑</button>
        <button type="button" aria-label={`Move ${name} down`} disabled={index === count - 1}
          onClick={() => change((draft) => shift(list(draft), index, 1))}>↓</button>
        <button type="button" aria-label={`Remove ${name}`} onClick={() => change((draft) => void list(draft).splice(index, 1))}>Remove</button>
      </span>
    </fieldset>
  );
}

/** The source anchors of one subunit. `one` is a subunit that holds a single reference. */
export function RefsEdit({refs = [], one, set}: {refs?: SourceRef[]; one?: boolean; set: (edit: (refs: SourceRef[]) => SourceRef[]) => void}) {
  const replace = (index: number, next: (ref: SourceRef) => SourceRef) =>
    set((held) => held.map((ref, at) => (at === index ? next(ref) : ref)));
  return (
    <div className="cbt-ref-edit">
      {refs.map((ref, index) => (
        <div key={index} className="cbt-ref-row">
          <Text label="Path" value={ref.path} commit={(path) => replace(index, (held) => reaim(held, {path}))} />
          <Text label="Lines" value={`${ref.startLine}-${ref.endLine}`}
            commit={(lines) => replace(index, (held) => reaim(held, parseLines(lines)))} />
          <Pick label="Side" value={ref.side} options={["base", "head"]} pick={(side) => replace(index, (held) => reaim(held, {side}))} />
          <button type="button" aria-label={`Remove source ${describeRef(ref)}`}
            onClick={() => set((held) => held.filter((_, at) => at !== index))}>Remove source</button>
        </div>
      ))}
      {!(one && refs.length) && (
        <Text label="New source path" value="" adds
          commit={(path) => set((held) => [...held, {path, side: "head", startLine: 1, endLine: 1}])} />
      )}
    </div>
  );
}
