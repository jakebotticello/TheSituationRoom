// The shared-snapshot page's entry: one frozen payload, read once and drawn by the same block packages, read-only.
// Nothing here can reach the room's calls: the bridge refuses and the actions answer from the payload alone.
import {useMemo, useState} from "react";
import {createRoot} from "react-dom/client";
import {Feature} from "../app/compose.tsx";
import {roomTheme, useRoomTheme, watchTheme} from "../app/theme.ts";
import {message} from "../blocks/basic/forms.tsx";
import type {HostBridge} from "../contracts/bridge.ts";
import {CodeboardError, sourceRefs} from "../contracts/model.ts";
import type {BlockActions, Selection} from "../contracts/renderers.ts";
import type {AssetGetResult, BoardDocument, Rev, SourceRef, VersionRecord} from "../contracts/types.ts";
import "../app/shell.css";
import "./viewer.css";

export interface Excerpt {
  pin: Rev;
  path: string;
  startLine: number;
  endLine: number;
  lines: string[];
}

/** What share.publish froze (room/codeboard_share.py). */
export interface Snapshot {
  boardVersion: number;
  savedAt: string;
  document: BoardDocument;
  excerpts: Excerpt[];
  assets: AssetGetResult[];
  missing: string[];
}

const same = (a: Rev, b: Rev) => a.repo === b.repo && a.commit === b.commit && a.snapshot === b.snapshot;

export function excerptFor(snapshot: Snapshot, ref: SourceRef): Excerpt | undefined {
  const pin = sourceRefs(snapshot.document).find((found) => found.ref === ref)?.pin ?? ref.pin;
  return pin && snapshot.excerpts.find((held) => held.path === ref.path && held.startLine === ref.startLine
    && held.endLine === ref.endLine && same(held.pin, pin));
}

const refused = () => Promise.reject(new CodeboardError({error: "forbidden", detail: "a shared snapshot is read-only"}));
const bridge: HostBridge = {
  arc: "", theme: roomTheme, subscribe: (listener) => watchTheme((theme) => listener({type: "theme", theme})), call: refused,
};

/** No cockpit pins a share's page: it takes the system's colour scheme and follows a change. Returns the stop. */
export function followSystem(): () => void {
  const light = window.matchMedia("(prefers-color-scheme: light)");
  const stamp = (): void => void (document.documentElement.dataset.theme = light.matches ? "light" : "dark");
  stamp();
  light.addEventListener("change", stamp);
  return () => light.removeEventListener("change", stamp);
}

export function SharedBoard({snapshot}: {snapshot: Snapshot}) {
  const [shown, setShown] = useState<Excerpt | string>();
  const [selection, select] = useState<Selection>();
  const theme = useRoomTheme();
  const {boardVersion, savedAt, missing} = snapshot;
  // Whoever opens a share did not draw it: its drawings wait to be enabled, whatever the snapshot says.
  const document = useMemo<BoardDocument>(() => ({...snapshot.document, origin: "imported"}), [snapshot]);
  const record: VersionRecord = {
    boardId: document.id, version: boardVersion, previousVersion: boardVersion - 1, actor: {kind: "room", id: "snapshot"},
    at: savedAt, event: "room:0", document,
  };
  const actions = useMemo<BlockActions>(() => ({
    openSource: (ref) => setShown(excerptFor(snapshot, ref) ?? `${ref.path}:${ref.startLine}-${ref.endLine} is not in this snapshot`),
    openEvent: (event) => setShown(`${event} is a room event; it is not in this snapshot`),
    mutate: refused,
    ask: () => {},
    select,
    focus: () => {},
    loadAsset: async (assetId) => {
      const held = snapshot.assets.find((found) => found.asset.id === assetId);
      if (!held) throw new CodeboardError({error: "not_found", detail: "this image is not in the snapshot"});
      return held;
    },
  }), [snapshot]);
  return (
    <div className="cb-root cb-share" data-cb-theme={theme}>
      <header className="cb-head">
        <div className="cb-identity"><span>Shared snapshot · v{boardVersion} · saved {new Date(savedAt).toLocaleString()} · read-only</span></div>
      </header>
      {missing.length > 0 && (
        <details className="cb-note">
          <summary>{missing.length} resources are missing from this snapshot</summary>
          <ul>{missing.map((line, index) => <li key={index}>{line}</li>)}</ul>
        </details>
      )}
      <div className="cb-body">
        <main className="cb-main">
          <Feature name="board">
            {({Component}) => <Component bridge={bridge} record={record} readOnly selection={selection} actions={actions} />}
          </Feature>
        </main>
        {shown && (
          <aside className="cb-excerpt" aria-label="Source excerpt">
            <button type="button" onClick={() => setShown(undefined)}>Close</button>
            {typeof shown === "string" ? <p>{shown}</p> : (
              <>
                <p><strong>{shown.path}:{shown.startLine}-{shown.endLine}</strong></p>
                <pre>{shown.lines.join("\n")}</pre>
              </>
            )}
          </aside>
        )}
      </div>
    </div>
  );
}

async function show(place: HTMLElement): Promise<void> {
  const root = createRoot(place);
  try {
    const response = await fetch(`${window.location.pathname}/payload`, {credentials: "omit"});
    if (!response.ok) throw new Error(response.status === 404 ? "This shared board is not available." : `HTTP ${response.status}`);
    root.render(<SharedBoard snapshot={await response.json()} />);
  } catch (error) {
    root.render(<p className="cb-fault" role="alert">{message(error)}</p>);
  }
}

const place = document.getElementById("share");              // the page the room serves; a test imports without it
if (place) {
  followSystem();                                            // for as long as the page lives
  void show(place);
}
