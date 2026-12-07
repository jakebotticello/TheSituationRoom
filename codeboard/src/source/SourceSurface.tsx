// The source inspector: the cited lines of one file at its pinned base, head or snapshot, read from the room and never
// opened or run; the way around the rest of that revision; and what the language services can say about it.
import {useEffect, useState} from "react";
import {revName, sameRev, type Side} from "../changes/coverage.ts";
import {useRead} from "../changes/read.ts";
import type {HostBridge, Theme} from "../contracts/bridge.ts";
import type {SurfaceProps} from "../contracts/renderers.ts";
import type {Comparison, Pins, Quote, Rev, SourceFile, SourceRef} from "../contracts/types.ts";
import {Browse} from "./Browse.tsx";
import {CodeView} from "./CodeView.tsx";
import {Lookup} from "./Lookup.tsx";
import type {Viewer} from "./monaco.ts";
import "./source.css";

interface Shown {
  rev: Rev;
  side: Side;
  path: string;
  lines?: [number, number];
  quote?: Quote;
}

const SIDES: Side[] = ["base", "head"];

// A move made in the pane goes out through the workspace like any link, so the surfaces beside it follow. What only the
// pane needs rides on the ref: the workspace spreads a ref it takes, which keeps this key; a document or room has none.
const MOVE: unique symbol = Symbol("moved in the source pane");
type Followed = SourceRef & {[MOVE]?: {home: SourceRef | undefined; lineless: boolean}};

function cited(ref: Followed, pins: Pins | undefined): Shown | undefined {
  const rev = ref.pin ?? pins?.[ref.side];
  // a move to no lines in particular still has to name some, and the pane claims none of them
  const lines: Shown["lines"] = ref[MOVE]?.lineless ? undefined : [ref.startLine, ref.endLine];
  return rev && {rev, side: ref.side, path: ref.path, lines, quote: ref.quote};
}

function useTheme(bridge: HostBridge): Theme {
  const [theme, setTheme] = useState(() => bridge.theme());
  useEffect(() => bridge.subscribe((event) => { if (event.type === "theme") setTheme(event.theme); }), [bridge]);
  return theme;
}

/** What the anchor quoted, checked against the lines the room returned. */
function drifted(shown: Shown, lines: string[]): boolean {
  if (!shown.quote || !shown.lines) return false;
  const [first, last] = shown.lines.map((line) => lines[line - 1]?.replace(/\r+$/, ""));
  return first !== shown.quote.first || last !== shown.quote.last;
}

const UNSHOWN: Record<Exclude<SourceFile["status"], "ok">, string> = {
  binary: "A binary file. It is not rendered or run.",
  too_large: "Too large to show here.",
  deleted: "Deleted at this revision.",
  absent: "Not present at this revision.",
};

function File({bridge, shown, opened, comparison, actions, go}: {
  bridge: HostBridge; shown: Shown; opened: unknown; comparison: Comparison | undefined; actions: SurfaceProps["actions"]; go: (to: Shown) => void;
}) {
  const theme = useTheme(bridge);
  const [viewer, setViewer] = useState<Viewer>();
  const {rev, path, side} = shown;
  const {got, again} = useRead("file", () => bridge.call("source.read", {rev, path}));
  if (got?.state === "failed") {
    return <p className="cb-fault" role="alert">The source could not be read: {got.detail} <button type="button" onClick={again}>Retry</button></p>;
  }
  if (got?.state !== "read") return <p className="cb-note" role="status">Reading the source…</p>;
  const file = got.value;
  if (file.status !== "ok") return <p className="cb-note" role="status">{UNSHOWN[file.status]} {file.detail}</p>;
  const text = file.text ?? "";
  const total = file.totalLines ?? 0;
  const ask = () => {
    // the reader shows an empty line after a final newline; the room has no such line
    const [startLine, endLine] = viewer!.selected().map((line) => Math.min(line, total));
    actions.ask({ref: {path, side, startLine, endLine, pin: rev}, ...(comparison ? {comparison} : {})});
  };
  return (
    <>
      {shown.lines && shown.lines[1] > total && <p className="cb-fault" role="alert">The link cites line {shown.lines[1]}; this file has {total} at this revision.</p>}
      {drifted(shown, text.split("\n")) && <p className="cb-fault" role="alert">These lines are not the ones the link quoted. The anchor needs checking.</p>}
      <div className="cb-bar">
        <button type="button" disabled={!viewer || !total} onClick={ask}>Ask about the selected lines</button>
      </div>
      <Lookup bridge={bridge} rev={rev} path={path} total={total} viewer={viewer}
        go={(at) => go({rev, side, path: at.path, lines: [at.startLine, at.endLine]})} />
      <CodeView text={text} language={file.language} lines={shown.lines} opened={opened} theme={theme}
        label={`${path} at ${revName(rev)}`} ready={setViewer} />
    </>
  );
}

export function SourceSurface({bridge, record, selection, actions}: SurfaceProps) {
  const pins = record?.document.pins;
  const comparison = pins?.base && pins.head ? {base: pins.base, head: pins.head} : undefined;
  // the last link followed stays on screen while something without a source is selected
  const [link, setLink] = useState<Followed | undefined>(selection?.ref);
  if (selection?.ref && selection.ref !== link) setLink(selection.ref);
  const shown = link && cited(link, pins);
  const home = link?.[MOVE] ? link[MOVE].home : link;      // the last link from outside, to switch back to its lines
  const go = ({rev, side, path, lines, quote}: Shown) => {
    const [startLine, endLine] = lines ?? [1, 1];
    const to: Followed = {path, side, startLine, endLine, pin: rev, quote, [MOVE]: {home, lineless: !lines}};
    actions.openSource(to);
  };
  const [browsing, setBrowsing] = useState(false);
  const [browseSide, setBrowseSide] = useState<Side>("head");

  const sides = SIDES.filter((side) => pins?.[side]);
  const side = sides.includes(browseSide) ? browseSide : sides[0];
  // beside a source the files listed are its own revision's; the side is chosen only while nothing is shown
  const browsed: {rev: Rev; side: Side} | undefined = shown ?? (side ? {rev: pins![side]!, side} : undefined);
  const switchTo = (next: Side) => {
    const back = home && cited(home, pins);
    const rev = pins![next]!;
    // back on the link's own side its lines mean something again; elsewhere they would point at other code
    go(back && sameRev(back.rev, rev) && back.path === shown!.path ? back : {rev, side: next, path: shown!.path});
  };

  return (
    <div className="cb-source-pane">
      {link && !cited(link, pins) && <p className="cb-fault" role="alert">{link.path}: this link names no revision, so it cannot be opened.</p>}
      {shown && (
        <div className="cb-bar">
          <strong>{shown.path}</strong>
          <span>{shown.side} @ {revName(shown.rev)}{shown.lines && ` · lines ${shown.lines[0]}-${shown.lines[1]}`}</span>
          {sides.map((id) => (
            <button key={id} type="button" aria-pressed={sameRev(shown.rev, pins![id])} onClick={() => switchTo(id)}>{id}</button>
          ))}
        </div>
      )}
      {!shown && !browsed && <p className="cb-note">Open a source link to inspect its pinned lines.</p>}
      {browsed && (
        <>
          <div className="cb-bar">
            {shown && <button type="button" aria-expanded={browsing} onClick={() => setBrowsing(!browsing)}>Files and search</button>}
            {shown && browsing && <span>Browsing {shown.side} @ {revName(shown.rev)}</span>}
            {!shown && sides.length > 1 && (
              <label>Browsing{" "}
                <select value={side} onChange={(event) => setBrowseSide(event.target.value as Side)}>
                  {sides.map((id) => <option key={id} value={id}>{id} @ {revName(pins![id]!)}</option>)}
                </select>
              </label>
            )}
          </div>
          {(browsing || !shown) && (
            <Browse key={JSON.stringify(browsed.rev)} bridge={bridge} rev={browsed.rev}
              open={(path, line) => { go({rev: browsed.rev, side: browsed.side, path, ...(line ? {lines: [line, line]} : {})}); setBrowsing(false); }} />
          )}
        </>
      )}
      {shown && <File key={JSON.stringify([shown.rev, shown.path])} bridge={bridge} shown={shown} opened={link} comparison={comparison} actions={actions} go={go} />}
    </div>
  );
}
