// Portable packages: bring one in as a new board, or take the open version out.
import {useState} from "react";
import {useRun} from "../catalog/run.tsx";
import type {HostBridge} from "../contracts/bridge.ts";
import type {VersionRecord} from "../contracts/types.ts";
import {download, readBase64} from "./files.ts";

export function Missing({names}: {names: string[] | undefined}) {
  if (!names) return null;
  if (!names.length) return <p className="cb-note">Nothing is missing.</p>;
  return <div className="cb-report"><p>{names.length} missing:</p><ul>{names.map((name, index) => <li key={index}>{name}</li>)}</ul></div>;
}

export function ImportPackage({bridge}: {bridge: HostBridge}) {
  const [missing, setMissing] = useState<string[]>();
  const {busy, run, alert} = useRun();
  const take = (file: File) => run(async () => {
    setMissing(undefined);
    const base64 = await readBase64(file);
    setMissing((await bridge.call("transfer.import", {requestId: crypto.randomUUID(), base64})).missing);     // it opens
  });
  return (
    <div className="cb-panel">
      <label>Import a board package
        <input type="file" accept=".zip,application/zip" disabled={busy} onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = "";                         // the same file can be chosen again
          if (file) take(file);
        }} />
      </label>
      <Missing names={missing} />
      {alert}
    </div>
  );
}

export function ExportPackage({bridge, record}: {bridge: HostBridge; record: VersionRecord}) {
  const [missing, setMissing] = useState<string[]>();
  const {busy, run, alert} = useRun();
  const take = () => run(async () => {
    const out = await bridge.call("transfer.export", {boardId: record.boardId, version: record.version});
    download(out.package);
    setMissing(out.missing);
  });
  return (
    <div className="cb-panel">
      <button type="button" disabled={busy} onClick={take}>Download v{record.version} as a package</button>
      <Missing names={missing} />
      {alert}
    </div>
  );
}
