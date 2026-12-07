// A markdown block's `text` is the only stored form: GFM. ProseMirror is a projection of it, parsed on the way in and
// serialized on the way out. Links `](cb:<anchorId>)` are ordinary links here, so they survive the round trip.
import {Schema, type Node} from "@tiptap/pm/model";
import {tableNodes} from "@tiptap/pm/tables";
import MarkdownIt from "markdown-it";
import {defaultMarkdownParser, defaultMarkdownSerializer, MarkdownParser, MarkdownSerializer, schema as commonmark} from "prosemirror-markdown";

const ALIGN = ["left", "center", "right"];

const tables = tableNodes({
  tableGroup: "block",
  cellContent: "inline*",
  cellAttributes: {
    align: {
      default: null,
      getFromDOM: (dom) => (ALIGN.includes(dom.style.textAlign) ? dom.style.textAlign : null),
      setDOMAttr: (value, attrs) => {
        if (value) attrs.style = `text-align: ${value}`;
      },
    },
  },
});

export const schema = new Schema({
  nodes: commonmark.spec.nodes
    .update("list_item", {
      ...commonmark.spec.nodes.get("list_item"),
      attrs: {checked: {default: null}},                   // null: not a task
      parseDOM: [{tag: "li", getAttrs: (dom: HTMLElement) => ({checked: dom.dataset.checked === undefined ? null : dom.dataset.checked === "true"})}],
      toDOM: (node: Node) => ["li", node.attrs.checked === null ? {} : {"data-checked": String(node.attrs.checked)}, 0],
    })
    .update("image", {
      ...commonmark.spec.nodes.get("image"),
      // Named, never fetched: a board must not load from the network. Stored images are `image` blocks.
      toDOM: (node: Node) => ["span", {class: "cb-md-image", title: node.attrs.src}, `[image: ${node.attrs.alt || node.attrs.src}]`],
    })
    .append(tables),
  marks: commonmark.spec.marks.addToEnd("strikethrough", {parseDOM: [{tag: "s"}, {tag: "del"}], toDOM: () => ["s", 0]}),
});

const tokenizer = new MarkdownIt("default", {html: false});

// "[ ] " or "[x] " opening a list item makes it a task. A marker alone on its line, directly over another block, is a
// task that opens with that block.
tokenizer.core.ruler.push("tasks", (state) => {
  const tokens = state.tokens;
  for (let i = 2; i < tokens.length; i++) {
    if (tokens[i].type !== "inline" || tokens[i - 1].type !== "paragraph_open" || tokens[i - 2].type !== "list_item_open") continue;
    const first = tokens[i].children?.[0];
    const task = first?.type === "text" ? /^\[([ xX])\](?:\s+|$)/.exec(first.content) : null;
    if (!task) continue;
    tokens[i - 2].attrSet("checked", String(task[1] !== " "));
    first!.content = first!.content.slice(task[0].length);
    const next = tokens[i + 2];
    if (tokens[i].content !== task[0] || next.type === "list_item_close" || next.type === "paragraph_open") continue;
    next.hidden = tokens[i - 1].hidden;                    // the list's tightness is read off its first block
    tokens.splice(i - 1, 3);
    i--;
  }
});

const cell = (name: string) => ({
  block: name,
  getAttrs: (token: {attrGet(key: string): unknown}) => ({align: /text-align:\s*(\w+)/.exec(String(token.attrGet("style") ?? ""))?.[1] ?? null}),
});

const parser = new MarkdownParser(schema, tokenizer, {
  ...defaultMarkdownParser.tokens,
  list_item: {
    block: "list_item",
    getAttrs: (token) => ({checked: token.attrGet("checked") === null ? null : token.attrGet("checked") === "true"}),
  },
  s: {mark: "strikethrough"},
  table: {block: "table"},
  thead: {ignore: true},
  tbody: {ignore: true},
  tr: {block: "table_row"},
  th: cell("table_header"),
  td: cell("table_cell"),
});

const RULE: Record<string, string> = {left: ":---", center: ":---:", right: "---:"};

const serializer: MarkdownSerializer = new MarkdownSerializer(
  {
    ...defaultMarkdownSerializer.nodes,
    bullet_list: (state, node) => state.renderList(node, "  ", () => "- "),
    list_item: (state, node) => {
      if (node.attrs.checked !== null) {
        const inText = node.firstChild!.type.name === "paragraph";
        state.write((node.attrs.checked ? "[x]" : "[ ]") + (inText ? " " : ""));
        if (!inText) state.ensureNewLine();                // any other block would be read as the marker line's text
      }
      state.renderContent(node);
    },
    table: (state, node) => {
      const lines: string[][] = [];
      node.forEach((row, _offset, index) => {
        lines.push(row.children.map(inline));
        if (index === 0) lines.push(row.children.map((held) => RULE[held.attrs.align] ?? "---"));
      });
      // One write per line: inside a quote or a list each needs its own prefix.
      lines.forEach((cells, index) => {
        if (index) state.ensureNewLine();
        state.write(`| ${cells.join(" | ")} |`);
      });
      state.closeBlock(node);
    },
  },
  {...defaultMarkdownSerializer.marks, strikethrough: {open: "~~", close: "~~", mixable: true, expelEnclosingWhitespace: true}},
);

/** One table cell on one line. */
function inline(held: Node): string {
  const paragraph = schema.node("doc", null, [schema.node("paragraph", null, held.content)]);
  return serializer.serialize(paragraph).replace(/\\?\n/g, " ").replace(/(?<!\\)\|/g, "\\|");
}

export const parseMarkdown = (text: string): Node => parser.parse(text);
export const serializeMarkdown = (document: Node): string => serializer.serialize(document);
