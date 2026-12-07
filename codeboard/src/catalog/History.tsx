// The open board's versions: view one as it was, or restore it as a new current version.
import {useEffect, useState} from "react";
import type {HostBridge} from "../contracts/bridge.ts";
import type {Id, VersionMeta, VersionRecord} from "../contracts/types.ts";
import {useRun} from "./run.tsx";

const PAGE = 30;

export function History({bridge, record, open}: {bridge: HostBridge; record: VersionRecord; open: (boardId: Id, version?: number) => void}) {
  const [versions, setVersions] = useState<VersionMeta[]>();
  const [turn, setTurn] = useState(0);                     // a restore reads the list again
  const {busy, run, alert} = useRun();
  const {boardId} = record;
  const read = async (before?: number) =>
    (await bridge.call("board.history", {boardId, limit: PAGE, ...(before ? {before} : {})})).versions;
  useEffect(() => run(async () => setVersions(await read())), [bridge, boardId, record.version, turn]);

  if (!versions) return <div className="cb-panel">{alert ?? <p className="cb-note">Reading history…</p>}</div>;
  const latest = versions[0]?.version ?? record.version;
  const oldest = versions[versions.length - 1]?.version ?? 1;
  const restore = (version: number) => run(async () => {
    await bridge.call("board.restore", {requestId: crypto.randomUUID(), boardId, expectedVersion: latest, version});
    open(boardId);
    setTurn((held) => held + 1);
  });
  return (
    <div className="cb-panel">
      <ul className="cb-versions">
        {versions.map((meta) => (
          <li key={meta.version} aria-current={meta.version === record.version}>
            <button type="button" onClick={() => open(boardId, meta.version === latest ? undefined : meta.version)}>
              v{meta.version} · {meta.actor.id} · {new Date(meta.at).toLocaleString()}
            </button>
            {meta.version < latest && <button type="button" disabled={busy} onClick={() => restore(meta.version)}>Restore</button>}
          </li>
        ))}
      </ul>
      {oldest > 1 && (
        <button type="button" disabled={busy} onClick={() => run(async () => setVersions([...versions, ...await read(oldest)]))}>Older</button>
      )}
      {alert}
    </div>
  );
}
