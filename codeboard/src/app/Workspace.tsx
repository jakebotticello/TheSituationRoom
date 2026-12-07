// The layout: catalog and outline, the Board / Map / Changes surface, and the source inspector. Narrow containers turn
// the side columns into drawers by CSS alone (shell.css).
import {useRef, useState, useSyncExternalStore, type KeyboardEvent, type PointerEvent} from "react";
import type {SurfaceProps} from "../contracts/renderers.ts";
import type {Block} from "../contracts/types.ts";
import {Feature} from "./compose.tsx";
import {describeBlock, describePins, describeTarget} from "./describe.ts";
import type {Chair} from "./host.ts";
import type {CenterSurface, WorkspaceState, WorkspaceStore} from "./store.ts";

const TABS: [CenterSurface, string][] = [["board", "Board"], ["map", "Map"], ["changes", "Changes"]];
const INSPECTOR = {min: 280, max: 900, start: 420, step: 40};

function BoardList({store, state}: {store: WorkspaceStore; state: WorkspaceState}) {
  const open = state.record?.boardId;
  if (!state.boards) return <p className="cb-note">Reading boards…</p>;
  return (
    <ul className="cb-list">
      <li><button type="button" disabled={state.opening} onClick={() => void store.create({kind: "plan"})}>New board</button></li>
      <li><button type="button" aria-current={!open} onClick={() => void store.open()}>Repository overview</button></li>
      {state.boards.filter((board) => !board.trashed).map((board) => (
        <li key={board.id}>
          <button type="button" aria-current={board.id === open} onClick={() => void store.open(board.id)}>
            {board.title}{board.unread && <span className="cb-unread"> · unread</span>}
          </button>
        </li>
      ))}
    </ul>
  );
}

function Outline({blocks, store, selected}: {blocks: Block[]; store: WorkspaceStore; selected?: string}) {
  return (
    <ul className="cb-list">
      {blocks.map((block) => (
        <li key={block.id}>
          <button type="button" aria-current={block.id === selected}
            onClick={() => store.set({surface: "board", selection: {blockId: block.id}})}>{describeBlock(block)}</button>
          {block.kind === "section" && <Outline blocks={block.children} store={store} selected={selected} />}
        </li>
      ))}
    </ul>
  );
}

function Header({store, state, drawer, toggle}: {
  store: WorkspaceStore; state: WorkspaceState; drawer: string; toggle: (name: "catalog") => void;
}) {
  const {record} = state;
  const document = store.document;
  const revision = !record ? "unsaved" : record.version < state.latest ? `v${record.version} of ${state.latest}, history` : `v${record.version}`;
  return (
    <header className="cb-head">
      <button type="button" className="cb-drawer-toggle" aria-expanded={drawer === "catalog"} onClick={() => toggle("catalog")}>Boards</button>
      <div className="cb-identity">
        <strong>{record ? record.document.title : "Repository overview"}</strong>
        <span>{document ? `${document.project.repo} · ${document.project.arc}` : store.bridge.arc || "no project"}</span>
        <span>{document ? `${describeTarget(document.target)} · ${describePins(document.pins)}` : "revision not read yet"}</span>
        <span>{revision}{store.readOnly && " · read-only"}{state.trashed && " · in Trash"}{state.opening && " · opening…"}</span>
      </div>
      {record && record.version < state.latest && <button type="button" onClick={() => void store.open(record.boardId)}>Latest</button>}
      <Tabs store={store} surface={state.surface} />
      <button type="button" aria-expanded={state.inspectorOpen} onClick={() => store.set({inspectorOpen: !state.inspectorOpen})}>Source</button>
      <button type="button" aria-expanded={state.askOpen} onClick={() => store.set({askOpen: !state.askOpen})}>Ask</button>
    </header>
  );
}

function Tabs({store, surface}: {store: WorkspaceStore; surface: CenterSurface}) {
  const arrows = (event: KeyboardEvent<HTMLDivElement>) => {
    const move = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (!move) return;
    event.preventDefault();
    const next = (TABS.findIndex(([id]) => id === surface) + move + TABS.length) % TABS.length;
    store.set({surface: TABS[next][0]});
    (event.currentTarget.children[next] as HTMLElement).focus();
  };
  return (
    <div className="cb-tabs" role="tablist" aria-label="View" onKeyDown={arrows}>
      {TABS.map(([id, label]) => (
        <button key={id} type="button" role="tab" aria-selected={id === surface} tabIndex={id === surface ? 0 : -1}
          onClick={() => store.set({surface: id})}>{label}</button>
      ))}
    </div>
  );
}

function Resizer({width, resize}: {width: number; resize: (width: number) => void}) {
  const clamp = (value: number) => resize(Math.min(INSPECTOR.max, Math.max(INSPECTOR.min, value)));
  const from = useRef<{x: number; width: number} | null>(null);
  return (
    <div className="cb-resizer" role="separator" tabIndex={0} aria-orientation="vertical" aria-label="Resize the inspector"
      aria-valuemin={INSPECTOR.min} aria-valuemax={INSPECTOR.max} aria-valuenow={width}
      onKeyDown={(event) => {
        if (event.key === "ArrowLeft") clamp(width + INSPECTOR.step);
        else if (event.key === "ArrowRight") clamp(width - INSPECTOR.step);
        else return;
        event.preventDefault();
      }}
      onPointerDown={(event: PointerEvent<HTMLDivElement>) => {
        from.current = {x: event.clientX, width};
        event.currentTarget.setPointerCapture(event.pointerId);      // moves stay on this element: no document listeners
      }}
      onPointerMove={(event) => from.current && clamp(from.current.width + from.current.x - event.clientX)}
      onLostPointerCapture={() => void (from.current = null)} />
  );
}

export function Workspace({store, chairs}: {store: WorkspaceStore; chairs: () => Chair[]}) {
  const state = useSyncExternalStore(store.subscribe, store.snapshot);
  const [catalog, setCatalog] = useState(false);
  const [width, setWidth] = useState(INSPECTOR.start);
  const props: SurfaceProps = {
    bridge: store.bridge, record: state.record, readOnly: store.readOnly, selection: state.selection, actions: store.actions,
  };
  const key = state.record?.boardId ?? "overview";         // a board change remounts its surfaces
  const closeDrawers = (event: KeyboardEvent) => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    if (catalog) setCatalog(false);
    else if (state.askOpen) store.set({askOpen: false});
    else if (state.inspectorOpen) store.set({inspectorOpen: false});
  };
  return (
    <div className="cb-root" data-cb-theme={state.theme} onKeyDown={closeDrawers}>
      <Header store={store} state={state} drawer={catalog ? "catalog" : ""} toggle={() => setCatalog(!catalog)} />
      {state.notice && (
        <p className="cb-notice" role="status">
          <span>{state.notice}</span>
          <button type="button" onClick={() => store.set({notice: undefined})}>Dismiss</button>
          {!state.boards && <button type="button" onClick={() => void store.start()}>Retry</button>}
        </p>
      )}
      {state.record && state.active && (
        <Feature key={`presence ${key}`} name="presence" fallback={null}>{({Component}) => <Component {...props} />}</Feature>
      )}
      <div className="cb-body">
        <nav className="cb-side" data-open={catalog} aria-label="Boards and outline">
          <Feature name="catalog" fallback={<BoardList store={store} state={state} />}>
            {({Component}) => <Component {...props} open={(id, version) => void store.open(id, version)} />}
          </Feature>
          {state.record && <Outline blocks={state.record.document.blocks} store={store} selected={state.selection?.blockId} />}
        </nav>
        <main className="cb-main" role="tabpanel">
          {state.ready
            ? <Feature key={`${state.surface} ${key}`} name={state.surface}>{({Component}) => <Component {...props} />}</Feature>
            : <p className="cb-note">Reading boards…</p>}
        </main>
        {(state.inspectorOpen || state.askOpen) && (
          <>
            <Resizer width={width} resize={setWidth} />
            <aside className="cb-inspector" style={{width}} aria-label="Inspector">
              {state.inspectorOpen && (
                <section className="cb-pane">
                  <Feature key={key} name="source">{({Component}) => <Component {...props} />}</Feature>
                  <Feature name="languages" fallback={null}>{({Component}) => <Component {...props} />}</Feature>
                </section>
              )}
              {state.askOpen && (
                <section className="cb-pane">
                  <Feature key={key} name="collaboration">{({Component}) => <Component {...props} ask={state.ask} chairs={chairs()} />}</Feature>
                </section>
              )}
            </aside>
          </>
        )}
      </div>
    </div>
  );
}
