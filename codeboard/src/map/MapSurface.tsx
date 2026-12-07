// The Map view: a saved board's software maps, or, with no board open, the repository overview the room discovers.
import { useEffect, useState } from "react";
import { BODY_MAX, type HostBridge } from "../contracts/bridge.ts";
import type { SurfaceProps } from "../contracts/renderers.ts";
import type { BoardDocument, Block, MapOverviewResult, Pins, SoftwareMapBlock, SourceRef, StructuralComparison } from "../contracts/types.ts";
import { MapView } from "./MapView.tsx";
import { discoveredAt, overlay } from "./projection.ts";

export function useTheme(bridge: HostBridge): "light" | "dark" {
  const [theme, setTheme] = useState(() => bridge.theme());
  useEffect(() => bridge.subscribe((event) => { if (event.type === "theme") setTheme(event.theme); }), [bridge]);
  return theme;
}

const mapsIn = (blocks: Block[]): SoftwareMapBlock[] => blocks.flatMap((block) =>
  block.kind === "software_map" ? [block] : block.kind === "section" ? mapsIn(block.children) : []);

type Read<T> = { state: "reading" } | { state: "read"; value: T } | { state: "failed"; detail: string };

/** One bridge read per key; an answer for an earlier key is dropped. null: nothing to read. */
function useRead<T>(key: string | null, read: () => Promise<T>): Read<T> | null {
  const [held, setHeld] = useState<{ key: string; read: Read<T> }>();
  useEffect(() => {
    if (key === null) return;
    let current = true;
    setHeld({ key, read: { state: "reading" } });
    read().then(
      (value) => current && setHeld({ key, read: { state: "read", value } }),
      (error) => current && setHeld({ key, read: { state: "failed", detail: String(error?.message ?? error) } }),
    );
    return () => { current = false; };
  }, [key]);
  if (key === null) return null;
  return held?.key === key ? held.read : { state: "reading" };
}

export function MapSurface({ bridge, record, selection, actions }: SurfaceProps) {
  const theme = useTheme(bridge);
  const [attempt, setAttempt] = useState(0);
  const [compare, setCompare] = useState(false);
  const [which, setWhich] = useState(0);
  const [picked, setPicked] = useState<string>();
  const [notice, setNotice] = useState<string>();
  const [browsing, setBrowsing] = useState<string>();       // the board whose map is being browsed deeper
  const saved = record ? mapsIn(record.document.blocks) : [];
  const kept = saved[which] ?? saved[0];
  // a map saved from a view is browsed deeper by discovering its repository again, at the revision its own links read
  const from = kept && discoveredAt(kept, record!.document.pins) ? kept.pins?.head ?? record!.document.pins.head : undefined;
  const rev = from && browsing === record!.boardId ? from : undefined;
  const discover = !saved.length || !!rev;
  const overview = useRead<MapOverviewResult>(discover ? `${bridge.arc} ${attempt} ${JSON.stringify(rev)}` : null,
    () => bridge.call("map.overview", rev ? { rev } : {}));
  const board: BoardDocument | undefined = discover ? (overview?.state === "read" ? overview.value.document : undefined) : record!.document;
  const maps = discover ? mapsIn(board?.blocks ?? []) : saved;
  const block = maps[which] ?? maps[0];
  const pins: Pins = discover ? {} : record!.document.pins;
  const back = rev && <button type="button" onClick={() => setBrowsing(undefined)}>Back to the saved map</button>;
  const { base, head } = pins;
  const changes = useRead<StructuralComparison>(compare && base && head ? JSON.stringify([base, head]) : null,
    () => bridge.call("compare.structural", { base: base!, head: head! }));

  if (overview?.state === "reading") return <p className="cb-note" role="status">Reading the repository… {back}</p>;
  if (overview?.state === "failed") {
    return (
      <p className="cb-fault" role="alert">
        The repository overview could not be read: {overview.detail}
        <button type="button" onClick={() => setAttempt(attempt + 1)}>Retry</button>
        {back}
      </p>
    );
  }
  if (!block || !board) return <p className="cb-note">There is no software map here.</p>;

  const compared = changes?.state === "read" ? changes.value : undefined;
  const elements = compared ? overlay(block.elements, compared) : block.elements;
  const selected = selection?.subId ?? picked;
  const openRef = (ref: SourceRef) => {
    // a saved board's own object is resolved by the host; a discovered reference carries the revision it came from
    const own = !discover && !compared;
    actions.openSource(own ? ref : { ...ref, pin: ref.pin ?? block.pins?.[ref.side] ?? board.pins[ref.side] });
  };
  const select = (id: string) => {
    setPicked(id);
    actions.select({ blockId: block.id, subId: id });
  };
  // The view on screen becomes the board's own map, pinned on the block too, so a retarget does not move its links.
  const save = async (view: Pick<SoftwareMapBlock, "elements" | "relations">) => {
    const document: BoardDocument = { ...board, id: `map-${crypto.randomUUID()}`, title: "Repository map",
      blocks: [{ ...block, ...view, pins: board.pins }] };
    const args = { requestId: crypto.randomUUID(), document };
    const bytes = new TextEncoder().encode(JSON.stringify({ call: "board.create", arc: bridge.arc, args })).length;
    if (bytes > BODY_MAX) {
      setNotice(`Not saved: this view holds ${view.elements.length} elements and ${view.relations.length} relations, `
        + `${Math.ceil(bytes / 1024)} KB against a limit of ${BODY_MAX / 1024} KB. Narrow the view and save again.`);
      return;
    }
    setNotice("Saving…");
    try {
      await bridge.call("board.create", args);
      setNotice("Saved as a board.");
    } catch (error) {
      setNotice(`Not saved: ${error instanceof Error ? error.message : String(error)}`);
    }
  };
  const coverage = overview?.state === "read" ? overview.value.coverage : undefined;
  const found = discover ? undefined : discoveredAt(block, board.pins);
  return (
    <div className="cb-map-surface">
      {record && !saved.length && <p className="cb-note">This board has no software map; this is the repository overview.</p>}
      {found && <p className="cb-note">{found}</p>}
      {coverage && (
        <details className="cb-map-coverage">
          <summary>{coverage.status === "full" ? "Full coverage" : "Partial coverage"} · {board.pins.head?.commit?.slice(0, 8) ?? board.pins.head?.snapshot}</summary>
          <ul>{coverage.notes.map((note) => <li key={note}>{note}</li>)}</ul>
        </details>
      )}
      {changes?.state === "failed" && <p className="cb-fault" role="alert">Changes could not be read: {changes.detail}</p>}
      {compared?.truncated && <p className="cb-note">The comparison is partial; some changes are not marked.</p>}
      <MapView key={`${board.id} ${block.id}`} elements={elements} relations={block.relations} theme={theme} selected={selected}
        openRef={openRef} select={select} saved={!discover} save={discover ? (view) => void save(view) : undefined} tools={
          <>
            {back}
            {!discover && from && (
              <button type="button" onClick={() => setBrowsing(record!.boardId)}>Browse deeper at {from.commit?.slice(0, 8) ?? from.snapshot}</button>
            )}
            {maps.length > 1 && (
              <select value={which} aria-label="Map" onChange={(event) => setWhich(Number(event.target.value))}>
                {maps.map((item, index) => <option key={item.id} value={index}>{item.title ?? `Map ${index + 1}`}</option>)}
              </select>
            )}
            {base && head && (
              <label><input type="checkbox" checked={compare} onChange={(event) => setCompare(event.target.checked)} />
                Changes{changes?.state === "reading" ? " (reading…)" : ""}</label>
            )}
            {!discover && selected && <button type="button" onClick={() => actions.ask({ blockId: block.id })}>Ask</button>}
            {notice && <span role="status">{notice}</span>}
          </>
        } />
    </div>
  );
}
