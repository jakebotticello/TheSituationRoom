// The Changes view of a saved review: its base against its head, structurally or line by line, with the lenses that
// group the changes, what they leave uncategorized, and what has been marked viewed.
import {useMemo, useState} from "react";
import type {SurfaceProps} from "../contracts/renderers.ts";
import type {Comparison, Lens, Op, RawComparison, SourceRef, VersionRecord} from "../contracts/types.ts";
import {fileViewed, markKeys, reach, reconcile, sameRev, viewedLines} from "./coverage.ts";
import {Lenses} from "./Lenses.tsx";
import {useRead} from "./read.ts";
import {FileBody, FileHead, fileShown, ReviewContext, useViewed, type LensEntry, type Review} from "./review.tsx";
import {Structural} from "./Structural.tsx";
import "./changes.css";

type Mode = "structural" | "raw";

const sameLines = (a: SourceRef, b: SourceRef): boolean =>
  a.path === b.path && a.side === b.side && a.startLine === b.startLine && a.endLine === b.endLine && sameRev(a.pin, b.pin);

function widened(lens: Lens, {paths = [], ranges = []}: LensEntry): Lens {
  return {
    ...lens,
    paths: [...new Set([...lens.paths, ...paths])],
    ranges: [...lens.ranges, ...ranges.filter((range) => !lens.ranges.some((held) => sameLines(held, range)))],
  };
}

type Props = Omit<SurfaceProps, "record"> & {record: VersionRecord; comparison: Comparison};

function Compared(props: Props & {raw: RawComparison}) {
  const {bridge, record, comparison, readOnly, actions, raw} = props;
  const [mode, setMode] = useState<Mode>("structural");
  const [filter, setFilter] = useState<string>();
  const [target, setTarget] = useState("");
  const [saving, setSaving] = useState(false);
  const structure = useRead(JSON.stringify(comparison), () => bridge.call("compare.structural", comparison)).got;
  const viewed = useViewed(bridge, record.boardId, record.version, comparison);
  const lenses = useMemo(() => reach(record.document, comparison), [record.document, raw]);
  const account = useMemo(() => reconcile(raw, lenses), [raw, lenses]);
  const keys = useMemo(() => viewed.marks && markKeys(viewed.marks), [viewed.marks]);

  // One lens write at a time: each replaces the whole lens, so a second built on the old one would drop the first.
  const save = readOnly || saving ? undefined : (ops: Op[]) => {
    setSaving(true);
    actions.mutate(ops).catch(() => {}).finally(() => setSaving(false));     // the shell says why a write failed
  };
  const lens = record.document.lenses.find((held) => held.id === target);
  const review: Review = {
    bridge, comparison, actions, account, viewed: keys,
    mark: readOnly || !keys ? undefined : viewed.set,
    filter: filter && !record.document.lenses.some((held) => held.id === filter) ? undefined : filter,
    lenses: record.document.lenses,
    add: lens && save ? (entry) => save([{op: "put_lens", lens: widened(lens, entry)}]) : undefined,
  };
  const shown = raw.files.filter((file) => fileShown(review, file));
  const ticked = keys ? raw.files.filter((file) => fileViewed(keys, file)).length : 0;
  const structural = mode === "structural" && structure?.state === "read" ? structure.value : undefined;

  return (
    <ReviewContext.Provider value={review}>
      <div className="cb-changes">
        <div className="cb-bar">
          <strong>{account.total} changed lines in {raw.files.length} {raw.files.length === 1 ? "file" : "files"}</strong>
          <span role="status">{keys ? `Viewed ${viewedLines(raw, account, keys)} of ${account.total} lines, ${ticked} of ${raw.files.length} files`
            : viewed.problem ? "Viewed marks unavailable" : "Viewed marks not read yet"}</span>
          <span className="cb-modes">
            {(["structural", "raw"] as const).map((id) => (
              <button key={id} type="button" aria-pressed={mode === id} onClick={() => setMode(id)}>{id === "raw" ? "Raw" : "Structural"}</button>
            ))}
          </span>
          <button type="button" onClick={() => actions.ask({comparison})}>Ask about these changes</button>
        </div>
        {viewed.problem && (
          <p className="cb-fault" role="alert">{viewed.problem} {!viewed.marks && <button type="button" onClick={viewed.again}>Retry</button>}</p>
        )}
        {raw.truncated && <p className="cb-note">This comparison is partial: some files or lines are withheld or over the room's limit. The counts cover only what is listed.</p>}
        <Lenses lenses={lenses} account={account} filter={review.filter} show={setFilter} target={target} aim={setTarget} save={save} />
        {mode === "structural" && structure?.state === "reading" && <p className="cb-note" role="status">Reading the structure; raw lines meanwhile.</p>}
        {mode === "structural" && structure?.state === "failed" && <p className="cb-fault" role="alert">The structural view is unavailable: {structure.detail}. Raw lines follow.</p>}
        {structural?.truncated && <p className="cb-note">The structural reading is partial; the files it did not finish are shown raw.</p>}
        {!raw.files.length && <p className="cb-note">The two revisions do not differ.</p>}
        {raw.files.length > 0 && !shown.length && <p className="cb-note">No changes are in this selection.</p>}
        {structural ? <Structural raw={raw} structure={structural} /> : shown.map((file) => (
          <article key={file.path} className="cb-file" aria-label={file.path}>
            <FileHead file={file} />
            <FileBody file={file} />
          </article>
        ))}
      </div>
    </ReviewContext.Provider>
  );
}

function Comparing(props: Props) {
  const {bridge, comparison} = props;
  const {got, again} = useRead(JSON.stringify(comparison), () => bridge.call("compare.raw", comparison));
  if (got?.state === "failed") {
    return (
      <p className="cb-fault" role="alert">
        The changes could not be read: {got.detail} <button type="button" onClick={again}>Retry</button>
      </p>
    );
  }
  if (got?.state !== "read") return <p className="cb-note" role="status">Comparing the revisions…</p>;
  return <Compared {...props} raw={got.value} />;
}

export function ChangesSurface({record, ...props}: SurfaceProps) {
  if (!record) return <p className="cb-note">Open a saved review board to read its changes.</p>;
  const {base, head} = record.document.pins;
  if (!base || !head) return <p className="cb-note">This board does not pin both a base and a head revision, so there is nothing to compare.</p>;
  return <Comparing key={record.boardId} {...props} record={record} comparison={{base, head}} />;
}
