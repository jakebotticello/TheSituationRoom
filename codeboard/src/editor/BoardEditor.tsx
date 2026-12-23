// The Board surface: the saved document's blocks in order, each rendered by its registered package. It opens for
// reading; Edit brings the controls that add, move, cut and remove blocks. It keeps no copy of the content.
import {useEffect, useReducer, useRef, useState, type KeyboardEvent} from "react";
import {BlockHost} from "../app/compose.tsx";
import {describeBlock} from "../app/describe.ts";
import {leaving, message, Unsaved, useDraft} from "../blocks/basic/forms.tsx";
import {heads, wide} from "../blocks/basic/grid.ts";
import {copyBlock} from "../contracts/model.ts";
import type {BlockActions, SurfaceProps} from "../contracts/renderers.ts";
import type {Block, VersionRecord} from "../contracts/types.ts";
import {Adder} from "./Adder.tsx";
import {clipboard, holdsDrawing, locate, target, writerFor, type Target, type Writer} from "./writer.ts";
import "./editor.css";

interface Board {
  surface: SurfaceProps;
  actions: BlockActions;                                   // the workspace's, with writes going through the writer
  writer: Writer;
  boardId: string;
  editing: boolean;                                        // how the board is shown; whether it may be written is surface.readOnly
  run: (work: () => Promise<unknown>) => void;             // shows a refusal, and redraws when it is over
  redraw: () => void;
}

function paste(board: Board, where: Target): void {
  const clip = clipboard.get(board.surface.actions);
  if (!clip) return;
  const move = clip.cut && clip.boardId === board.boardId && locate(board.writer.document.blocks, clip.block.id);
  if (move && where.before === clip.block.id) return;
  board.run(async () => {
    // A copy has no origin of its own: a drawing pasted out of an imported board into one drawn here would run unasked.
    if (clip.imported && board.writer.saved.origin !== "imported" && holdsDrawing(clip.block)) {
      throw new Error("a drawing from an imported or shared board can't be pasted into a board drawn here, where it would run");
    }
    await board.writer.write([move ? {op: "move", id: clip.block.id, ...where}
      : {op: "insert", block: copyBlock(clip.block, () => crypto.randomUUID()), ...where}]);
    if (move) clipboard.delete(board.surface.actions);
  });
}

function Controls({board, block, siblings, parent}: {board: Board; block: Block; siblings: Block[]; parent?: string}) {
  const index = siblings.findIndex((held) => held.id === block.id);
  const take = (cut: boolean) => {
    clipboard.set(board.surface.actions, {boardId: board.boardId, imported: board.writer.saved.origin === "imported", block, cut});
    board.redraw();
  };
  const move = (before?: string) => board.run(() => board.writer.write([{op: "move", id: block.id, ...target(parent, before)}]));
  const button = (label: string, title: string, act: () => void, disabled = false) => (
    <button type="button" title={title} aria-label={title} disabled={disabled} onClick={act}>{label}</button>
  );
  const {editing} = board;
  return (
    <div className="cb-controls" role="toolbar" aria-label="Block">
      {editing && button("↑", "Move up", () => move(siblings[index - 1].id), index === 0)}
      {editing && button("↓", "Move down", () => move(siblings[index + 2]?.id), index === siblings.length - 1)}
      {editing && button("Cut", "Cut", () => take(true))}
      {button("Copy", "Copy", () => take(false))}
      {editing && clipboard.has(board.surface.actions) && button("Paste", "Paste above", () => paste(board, target(parent, block.id)))}
      {button("Ask", "Ask about this block", () => board.surface.actions.ask({blockId: block.id}))}
      {editing && button("✕", "Remove", () => board.run(async () => {
        await board.writer.write([{op: "remove", id: block.id}]);
        board.surface.actions.focus(null);                 // a removed block sends no blur to give its lease back
      }))}
    </div>
  );
}

function Blocks({board, blocks, parent}: {board: Board; blocks: Block[]; parent?: string}) {
  const {surface, actions, editing} = board;
  const clip = clipboard.get(surface.actions);
  return (
    <div className="cb-flow">
      {blocks.map((block, index) => (
        <div key={block.id} className="cb-block" data-block={block.id} data-wide={wide(blocks, index) || undefined} tabIndex={-1}
          data-selected={surface.selection?.blockId === block.id} data-cut={editing && clip?.cut && clip.block.id === block.id}
          // The human edit lease is on the innermost block holding focus, while editing.
          onFocus={(event) => {
            event.stopPropagation();
            if (editing) surface.actions.focus(block.id);
          }}
          onBlur={(event) => {
            event.stopPropagation();
            if (editing) leaving(() => surface.actions.focus(null))(event);
          }}>
          {!surface.readOnly && <Controls board={board} block={block} siblings={blocks} parent={parent} />}
          <BlockHost block={block} board={board.writer.saved} readOnly={surface.readOnly} editing={editing}
            selection={surface.selection} actions={actions} />
          {editing && block.kind === "section" && (
            <div className="cb-children"><Blocks board={board} blocks={block.children} parent={block.id} /></div>
          )}
        </div>
      ))}
      {editing && (
        <div className="cb-end" data-wide>
          <Adder bridge={surface.bridge} selected={surface.selection?.ref}
            add={(block) => board.writer.write([{op: "insert", block, ...target(parent)}])} />
          {clip && <button type="button" onClick={() => paste(board, target(parent))}>Paste here</button>}
        </div>
      )}
    </div>
  );
}

function Title({board}: {board: Board}) {
  const {title} = board.writer.saved;
  const draft = useDraft({title}, (values) => board.writer.write([{op: "set_title", title: values.title}]));
  if (!board.editing) return <h1>{title}</h1>;
  return (
    <div onBlur={leaving(draft.commit)} onKeyDown={(event) => event.key === "Enter" && draft.commit()}>
      <input className="cb-title" aria-label="Board title" value={draft.values.title} onChange={(event) => draft.change({title: event.target.value})} />
      <Unsaved problem={draft.problem} discard={draft.discard} />
    </div>
  );
}

function Saved({surface, record}: {surface: SurfaceProps; record: VersionRecord}) {
  const [, redraw] = useReducer((turn: number) => turn + 1, 0);
  const [problem, setProblem] = useState<string>();
  const [wanted, setWanted] = useState(false);
  const editing = wanted && !surface.readOnly;
  const root = useRef<HTMLDivElement>(null);
  const writer = writerFor(surface.actions, record.boardId);
  writer.saved = record.document;

  const run = (work: () => Promise<unknown>) => {
    setProblem(undefined);
    work().catch((error) => setProblem(message(error))).finally(redraw);
  };
  // A block editor saving as it is torn down with the board is refused: the workspace writes to whichever board it holds by then.
  const closed = useRef(false);
  useEffect(() => {
    closed.current = false;
    return () => void (closed.current = true);
  }, []);
  // Block editors write through the writer too, so their edits can be undone.
  const actions: BlockActions = {...surface.actions,
    mutate: (ops) => (closed.current ? Promise.reject(new Error("this board view has closed")) : writer.write(ops).finally(redraw))};
  const board: Board = {surface, actions, writer, boardId: record.boardId, editing, run, redraw};
  const outline = heads(record.document.blocks);

  const toggle = async () => {
    if (editing) {
      // A refused change is only on screen, and leaving Edit would drop what was typed: a save still out is waited for.
      const refused = await writer.pending?.then(() => false, () => true);
      if (refused || root.current?.querySelector(".cb-unsaved")) return setProblem("a block holds an unsaved change; save or discard it first");
      surface.actions.focus(null);
    }
    setProblem(undefined);
    setWanted(!editing);
  };
  const visit = (id: string) => {
    surface.actions.select({blockId: id});
    root.current?.querySelector(`[data-block="${id}"]`)?.scrollIntoView?.({block: "start"});
  };

  const selected = surface.selection?.blockId;
  useEffect(() => {
    // A contract id needs no escaping in a selector.
    if (selected) root.current?.querySelector(`[data-block="${selected}"]`)?.scrollIntoView?.({block: "nearest"});
  }, [selected]);
  useEffect(() => () => surface.actions.focus(null), [surface.actions]);      // leaving the view gives the lease back

  // Inside a text field the field's own undo answers.
  const keys = (event: KeyboardEvent) => {
    const field = (event.target as HTMLElement).closest("input, textarea, select, [contenteditable='true']");
    if (!editing || field || !(event.ctrlKey || event.metaKey)) return;
    const key = event.key.toLowerCase();
    if (key !== "z" && key !== "y") return;
    event.preventDefault();
    run(() => (key === "y" || event.shiftKey ? writer.redo() : writer.undo()));
  };

  return (
    <div className="cb-board" data-mode={editing ? "edit" : "read"} ref={root} onKeyDown={keys}>
      {(outline.length > 1 || !surface.readOnly) && (
        <div className="cb-bar">
          {outline.length > 1 && (
            <ol className="cb-steps" aria-label="Reading outline">
              {outline.map((block) => (
                <li key={block.id}><button type="button" title={describeBlock(block)} onClick={() => visit(block.id)}>{describeBlock(block)}</button></li>
              ))}
            </ol>
          )}
          {!surface.readOnly && (
            <div className="cb-history" role="toolbar" aria-label="History">
              <button type="button" onClick={toggle}>{editing ? "Done" : "Edit"}</button>
              {editing && <button type="button" disabled={!writer.canUndo} onClick={() => run(() => writer.undo())}>Undo</button>}
              {editing && <button type="button" disabled={!writer.canRedo} onClick={() => run(() => writer.redo())}>Redo</button>}
            </div>
          )}
        </div>
      )}
      {problem && <p className="cb-fault" role="alert">Not changed: {problem}</p>}
      <Title board={board} />
      <Blocks board={board} blocks={record.document.blocks} />
    </div>
  );
}

export function BoardEditor(props: SurfaceProps) {
  if (!props.record) return <p className="cb-note">No saved board is open. Pick one from the list.</p>;
  return <Saved key={props.record.boardId} surface={props} record={props.record} />;
}
