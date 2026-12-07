// What a parsed tree declares: the definitions (functions, classes, sections), their structure hash, calls, outline and
// imports. Source is read, never run. Plain erasable TypeScript, so Node runs it as it stands.
import { createHash } from "node:crypto";
import type { Node } from "web-tree-sitter";
import type { CodeUnit } from "../contracts/types.ts";

export type Language = "python" | "javascript" | "typescript" | "tsx" | "json" | "html" | "css";

export interface Def {
  kind: CodeUnit["kind"];
  name: string;
  qual: string;                                            // unique in its file: parents joined by ".", repeats "~2"
  start: number;                                           // 1-based, inclusive
  end: number;
  shape: string;                                           // structure and tokens, without comments or its own name
  size: number;                                            // leaf tokens
  calls: string[];
  outline: string[];
  children: Def[];
}

export interface Import { spec: string; names: string[]; line: number }

interface Seen { kind: Def["kind"]; name: string; nameId?: number; body: Node; inner?: Node | null }

const CALL_LIMIT = 50;
const OUTLINE_LIMIT = 60;
const SECTION_TAGS = new Set(["head", "body", "script", "style", "main", "nav", "section", "header", "footer", "article",
  "aside", "template"]);
const FUNCTIONS = new Set(["arrow_function", "function_expression", "generator_function"]);

const clip = (text: string, limit: number): string => {
  const flat = text.replace(/\s+/g, " ").trim();
  return flat.length > limit ? `${flat.slice(0, limit)}…` : flat;
};
const firstLine = (node: Node): string => clip(node.text.split("\n", 1)[0], 100);
const named = (node: Node): Node[] => node.namedChildren.filter((child): child is Node => child !== null);
const child = (node: Node, type: string): Node | undefined => named(node).find((item) => item.type === type);
const bare = (text: string): string => text.replace(/^["'`]|["'`]$/g, "");
export const startLine = (node: Node): number => node.startPosition.row + 1;
export const endLine = (node: Node): number =>
  node.endPosition.column === 0 && node.endPosition.row > node.startPosition.row ? node.endPosition.row : node.endPosition.row + 1;

function titled(kind: Def["kind"], node: Node, field: string, inner?: Node | null): Seen | null {
  const name = node.childForFieldName(field);
  return name ? { kind, name: clip(name.text, 120), nameId: name.id, body: node, inner } : null;
}

function python(node: Node): Seen | null {
  if (node.type === "decorated_definition") {
    const target = node.childForFieldName("definition");
    const seen = target && python(target);
    return seen ? { ...seen, body: node } : null;
  }
  if (node.type === "function_definition") return titled("function", node, "name");
  if (node.type === "class_definition") return titled("class", node, "name", node.childForFieldName("body"));
  return null;
}

function valued(node: Node, name: Node | null, value: Node | null): Seen | null {
  if (!name || !value) return null;
  const isClass = value.type === "class";
  if (!isClass && !FUNCTIONS.has(value.type)) return null;
  return { kind: isClass ? "class" : "function", name: clip(name.text, 120), nameId: name.id, body: node,
    inner: isClass ? value.childForFieldName("body") : undefined };
}

function script(node: Node): Seen | null {
  switch (node.type) {
    case "export_statement": {
      const target = node.childForFieldName("declaration") ?? node.childForFieldName("value");
      if (!target) return null;
      const seen = script(target);
      if (seen) return { ...seen, body: node };
      if (target.type !== "class" && !FUNCTIONS.has(target.type)) return null;
      return { kind: target.type === "class" ? "class" : "function", name: "default", body: node,
        inner: target.type === "class" ? target.childForFieldName("body") : undefined };
    }
    case "function_declaration":
    case "generator_function_declaration":
    case "method_definition":
      return titled("function", node, "name");
    case "class_declaration":
    case "abstract_class_declaration":
      return titled("class", node, "name", node.childForFieldName("body"));
    case "interface_declaration":
    case "enum_declaration":
    case "type_alias_declaration":
      return titled("class", node, "name");
    case "field_definition":
      return valued(node, node.childForFieldName("property"), node.childForFieldName("value"));
    case "public_field_definition":
    case "variable_declarator":
      return valued(node, node.childForFieldName("name"), node.childForFieldName("value"));
    case "pair":
      return valued(node, node.childForFieldName("key"), node.childForFieldName("value"));
    case "assignment_expression":
      return valued(node, node.childForFieldName("left"), node.childForFieldName("right"));
    case "lexical_declaration":
    case "variable_declaration": {
      const only = named(node).filter((item) => item.type === "variable_declarator");
      const seen = only.length === 1 ? script(only[0]) : null;
      return seen ? { ...seen, body: node } : null;
    }
    default:
      return null;
  }
}

function json(node: Node, depth: number): Seen | null {
  if (node.type !== "pair") return null;
  const key = node.childForFieldName("key");
  const value = node.childForFieldName("value");
  if (!key) return null;
  return { kind: "section", name: clip(bare(key.text), 120), nameId: key.id, body: node,
    inner: depth === 0 && value?.type === "object" ? value : undefined };
}

function attributes(element: Node): { tag: string; values: Map<string, string> } {
  const open = child(element, "start_tag") ?? child(element, "self_closing_tag");
  const values = new Map<string, string>();
  if (!open) return { tag: "", values };
  for (const item of named(open).filter((part) => part.type === "attribute")) {
    const [key, value] = named(item);
    if (key) values.set(key.text.toLowerCase(), value ? bare(value.text) : "");
  }
  return { tag: child(open, "tag_name")?.text.toLowerCase() ?? "", values };
}

function html(node: Node): Seen | null {
  if (!["element", "script_element", "style_element"].includes(node.type)) return null;
  const { tag, values } = attributes(node);
  const id = values.get("id");
  if (!id && !SECTION_TAGS.has(tag)) return null;
  return { kind: "section", name: clip(id ? `${tag}#${id}` : tag, 120), body: node, inner: node };
}

function css(node: Node): Seen | null {
  if (node.type === "rule_set") {
    const selectors = child(node, "selectors");
    return selectors ? { kind: "section", name: clip(selectors.text, 120), body: node } : null;
  }
  if (!["media_statement", "supports_statement", "keyframes_statement", "at_rule"].includes(node.type)) return null;
  const inner = node.type === "keyframes_statement" ? undefined : child(node, "block");
  return { kind: "section", name: clip(node.text.split("{", 1)[0], 120), body: node, inner };
}

const RECOGNIZE: Record<Language, (node: Node, depth: number) => Seen | null> =
  { python, javascript: script, typescript: script, tsx: script, json, html, css };

function shapeOf(node: Node, skip: number | undefined): { shape: string; size: number } {
  const hash = createHash("sha1");
  let size = 0;
  const walk = (item: Node): void => {
    if (item.id === skip || item.type.includes("comment")) return;
    if (item.childCount === 0) {
      size += 1;
      hash.update(`${item.type}\0${item.text}\0`);
      return;
    }
    hash.update(`(${item.type}\0`);
    for (const part of item.children) if (part) walk(part);
    hash.update(")");
  };
  walk(node);
  return { shape: hash.digest("hex"), size };
}

function callee(node: Node): string | undefined {
  const target = node.childForFieldName(node.type === "new_expression" ? "constructor" : "function");
  if (!target) return undefined;
  if (target.type === "identifier") return target.text;
  if (target.type === "attribute") return target.childForFieldName("attribute")?.text;
  if (target.type === "member_expression") return target.childForFieldName("property")?.text;
  return undefined;
}

function callsIn(node: Node): string[] {
  const found = new Set<string>();
  for (const item of node.descendantsOfType(["call", "call_expression", "new_expression"])) {
    const name = item && callee(item);
    if (name && found.size < CALL_LIMIT) found.add(clip(name, 80));
  }
  return [...found];
}

const FLOW = new Set(["if_statement", "elif_clause", "else_clause", "for_statement", "for_in_statement", "while_statement",
  "do_statement", "switch_statement", "switch_case", "switch_default", "try_statement", "except_clause", "catch_clause",
  "finally_clause", "with_statement", "match_statement", "case_clause", "function_definition", "class_definition",
  "function_declaration", "class_declaration", "method_definition"]);
const ACTS = new Set(["return_statement", "raise_statement", "throw_statement"]);
const MAY_CALL = new Set(["expression_statement", "lexical_declaration", "variable_declaration"]);

/** The control flow, exits and calls of a definition, one source line each, indented by nesting. */
function outlineOf(node: Node): string[] {
  const lines: string[] = [];
  let more = 0;
  const walk = (item: Node, depth: number): void => {
    for (const part of named(item)) {
      const flow = FLOW.has(part.type);
      const act = ACTS.has(part.type) ||
        (MAY_CALL.has(part.type) && part.descendantsOfType(["call", "call_expression", "new_expression", "await"]).length > 0);
      if (flow || act) {
        if (lines.length < OUTLINE_LIMIT) lines.push(`${"  ".repeat(depth)}${firstLine(part)}`);
        else more += 1;
      }
      if (!act) walk(part, flow ? depth + 1 : depth);
    }
  };
  // the definition's own header is the unit's name, so the walk starts inside it
  let inside = node;
  while (inside.type === "decorated_definition" || inside.type === "export_statement") {
    const next = inside.childForFieldName("definition") ?? inside.childForFieldName("declaration") ?? inside.childForFieldName("value");
    if (!next) break;
    inside = next;
  }
  walk(inside, 0);
  if (more) lines.push(`… ${more} more`);
  return lines;
}

export function definitions(root: Node, language: Language): Def[] {
  const recognize = RECOGNIZE[language];
  const used = new Map<string, number>();
  const walk = (node: Node, prefix: string, depth: number): Def[] => {
    const out: Def[] = [];
    for (const item of named(node)) {
      const seen = recognize(item, depth);
      if (!seen) {
        out.push(...walk(item, prefix, depth));
        continue;
      }
      const stem = prefix + seen.name;
      const times = (used.get(stem) ?? 0) + 1;
      used.set(stem, times);
      const qual = times === 1 ? stem : `${stem}~${times}`;
      const callable = seen.kind === "function";
      out.push({ kind: seen.kind, name: seen.name, qual, start: startLine(seen.body), end: endLine(seen.body),
        ...shapeOf(seen.body, seen.nameId), calls: callable ? callsIn(seen.body) : [],
        outline: callable ? outlineOf(seen.body) : [],
        children: seen.inner ? walk(seen.inner, `${qual}.`, depth + 1) : [] });
    }
    return out;
  };
  return walk(root, "", 0);
}

export function imports(root: Node, language: Language): Import[] {
  const out: Import[] = [];
  const add = (spec: string, node: Node, names: string[] = []): void => {
    if (spec) out.push({ spec: clip(spec, 300), names, line: startLine(node) });
  };
  const all = (types: string[]): Node[] => root.descendantsOfType(types).filter((node): node is Node => node !== null);
  const plain = (node: Node): string => (node.type === "aliased_import" ? node.childForFieldName("name")?.text ?? "" : node.text);
  if (language === "python") {
    for (const node of all(["import_statement", "import_from_statement"])) {
      const from = node.childForFieldName("module_name");
      const names = node.childrenForFieldName("name").filter((item): item is Node => item !== null).map(plain);
      if (from) add(from.text, node, names);
      else for (const name of names) add(name, node);
    }
  } else if (language === "javascript" || language === "typescript" || language === "tsx") {
    for (const node of all(["import_statement", "export_statement", "call_expression"])) {
      if (node.type !== "call_expression") {
        const source = node.childForFieldName("source");
        if (source) add(bare(source.text), node);
        continue;
      }
      const target = node.childForFieldName("function");
      if (target?.type !== "import" && target?.text !== "require") continue;
      const list = node.childForFieldName("arguments");
      const first = list ? named(list)[0] : undefined;
      if (first?.type === "string") add(bare(first.text), node);
    }
  } else if (language === "html") {
    for (const node of all(["element", "script_element", "style_element"])) {
      const { tag, values } = attributes(node);
      add((tag === "script" ? values.get("src") : tag === "link" ? values.get("href") : "") ?? "", node);
    }
  } else if (language === "css") {
    for (const node of all(["import_statement"])) {
      const first = named(node)[0];
      if (first) add(bare(first.text.replace(/^url\(|\)$/g, "")), node);
    }
  }
  return out;
}
