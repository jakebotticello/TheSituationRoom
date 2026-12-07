// The language-services panel under the source inspector: which servers can answer for the revision being read, and the
// open file's symbols, definitions, references and hovers. A server starts on the first question, not on opening a file.
import {useCallback, useEffect, useRef, useState, type ReactNode} from "react";
import {revName} from "../changes/coverage.ts";
import type {SurfaceModule, SurfaceProps} from "../contracts/renderers.ts";
import type {CodeSymbol, LanguageAnswer, LanguageServer, LspQueryArgs, Rev, SourceRef} from "../contracts/types.ts";
import "./languages.css";

type Query = LspQueryArgs["query"];
interface Held<T> {value?: T; problem?: string; waiting?: boolean}
interface Position {line: number; column: number}
type Open = (path: string, startLine: number, endLine: number, column: number) => void;
/** The column a click in this panel is about to open: a source link carries none. */
type Landing = {current: {path: string; column: number} | undefined};

/** The latest question's outcome; an earlier one still on its way is dropped when it lands. With `keep`, the last value
 *  stays while the next is on its way and when it fails. */
function useLatest<T>(keep = false): [Held<T>, (work: () => Promise<T>) => Promise<void>] {
  const [held, setHeld] = useState<Held<T>>({});
  const turn = useRef(0);
  const ask = useCallback((work: () => Promise<T>) => {
    const mine = ++turn.current;
    const hold = (next: Held<T>) => setHeld((last) => (keep ? {value: last.value, ...next} : next));
    hold({waiting: true});
    return work().then(
      (value) => void (mine === turn.current && hold({value})),
      (error) => void (mine === turn.current && hold({problem: String(error?.message ?? error)})),
    );
  }, []);
  return [held, ask];
}

const QUESTIONS: [Query, string][] = [["definition", "Definition"], ["references", "References"], ["hover", "Hover"]];

function Asks({what, ask}: {what: string; ask: (query: Query) => void}) {
  return (
    <>
      {QUESTIONS.map(([query, label]) => (
        <button key={query} type="button" aria-label={`${label} of ${what}`} onClick={() => ask(query)}>{label}</button>
      ))}
    </>
  );
}

function Symbols({symbols, open, ask}: {
  symbols: CodeSymbol[];
  open: (symbol: CodeSymbol) => void;
  ask: (query: Query, symbol: CodeSymbol) => void;
}) {
  return (
    <ul className="cb-list">
      {symbols.map((symbol, index) => (
        <li key={index}>
          <div className="cb-lsp-symbol">
            <button type="button" className="cb-lsp-link" onClick={() => open(symbol)}>
              {symbol.name} <span>{symbol.kind}, line {symbol.location.startLine}</span>
            </button>
            <Asks what={symbol.name} ask={(query) => ask(query, symbol)} />
          </div>
          {symbol.children && <Symbols symbols={symbol.children} open={open} ask={ask} />}
        </li>
      ))}
    </ul>
  );
}

function Answer({held, open}: {held: Held<LanguageAnswer>; open: Open}) {
  if (held.waiting) return <p className="cb-note" role="status">Asking the language server…</p>;
  if (held.problem) return <p className="cb-fault" role="alert">{held.problem}</p>;
  const answer = held.value;
  if (!answer) return null;
  if (answer.status !== "ok") {
    return <p className="cb-fault" role="alert">{answer.status === "mismatch" ? "Revision mismatch" : "Unavailable"}: {answer.detail}</p>;
  }
  return (
    <div className="cb-lsp-answer">
      {answer.hover && <pre>{answer.hover}</pre>}
      <ul className="cb-list">
        {answer.locations.map((at, index) => (
          <li key={index}>
            <button type="button" onClick={() => open(at.path, at.startLine, at.endLine, at.startColumn)}>
              {at.path}:{at.startLine}:{at.startColumn}
            </button>
          </li>
        ))}
      </ul>
      {!answer.hover && answer.locations.length === 0 && <p className="cb-note">No results.</p>}
      {answer.detail && <p className="cb-note">{answer.detail}</p>}
    </div>
  );
}

/** The open file's own part: the position asked about and its symbols. `children` is the revision's last answer. */
function File({source, landing, list, ask, open, refresh, children}: {
  source: SourceRef;
  landing: Landing;
  list: () => Promise<LanguageAnswer>;
  ask: (query: Query, at: Position) => void;
  open: Open;
  refresh: () => void;
  children: ReactNode;
}) {
  const [symbols, askSymbols] = useLatest<LanguageAnswer>();
  const [line, setLine] = useState(String(source.startLine));
  const [column, setColumn] = useState("1");
  // Every opening, of the same place too, moves the position there without discarding what was asked.
  useEffect(() => {
    const to = landing.current;
    landing.current = undefined;
    setLine(String(source.startLine));
    setColumn(String(to?.path === source.path ? to.column : 1));
  }, [source]);

  const position = {line: Number(line), column: Number(column)};
  const placed = Object.values(position).every((value) => Number.isInteger(value) && value >= 1);

  return (
    <>
      <div className="cb-lsp-row">
        <button type="button" onClick={() => void askSymbols(list).then(refresh)}>List symbols</button>
        <label>Line <input inputMode="numeric" size={5} value={line} onChange={(event) => setLine(event.target.value)} /></label>
        <label>Column <input inputMode="numeric" size={3} value={column} onChange={(event) => setColumn(event.target.value)} /></label>
        {placed && <Asks what="the position" ask={(what) => ask(what, position)} />}
      </div>
      {children}
      {symbols.value?.status === "ok" ? (
        <>
          <Symbols symbols={symbols.value.symbols}
            open={({location}) => open(source.path, location.startLine, location.endLine, location.startColumn)}
            ask={(what, {location}) => ask(what, {line: location.startLine, column: location.startColumn})} />
          {symbols.value.symbols.length === 0 && <p className="cb-note">No symbols.</p>}
          {symbols.value.detail && <p className="cb-note">{symbols.value.detail}</p>}
        </>
      ) : <Answer held={symbols} open={open} />}
    </>
  );
}

/** What belongs to the revision and survives moving between its files: the server states and the last answer. */
function Revision({bridge, actions, source, rev}: Pick<SurfaceProps, "bridge" | "actions"> & {source: SourceRef; rev: Rev}) {
  const [servers, askServers] = useLatest<LanguageServer[]>(true);
  const [answer, askAnswer] = useLatest<LanguageAnswer>();
  const [asked, setAsked] = useState("");
  const landing: Landing = useRef(undefined);
  const refresh = () => askServers(async () => (await bridge.call("lsp.status", {rev})).servers);
  useEffect(() => void refresh(), []);

  const query = (what: Query, at?: Position) => () => bridge.call("lsp.query", {rev, path: source.path, query: what, ...at});
  // A question may have started a server, or failed to: the states are read again after it.
  const ask = (what: Query, at: Position) => {
    setAsked(`${what} at ${source.path}:${at.line}:${at.column}`);
    void askAnswer(query(what, at)).then(refresh);
  };
  const open: Open = (path, startLine, endLine, column) => {
    landing.current = {path, column};
    actions.openSource({path, side: source.side, startLine, endLine, pin: rev});
  };
  const mismatch = servers.value?.find((server) => server.mismatch)?.mismatch;

  return (
    <section className="cb-lsp" aria-label="Language services">
      <header>
        <div>
          <h2>Language services</h2>
          <p className="cb-note">{source.path} · {source.side} @ {revName(rev)}</p>
        </div>
        <button type="button" onClick={() => void refresh()}>Refresh</button>
      </header>
      {servers.problem && <p className="cb-fault" role="alert">{servers.problem}</p>}
      {mismatch && <p className="cb-notice" role="status">Revision mismatch: {mismatch}</p>}
      <dl>
        {servers.value?.map((server) => (
          <div key={server.language} data-state={server.state}>
            <dt>{server.language}</dt>
            <dd>{server.state}{server.detail && `: ${server.detail}`}</dd>
          </div>
        ))}
      </dl>
      <File key={source.path} source={source} landing={landing} list={query("symbols")} ask={ask} open={open} refresh={refresh}>
        {asked && <p className="cb-note">Asked: {asked}</p>}
        <Answer held={answer} open={open} />
      </File>
    </section>
  );
}

function Languages({bridge, actions, selection}: SurfaceProps) {
  const source = selection?.ref;
  const rev = source?.pin;                                 // the workspace pins a link when it opens it
  if (!source || !rev) return <p className="cb-note">Open a source link to ask the language servers about it.</p>;
  return <Revision key={JSON.stringify([bridge.arc, rev])} bridge={bridge} actions={actions} source={source} rev={rev} />;
}

export const surface: SurfaceModule = {id: "languages", title: "Language services", Component: Languages};
