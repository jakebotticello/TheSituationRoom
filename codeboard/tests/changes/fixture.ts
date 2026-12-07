// A two-file commit review: one modified Python file with a long addition, and one binary file.
import type {Lens, RawComparison, Rev, StructuralComparison, VersionRecord} from "../../src/contracts/types.ts";

export const base: Rev = {repo: "demo", commit: "a".repeat(40)};
export const head: Rev = {repo: "demo", commit: "b".repeat(40)};
const earlier: Rev = {repo: "demo", commit: "c".repeat(40)};
const range = {path: "app/main.py", side: "head" as const};

export const lenses: Lens[] = [
  {id: "values", title: "Values", paths: [], ranges: [{...range, startLine: 2, endLine: 3, pin: head}]},
  {id: "art", title: "Art", paths: ["assets"], ranges: []},
  {id: "old", title: "Old", paths: [], ranges: [{...range, startLine: 1, endLine: 4, pin: earlier}]},
];

export const record: VersionRecord = {
  boardId: "board-1", version: 2, previousVersion: 1, actor: {kind: "human", id: "jake"}, at: "2026-12-04T09:00:00Z", event: "room:1",
  document: {
    schema: 1, id: "board-1", project: {arc: "HARNESS_demo", repo: "demo"}, title: "Review",
    target: {kind: "commits", base: base.commit!, head: head.commit!}, pins: {base, head}, blocks: [], lenses,
  },
};

export const raw: RawComparison = {
  base, head, truncated: false,
  files: [
    {path: "app/main.py", status: "modified", binary: false, tooLarge: false, hunks: [
      {id: "h1", oldStart: 1, oldLines: 3, newStart: 1, newLines: 4, lines: [" import os", "-x = 1", "-y = 2", "+x = 10", "+y = 20", "+z = 30"]},
    ]},
    {path: "assets/logo.png", status: "added", binary: true, tooLarge: false, hunks: []},
  ],
};

export const structure: StructuralComparison = {
  base, head, truncated: false,
  files: [
    {path: "app/main.py", mode: "structural", language: "python", hunks: ["h1"], units: [
      {id: "app/main.py#run", kind: "function", name: "run", change: "added", hunks: ["h1"],
        head: {...range, startLine: 2, endLine: 4, pin: head}, summary: {label: "structural summary", text: "sets three values"}},
    ]},
    {path: "assets/logo.png", mode: "raw", units: [], hunks: [], reason: "binary file"},
  ],
  groups: [{id: "g1", label: "app", unitIds: ["app/main.py#run"]}],
};
