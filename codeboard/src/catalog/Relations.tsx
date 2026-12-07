// The open board's plan parent and dependencies. They are catalog state, outside the document's history; the room
// refuses a cycle or a second level of plans and says why.
import {useState} from "react";
import type {HostBridge} from "../contracts/bridge.ts";
import type {BoardSummary, Id} from "../contracts/types.ts";
import {titleOf} from "./model.ts";
import {useRun} from "./run.tsx";

export interface RelationsProps {
  bridge: HostBridge;
  board: BoardSummary;
  boards: BoardSummary[];
  open: (boardId: Id) => void;
  saved: () => void;
}

/** The caller keys this by board and relations version, so the form starts from what the room holds. */
export function Relations({bridge, board, boards, open, saved}: RelationsProps) {
  const [parent, setParent] = useState(board.relations.parent ?? "");
  const [depends, setDepends] = useState(board.relations.dependsOn);
  const {busy, run, alert} = useRun();
  // A related board stays offered after it is trashed, or it could never be removed.
  const others = boards.filter((other) => other.id !== board.id
    && (!other.trashed || other.id === parent || depends.includes(other.id)));
  const save = () => run(async () => {
    await bridge.call("board.relate", {
      requestId: crypto.randomUUID(), boardId: board.id, expectedRelationsVersion: board.relations.version,
      parent: parent || null, dependsOn: depends,
    });
    saved();
  });
  const link = (id: Id) => <li key={id}><button type="button" onClick={() => open(id)}>{titleOf(boards, id)}</button></li>;
  return (
    <div className="cb-panel">
      <label>Child of plan
        <select value={parent} onChange={(event) => setParent(event.target.value)}>
          <option value="">none</option>
          {others.map((other) => <option key={other.id} value={other.id}>{other.title}</option>)}
        </select>
      </label>
      {parent && <ul className="cb-list">{link(parent)}</ul>}
      <fieldset>
        <legend>Depends on</legend>
        {others.map((other) => (
          <label key={other.id} className="cb-check">
            <input type="checkbox" checked={depends.includes(other.id)}
              onChange={(event) => setDepends(event.target.checked ? [...depends, other.id] : depends.filter((id) => id !== other.id))} />
            {other.title}
          </label>
        ))}
        {!others.length && <p className="cb-note">No other board to relate to.</p>}
      </fieldset>
      {board.relations.children.length > 0 && <><p>Child boards</p><ul className="cb-list">{board.relations.children.map(link)}</ul></>}
      <button type="button" disabled={busy} onClick={save}>Save relations</button>
      {alert}
    </div>
  );
}
