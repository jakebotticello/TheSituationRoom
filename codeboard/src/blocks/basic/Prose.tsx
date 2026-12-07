// The ProseMirror view of one markdown block. It holds no state of its own beyond what has been typed and not yet saved.
import {baseKeymap, setBlockType, toggleMark, wrapIn} from "@tiptap/pm/commands";
import {history, redo, undo} from "@tiptap/pm/history";
import {InputRule, inputRules, textblockTypeInputRule, wrappingInputRule} from "@tiptap/pm/inputrules";
import {keymap} from "@tiptap/pm/keymap";
import type {Node} from "@tiptap/pm/model";
import {liftListItem, sinkListItem, splitListItem, wrapInList} from "@tiptap/pm/schema-list";
import {EditorState, type Command} from "@tiptap/pm/state";
import {addColumnAfter, addRowAfter, deleteColumn, deleteRow, goToNextCell, tableEditing} from "@tiptap/pm/tables";
import {EditorView, type NodeViewConstructor} from "@tiptap/pm/view";
import {useEffect, useRef, useState} from "react";
import {leaving, message, Unsaved} from "./forms.tsx";
import {parseMarkdown, schema, serializeMarkdown} from "./markdown.ts";

const {nodes, marks} = schema;
const ITEM = nodes.list_item;

const splitItem: Command = (state, dispatch) => {
  const {$from} = state.selection;
  if ($from.parent.type.spec.code) return false;           // in code, Enter is a new line
  const task = $from.depth > 1 && $from.node(-1).type === ITEM && $from.node(-1).attrs.checked !== null;
  return splitListItem(ITEM, task ? {checked: false} : undefined)(state, dispatch);
};

/** In a list item: make it a task, or plain again. Elsewhere: start a list. */
const toggleTask: Command = (state, dispatch) => {
  const {$from} = state.selection;
  for (let depth = $from.depth; depth > 0; depth--) {
    const node = $from.node(depth);
    if (node.type !== ITEM) continue;
    dispatch?.(state.tr.setNodeMarkup($from.before(depth), undefined, {checked: node.attrs.checked === null ? false : null}));
    return true;
  }
  return bullets(state, dispatch);
};

const bullets = wrapInList(nodes.bullet_list, {tight: true});

const insertTable: Command = (state, dispatch) => {
  const row = (type: typeof nodes.table_cell) => nodes.table_row.create(null, [type.createAndFill()!, type.createAndFill()!]);
  dispatch?.(state.tr.replaceSelectionWith(nodes.table.create(null, [row(nodes.table_header), row(nodes.table_cell)])).scrollIntoView());
  return true;
};

const TOOLS: [string, string, Command][] = [
  ["B", "Bold", toggleMark(marks.strong)], ["I", "Italic", toggleMark(marks.em)], ["S", "Strikethrough", toggleMark(marks.strikethrough)],
  ["<>", "Inline code", toggleMark(marks.code)], ["H", "Heading", setBlockType(nodes.heading, {level: 2})],
  ["¶", "Paragraph", setBlockType(nodes.paragraph)], ["•", "List", (state, dispatch) => bullets(state, dispatch)],
  ["1.", "Numbered list", wrapInList(nodes.ordered_list, {tight: true})],
  ["☐", "Task", toggleTask], ["❝", "Quote", wrapIn(nodes.blockquote)], ["{ }", "Code block", setBlockType(nodes.code_block)],
  ["Table", "Insert a table", insertTable], ["+Row", "Add a row", addRowAfter], ["+Col", "Add a column", addColumnAfter],
  ["−Row", "Delete the row", deleteRow], ["−Col", "Delete the column", deleteColumn],
];

const taskRule = new InputRule(/^\[( |x)?\]\s$/, (state, match, start, end) => {
  const $start = state.doc.resolve(start);
  if ($start.depth < 2 || $start.node(-1).type !== ITEM) return null;
  return state.tr.delete(start, end).setNodeMarkup($start.before(-1), undefined, {checked: match[1] === "x"});
});

const RULES = inputRules({
  rules: [
    textblockTypeInputRule(/^(#{1,6})\s$/, nodes.heading, (match) => ({level: match[1].length})),
    textblockTypeInputRule(/^```$/, nodes.code_block),
    wrappingInputRule(/^\s*[-*]\s$/, nodes.bullet_list, {tight: true}),
    wrappingInputRule(/^(\d+)\.\s$/, nodes.ordered_list, (match) => ({order: Number(match[1]), tight: true})),
    wrappingInputRule(/^>\s$/, nodes.blockquote),
    taskRule,
  ],
});

function stateOf(text: string, save: () => void): EditorState {
  const commit: Command = () => {
    save();
    return true;
  };
  return EditorState.create({
    doc: parseMarkdown(text),
    plugins: [
      RULES,
      keymap({
        "Mod-Enter": commit, "Mod-s": commit, "Mod-z": undo, "Mod-y": redo, "Shift-Mod-z": redo,
        "Mod-b": toggleMark(marks.strong), "Mod-i": toggleMark(marks.em), "Mod-`": toggleMark(marks.code),
        Enter: splitItem, "Mod-[": liftListItem(ITEM), "Mod-]": sinkListItem(ITEM),
        Tab: goToNextCell(1), "Shift-Tab": goToNextCell(-1),
      }),
      keymap(baseKeymap),
      history(),
      tableEditing(),
    ],
  });
}

const taskItem: NodeViewConstructor = (node, view, getPos) => {
  const item = document.createElement("li");
  if (node.attrs.checked === null) {
    return {dom: item, contentDOM: item, update: (next: Node) => next.type === ITEM && next.attrs.checked === null};
  }
  const box = document.createElement("input");
  const body = document.createElement("div");
  box.type = "checkbox";
  box.checked = node.attrs.checked;
  box.disabled = !view.editable;
  box.setAttribute("aria-label", "Done");
  box.addEventListener("change", () => view.dispatch(view.state.tr.setNodeMarkup(getPos()!, undefined, {checked: box.checked})));
  item.className = "cb-task";
  item.append(box, body);
  return {
    dom: item,
    contentDOM: body,
    stopEvent: (event: Event) => event.target === box,
    update(next: Node) {
      if (next.type !== ITEM || next.attrs.checked === null) return false;
      box.checked = next.attrs.checked;
      return true;
    },
  };
};

export function Prose({text, editable, save, openLink}: {
  text: string;
  editable: boolean;
  save?: (text: string) => Promise<unknown>;
  openLink: (href: string) => void;
}) {
  const place = useRef<HTMLDivElement>(null);
  const view = useRef<EditorView>(null);
  const dirty = useRef(false);
  const flight = useRef<Node | null>(null);                // the document of the latest save, while it is out
  const attempt = useRef(0);                               // only the latest save's answer counts
  const [problem, setProblem] = useState<string>();
  const latest = useRef({text, save, openLink});
  latest.current = {text, save, openLink};

  function commit(): void {
    const editor = view.current;
    if (!editor || !dirty.current || !latest.current.save) return;
    const sent = editor.state.doc;
    if (flight.current?.eq(sent)) return;
    const markdown = serializeMarkdown(sent);
    const settled = (): void => {
      if (view.current?.state.doc.eq(sent)) dirty.current = false;
      setProblem(undefined);
    };
    if (markdown === latest.current.text) return settled();
    const turn = ++attempt.current;
    flight.current = sent;
    const answered = (then: () => void): void => {
      if (turn !== attempt.current) return;
      flight.current = null;
      then();
    };
    latest.current.save(markdown).then(() => answered(settled), (error) => answered(() => setProblem(message(error))));
  }

  function load(): void {
    attempt.current++;
    flight.current = null;
    dirty.current = false;
    setProblem(undefined);
    view.current?.updateState(stateOf(latest.current.text, commit));
  }

  useEffect(() => {
    const editor: EditorView = new EditorView(place.current!, {
      state: stateOf(latest.current.text, commit),
      editable: () => editable,
      nodeViews: {list_item: taskItem},
      attributes: {"aria-label": "Text"},
      dispatchTransaction(transaction) {
        if (transaction.docChanged) dirty.current = true;
        editor.updateState(editor.state.apply(transaction));
      },
      handleDOMEvents: {
        click(_view, event) {
          const link = (event.target as HTMLElement).closest("a");
          if (!link) return false;
          event.preventDefault();                          // the page never navigates away
          if (!editable || event.ctrlKey || event.metaKey) latest.current.openLink(link.getAttribute("href") ?? "");
          return true;
        },
      },
    });
    view.current = editor;
    return () => {
      commit();                                            // a block moved elsewhere is remounted without a blur
      view.current = null;
      editor.destroy();
    };
  }, [editable]);

  // A newly saved text replaces the view, unless a person's unsaved typing is in it.
  useEffect(() => {
    const editor = view.current;
    if (!editor || dirty.current || serializeMarkdown(editor.state.doc) === text) return;
    editor.updateState(stateOf(text, commit));
  }, [text]);

  return (
    <div className="cb-prose" onBlur={leaving(commit)}>
      {editable && (
        <div className="cb-tools" role="toolbar" aria-label="Formatting">
          {TOOLS.map(([label, title, command]) => (
            <button key={title} type="button" title={title} aria-label={title}
              onMouseDown={(event) => event.preventDefault()}        // the selection stays in the text
              onClick={() => view.current && command(view.current.state, view.current.dispatch, view.current)}>{label}</button>
          ))}
        </div>
      )}
      <div ref={place} />
      <Unsaved problem={problem} discard={load} />
    </div>
  );
}
