// "Add a block here": the kinds a person writes by hand.
import {useState} from "react";
import {FORMS, Inputs, message, QUOTING, type Values} from "../blocks/basic/forms.tsx";
import type {SurfaceProps} from "../contracts/renderers.ts";
import type {Block, SourceRef} from "../contracts/types.ts";

const KINDS: [Block["kind"], string][] = [
  ["markdown", "Text"], ["code", "Code"], ["code_peek", "Code peek"], ["callout", "Callout"], ["section", "Section"],
  ["image", "Image"], ["trace_quote", "Trace quote"], ["divider", "Divider"],
];
const AT_ONCE: Partial<Record<Block["kind"], Record<string, unknown>>> = {markdown: {text: ""}, divider: {}};

const formOf = (kind: Block["kind"]) => (kind === "trace_quote" ? QUOTING : FORMS[kind]!);

function base64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1]);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

export function Adder({bridge, selected, add}: {
  bridge: SurfaceProps["bridge"];
  selected?: SourceRef;                                    // the lines open in the inspector start a code peek
  add: (block: Block) => Promise<unknown>;
}) {
  const [open, setOpen] = useState<{kind: Block["kind"]; values: Values; file?: File}>();
  const [problem, setProblem] = useState<string>();
  const prefill = selected ? {ref: selected} : undefined;

  const insert = async (kind: Block["kind"], fields: Record<string, unknown>) => {
    await add({id: crypto.randomUUID(), kind, ...fields} as Block);
    setOpen(undefined);
  };
  const choose = (kind: Block["kind"]) => {
    setProblem(undefined);
    const ready = AT_ONCE[kind];
    if (ready) insert(kind, ready).catch((error) => setProblem(message(error)));
    else setOpen({kind, values: formOf(kind).read(kind === "code_peek" ? prefill : undefined)});
  };
  const submit = async () => {
    const {kind, values, file} = open!;
    const fields = formOf(kind).write(values, kind === "code_peek" ? prefill : undefined);
    if (kind === "section") fields.children = [];
    if (kind === "image") {
      if (!file) throw new Error("choose an image file");
      const {asset} = await bridge.call("asset.put",
        {requestId: crypto.randomUUID(), name: file.name, mediaType: file.type || "application/octet-stream", base64: await base64(file)});
      fields.assetId = asset.id;
    }
    await insert(kind, fields);
  };

  return (
    <div className="cb-adder">
      <select aria-label="Add a block" value="" onChange={(event) => choose(event.target.value as Block["kind"])}>
        <option value="" disabled>+ Add a block</option>
        {KINDS.map(([kind, label]) => <option key={kind} value={kind}>{label}</option>)}
      </select>
      {open && (
        <form onSubmit={(event) => {
          event.preventDefault();
          setProblem(undefined);
          submit().catch((error) => setProblem(message(error)));
        }}>
          {open.kind === "image" && (
            <input type="file" accept="image/*" aria-label="Image file" onChange={(event) => setOpen({...open, file: event.target.files?.[0]})} />
          )}
          <Inputs fields={formOf(open.kind).fields} values={open.values} change={(values) => setOpen({...open, values})} />
          <button type="submit">Add</button>
          <button type="button" onClick={() => setOpen(undefined)}>Cancel</button>
        </form>
      )}
      {problem && <p className="cb-fault" role="alert">Not added: {problem}</p>}
    </div>
  );
}
