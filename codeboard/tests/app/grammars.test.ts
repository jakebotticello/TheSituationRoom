// @vitest-environment node
// The pinned grammar .wasm files must load in the pinned web-tree-sitter: a pin change that breaks that fails here.
import {readFileSync} from "node:fs";
import {beforeAll, describe, expect, it} from "vitest";
import {Language, Parser} from "web-tree-sitter";

const CASES: [file: string, root: string, source: string][] = [
  ["tree-sitter-python/tree-sitter-python.wasm", "module", "def f(a):\n    return a\n"],
  ["tree-sitter-javascript/tree-sitter-javascript.wasm", "program", "export const f = (a) => a;\n"],
  ["tree-sitter-typescript/tree-sitter-typescript.wasm", "program", "const f = (a: number): number => a;\n"],
  ["tree-sitter-typescript/tree-sitter-tsx.wasm", "program", "const x = <div a=\"1\">hi</div>;\n"],
  ["tree-sitter-json/tree-sitter-json.wasm", "document", "{\"a\": [1, true]}\n"],
  ["tree-sitter-html/tree-sitter-html.wasm", "document", "<p class=\"a\">hi</p>\n"],
  ["tree-sitter-css/tree-sitter-css.wasm", "stylesheet", ".a { color: red; }\n"],
];

describe("pinned grammars", () => {
  beforeAll(() => Parser.init());

  it.each(CASES)("%s loads and parses", async (file, root, source) => {
    const language = await Language.load(readFileSync(new URL(`../../node_modules/${file}`, import.meta.url)));
    const parser = new Parser();
    parser.setLanguage(language);
    const tree = parser.parse(source)!;
    expect(tree.rootNode.type).toBe(root);
    expect(tree.rootNode.hasError).toBe(false);
    tree.delete();
    parser.delete();
  });
});
