// What every part of the Changes view works against: the comparison, its account, the viewed marks and the one way a
// lens is written. Files and hunks are drawn here; both the raw and the structural views are built from them.
import {createContext, useContext, useEffect, useRef, useState} from "react";
import type {HostBridge} from "../contracts/bridge.ts";
import type {BlockActions} from "../contracts/renderers.ts";
import type {Comparison, FileDiff, Hunk, Lens, SourceRef, ViewedMark} from "../contracts/types.ts";
import {changedLines, fileMarks, fileViewed, hunkKey, hunkMarks, hunkRef, hunkViewed, inFilter, type Account} from "./coverage.ts";
import {message} from "./read.ts";

const OPEN_LINES = 400;                        // a file whose hunks hold more lines than this, context included, starts folded

export interface LensEntry {
  paths?: string[];
  ranges?: SourceRef[];
}

export interface Review {
  bridge: HostBridge;
  comparison: Comparison;
  actions: BlockActions;
  account: Account;
  filter: string | undefined;
  viewed: Set<string> | undefined;                         // undefined until read: nothing can be ticked yet
  mark: ((marks: ViewedMark[], viewed: boolean) => void) | undefined;      // undefined on a read-only version
  lenses: Lens[];
  add: ((entry: LensEntry) => void) | undefined;           // undefined: no lens is chosen, or one is being saved
}

export const ReviewContext = createContext<Review | null>(null);
export const useReview = (): Review => useContext(ReviewContext)!;

/** The viewed marks of one board version and comparison, as the room holds them. Reads and writes go to the room one
 *  at a time, in the order asked. */
export function useViewed(bridge: HostBridge, boardId: string, version: number, comparison: Comparison) {
  const key = `${boardId} ${version} ${JSON.stringify(comparison)}`;
  const [held, setHeld] = useState<{key: string; marks: ViewedMark[]}>();
  const [problem, setProblem] = useState<string>();
  const line = useRef(Promise.resolve());
  const waiting = useRef(0);                               // writes asked for and not yet answered
  const current = useRef(key);                             // an answer for an earlier key is not shown
  current.current = key;

  const queue = (step: () => Promise<void>) => void (line.current = line.current.then(step));
  const show = (marks: ViewedMark[]) => { if (current.current === key) setHeld({key, marks}); };
  const read = () => bridge.call("viewed.get", {boardId, version, comparison}).then(
    ({marks}) => show(marks),
    (error) => {
      const failed = `Viewed marks could not be read: ${message(error)}`;
      if (current.current === key) setProblem((before) => (before ? `${before}. ${failed}` : failed));
    },
  );
  const again = () => {
    setProblem(undefined);
    queue(read);
  };
  useEffect(again, [key]);

  const set = (marks: ViewedMark[], viewed: boolean) => {
    if (!waiting.current++) setProblem(undefined);         // a failure stays up while later writes are still waiting
    queue(() => bridge.call("viewed.set", {requestId: crypto.randomUUID(), boardId, version, comparison, marks, viewed}).then(
      (result) => {
        waiting.current--;
        show(result.marks);
      },
      (error) => {
        setProblem(`Not marked: ${message(error)}`);
        if (!--waiting.current) return read();             // this one or one before it may have landed unseen
      },
    ));
  };
  return {marks: held?.key === key ? held.marks : undefined, set, again, problem};
}

function Tick({label, checked, change}: {label: string; checked: boolean; change: ((viewed: boolean) => void) | undefined}) {
  return (
    <label className="cb-tick">
      <input type="checkbox" checked={checked} disabled={!change} onChange={(event) => change?.(event.target.checked)} />
      {label}
    </label>
  );
}

/** The ticks, "add to lens" and "ask" that a file, a hunk and a definition all carry. */
export function Marks({label, path, hunks, refs}: {label: string; path: string; hunks: string[]; refs: SourceRef[]}) {
  const {actions, comparison, viewed, mark, add} = useReview();
  return (
    <>
      {hunks.length > 0 && (
        <Tick label={label} checked={!!viewed && hunks.every((hunk) => hunkViewed(viewed, path, hunk))}
          change={viewed && mark && ((on) => mark(hunkMarks(path, hunks, on), on))} />
      )}
      {add && refs.length > 0 && <button type="button" onClick={() => add({ranges: refs})}>Add to lens</button>}
      {refs.length > 0 && <button type="button" onClick={() => actions.ask({ref: refs[refs.length - 1], comparison})}>Ask</button>}
    </>
  );
}

export function OpenRef({source, children}: {source: SourceRef; children?: string}) {
  const {actions} = useReview();
  const lines = source.startLine === source.endLine ? `${source.startLine}` : `${source.startLine}-${source.endLine}`;
  return (
    <button type="button" className="cb-source" title={`${source.path}:${lines} at ${source.side}`} onClick={() => actions.openSource(source)}>
      {children ?? `${source.side} ${lines}`}
    </button>
  );
}

export function HunkView({file, hunk}: {file: FileDiff; hunk: Hunk}) {
  const {comparison} = useReview();
  const refs = (["base", "head"] as const).flatMap((side) => hunkRef(file, hunk, side, comparison) ?? []);
  let old = hunk.oldStart;
  let now = hunk.newStart;
  return (
    <div className="cb-hunk">
      <div className="cb-bar">
        <code>@@ -{hunk.oldStart},{hunk.oldLines} +{hunk.newStart},{hunk.newLines} @@</code>
        {refs.map((source) => <OpenRef key={source.side} source={source} />)}
        <Marks label="Viewed" path={file.path} hunks={[hunk.id]} refs={refs} />
      </div>
      <pre tabIndex={0} aria-label={`Changed lines of ${file.path}`}>
        {hunk.lines.map((text, index) => {
          const kind = text[0] === "+" ? "added" : text[0] === "-" ? "removed" : text[0] === "\\" ? "note" : "same";
          const left = kind === "removed" || kind === "same" ? old++ : "";
          const right = kind === "added" || kind === "same" ? now++ : "";
          return (
            <span key={index} className="cb-line" data-kind={kind}>
              <span className="cb-number">{left}</span><span className="cb-number">{right}</span>{text}{"\n"}
            </span>
          );
        })}
      </pre>
    </div>
  );
}

/** The hunks of a file that the active filter keeps. */
export const shownHunks = (review: Review, file: FileDiff): Hunk[] =>
  file.hunks.filter((hunk) => inFilter(review.account.shares.get(hunkKey(file.path, hunk.id)), review.filter));

export function FileHead({file}: {file: FileDiff}) {
  const review = useReview();
  const {actions, comparison, account, viewed, mark, add, lenses} = review;
  // under a filter the file's tick reads and writes only the hunks on screen; a file without hunks is only itself
  const narrowed = review.filter !== undefined && file.hunks.length > 0;
  const onScreen = shownHunks(review, file).map((hunk) => hunk.id);
  const lines = file.hunks.flatMap((hunk) => changedLines(file, hunk));
  const added = lines.filter((line) => line.side === "head").length;
  const covering = new Set(
    (file.hunks.length ? file.hunks.map((hunk) => hunk.id) : [undefined])
      .flatMap((hunk) => [...(account.shares.get(hunkKey(file.path, hunk))?.lenses ?? [])]));
  const side = file.status === "deleted" ? "base" : "head";
  const whole: SourceRef = {path: side === "base" ? file.oldPath ?? file.path : file.path, side, startLine: 1, endLine: 1, pin: comparison[side]};
  return (
    <div className="cb-bar cb-file-head">
      <strong>{file.oldPath ? `${file.oldPath} → ${file.path}` : file.path}</strong>
      <span>{file.status}</span>
      {!file.binary && !file.tooLarge && <span>+{added} −{lines.length - added}</span>}
      {lenses.filter((lens) => covering.has(lens.id)).map((lens) => <span key={lens.id} className="cb-tag">{lens.title}</span>)}
      <button type="button" className="cb-source" onClick={() => actions.openSource(whole)}>Open file</button>
      <Tick label={narrowed ? "Shown hunks viewed" : "File viewed"}
        checked={!!viewed && (narrowed ? onScreen.every((hunk) => hunkViewed(viewed, file.path, hunk)) : fileViewed(viewed, file))}
        change={viewed && mark && ((on) => mark(narrowed ? hunkMarks(file.path, onScreen, on) : fileMarks(file, on), on))} />
      {add && <button type="button" onClick={() => add({paths: [file.path]})}>Add file to lens</button>}
    </div>
  );
}

/** A file's raw hunks (those the filter keeps), or the reason it has none to show. */
export function FileBody({file, folded = false}: {file: FileDiff; folded?: boolean}) {
  const shown = shownHunks(useReview(), file);
  const size = file.hunks.reduce((sum, hunk) => sum + hunk.lines.length, 0);
  const [open, setOpen] = useState(!folded && size <= OPEN_LINES);
  if (file.binary) return <p className="cb-note">Binary file: there are no lines to show.</p>;
  if (file.tooLarge) return <p className="cb-note">Too large to compare line by line.</p>;
  if (!file.hunks.length) return <p className="cb-note">No lines changed.</p>;
  return (
    <>
      <button type="button" className="cb-fold" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? "Hide" : "Show"} {shown.length} {shown.length === 1 ? "hunk" : "hunks"}
      </button>
      {open && shown.map((hunk) => <HunkView key={hunk.id} file={file} hunk={hunk} />)}
    </>
  );
}

export const fileShown = (review: Review, file: FileDiff): boolean =>
  (file.hunks.length ? file.hunks.map((hunk) => hunk.id) : [undefined])
    .some((hunk) => inFilter(review.account.shares.get(hunkKey(file.path, hunk)), review.filter));
