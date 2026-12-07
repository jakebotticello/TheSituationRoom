// P52-12's catalog: the project's boards, and what can be done with the open one besides editing its blocks. It reads
// its own list, because relations and Trash restores are not the shell's business.
import {useCallback, useEffect, useRef, useState} from "react";
import {message} from "../blocks/basic/forms.tsx";
import type {HostBridge} from "../contracts/bridge.ts";
import type {BoardSummary} from "../contracts/types.ts";
import type {CatalogProps} from "../registry.ts";
import {SharePanel} from "../transfer/SharePanel.tsx";
import {ExportPackage, ImportPackage} from "../transfer/TransferPanel.tsx";
import {History} from "./History.tsx";
import {families, type View} from "./model.ts";
import {Relations} from "./Relations.tsx";
import {useRun} from "./run.tsx";
import {NewBoard, Retarget} from "./target.tsx";
import "./catalog.css";

function useBoards(bridge: HostBridge, stamp: string) {
  const [held, setHeld] = useState<{boards?: BoardSummary[]; problem?: string}>({});
  const turn = useRef(0);
  const load = useCallback(async () => {
    const mine = ++turn.current;
    try {
      const {boards} = await bridge.call("board.list", {includeTrashed: true});
      if (mine === turn.current) setHeld({boards});
    } catch (error) {
      if (mine === turn.current) setHeld(({boards}) => ({boards, problem: `The board list could not be read: ${message(error)}`}));
    }
  }, [bridge]);
  useEffect(() => void load(), [load, stamp]);
  useEffect(() => bridge.subscribe((event) => void (event.type === "board" && load())), [bridge, load]);
  return {...held, load};
}

type Panel = "history" | "relations" | "target" | "export" | "share";

function OpenBoard({props, board, boards, load}: {props: CatalogProps; board: BoardSummary; boards: BoardSummary[]; load: () => Promise<void>}) {
  const {bridge, record, readOnly, actions, open} = props;
  const [panel, setPanel] = useState<Panel>();
  const {busy, run, alert} = useRun();
  const shelve = () => run(async () => {
    await bridge.call(board.trashed ? "board.untrash" : "board.trash",
      {requestId: crypto.randomUUID(), boardId: board.id, expectedVersion: board.version});
    await load();
  });
  const toggle = (name: Panel, title: string, disabled = false) => (
    <button type="button" disabled={disabled} aria-expanded={panel === name} onClick={() => setPanel(panel === name ? undefined : name)}>{title}</button>
  );
  if (!record) return null;
  return (
    <section aria-label="This board">
      <div className="cb-actions">
        {toggle("history", "History")}
        {toggle("relations", "Relations", board.trashed)}
        {toggle("target", "Retarget", readOnly)}
        {toggle("export", "Export")}
        {toggle("share", "Share")}
        <button type="button" disabled={busy} onClick={shelve}>{board.trashed ? "Restore from Trash" : "Move to Trash"}</button>
      </div>
      {alert}
      {panel === "history" && <History bridge={bridge} record={record} open={open} />}
      {panel === "relations" && !board.trashed && (
        <Relations key={board.relations.version} bridge={bridge} board={board} boards={boards} open={open} saved={() => void load()} />
      )}
      {panel === "target" && !readOnly && <Retarget key={record.version} bridge={bridge} record={record} actions={actions} />}
      {panel === "export" && <ExportPackage key={record.version} bridge={bridge} record={record} />}
      {panel === "share" && <SharePanel key={record.version} bridge={bridge} record={record} />}
    </section>
  );
}

export function Catalog(props: CatalogProps) {
  const {bridge, record, readOnly, open} = props;
  const {boards, problem, load} = useBoards(bridge, `${record?.boardId} ${record?.version} ${readOnly}`);
  const [query, setQuery] = useState("");
  const [view, setView] = useState<View>("live");
  const [creating, setCreating] = useState(false);
  const [importing, setImporting] = useState(false);
  const [notes, setNotes] = useState<string[]>([]);        // what the last new board left out, until the next one
  const current = boards?.find((board) => board.id === record?.boardId);
  const created = (said: string[]) => {
    setNotes(said);
    setCreating(false);
    void load();
  };

  const row = (board: BoardSummary) => (
    <button type="button" aria-current={board.id === record?.boardId} onClick={() => open(board.id)}>
      {board.title}
      <span className="cb-kind"> · {board.targetKind}</span>
      {board.unread && <span className="cb-unread"> · unread</span>}
    </button>
  );
  const count = (wanted: View) => boards?.filter((board) => board.trashed === (wanted === "trash") && (wanted !== "unread" || board.unread)).length ?? 0;
  const tab = (wanted: View, title: string) => (
    <button type="button" aria-pressed={view === wanted} onClick={() => setView(wanted)}>{title} {count(wanted)}</button>
  );
  const listed = families(boards ?? [], view, query);

  return (
    <div className="cb-catalog">
      <div className="cb-actions">
        <button type="button" aria-current={!record} onClick={() => open()}>Repository overview</button>
      </div>
      <details className="cb-menu" onKeyDown={(event) => {
        if (event.key !== "Escape" || !event.currentTarget.open) return;
        event.preventDefault();                              // or the workspace's Escape would close a drawer too
        event.currentTarget.open = false;
        event.currentTarget.querySelector("summary")!.focus();
      }}>
        <summary>Board ⋯</summary>
        <div className="cb-actions">
          <button type="button" aria-expanded={creating} onClick={() => { setNotes([]); setCreating(!creating); }}>New board</button>
          <button type="button" aria-expanded={importing} onClick={() => setImporting(!importing)}>Import</button>
        </div>
        {creating && <NewBoard bridge={bridge} created={created} />}
        {importing && <ImportPackage bridge={bridge} />}
        {current && <OpenBoard key={current.id} props={props} board={current} boards={boards!} load={load} />}
      </details>
      {notes.map((note) => <p key={note} className="cb-note">{note}</p>)}
      <input type="search" aria-label="Search boards" placeholder="Search boards" value={query} onChange={(event) => setQuery(event.target.value)} />
      <div className="cb-actions" role="group" aria-label="Which boards">{tab("live", "All")}{tab("unread", "Unread")}{tab("trash", "Trash")}</div>
      {problem && <p className="cb-fault" role="alert">{problem} <button type="button" onClick={() => void load()}>Retry</button></p>}
      {!boards ? !problem && <p className="cb-note">Reading boards…</p> : (
        <ul className="cb-list" aria-label="Boards">
          {listed.map(({board, children}) => (
            <li key={board.id}>
              {row(board)}
              {children.length > 0 && <ul className="cb-list">{children.map((child) => <li key={child.id}>{row(child)}</li>)}</ul>}
            </li>
          ))}
          {!listed.length && <li className="cb-note">{query ? "No title matches." : "No boards here."}</li>}
        </ul>
      )}
    </div>
  );
}
