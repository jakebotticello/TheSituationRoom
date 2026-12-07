// The semantic child process: one JSON request on stdin, one JSON line per answer on stdout, then it exits. A caller that
// stops waiting keeps every line already written, and the worker stops itself at its own budget.
//
//   {"op":"compare","budgetMs":N,"pins":{base,head},"files":[{path,oldPath?,language,hunks,baseText|null,headText|null}]}
//       {"type":"file","path",mode:"structural",units} | {"type":"file","path",mode:"raw",reason}
//       {"type":"moved","path","id","base","head"}                     after the files
//   {"op":"index","budgetMs":N,"files":[{path,language,text}]}
//       {"type":"index","path",status:"ok",units,imports} | {"type":"index","path",status:"raw",reason}
//   both end with {"type":"done"}. "modules" names a node_modules directory for a source run outside the package.
import type { CodeUnit, Hunk, Rev } from "../contracts/types.ts";
import { compareFile, crossMoves, type Loose } from "./compare.ts";
import type { Def } from "./extract.ts";
import { loadParser, type Parse } from "./parse.ts";

interface CompareFile {
  path: string; oldPath?: string; language: string; hunks: Hunk[]; baseText: string | null; headText: string | null;
}
interface IndexFile { path: string; language: string; text: string }

type Request =
  | { op: "compare"; budgetMs: number; modules?: string; summaryLines?: number; pins: { base: Rev; head: Rev };
      files: CompareFile[] }
  | { op: "index"; budgetMs: number; modules?: string; files: IndexFile[] };

interface Outline { kind: CodeUnit["kind"]; name: string; startLine: number; endLine: number; calls: string[];
  children: Outline[] }

type Emit = (line: object) => void;

const reasonFor = (error: unknown): string =>
  error instanceof RangeError ? "too deeply nested to analyze" : "the parser failed";

const symbols = (defs: Def[]): Outline[] => defs.map((def) =>
  ({ kind: def.kind, name: def.name, startLine: def.start, endLine: def.end, calls: def.calls, children: symbols(def.children) }));

async function compare(request: Extract<Request, { op: "compare" }>, parse: Parse, deadline: number, emit: Emit) {
  const loose: Loose[] = [];
  for (const file of request.files) {
    const raw = (reason: string) => emit({ type: "file", path: file.path, mode: "raw", reason });
    if (Date.now() > deadline) {
      raw("time budget");
      continue;
    }
    try {
      const sides: Def[][] = [];
      let refused: string | undefined;
      for (const text of [file.baseText, file.headText]) {
        const parsed = text === null ? undefined : await parse(file.language, text, deadline);
        if (parsed && !parsed.ok) refused ??= parsed.reason;
        sides.push(parsed?.ok ? parsed.defs : []);
      }
      if (refused) {
        raw(refused);
        continue;
      }
      const result = compareFile({ path: file.path, oldPath: file.oldPath, pins: request.pins, hunks: file.hunks,
        base: sides[0], head: sides[1], summaryLines: request.summaryLines });
      loose.push(...result.loose);
      emit({ type: "file", path: file.path, mode: "structural", units: result.units });
    } catch (error) {
      raw(reasonFor(error));
    }
  }
  for (const moved of crossMoves(loose)) emit({ type: "moved", ...moved });
}

async function index(request: Extract<Request, { op: "index" }>, parse: Parse, deadline: number, emit: Emit) {
  for (const file of request.files) {
    const raw = (reason: string) => emit({ type: "index", path: file.path, status: "raw", reason });
    if (Date.now() > deadline) {
      raw("time budget");
      continue;
    }
    try {
      const parsed = await parse(file.language, file.text, deadline);
      if (parsed.ok) emit({ type: "index", path: file.path, status: "ok", units: symbols(parsed.defs), imports: parsed.imports });
      else raw(parsed.reason);
    } catch (error) {
      raw(reasonFor(error));
    }
  }
}

async function main(): Promise<void> {
  const chunks: Buffer[] = [];
  for await (const chunk of process.stdin) chunks.push(chunk as Buffer);
  const request = JSON.parse(Buffer.concat(chunks).toString("utf8")) as Request;
  const emit: Emit = (line) => process.stdout.write(`${JSON.stringify(line)}\n`);
  const deadline = Date.now() + request.budgetMs;
  const parse = await loadParser(request.modules);
  if (request.op === "compare") await compare(request, parse, deadline, emit);
  else if (request.op === "index") await index(request, parse, deadline, emit);
  else throw new Error("unknown op");
  emit({ type: "done" });
}

main().catch((error) => {
  process.stderr.write(`${error instanceof Error ? error.message : error}\n`);
  process.exitCode = 1;
});
