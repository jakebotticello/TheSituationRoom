// A software map as a board block: the same map, and for an authored board the controls that change what it says.
import { useState, type FormEvent } from "react";
import { useRoomTheme } from "../app/theme.ts";
import type { BlockProps } from "../contracts/renderers.ts";
import type { MapElement, SoftwareMapBlock, SourceRef } from "../contracts/types.ts";
import { MapView } from "./MapView.tsx";
import { addElement, addRelation, discoveredAt, removeElement, renameElement } from "./projection.ts";

const LEVELS: MapElement["level"][] = ["person", "system", "container", "component", "store", "code"];
const newId = (prefix: string): string => `${prefix}-${crypto.randomUUID()}`;

function useSelected(props: BlockProps<SoftwareMapBlock>) {
  const [picked, setPicked] = useState<string>();
  const here = props.selection?.blockId === props.block.id ? props.selection.subId : undefined;
  return {
    selected: here ?? picked,
    select: (id: string) => {
      setPicked(id);
      props.actions.select({ blockId: props.block.id, subId: id });
    },
  };
}

export function MapBlockView(props: BlockProps<SoftwareMapBlock>) {
  const { selected, select } = useSelected(props);
  const theme = useRoomTheme();
  const caption = [props.block.title, discoveredAt(props.block, props.board.pins)].filter(Boolean).join(" · ");
  return (
    <figure className="cb-map-block">
      {caption && <figcaption>{caption}</figcaption>}
      <MapView elements={props.block.elements} relations={props.block.relations} theme={theme} selected={selected}
        openRef={(ref: SourceRef) => props.actions.openSource(ref)} select={select} saved inPage />
    </figure>
  );
}

export function MapBlockEditor(props: BlockProps<SoftwareMapBlock>) {
  const { block, actions } = props;
  const { selected, select } = useSelected(props);
  const [fault, setFault] = useState<string>();
  const element = block.elements.find((item) => item.id === selected);
  const write = (content: Pick<SoftwareMapBlock, "elements" | "relations">) => {
    setFault(undefined);
    actions.mutate([{ op: "update", id: block.id, set: { elements: content.elements, relations: content.relations } }])
      .catch((error) => setFault(String(error?.message ?? error)));
  };
  const submit = (change: (form: Record<string, string>) => void) => (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    change(Object.fromEntries(new FormData(event.currentTarget)) as Record<string, string>);
    event.currentTarget.reset();
  };
  const choices = block.elements.map((item) => <option key={item.id} value={item.id}>{item.label}</option>);
  return (
    <div className="cb-map-edit" onFocus={() => actions.focus(block.id)}
      onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) actions.focus(null); }}>
      <MapBlockView {...props} selection={{ blockId: block.id, subId: selected }}
        actions={{ ...actions, select: (selection) => selection.subId && select(selection.subId) }} />
      {fault && <p className="cb-fault" role="alert">Not saved: {fault}</p>}
      <form onSubmit={submit((form) => write(addElement(block, { id: newId("el"), label: form.label.trim(),
        level: form.level as MapElement["level"], ...(form.parent ? { parent: form.parent } : {}) })))}>
        <input name="label" required pattern=".*\S.*" placeholder="New element" aria-label="New element name" />
        <select name="level" aria-label="Level" defaultValue="component">{LEVELS.map((level) => <option key={level}>{level}</option>)}</select>
        <select name="parent" aria-label="Inside"><option value="">at the top</option>{choices}</select>
        <button type="submit">Add element</button>
      </form>
      <form onSubmit={submit((form) => write(addRelation(block, { id: newId("rel"), from: form.from, to: form.to,
        ...(form.label.trim() ? { label: form.label.trim() } : {}) })))}>
        <select name="from" required aria-label="From">{choices}</select>
        <select name="to" required aria-label="To">{choices}</select>
        <input name="label" placeholder="How they relate" aria-label="Relation label" />
        <button type="submit" disabled={block.elements.length < 2}>Add relation</button>
      </form>
      {element && (
        <form key={element.id} onSubmit={(event) => {
          event.preventDefault();
          const label = String(new FormData(event.currentTarget).get("label")).trim();
          if (label) write(renameElement(block, element.id, label));
        }}>
          <input name="label" defaultValue={element.label} required aria-label={`Rename ${element.label}`} />
          <button type="submit">Rename</button>
          <button type="button" onClick={() => write(removeElement(block, element.id))}>Remove with its contents</button>
        </form>
      )}
    </div>
  );
}
