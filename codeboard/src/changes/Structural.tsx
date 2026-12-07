// The structural reading of a comparison: definitions under the room's own groups, long additions summarized, and every
// hunk no definition claims still listed where the filter keeps it. Files come from the raw comparison, so the
// structural reading cannot drop one.
import {useState} from "react";
import type {CodeUnit, FileDiff, RawComparison, SourceRef, StructuralComparison, StructuralFile} from "../contracts/types.ts";
import {hunkKey, inFilter} from "./coverage.ts";
import {useRead} from "./read.ts";
import {FileBody, FileHead, fileShown, HunkView, Marks, OpenRef, shownHunks, useReview, type Review} from "./review.tsx";

const FOLDED = new Set(["Tests", "Docs", "Generated"]);    // collapsed until asked for
const REST = "No definitions to show";

const within = (unit: CodeUnit): string[] => [...unit.hunks, ...(unit.children ?? []).flatMap(within)];

const shows = (review: Review, path: string, unit: CodeUnit): boolean =>
  review.filter === undefined || within(unit).some((hunk) => inFilter(review.account.shares.get(hunkKey(path, hunk)), review.filter));

function ExactSource({source}: {source: SourceRef}) {
  const {bridge, comparison} = useReview();
  const rev = source.pin ?? comparison[source.side];
  const {got} = useRead(JSON.stringify([rev, source]), () =>
    bridge.call("source.read", {rev, path: source.path, startLine: source.startLine, endLine: source.endLine}));
  if (got?.state === "failed") return <p className="cb-fault" role="alert">The source could not be read: {got.detail}</p>;
  if (got?.state !== "read") return <p className="cb-note">Reading the source…</p>;
  if (got.value.status !== "ok") return <p className="cb-note">The source is {got.value.status.replace("_", " ")}. {got.value.detail}</p>;
  return <pre tabIndex={0} aria-label={`Source of ${source.path}`}>{got.value.text}</pre>;
}

function Summary({unit}: {unit: CodeUnit}) {
  const [exact, setExact] = useState(false);
  const source = unit.head ?? unit.base;
  return (
    <details className="cb-summary">
      <summary>{unit.summary!.label}: an outline, not the code</summary>
      <pre tabIndex={0}>{unit.summary!.text}</pre>
      {source && <button type="button" aria-expanded={exact} onClick={() => setExact(!exact)}>Exact source</button>}
      {source && exact && <ExactSource source={source} />}
    </details>
  );
}

function Unit({file, unit}: {file: FileDiff; unit: CodeUnit}) {
  const review = useReview();
  const [diff, setDiff] = useState(false);
  const refs = [unit.base, unit.head].filter((source): source is SourceRef => !!source);
  const hunks = shownHunks(review, file).filter((hunk) => unit.hunks.includes(hunk.id));
  const moved = unit.change === "moved" && unit.base && unit.head;
  return (
    <li className="cb-unit">
      <div className="cb-bar">
        <span className="cb-change" data-change={unit.change}>{unit.change}</span>
        <span>{unit.kind === "other" ? unit.name : <>{unit.kind} <code>{unit.name}</code></>}</span>
        {moved && <span>{unit.base!.path} → {unit.head!.path}</span>}
        {refs.map((source) => <OpenRef key={source.side} source={source} />)}
        {hunks.length > 0 && <button type="button" aria-expanded={diff} onClick={() => setDiff(!diff)}>Diff</button>}
        <Marks label={review.filter === undefined ? "Hunks viewed" : "Shown hunks viewed"}
          path={file.path} hunks={hunks.map((hunk) => hunk.id)} refs={refs} />
      </div>
      {unit.calls && <p className="cb-calls">calls {unit.calls.join(", ")}</p>}
      {unit.summary && <Summary unit={unit} />}
      {diff && hunks.map((hunk) => <HunkView key={hunk.id} file={file} hunk={hunk} />)}
      {unit.children && (
        <ul className="cb-units">
          {unit.children.filter((child) => shows(review, file.path, child)).map((child) => <Unit key={child.id} file={file} unit={child} />)}
        </ul>
      )}
    </li>
  );
}

function File({file, entry}: {file: FileDiff; entry: StructuralFile | undefined}) {
  const review = useReview();
  const units = entry?.mode === "structural" ? entry.units : [];
  const claimed = new Set(units.flatMap(within));
  const unclaimed = shownHunks(review, file).filter((hunk) => !claimed.has(hunk.id));
  return (
    <article className="cb-file" aria-label={file.path}>
      <FileHead file={file} />
      {!units.length && <p className="cb-note">Raw{entry?.reason ? `: ${entry.reason}` : entry?.mode === "structural" ? ": no definitions changed" : ""}</p>}
      {!units.length ? <FileBody file={file} /> : (
        <>
          <ul className="cb-units">
            {units.filter((unit) => shows(review, file.path, unit)).map((unit) => <Unit key={unit.id} file={file} unit={unit} />)}
          </ul>
          {unclaimed.length > 0 && (
            <>
              <p className="cb-note">Changed lines outside the definitions:</p>
              {unclaimed.map((hunk) => <HunkView key={hunk.id} file={file} hunk={hunk} />)}
            </>
          )}
        </>
      )}
    </article>
  );
}

function Group({label, files}: {label: string; files: Array<[FileDiff, StructuralFile | undefined]>}) {
  const [open, setOpen] = useState(!FOLDED.has(label));
  return (
    <section className="cb-group">
      <h3><button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? "▾" : "▸"} {label} · {files.length} {files.length === 1 ? "file" : "files"}
      </button></h3>
      {open && files.map(([file, entry]) => <File key={file.path} file={file} entry={entry} />)}
    </section>
  );
}

export function Structural({raw, structure}: {raw: RawComparison; structure: StructuralComparison}) {
  const review = useReview();
  const entries = new Map(structure.files.map((entry) => [entry.path, entry]));
  const named = new Map<string, string>(structure.groups.flatMap((group) => group.unitIds.map((id): [string, string] => [id, group.label])));
  const groups = new Map<string, Array<[FileDiff, StructuralFile | undefined]>>(structure.groups.map((group) => [group.label, []]));
  groups.set(REST, []);
  for (const file of raw.files) {
    if (!fileShown(review, file)) continue;
    const entry = entries.get(file.path);
    const label = named.get(entry?.units[0]?.id ?? "") ?? REST;
    groups.get(label)!.push([file, entry]);
  }
  return <>{[...groups].filter(([, files]) => files.length).map(([label, files]) => <Group key={label} label={label} files={files} />)}</>;
}
