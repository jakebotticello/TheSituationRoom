// The lenses of a review: how many changed lines each covers, what none covers, and the structured edits to them.
import {useState} from "react";
import type {Lens, Op} from "../contracts/types.ts";
import {REMAINDER, type Account, type LensReach} from "./coverage.ts";

const count = (n: number, word: string): string => `${n} ${word}${n === 1 ? "" : "s"}`;

function Entries({lens, save}: {lens: Lens; save: ((ops: Op[]) => void) | undefined}) {
  const put = (patch: Partial<Lens>) => save?.([{op: "put_lens", lens: {...lens, ...patch}}]);
  return (
    <ul className="cb-lens-entries" aria-label={`What ${lens.title} holds`}>
      {lens.paths.map((path) => (
        <li key={path}>
          <code>{path}</code>
          {save && <button type="button" aria-label={`Remove ${path}`} onClick={() => put({paths: lens.paths.filter((held) => held !== path)})}>Remove</button>}
        </li>
      ))}
      {lens.ranges.map((range, index) => (
        <li key={index}>
          <code>{range.path}:{range.startLine}-{range.endLine} ({range.side})</code>
          {save && (
            <button type="button" aria-label={`Remove ${range.path}:${range.startLine}-${range.endLine}`}
              onClick={() => put({ranges: lens.ranges.filter((_, at) => at !== index)})}>Remove</button>
          )}
        </li>
      ))}
      {!lens.paths.length && !lens.ranges.length && <li>Nothing yet.</li>}
    </ul>
  );
}

export function Lenses({lenses, account, filter, show, target, aim, save}: {
  lenses: LensReach[];
  account: Account;
  filter: string | undefined;
  show: (filter: string | undefined) => void;
  target: string;                                          // the lens "add" buttons write to; "" for none
  aim: (lensId: string) => void;
  save: ((ops: Op[]) => void) | undefined;                 // undefined: read-only, or a save is on its way
}) {
  const [title, setTitle] = useState("");
  const uncoveredFiles = account.unlined.filter((file) => ![...account.shares.get(`${file.path}\0`)!.lenses].length).length;
  const chosen = lenses.find(({lens}) => lens.id === filter);
  const create = () => {
    const id = `lens-${crypto.randomUUID()}`;
    save?.([{op: "put_lens", lens: {id, title: title.trim(), paths: [], ranges: []}}]);
    aim(id);
    setTitle("");
  };
  return (
    <section className="cb-lenses" aria-label="Lenses">
      <div className="cb-bar">
        <button type="button" aria-pressed={filter === undefined} onClick={() => show(undefined)}>All changes</button>
        {lenses.map(({lens, elsewhere}) => (
          <button key={lens.id} type="button" aria-pressed={filter === lens.id} onClick={() => show(lens.id)}>
            {lens.title} · {count(account.byLens.get(lens.id)!, "line")}{elsewhere > 0 && ` · ${elsewhere} pinned elsewhere`}
          </button>
        ))}
        <button type="button" aria-pressed={filter === REMAINDER} onClick={() => show(REMAINDER)}>
          Uncategorized · {count(account.remainder, "line")}{uncoveredFiles > 0 && ` · ${count(uncoveredFiles, "file")} without lines`}
        </button>
      </div>
      {chosen && (
        <>
          {chosen.lens.description && <p>{chosen.lens.description}</p>}
          <Entries lens={chosen.lens} save={save} />
          {save && (
            <button type="button" onClick={() => { save([{op: "remove_lens", id: chosen.lens.id}]); show(undefined); }}>Delete this lens</button>
          )}
        </>
      )}
      <form className="cb-bar" onSubmit={(event) => { event.preventDefault(); if (title.trim()) create(); }}>
        {lenses.length > 0 && (
          <label>Add to{" "}
            <select value={target} disabled={!save} onChange={(event) => aim(event.target.value)}>
              <option value="">no lens</option>
              {lenses.map(({lens}) => <option key={lens.id} value={lens.id}>{lens.title}</option>)}
            </select>
          </label>
        )}
        <input value={title} disabled={!save} placeholder="New lens name" aria-label="New lens name" onChange={(event) => setTitle(event.target.value)} />
        <button type="submit" disabled={!save || !title.trim()}>Create lens</button>
      </form>
    </section>
  );
}
