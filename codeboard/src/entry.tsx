// The one entry the page loads: mount(body, host) -> {title, setActive, open, dispose}. Nothing is read until the first
// activation or open, and a project change replaces the whole workspace.
import {flushSync} from "react-dom";
import {createRoot} from "react-dom/client";
import {createBridge, type HostOptions} from "./app/host.ts";
import {RegistryContext} from "./app/compose.tsx";
import {WorkspaceStore} from "./app/store.ts";
import {Workspace} from "./app/Workspace.tsx";
import type {Id, TargetRequest} from "./contracts/types.ts";
import {createRegistry, type Registry} from "./registry.ts";
import "./app/shell.css";

export type {HostOptions} from "./app/host.ts";

function loadStyle(): void {
  if (document.querySelector("link[data-codeboard-css]")) return;
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = new URL(/* @vite-ignore */ "./codeboard.css", import.meta.url).href;
  link.dataset.codeboardCss = "1";
  document.head.append(link);
}

export function mount(body: HTMLElement, host: HostOptions, registry: Registry = createRegistry()) {
  loadStyle();
  const root = createRoot(body);
  const ctl = new AbortController();
  let active = false, disposed = false;
  let session: ReturnType<typeof open>;

  function open() {
    const arc = host.context().arc;
    const handle = createBridge(host, arc);
    const store = new WorkspaceStore(handle.bridge, {openEvent: host.openEvent, storage: window.localStorage});
    return {arc, handle, store, shown: false};
  }
  /** Features mount, and may read, from the first activation on. */
  function show(): void {
    const {arc, store} = session;
    if (!session.shown) {
      session.shown = true;
      flushSync(() => root.render(
        <RegistryContext.Provider value={registry}>
          <Workspace key={arc} store={store} chairs={host.chairs ?? (() => [])} />
        </RegistryContext.Provider>,
      ));
    }
    void store.start();
  }
  function close(): void {
    session.store.dispose();                               // first: it hands back its lease while the bridge still sends
    session.handle.dispose();
    flushSync(() => root.render(null));
  }

  session = open();
  host.context().events?.addEventListener("arc", () => {
    const arc = host.context().arc;
    if (arc === session.arc) return;
    session.handle.emit({type: "project", arc});
    close();
    session = open();
    if (active) show();
  }, {signal: ctl.signal});

  return {
    title: "Code Map",
    setActive(on: boolean): void {
      if (disposed) return;
      active = on;
      session.store.set({active: on});
      if (on) show();
      else session.store.focus(null);
    },
    /** Show a saved board, or make one about a target: the page's Diff and review actions come in here. */
    open(what: Id | TargetRequest): Promise<void> {
      if (disposed) return Promise.resolve();
      show();
      return typeof what === "string" ? session.store.open(what) : session.store.create(what);
    },
    dispose(): void {
      if (disposed) return;
      disposed = true;
      ctl.abort();
      close();
      root.unmount();
      body.replaceChildren();
    },
  };
}
