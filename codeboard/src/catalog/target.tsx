// Choosing what a board is about: a new board on commits, a pull request, the working files or a plan, and moving the
// open board to another one after seeing what that does to its source references.
import {useState, type FormEvent} from "react";
import {describePins, describeTarget} from "../app/describe.ts";
import type {HostBridge} from "../contracts/bridge.ts";
import type {BlockActions} from "../contracts/renderers.ts";
import type {Target, TargetRequest, TargetResolveResult, VersionRecord} from "../contracts/types.ts";
import {describeCheck, EMPTY_TARGET, newDocument, targetRequest, type TargetFields} from "./model.ts";
import {useRun} from "./run.tsx";

const KINDS: [Target["kind"], string][] = [["commits", "Commits"], ["snapshot", "Working files"], ["pr", "Pull request"], ["plan", "Plan"]];

function TargetForm({label, busy, submit}: {label: string; busy: boolean; submit: (request: TargetRequest) => void}) {
  const [fields, setFields] = useState(EMPTY_TARGET);
  const input = (name: keyof TargetFields, title: string, hint = "") => (
    <label>{title}<input value={fields[name]} placeholder={hint} onChange={(event) => setFields({...fields, [name]: event.target.value})} /></label>
  );
  const send = (event: FormEvent) => {
    event.preventDefault();
    submit(targetRequest(fields));
  };
  return (
    <form className="cb-form" onSubmit={send}>
      <label>Target
        <select value={fields.kind} onChange={(event) => setFields({...fields, kind: event.target.value as Target["kind"]})}>
          {KINDS.map(([kind, title]) => <option key={kind} value={kind}>{title}</option>)}
        </select>
      </label>
      {fields.kind === "commits" && <>{input("base", "Base", "none: head only")}{input("head", "Head")}</>}
      {fields.kind === "pr" && input("number", "Number")}
      {fields.kind === "snapshot" && (
        <>
          {input("worktree", "Worktree", "the main checkout")}
          <label>Untracked files to include, one per line
            <textarea rows={2} value={fields.untracked} onChange={(event) => setFields({...fields, untracked: event.target.value})} />
          </label>
        </>
      )}
      <button type="submit" disabled={busy}>{label}</button>
    </form>
  );
}

export function NewBoard({bridge, created}: {bridge: HostBridge; created: (notes: string[]) => void}) {
  const [title, setTitle] = useState("");
  const {busy, run, alert} = useRun();
  const create = (request: TargetRequest) => run(async () => {
    const resolved = await bridge.call("target.resolve", {requestId: crypto.randomUUID(), request});
    const document = newDocument(bridge.arc, resolved.target, resolved.pins, title, crypto.randomUUID());
    await bridge.call("board.create", {requestId: crypto.randomUUID(), document});       // the workspace opens it
    created(resolved.notes);
  });
  return (
    <div className="cb-panel">
      <label>Title<input value={title} placeholder="named after the target" onChange={(event) => setTitle(event.target.value)} /></label>
      <TargetForm label="Create board" busy={busy} submit={create} />
      {alert}
    </div>
  );
}

/** The caller keys this by board and version: a report is only good for the version it was made from. */
export function Retarget({bridge, record, actions}: {bridge: HostBridge; record: VersionRecord; actions: BlockActions}) {
  const [found, setFound] = useState<TargetResolveResult>();
  const {busy, run, alert} = useRun();
  const resolve = (request: TargetRequest) => run(async () => {
    setFound(undefined);
    setFound(await bridge.call("target.resolve",
      {requestId: crypto.randomUUID(), request, boardId: record.boardId, version: record.version}));
  });
  const apply = ({target, pins}: TargetResolveResult) => run(async () => {
    await actions.mutate([{op: "retarget", target, pins}]);
  });
  const stale = found?.report.filter((check) => check.status !== "unchanged") ?? [];
  return (
    <div className="cb-panel">
      <TargetForm label="Check new target" busy={busy} submit={resolve} />
      {found && (
        <div className="cb-report">
          <p><strong>{describeTarget(found.target)}</strong><br />{describePins(found.pins)}</p>
          <p>{found.report.length} source references follow the board's pins; {stale.length} would not read the same.</p>
          <ul>{stale.map((check, index) => <li key={index}>{describeCheck(check)}</li>)}</ul>
          {found.notes.map((note) => <p key={note} className="cb-note">{note}</p>)}
          <button type="button" disabled={busy} onClick={() => apply(found)}>Move board to this target</button>
          <button type="button" onClick={() => setFound(undefined)}>Cancel</button>
        </div>
      )}
      {alert}
    </div>
  );
}
