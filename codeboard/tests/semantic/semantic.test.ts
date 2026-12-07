// The semantic worker end to end: real grammars, real child process. Run: node codeboard/tests/semantic/semantic.test.ts
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const here = (path: string): string => fileURLToPath(new URL(path, import.meta.url));
const WORKER = here("../../src/semantic/worker.ts");
// a worktree without its own install reads the shell worktree's packages (lead2 1301912, tests only)
const MODULES = [process.env.CODEBOARD_NODE_MODULES, here("../../node_modules"),
  here("../../../../p52-shell/codeboard/node_modules")].find((path) => path && existsSync(`${path}/web-tree-sitter`));

const PINS = { base: { repo: "demo", commit: "a".repeat(40) }, head: { repo: "demo", commit: "b".repeat(40) } };

/** Zero-context hunks between two texts, as git -U0 would number them. */
function hunks(base: string | null, head: string | null, stem = "h") {
  const a = base === null ? [] : base.replace(/\n$/, "").split("\n");
  const b = head === null ? [] : head.replace(/\n$/, "").split("\n");
  const same = Array.from({ length: a.length + 1 }, () => new Array<number>(b.length + 1).fill(0));
  for (let i = a.length - 1; i >= 0; i -= 1) {
    for (let j = b.length - 1; j >= 0; j -= 1) {
      same[i][j] = a[i] === b[j] ? same[i + 1][j + 1] + 1 : Math.max(same[i + 1][j], same[i][j + 1]);
    }
  }
  const out: Array<{ id: string; oldStart: number; oldLines: number; newStart: number; newLines: number; lines: string[] }> = [];
  let i = 0;
  let j = 0;
  let open: (typeof out)[number] | undefined;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) {
      open = undefined;
      i += 1;
      j += 1;
      continue;
    }
    if (!open) out.push(open = { id: `${stem}${out.length + 1}`, oldStart: i + 1, oldLines: 0, newStart: j + 1, newLines: 0, lines: [] });
    if (j >= b.length || (i < a.length && same[i + 1][j] >= same[i][j + 1])) {
      open.lines.push(`-${a[i++]}`);
      open.oldLines += 1;
    } else {
      open.lines.push(`+${b[j++]}`);
      open.newLines += 1;
    }
  }
  return out;
}

function ask(request: object): any[] {
  assert.ok(MODULES, "no node_modules with web-tree-sitter");
  const done = spawnSync(process.execPath, [WORKER],
    { input: JSON.stringify({ budgetMs: 30000, modules: MODULES, ...request }), encoding: "utf8", timeout: 60000 });
  assert.equal(done.status, 0, done.stderr);
  const lines = done.stdout.trim().split("\n").map((line) => JSON.parse(line));
  assert.equal(lines.at(-1).type, "done");
  return lines.slice(0, -1);
}

type Pair = [path: string, language: string, base: string | null, head: string | null];

function compare(...files: Pair[]) {
  const lines = ask({ op: "compare", pins: PINS, files: files.map(([path, language, baseText, headText], n) =>
    ({ path, language, baseText, headText, hunks: hunks(baseText, headText, `f${n}h`) })) });
  return { files: new Map<string, any>(lines.filter((line) => line.type === "file").map((line) => [line.path, line])),
    moved: lines.filter((line) => line.type === "moved") };
}

const flat = (units: any[]): any[] => units.flatMap((unit) => [unit, ...flat(unit.children ?? [])]);
const byName = (file: any, name: string): any => flat(file.units).find((unit) => unit.name === name);

const pyDef = (name: string, word: string) =>
  `def ${name}(value):\n    total = value + len("${word}")\n    print(total)\n    return total\n`;

test("python: a function moved within its file is moved, with both references and its hunks", () => {
  const base = [pyDef("first", "a"), pyDef("second", "bb"), pyDef("third", "ccc")].join("\n\n");
  const head = [pyDef("third", "ccc"), pyDef("first", "a"), pyDef("second", "bb")].join("\n\n");
  const file = compare(["a.py", "python", base, head]).files.get("a.py");
  assert.equal(file.mode, "structural");
  const moved = byName(file, "third");
  assert.equal(moved.change, "moved");
  assert.equal(moved.head.startLine, 1);
  assert.equal(moved.base.startLine, base.split("\n").indexOf("def third(value):") + 1);
  assert.ok(moved.hunks.length >= 1);
  assert.deepEqual(moved.calls, ["len", "print"]);
  for (const unit of file.units) assert.ok(unit.change === "moved" || unit.hunks.length, `${unit.name} is noise`);
});

test("typescript: a moved function, a changed method and its calls", () => {
  const helper = "export function helper(items: string[]): number {\n  const seen = new Set(items);\n  return seen.size;\n}\n";
  const store = (word: string) => `export class Store {\n  save(key: string): void {\n    this.log(${word});\n    write(key);\n  }\n}\n`;
  const file = compare(["s.ts", "typescript", `${store("1")}\n${helper}`, `${helper}\n${store("2")}`]).files.get("s.ts");
  assert.equal(byName(file, "Store").change, "changed");
  const save = byName(file, "save");
  assert.equal(save.change, "changed");
  assert.deepEqual(save.calls, ["log", "write"]);
  assert.ok(["moved", "unchanged"].includes(byName(file, "helper")?.change ?? "unchanged"));
});

test("javascript: a function moved to another file is moved at both ends", () => {
  const carried = "function carried(list) {\n  return list.map((item) => item.id).filter(Boolean);\n}\n";
  const result = compare(["from.js", "javascript", `const a = 1;\n\n${carried}`, "const a = 1;\n"],
    ["to.mjs", "javascript", "const b = 2;\n", `const b = 2;\n\n${carried}`]);
  for (const path of ["from.js", "to.mjs"]) {
    const unit = byName(result.files.get(path), "carried");
    const patch = result.moved.find((line) => line.path === path && line.id === unit.id);
    assert.ok(patch, path);
    assert.equal(patch.base.path, "from.js");
    assert.equal(patch.head.path, "to.mjs");
  }
});

test("changed lines outside every definition are a labeled unit of their own", () => {
  const body = pyDef("same", "a");
  const file = compare(["m.py", "python", `import os\n\n\n${body}`, `import sys\n\n\n${body}`]).files.get("m.py");
  assert.deepEqual(file.units.map((unit: any) => [unit.kind, unit.change, unit.head.startLine, unit.hunks]),
    [["other", "changed", 1, ["f0h1"]]]);
});

test("a large added function carries a labeled structural summary over its exact lines", () => {
  const steps = Array.from({ length: 45 }, (_, n) => `    value_${n} = ${n}`).join("\n");
  const head = `def long_one(rows):\n    for row in rows:\n        if row:\n            handle(row)\n${steps}\n    return rows\n`;
  const file = compare(["l.py", "python", null, head]).files.get("l.py");
  const unit = byName(file, "long_one");
  assert.equal(unit.change, "added");
  assert.deepEqual([unit.head.startLine, unit.head.endLine], [1, head.trimEnd().split("\n").length]);
  assert.equal(unit.summary.label, "structural summary");
  assert.equal(unit.summary.text, "for row in rows:\n  if row:\n    handle(row)\nreturn rows");
});

test("malformed and unsupported syntax stay raw", () => {
  const result = compare(["bad.py", "python", "x = 1\n", "def (:\n"], ["x.zz", "cobol", "a\n", "b\n"]);
  assert.deepEqual([result.files.get("bad.py").mode, result.files.get("bad.py").reason], ["raw", "syntax error"]);
  assert.deepEqual([result.files.get("x.zz").mode, result.files.get("x.zz").reason], ["raw", "unsupported language"]);
});

test("every declared parser runs and the index gives units, calls and imports", () => {
  const sources: Array<[string, string, string]> = [
    ["a.py", "python", "from pkg import thing\nclass A:\n    def go(self):\n        thing()\n"],
    ["a.js", "javascript", "import x from './x.js';\nexport const go = () => x();\n"],
    ["a.mjs", "javascript", "const y = require('y');\nfunction go() { y.run(); }\n"],
    ["a.ts", "typescript", "interface Shape { n: number }\nexport function go(s: Shape) { return s.n; }\n"],
    ["a.tsx", "tsx", "export const View = () => <div>{label()}</div>;\n"],
    ["a.json", "json", "{\n  \"scripts\": { \"build\": \"x\" }\n}\n"],
    ["a.html", "html", "<html><body><div id=\"app\"></div><script src=\"./a.js\"></script></body></html>\n"],
    ["a.css", "css", "@import 'b.css';\n.card { color: red; }\n@media print { .card { color: black; } }\n"],
  ];
  const answers = new Map<string, any>(ask({ op: "index", files: sources.map(([path, language, text]) => ({ path, language, text })) })
    .map((line) => [line.path, line]));
  const names = (path: string): string[] => flat(answers.get(path).units.map(function nest(unit: any): any {
    return { ...unit, children: unit.children.map(nest) };
  })).map((unit) => unit.name);
  for (const [path] of sources) assert.equal(answers.get(path).status, "ok", `${path} ${answers.get(path).reason}`);
  assert.deepEqual(names("a.py"), ["A", "go"]);
  assert.deepEqual(names("a.js"), ["go"]);
  assert.deepEqual(names("a.mjs"), ["go"]);
  assert.deepEqual(names("a.ts"), ["Shape", "go"]);
  assert.deepEqual(names("a.tsx"), ["View"]);
  assert.deepEqual(names("a.json"), ["scripts", "build"]);
  assert.deepEqual(names("a.html"), ["body", "div#app", "script"]);
  assert.deepEqual(names("a.css"), [".card", "@media print", ".card"]);
  assert.deepEqual(answers.get("a.py").imports, [{ spec: "pkg", names: ["thing"], line: 1 }]);
  assert.deepEqual(answers.get("a.js").imports.map((item: any) => item.spec), ["./x.js"]);
  assert.deepEqual(answers.get("a.mjs").imports.map((item: any) => item.spec), ["y"]);
  assert.deepEqual(answers.get("a.html").imports.map((item: any) => item.spec), ["./a.js"]);
  assert.deepEqual(answers.get("a.css").imports.map((item: any) => item.spec), ["b.css"]);
  assert.deepEqual(answers.get("a.py").units[0].children[0].calls, ["thing"]);
});

test("a spent budget answers every file raw", () => {
  const lines = ask({ op: "compare", pins: PINS, budgetMs: -1, files:
    [{ path: "a.py", language: "python", baseText: "a = 1\n", headText: "a = 2\n", hunks: hunks("a = 1\n", "a = 2\n") }] });
  assert.deepEqual(lines, [{ type: "file", path: "a.py", mode: "raw", reason: "time budget" }]);
});
