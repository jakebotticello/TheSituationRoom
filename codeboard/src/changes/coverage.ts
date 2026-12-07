// The account of a raw comparison: which changed lines each lens covers, what is left over, and what has been marked
// viewed. The raw hunks are the whole truth here, so a structural view can never make the count come out better. Pure.
import {sourceRefs} from "../contracts/model.ts";
import type {BoardDocument, Comparison, FileDiff, Hunk, Lens, RawComparison, Rev, SourceRef, ViewedMark} from "../contracts/types.ts";

export type Side = "base" | "head";

export interface Line {
  side: Side;
  path: string;
  line: number;
}

/** The removed and added lines of one hunk, each numbered on the side that holds it. */
export function changedLines(file: FileDiff, hunk: Hunk): Line[] {
  const out: Line[] = [];
  let old = hunk.oldStart;
  let now = hunk.newStart;
  for (const text of hunk.lines) {
    const mark = text[0];
    if (mark === "-") out.push({side: "base", path: file.oldPath ?? file.path, line: old++});
    else if (mark === "+") out.push({side: "head", path: file.path, line: now++});
    else if (mark !== "\\") {
      old++;
      now++;
    }
  }
  return out;
}

/** One side of a hunk from its first changed line through its last (context between them included), as a reference
 *  pinned to that side, if the side changed at all. */
export function hunkRef(file: FileDiff, hunk: Hunk, side: Side, comparison: Comparison): SourceRef | undefined {
  const lines = changedLines(file, hunk).filter((line) => line.side === side);
  if (!lines.length) return undefined;
  return {path: lines[0].path, side, startLine: lines[0].line, endLine: lines[lines.length - 1].line, pin: comparison[side]};
}

export const sameRev = (a: Rev | undefined, b: Rev | undefined): boolean =>
  !!a && !!b && a.repo === b.repo && a.commit === b.commit && a.snapshot === b.snapshot;

/** The short name a surface shows for a revision beside a file. */
export const revName = (rev: Rev): string => rev.commit?.slice(0, 8) ?? `snapshot ${rev.snapshot}`;

export interface LensReach {
  lens: Lens;
  ranges: SourceRef[];                                     // those pinned to a side of this comparison
  elsewhere: number;                                       // ranges pinned to some other revision: they cover nothing here
}

export function reach(document: BoardDocument, comparison: Comparison): LensReach[] {
  const pins = new Map(sourceRefs(document).map((source) => [source.ref, source.pin]));
  return document.lenses.map((lens) => {
    const ranges = lens.ranges.filter((ref) => sameRev(pins.get(ref), comparison[ref.side]));
    return {lens, ranges, elsewhere: lens.ranges.length - ranges.length};
  });
}

const holdsFile = (lens: Lens, file: FileDiff): boolean =>
  lens.paths.some((path) => [file.path, file.oldPath].some((name) => name === path || !!name?.startsWith(`${path}/`)));

const holdsLine = (ranges: SourceRef[], line: Line): boolean =>
  ranges.some((ref) => ref.side === line.side && ref.path === line.path && line.line >= ref.startLine && line.line <= ref.endLine);

export const hunkKey = (path: string, hunk?: string): string => `${path}\0${hunk ?? ""}`;

export interface Share {
  lenses: Set<string>;                                     // the lenses covering any of it
  total: number;                                           // changed lines
  left: number;                                            // of those, covered by no lens
}

export interface Account {
  total: number;
  remainder: number;
  byLens: Map<string, number>;
  /** By hunkKey. A file with no hunks (binary, too large, a pure rename) is held under hunkKey(path). */
  shares: Map<string, Share>;
  unlined: FileDiff[];                                     // those files: counted as files, never as lines
}

export function reconcile(raw: RawComparison, lenses: LensReach[]): Account {
  const account: Account = {total: 0, remainder: 0, byLens: new Map(lenses.map(({lens}) => [lens.id, 0])), shares: new Map(), unlined: []};
  for (const file of raw.files) {
    const whole = lenses.filter(({lens}) => holdsFile(lens, file)).map(({lens}) => lens.id);
    if (!file.hunks.length) {
      account.unlined.push(file);
      account.shares.set(hunkKey(file.path), {lenses: new Set(whole), total: 0, left: 0});
      continue;
    }
    for (const hunk of file.hunks) {
      const share: Share = {lenses: new Set(), total: 0, left: 0};
      for (const line of changedLines(file, hunk)) {
        const covering = lenses.filter(({lens, ranges}) => whole.includes(lens.id) || holdsLine(ranges, line));
        for (const {lens} of covering) {
          share.lenses.add(lens.id);
          account.byLens.set(lens.id, account.byLens.get(lens.id)! + 1);
        }
        share.total++;
        if (!covering.length) share.left++;
      }
      account.total += share.total;
      account.remainder += share.left;
      account.shares.set(hunkKey(file.path, hunk.id), share);
    }
  }
  return account;
}

/** undefined shows everything; REMAINDER what no lens covers; otherwise one lens's id. */
export const REMAINDER = "";

export function inFilter(share: Share | undefined, filter: string | undefined): boolean {
  if (filter === undefined) return true;
  if (!share) return false;
  if (filter !== REMAINDER) return share.lenses.has(filter);
  return share.total ? share.left > 0 : !share.lenses.size;
}

export const markKeys = (marks: ViewedMark[]): Set<string> => new Set(marks.map((mark) => hunkKey(mark.path, mark.hunk)));

export const hunkViewed = (viewed: Set<string>, path: string, hunk: string): boolean =>
  viewed.has(hunkKey(path, hunk)) || viewed.has(hunkKey(path));

export const fileViewed = (viewed: Set<string>, file: FileDiff): boolean =>
  viewed.has(hunkKey(file.path)) || (file.hunks.length > 0 && file.hunks.every((hunk) => viewed.has(hunkKey(file.path, hunk.id))));

/** The marks to send when a whole file is ticked or unticked. */
export function fileMarks(file: FileDiff, viewed: boolean): ViewedMark[] {
  const hunks = file.hunks.map((hunk) => ({path: file.path, hunk: hunk.id}));
  if (!hunks.length) return [{path: file.path}];
  return viewed ? hunks : [{path: file.path}, ...hunks];
}

/** The marks to send for some of a file's hunks; unticking also lifts a whole-file mark over them. */
export function hunkMarks(path: string, hunks: string[], viewed: boolean): ViewedMark[] {
  const marks: ViewedMark[] = hunks.map((hunk) => ({path, hunk}));
  return viewed ? marks : [{path}, ...marks];
}

export function viewedLines(raw: RawComparison, account: Account, viewed: Set<string>): number {
  let lines = 0;
  for (const file of raw.files) {
    for (const hunk of file.hunks) {
      if (hunkViewed(viewed, file.path, hunk.id)) lines += account.shares.get(hunkKey(file.path, hunk.id))!.total;
    }
  }
  return lines;
}
