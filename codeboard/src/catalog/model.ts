// What the catalog lists, and the words and requests it makes. No React and no bridge.
import type {AnchorCheck, BoardDocument, BoardSummary, Id, Pins, Target, TargetRequest} from "../contracts/types.ts";
import {describeTarget} from "../app/describe.ts";

export type View = "live" | "unread" | "trash";

export interface Family {
  board: BoardSummary;
  children: BoardSummary[];
}

/** The boards of one view whose title matches, in the room's order (newest first). A plan child sits under its parent
 *  when both are listed, and stands alone when its parent is not. */
export function families(boards: BoardSummary[], view: View, query: string): Family[] {
  const wanted = query.trim().toLocaleLowerCase();
  const shown = boards.filter((board) => board.trashed === (view === "trash") && (view !== "unread" || board.unread)
    && board.title.toLocaleLowerCase().includes(wanted));
  const listed = new Set(shown.map((board) => board.id));
  const nested = (board: BoardSummary) => !!board.relations.parent && listed.has(board.relations.parent);
  return shown.filter((board) => !nested(board))
    .map((board) => ({board, children: shown.filter((child) => child.relations.parent === board.id)}));
}

export const titleOf = (boards: BoardSummary[], id: Id): string => boards.find((board) => board.id === id)?.title ?? id;

export interface TargetFields {
  kind: Target["kind"];
  base: string;
  head: string;
  number: string;
  worktree: string;
  untracked: string;                                       // one path per line
}

export const EMPTY_TARGET: TargetFields = {kind: "commits", base: "", head: "HEAD", number: "", worktree: "", untracked: ""};

/** The request as typed. A blank optional field is left out; the room judges the rest and refuses by name. */
export function targetRequest(fields: TargetFields): TargetRequest {
  const {kind} = fields;
  const base = fields.base.trim(), worktree = fields.worktree.trim();
  if (kind === "plan") return {kind};
  if (kind === "pr") return {kind, number: Number(fields.number)};
  if (kind === "commits") return {kind, head: fields.head.trim(), ...(base ? {base} : {})};
  const includeUntracked = fields.untracked.split("\n").map((line) => line.trim()).filter(Boolean);
  return {kind, ...(worktree ? {worktree} : {}), ...(includeUntracked.length ? {includeUntracked} : {})};
}

export function newDocument(arc: string, target: Target, pins: Pins, title: string, id: Id): BoardDocument {
  const repo = (pins.head ?? pins.base)?.repo;
  if (!repo) throw new Error("the target names no repository");
  const named = title.trim() || (target.kind === "plan" ? "New plan" : describeTarget(target));
  return {schema: 1, id, project: {arc, repo}, title: named, target, pins, blocks: [], lenses: []};
}

const lines = (ref: AnchorCheck["ref"]) => `${ref.startLine}-${ref.endLine}`;

/** One row of a retarget report. */
export function describeCheck(check: AnchorCheck): string {
  const moved = check.suggested ? `, now at ${lines(check.suggested)}` : "";
  return `${check.ref.path}:${lines(check.ref)} (${check.ref.side}, block ${check.owner}): ${check.status}${moved}`;
}
