// P52-10's exports for the registry. Presence: who is on this board and what was just edited. The Ask pane: a question
// to a chair about what is selected, and the discussions kept beside the board.
import { useCallback, useEffect, useRef, useState, useSyncExternalStore, type FormEvent } from "react";
import { describeBlock } from "../app/describe.ts";
import type { Slot, CollaborationProps } from "../registry.ts";
import type { SurfaceProps } from "../contracts/renderers.ts";
import type { AskContext, Block, Discussion, Rev, SourceRef } from "../contracts/types.ts";
import "./collaboration.css";

export const POLL_MS = 5000;                               // presence and a chair's replies push nothing to this page

const where = (ref: SourceRef) => `${ref.path}:${ref.startLine}-${ref.endLine}`;
const revision = (rev: Rev) => (rev.commit ? rev.commit.slice(0, 12) : `snapshot ${rev.snapshot}`);
const reason = (error: unknown) => (error instanceof Error ? error.message : String(error));

function about(context: AskContext): string {
  const parts = [
    context.blockId && `block ${context.blockId}`,
    context.ref && where(context.ref),
    context.comparison && `${revision(context.comparison.base)} → ${revision(context.comparison.head)}`,
  ].filter(Boolean);
  return parts.join(" · ") || "the whole board";
}

/** One read about a board, kept fresh on an interval and whenever the room says the board moved. */
function useBoard<T>(bridge: CollaborationProps["bridge"], boardId: string, load: () => Promise<T>) {
  const [value, setValue] = useState<T>();
  const [fault, setFault] = useState<string>();
  const alive = useRef(true);
  const asked = useRef(0);
  const read = useCallback(async () => {
    const mine = ++asked.current;
    try {
      const now = await load();
      if (!alive.current || mine !== asked.current) return;          // a newer read answers instead
      setValue(now);
      setFault(undefined);
    } catch (error) {
      if (alive.current && mine === asked.current) setFault(reason(error));
    }
  }, [load]);
  useEffect(() => {
    alive.current = true;
    void read();
    const timer = setInterval(() => void read(), POLL_MS);
    const stop = bridge.subscribe((event) => {
      if ((event.type === "activity" || event.type === "board") && event.boardId === boardId) void read();
    });
    return () => {
      alive.current = false;
      clearInterval(timer);
      stop();
    };
  }, [bridge, boardId, read]);
  return { value, fault, read };
}

/** A board's unsent question. The pane unmounts when it is closed or the board changes, so the words, their recipient
 *  and the id of a send not yet confirmed are held for as long as the session's bridge. */
interface Draft { text: string; to: string; request?: { of: string; id: string } }

function holder() {
  let held: Draft = { text: "", to: "" };
  const listeners = new Set<() => void>();
  return {
    read: () => held,
    write(change: Partial<Draft>) {
      held = { ...held, ...change };
      listeners.forEach((listener) => listener());
    },
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => void listeners.delete(listener);
    },
  };
}

const DRAFTS = new WeakMap<CollaborationProps["bridge"], Map<string, ReturnType<typeof holder>>>();

function draftOf(bridge: CollaborationProps["bridge"], boardId: string) {
  const boards = DRAFTS.get(bridge) ?? new Map<string, ReturnType<typeof holder>>();
  DRAFTS.set(bridge, boards);
  const draft = boards.get(boardId) ?? holder();
  boards.set(boardId, draft);
  return draft;
}

function AskForm({ props, boardId, version, sent }: {
  props: CollaborationProps; boardId: string; version: number; sent: () => void;
}) {
  const { bridge, chairs, actions } = props;
  const context: AskContext = props.ask ?? (props.selection?.blockId ? { blockId: props.selection.blockId } : {});
  const draft = draftOf(bridge, boardId);
  const { text, to } = useSyncExternalStore(draft.subscribe, draft.read);
  const [busy, setBusy] = useState(false);
  const [receipt, setReceipt] = useState<{ destination: string; event: string }>();
  const [fault, setFault] = useState<string>();
  // A chosen recipient who has left is never replaced by another: the asker chooses again.
  const chair = to ? (chairs.some((item) => item.id === to) ? to : "") : chairs[0]?.id ?? "";

  async function send(event: FormEvent) {
    event.preventDefault();
    if (busy || !chair || !text.trim()) return;
    const question = { boardId, version, to: chair, text: text.trim(), context };
    const of = JSON.stringify(question);
    const last = draft.read().request;
    const request = last?.of === of ? last : { of, id: crypto.randomUUID() };    // a retry is the same question
    draft.write({ to: chair, request });
    setBusy(true);
    setFault(undefined);
    setReceipt(undefined);
    try {
      const out = await bridge.call("ask.send", { requestId: request.id, ...question });
      const now = draft.read();    // only what this send confirmed is cleared; words typed while it was on its way stay
      draft.write({ request: now.request?.id === request.id ? undefined : now.request, text: now.text === text ? "" : now.text });
      setReceipt({ destination: out.destination, event: out.discussion.event });
      sent();
    } catch (error) {
      setFault(reason(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="cbc-ask" onSubmit={send}>
      <p className="cbc-about">Ask about {about(context)} (v{version})</p>
      <label>
        To
        <select value={chair} onChange={(event) => draft.write({ to: event.target.value })}>
          {!chair && chairs.length > 0 && <option value="">Choose a chair</option>}
          {chairs.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
        </select>
      </label>
      <textarea aria-label="Question" rows={3} value={text}
        onChange={(event) => draft.write({ text: event.target.value, to: to || chair })} />
      <button type="submit" disabled={busy || !chair || !text.trim()}>{busy ? "Sending…" : "Send question"}</button>
      {!chairs.length && <p className="cb-note">No chair is seated to ask.</p>}
      {fault && <p className="cbc-fault" role="alert">Not sent: {fault}</p>}
      {receipt && (
        <p className="cbc-sent" role="status">
          Sent to {receipt.destination} as{" "}
          <button type="button" onClick={() => actions.openEvent(receipt.event)}>{receipt.event}</button>
        </p>
      )}
    </form>
  );
}

function Thread({ found, props }: { found: Discussion; props: CollaborationProps }) {
  const { actions } = props;
  const { context } = found;
  const reopen = () => {
    if (context.blockId || context.ref) actions.select({ blockId: context.blockId, ref: context.ref });
    if (context.ref) actions.openSource(context.ref);         // the room stored it with its pin: the lines asked about
  };
  return (
    <li className="cbc-thread">
      <button type="button" className="cbc-context" onClick={reopen}>{about(context)} · v{found.version}</button>
      <p><strong>to {found.to}</strong> {found.text}</p>
      {found.replies.map((reply) => (
        <p key={reply.event} className="cbc-reply">
          <button type="button" onClick={() => actions.openEvent(reply.event)}>{reply.from}</button> {reply.text}
        </p>
      ))}
      {!found.replies.length && <p className="cbc-waiting">No reply yet.</p>}
    </li>
  );
}

/** Every block, a section's own among them. */
const within = (blocks: Block[]): Block[] => blocks.flatMap((block) => (block.kind === "section" ? [block, ...within(block.children)] : [block]));

/** Who is on the board and what was just edited, whether or not the Ask pane is open. */
function Present({ bridge, actions, record, boardId }: SurfaceProps & { boardId: string }) {
  const shown = within(record?.document.blocks ?? []);
  // a block in the outline's words; its id only when the version on screen doesn't hold it
  const named = (id: string) => {
    const block = shown.find((item) => item.id === id);
    return block ? describeBlock(block) : id;
  };
  const load = useCallback(() => bridge.call("activity.list", { boardId }), [bridge, boardId]);
  const { value, fault } = useBoard(bridge, boardId, load);
  const here = value?.activities ?? [];
  const edited = value?.edits ?? [];
  if (!fault && !here.length && !edited.length) return null;
  return (
    <div className="cbc-presence">
      {/* The editor marks each block with data-block; ids are letters, digits, "_" and "-" by contract. */}
      {edited.length > 0 && <style>{`${edited.map((m) => `.cb-block[data-block="${m.blockId}"]`).join(",")}{box-shadow:inset 3px 0 0 var(--accent)}`}</style>}
      {here.length > 0 && <span className="cbc-about">Here now</span>}
      {here.map((a) => (
        <button key={`${a.actor.kind} ${a.actor.id}`} type="button" disabled={!a.blockId} onClick={() => actions.select({ blockId: a.blockId })}>
          {a.actor.id} · {a.surface}{a.blockId && ` · ${named(a.blockId)}`}
        </button>
      ))}
      {edited.length > 0 && <span className="cbc-about">Just edited</span>}
      {edited.map((m) => (
        <button key={m.blockId} type="button" onClick={() => actions.select({ blockId: m.blockId })}>{named(m.blockId)} · {m.actor.id} · v{m.version}</button>
      ))}
      {fault && <span className="cbc-fault" role="alert">Presence: {fault}</span>}
    </div>
  );
}

function Panel(props: CollaborationProps & { boardId: string; version: number }) {
  const { bridge, boardId, version } = props;
  const load = useCallback(() => bridge.call("ask.list", { boardId }), [bridge, boardId]);
  const { value, fault, read } = useBoard(bridge, boardId, load);
  const discussions = value?.discussions;
  return (
    <div className="cbc">
      <AskForm props={props} boardId={boardId} version={version} sent={() => void read()} />
      {fault && <p className="cbc-fault" role="alert">{fault}</p>}
      <h3>Discussions</h3>
      {discussions && !discussions.length && <p className="cbc-waiting">Nothing asked about this board yet.</p>}
      <ul className="cbc-threads">{discussions?.map((found) => <Thread key={found.id} found={found} props={props} />)}</ul>
    </div>
  );
}

function Collaboration(props: CollaborationProps) {
  const { record } = props;
  if (!record) return <p className="cb-note">Save a board to ask about it.</p>;
  return <Panel key={record.boardId} {...props} boardId={record.boardId} version={record.version} />;
}

function Presence(props: SurfaceProps) {
  const { record } = props;
  return record ? <Present key={record.boardId} {...props} boardId={record.boardId} /> : null;
}

export const surface: Slot<"collaboration"> = { id: "collaboration", title: "Ask", Component: Collaboration };
export const presence: Slot<"presence"> = { id: "presence", title: "Presence", Component: Presence };
