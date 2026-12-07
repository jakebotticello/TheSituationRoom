// A database seen through one use case at a time: which fields it reads and writes, how the tables point at each other,
// and where the schema and each operation are written.
import {useState} from "react";
import type {BlockProps} from "../../contracts/renderers.ts";
import type {DatabaseLensBlock, DbOperation, DbTable, Id} from "../../contracts/types.ts";
import {put} from "./edits.ts";
import {Add, EditPanel, Pick, RefsEdit, Row, Text, type Change} from "./forms.tsx";
import {Detail, Panel, Sources, stepFocus, useSelected} from "./parts.tsx";

// Heights in rem, matched by technical.css, so the reference lines meet their rows at any text scale.
const HEAD = 2, ROW = 1.75, GAP = 0.75, GUTTER = 40, UNIT = 10;

/** "table.field" for every field, by field id. */
const fieldNames = (tables: DbTable[]): Map<Id, string> =>
  new Map(tables.flatMap((table) => table.fields.map((field): [Id, string] => [field.id, `${table.label}.${field.name}`])));

function References({tables, lit}: {tables: DbTable[]; lit: Set<Id>}) {
  const middle = new Map<Id, number>();
  let top = 0;
  for (const table of tables) {
    table.fields.forEach((field, index) => middle.set(field.id, (top + HEAD + (index + 0.5) * ROW) * UNIT));
    top += HEAD + table.fields.length * ROW + GAP;
  }
  const links = tables.flatMap((table) => table.fields.filter((field) => field.references !== undefined));
  if (!links.length) return null;
  return (
    <svg className="cbt-links" width={GUTTER} style={{height: `${top}rem`}} viewBox={`0 0 ${GUTTER} ${top * UNIT}`}
      preserveAspectRatio="none" aria-hidden="true">
      {links.map((field, index) => {
        const from = middle.get(field.id)!, to = middle.get(field.references!)!, bend = 2 + (index % 4) * 8;
        return (
          <path key={field.id} className={lit.has(field.id) ? "cbt-on" : undefined} vectorEffect="non-scaling-stroke"
            d={`M${GUTTER} ${from}C${bend} ${from} ${bend} ${to} ${GUTTER} ${to}M${GUTTER - 6} ${to - 4}L${GUTTER} ${to}L${GUTTER - 6} ${to + 4}`} />
        );
      })}
    </svg>
  );
}

function Modes({operations}: {operations: DbOperation[]}) {
  return (
    <>
      {(["read", "write"] as const).filter((mode) => operations.some((operation) => operation.mode === mode))
        .map((mode) => <small key={mode} className={`cbt-mode cbt-${mode}`}>{mode}</small>)}
    </>
  );
}

export function DatabaseView(props: BlockProps<DatabaseLensBlock>) {
  const {block, actions} = props;
  const {tables, useCases} = block;
  const [subId, select] = useSelected(props);
  const owning = useCases.find((useCase) => useCase.id === subId || useCase.operations.some((operation) => operation.id === subId));
  const [held, setHeld] = useState(owning?.id);
  if (owning && owning.id !== held) setHeld(owning.id);     // a selection elsewhere brings its use case with it
  const current = owning ?? useCases.find((useCase) => useCase.id === held) ?? useCases[0];
  const operations = current?.operations ?? [];
  const operation = operations.find((one) => one.id === subId);
  const table = tables.find((one) => one.id === (operation?.table ?? subId));
  const names = fieldNames(tables);
  const lit = new Set(operation?.fields);
  return (
    <Panel kind="database_lens" title={block.title}>
      <div className="cbt-cases" role="group" aria-label="Use case">
        {useCases.map((useCase) => (
          <button key={useCase.id} type="button" aria-pressed={useCase.id === current?.id}
            onClick={() => {
              setHeld(useCase.id);
              select(useCase.id);
            }}>{useCase.label}</button>
        ))}
      </div>
      {current?.description && <p className="cbt-none">{current.description}</p>}
      <div className="cbt-columns">
        <div className="cbt-schema">
          <References tables={tables} lit={lit} />
          <div className="cbt-tables" onKeyDown={stepFocus}>
            {tables.map((one) => {
              const here = operations.filter((used) => used.table === one.id);
              return (
                <section key={one.id} className={here.length ? "cbt-table cbt-used" : "cbt-table"} aria-label={`Table ${one.label}`}>
                  <button type="button" data-cbt-item aria-pressed={one.id === subId} className="cbt-table-head" onClick={() => select(one.id)}>
                    <strong>{one.label}</strong> <Modes operations={here} />
                  </button>
                  <ul>
                    {one.fields.map((field) => (
                      <li key={field.id} className={lit.has(field.id) ? "cbt-column cbt-on" : "cbt-column"}>
                        <span>{field.name}</span>
                        {field.type && <small>{field.type}</small>}
                        {field.key && <small className="cbt-key">{field.key === "primary" ? "PK" : "FK"}</small>}
                        {field.references !== undefined && <small>→ {names.get(field.references)}</small>}
                        <Modes operations={here.filter((used) => used.fields.includes(field.id))} />
                      </li>
                    ))}
                  </ul>
                </section>
              );
            })}
          </div>
        </div>
        <section aria-label="Operations" onKeyDown={stepFocus}>
          <h4>Operations</h4>
          {!operations.length && <p className="cbt-none">None in this use case.</p>}
          <ol className="cbt-operations">
            {operations.map((one) => {
              const target = tables.find((held) => held.id === one.table)!;
              const fields = one.fields.map((id) => target.fields.find((field) => field.id === id)?.name);
              return (
                <li key={one.id}>
                  <button type="button" data-cbt-item aria-pressed={one.id === subId} onClick={() => select(one.id)}>
                    <small className={`cbt-mode cbt-${one.mode}`}>{one.mode}</small>{" "}
                    {one.label ? `${one.label} · ` : ""}{target.label}{fields.length > 0 && `: ${fields.join(", ")}`}
                  </button>
                </li>
              );
            })}
          </ol>
        </section>
      </div>
      {table && (
        <Detail title={operation ? `${operation.mode} ${table.label}` : `Table ${table.label}`}>
          {operation && <Sources refs={operation.ref ? [operation.ref] : undefined} actions={actions} label="Operation source" />}
          <Sources refs={table.schemaRefs} actions={actions} label="Schema source" />
        </Detail>
      )}
    </Panel>
  );
}

function TableRows({block, change}: {block: DatabaseLensBlock; change: Change<DatabaseLensBlock>}) {
  const names = fieldNames(block.tables);
  return (
    <>
      {block.tables.map((table, t) => (
        <Row key={table.id} name={`table ${table.label}`} index={t} count={block.tables.length} change={change} list={(draft) => draft.tables}>
          <Text label="Name" value={table.label} commit={(label) => change((draft) => void (draft.tables[t].label = label))} />
          {table.fields.map((field, f) => (
            <Row key={field.id} name={`field ${table.label}.${field.name}`} index={f} count={table.fields.length}
              change={change} list={(draft) => draft.tables[t].fields}>
              <Text label="Name" value={field.name} commit={(name) => change((draft) => void (draft.tables[t].fields[f].name = name))} />
              <Text label="Type" value={field.type ?? ""} commit={(type) => change((draft) => put(draft.tables[t].fields[f], "type", type))} />
              <Pick label="Key" value={field.key ?? ""} options={[["", "none"], "primary", "foreign"]}
                pick={(key) => change((draft) => put(draft.tables[t].fields[f], "key", key || undefined))} />
              <Pick label="References" value={field.references ?? ""} options={[["", "nothing"], ...names]}
                pick={(to) => change((draft) => put(draft.tables[t].fields[f], "references", to))} />
            </Row>
          ))}
          <Add what={`field to ${table.label}`} add={() => change((draft) => void draft.tables[t].fields.push({id: crypto.randomUUID(), name: "field"}))} />
          <RefsEdit refs={table.schemaRefs}
            set={(edit) => change((draft) => put(draft.tables[t], "schemaRefs", edit(draft.tables[t].schemaRefs ?? [])))} />
        </Row>
      ))}
      <Add what="table" add={() => change((draft) => void draft.tables.push({id: crypto.randomUUID(), label: "table", fields: []}))} />
    </>
  );
}

function UseCaseRows({block, change}: {block: DatabaseLensBlock; change: Change<DatabaseLensBlock>}) {
  const targets = block.tables.map((table): [string, string] => [table.id, table.label]);
  return (
    <>
      {block.useCases.map((useCase, u) => (
        <Row key={useCase.id} name={`use case ${useCase.label}`} index={u} count={block.useCases.length}
          change={change} list={(draft) => draft.useCases}>
          <Text label="Name" value={useCase.label} commit={(label) => change((draft) => void (draft.useCases[u].label = label))} />
          <Text label="Description" value={useCase.description ?? ""}
            commit={(text) => change((draft) => put(draft.useCases[u], "description", text))} />
          {useCase.operations.map((operation, o) => {
            const here = (draft: DatabaseLensBlock) => draft.useCases[u].operations[o];
            return (
              <Row key={operation.id} name={`operation ${o + 1} of ${useCase.label}`} index={o} count={useCase.operations.length}
                change={change} list={(draft) => draft.useCases[u].operations}>
                <Text label="Label" value={operation.label ?? ""} commit={(label) => change((draft) => put(here(draft), "label", label))} />
                <Pick label="Mode" value={operation.mode} options={["read", "write"]} pick={(mode) => change((draft) => void (here(draft).mode = mode))} />
                <Pick label="Table" value={operation.table} options={targets} pick={(to) => change((draft) => void (here(draft).table = to))} />
                {block.tables.find((table) => table.id === operation.table)?.fields.map((field) => (
                  <label key={field.id} className="cbt-check">
                    <input type="checkbox" checked={operation.fields.includes(field.id)}
                      onChange={(event) => {
                        const on = event.target.checked;
                        change((draft) => {
                          const held = here(draft).fields.filter((id) => id !== field.id);
                          here(draft).fields = on ? [...held, field.id] : held;
                        });
                      }} />
                    {field.name}
                  </label>
                ))}
                <RefsEdit one refs={operation.ref ? [operation.ref] : []}
                  set={(edit) => change((draft) => put(here(draft), "ref", edit(here(draft).ref ? [here(draft).ref!] : [])[0]))} />
              </Row>
            );
          })}
          <Add what={`operation to ${useCase.label}`} disabled={!block.tables.length} add={() => change((draft) => {
            draft.useCases[u].operations.push({id: crypto.randomUUID(), mode: "read", table: draft.tables[0].id, fields: []});
          })} />
        </Row>
      ))}
      <Add what="use case" add={() => change((draft) => void draft.useCases.push({id: crypto.randomUUID(), label: "use case", operations: []}))} />
    </>
  );
}

export function DatabaseEditor(props: BlockProps<DatabaseLensBlock>) {
  return (
    <>
      <DatabaseView {...props} />
      <EditPanel {...props}>
        {(change) => (
          <>
            <TableRows block={props.block} change={change} />
            <UseCaseRows block={props.block} change={change} />
          </>
        )}
      </EditPanel>
    </>
  );
}
