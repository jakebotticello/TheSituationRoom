// The field forms of the basic blocks, used both to edit a block and to add one, and the draft that holds what a person
// has typed until the room has it.
import {useState, type FocusEvent} from "react";
import type {Block, Op} from "../../contracts/types.ts";

export interface Field {
  key: string;
  label: string;
  as?: "area" | "number" | readonly string[];              // default: one line; a list is a choice
  optional?: boolean;                                      // empty means the block has no such field
}
export type Values = Record<string, string>;

export interface Form {
  fields: Field[];
  read(block?: any): Values;                               // no block: the starting values of a new one
  write(values: Values, block?: any): Record<string, unknown>;       // the block's own fields
}

function plain(fields: Field[], start: Values = {}): Form {
  return {
    fields,
    read: (block) => Object.fromEntries(fields.map(({key}) => [key, String(block?.[key] ?? start[key] ?? "")])),
    write: (values) => Object.fromEntries(fields.filter(({key, optional}) => !optional || values[key] !== "").map(({key}) => [key, values[key]])),
  };
}

const TITLE: Field = {key: "title", label: "Title", optional: true};

const peek: Form = {
  fields: [
    TITLE, {key: "path", label: "File"}, {key: "side", label: "Side", as: ["head", "base"]},
    {key: "startLine", label: "First line", as: "number"}, {key: "endLine", label: "Last line", as: "number"},
    {key: "note", label: "Note", as: "area", optional: true},
  ],
  read: (block) => ({
    title: block?.title ?? "", note: block?.note ?? "", path: block?.ref.path ?? "", side: block?.ref.side ?? "head",
    startLine: String(block?.ref.startLine ?? 1), endLine: String(block?.ref.endLine ?? 1),
  }),
  write: ({title, note, path, side, startLine, endLine}, block) => {
    const {quote: _stale, ...kept} = block?.ref ?? {};     // a quote of other lines would be a false assertion
    return {
      ...(title ? {title} : {}), ...(note ? {note} : {}),
      ref: {...kept, path, side, startLine: Number(startLine), endLine: Number(endLine)},
    };
  },
};

export const FORMS: Partial<Record<Block["kind"], Form>> = {
  code: plain([TITLE, {key: "language", label: "Language"}, {key: "text", label: "Code", as: "area"}], {language: "text"}),
  callout: plain(
    [{key: "tone", label: "Tone", as: ["note", "info", "warning", "decision", "risk"]}, TITLE, {key: "text", label: "Text", as: "area"}],
    {tone: "note"}),
  section: plain([{key: "title", label: "Section title"}], {title: "Section"}),
  image: plain([{key: "alt", label: "Description"}, {key: "caption", label: "Caption", optional: true}]),
  code_peek: peek,
  // What was said is evidence: only the reading of it is edited afterwards.
  trace_quote: plain([{key: "explanation", label: "Explanation", as: "area", optional: true}]),
};

/** The extra fields a new trace quote needs. */
export const QUOTING: Form = plain([
  {key: "event", label: "Room event (room:N)"}, {key: "from", label: "Said by"}, {key: "quote", label: "Quote", as: "area"},
  {key: "explanation", label: "Explanation", as: "area", optional: true},
]);

/** The update that makes `block` match the edited values. */
export function edit(form: Form, block: Block, values: Values): Op {
  const set = form.write(values, block);
  const unset = form.fields.filter(({key, optional}) => optional && !(key in set) && key in block).map(({key}) => key);
  return {op: "update", id: block.id, set, ...(unset.length ? {unset} : {})};
}

export function Inputs({fields, values, change}: {fields: Field[]; values: Values; change: (values: Values) => void}) {
  return (
    <div className="cb-fields">
      {fields.map(({key, label, as}) => {
        const props = {value: values[key], onChange: (event: {target: {value: string}}) => change({...values, [key]: event.target.value})};
        return (
          <label key={key}>
            <span>{label}</span>
            {as === "area" ? <textarea rows={Math.min(20, Math.max(2, values[key].split("\n").length))} spellCheck {...props} />
              : Array.isArray(as) ? <select {...props}>{as.map((option) => <option key={option}>{option}</option>)}</select>
              : <input type={as === "number" ? "number" : "text"} min={as === "number" ? 1 : undefined} {...props} />}
          </label>
        );
      })}
    </div>
  );
}

export const message = (error: unknown): string => (error instanceof Error ? error.message : String(error));

/** Runs `then` when focus leaves the element altogether, not when it moves within it. */
export const leaving = (then: () => void) => (event: FocusEvent) => {
  if (!event.currentTarget.contains(event.relatedTarget as Node | null)) then();
};

/** What a person typed over `saved`, until a save of exactly that succeeds. A refused save keeps it, with the reason. */
export function useDraft(saved: Values, save: (values: Values) => Promise<unknown>) {
  const [draft, setDraft] = useState<Values | null>(null);
  const [problem, setProblem] = useState<string>();
  const drop = () => {
    setDraft(null);
    setProblem(undefined);
  };
  return {
    values: draft ?? saved,
    problem,
    change: setDraft,
    discard: drop,
    commit() {
      if (!draft) return;
      if (JSON.stringify(draft) === JSON.stringify(saved)) return drop();
      save(draft).then(
        () => {
          setDraft((held) => (held === draft ? null : held));        // typing that went on during the save stays
          setProblem(undefined);
        },
        (error) => setProblem(message(error)),
      );
    },
  };
}

export function Unsaved({problem, discard}: {problem?: string; discard: () => void}) {
  if (!problem) return null;
  return (
    <p className="cb-fault cb-unsaved" role="alert">
      Not saved: {problem} <button type="button" onClick={discard}>Discard my change</button>
    </p>
  );
}
