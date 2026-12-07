// The grammar loader. A built worker has its .wasm files beside it; a source run reads web-tree-sitter and the grammars
// from a node_modules directory (the package's own, or the one the caller names).
import { existsSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { type Def, definitions, type Import, imports, type Language } from "./extract.ts";

export const GRAMMARS: Record<Language, string> = {
  python: "tree-sitter-python/tree-sitter-python.wasm",
  javascript: "tree-sitter-javascript/tree-sitter-javascript.wasm",
  typescript: "tree-sitter-typescript/tree-sitter-typescript.wasm",
  tsx: "tree-sitter-typescript/tree-sitter-tsx.wasm",
  json: "tree-sitter-json/tree-sitter-json.wasm",
  html: "tree-sitter-html/tree-sitter-html.wasm",
  css: "tree-sitter-css/tree-sitter-css.wasm",
};

export type Parsed = { ok: true; defs: Def[]; imports: Import[] } | { ok: false; reason: string };

export type Parse = (language: string, text: string, deadline: number) => Promise<Parsed>;

export async function loadParser(modules?: string): Promise<Parse> {
  const root = modules ?? fileURLToPath(new URL("../../node_modules", import.meta.url));
  const wasm = (path: string): string => {
    const beside = fileURLToPath(new URL(`./${path.slice(path.lastIndexOf("/") + 1)}`, import.meta.url));
    return existsSync(beside) ? beside : join(root, path);
  };
  // the literal specifier is what a build bundles; a named directory is for source runs outside the package
  const { Parser, Language: Grammar } = (modules
    ? await import(pathToFileURL(join(modules, "web-tree-sitter", "web-tree-sitter.js")).href)
    : await import("web-tree-sitter")) as typeof import("web-tree-sitter");
  await Parser.init({ locateFile: () => wasm("web-tree-sitter/web-tree-sitter.wasm") });
  const parser = new Parser();
  const loaded = new Map<string, InstanceType<typeof Grammar>>();
  return async (language, text, deadline) => {
    if (!Object.hasOwn(GRAMMARS, language)) return { ok: false, reason: "unsupported language" };
    const id = language as Language;
    let grammar = loaded.get(id);
    if (!grammar) {
      grammar = await Grammar.load(wasm(GRAMMARS[id]));
      loaded.set(id, grammar);
    }
    parser.setLanguage(grammar);
    const tree = parser.parse(text, null, { progressCallback: () => Date.now() > deadline });
    if (!tree) {
      parser.reset();
      return { ok: false, reason: "time budget" };
    }
    try {
      if (tree.rootNode.hasError) return { ok: false, reason: "syntax error" };
      return { ok: true, defs: definitions(tree.rootNode, id), imports: imports(tree.rootNode, id) };
    } finally {
      tree.delete();
    }
  };
}
