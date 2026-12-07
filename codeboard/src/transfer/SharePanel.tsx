// Frozen publications of the open board: what a publication will carry, the link it answers once, and revocation.
import {useEffect, useState} from "react";
import {useRun} from "../catalog/run.tsx";
import type {HostBridge} from "../contracts/bridge.ts";
import {sourceRefs} from "../contracts/model.ts";
import type {Block, Share, VersionRecord} from "../contracts/types.ts";

const images = (blocks: Block[]): number =>
  blocks.reduce((sum, block) => sum + (block.kind === "image" ? 1 : block.kind === "section" ? images(block.children) : 0), 0);

export function carries(record: VersionRecord): string {
  const refs = sourceRefs(record.document);
  const files = new Set(refs.map((found) => found.ref.path)).size;
  return `v${record.version}: the board, ${refs.length} source excerpts from ${files} files, and ${images(record.document.blocks)} images`;
}

/** The caller keys this by board and version: a link belongs to the publication that made it. */
export function SharePanel({bridge, record}: {bridge: HostBridge; record: VersionRecord}) {
  const [shares, setShares] = useState<Share[]>();
  const [link, setLink] = useState<string>();
  const {busy, run, alert} = useRun();
  const {boardId, version} = record;
  const read = async () => setShares((await bridge.call("share.list", {boardId})).shares);
  useEffect(() => run(read), [bridge, boardId]);
  const publish = () => run(async () => {
    const {share} = await bridge.call("share.publish", {requestId: crypto.randomUUID(), boardId, version});
    setLink(share.url && new URL(share.url, window.location.origin).href);
    await read();
  });
  const revoke = (shareId: string) => run(async () => {
    await bridge.call("share.revoke", {requestId: crypto.randomUUID(), shareId});
    setLink(undefined);
    await read();
  });
  return (
    <div className="cb-panel">
      <p>Publishing freezes {carries(record)}. Anyone holding the link can read it. Later edits stay private until you publish again.</p>
      <button type="button" disabled={busy} onClick={publish}>Publish v{version}</button>
      {link && <label>Copy this link now; the room does not keep it<input readOnly value={link} onFocus={(event) => event.target.select()} /></label>}
      <ul className="cb-versions">
        {shares?.map((share) => (
          <li key={share.id}>
            <span>v{share.version} · {new Date(share.at).toLocaleString()}{share.revoked && " · revoked"}</span>
            {!share.revoked && <button type="button" disabled={busy} onClick={() => revoke(share.id)}>Revoke</button>}
          </li>
        ))}
      </ul>
      {alert}
    </div>
  );
}
