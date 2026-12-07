// Definitions, references, hover text and symbols from the room's language services, for the file and revision on
// screen. A service that is unavailable, or cannot speak for this revision, says so; no answer is invented for it.
import {useRef, useState} from "react";
import {message} from "../changes/read.ts";
import type {HostBridge} from "../contracts/bridge.ts";
import type {CodeSymbol, LanguageAnswer, Rev, SourceLocation} from "../contracts/types.ts";
import type {Viewer} from "./monaco.ts";

type Query = "definition" | "references" | "hover" | "symbols";
const LABELS: Record<Query, string> = {definition: "Definition", references: "References", hover: "Hover", symbols: "Symbols"};

type Asked = {query: Query} & ({answer?: LanguageAnswer; failed?: string});

function Place({at, go, children}: {at: SourceLocation; go: (at: SourceLocation) => void; children?: string}) {
  return <button type="button" onClick={() => go(at)}>{children ?? `${at.path}:${at.startLine}`}</button>;
}

function Symbols({symbols, go}: {symbols: CodeSymbol[]; go: (at: SourceLocation) => void}) {
  return (
    <ul className="cb-list">
      {symbols.map((symbol, index) => (
        <li key={index}>
          <Place at={symbol.location} go={go}>{`${symbol.kind} ${symbol.name}`}</Place>
          {symbol.children && <Symbols symbols={symbol.children} go={go} />}
        </li>
      ))}
    </ul>
  );
}

function Answer({asked, go}: {asked: Asked; go: (at: SourceLocation) => void}) {
  const label = LABELS[asked.query];
  if (asked.failed) return <p className="cb-fault" role="alert">{label} is unavailable: {asked.failed}</p>;
  const {answer} = asked;
  if (!answer) return <p className="cb-note" role="status">Asking…</p>;
  if (answer.status !== "ok") {
    const why = answer.status === "mismatch" ? "the language service cannot answer for this revision" : "unavailable";
    return <p className="cb-note" role="status">{label}: {why}.{answer.detail && ` ${answer.detail}`}</p>;
  }
  if (!answer.hover && !answer.locations.length && !answer.symbols.length) return <p className="cb-note" role="status">{label}: nothing found.</p>;
  return (
    <div role="status">
      {answer.hover && <pre tabIndex={0}>{answer.hover}</pre>}
      {answer.locations.length > 0 && <ul className="cb-list">{answer.locations.map((at, index) => <li key={index}><Place at={at} go={go} /></li>)}</ul>}
      <Symbols symbols={answer.symbols} go={go} />
    </div>
  );
}

/** Key it by what is on screen, so an answer never outlives its file. */
export function Lookup({bridge, rev, path, total, viewer, go}: {
  bridge: HostBridge; rev: Rev; path: string; total: number; viewer: Viewer | undefined; go: (at: SourceLocation) => void;
}) {
  const [asked, setAsked] = useState<Asked>();
  const turn = useRef(0);
  const pointed = () => {
    const {line, column} = viewer!.cursor();
    return {line: Math.min(line, total), column};          // never a line the room's file does not have
  };
  const ask = (query: Query) => {
    const mine = ++turn.current;
    const at = query === "symbols" ? {} : pointed();
    setAsked({query});
    bridge.call("lsp.query", {rev, path, query, ...at}).then(
      (answer) => mine === turn.current && setAsked({query, answer}),
      (error) => mine === turn.current && setAsked({query, failed: message(error)}),
    );
  };
  return (
    <div className="cb-lookup">
      <div className="cb-bar">
        {(Object.keys(LABELS) as Query[]).map((query) => (
          <button key={query} type="button" disabled={query !== "symbols" && (!viewer || !total)} onClick={() => ask(query)}>{LABELS[query]}</button>
        ))}
      </div>
      {asked && <Answer asked={asked} go={go} />}
    </div>
  );
}
