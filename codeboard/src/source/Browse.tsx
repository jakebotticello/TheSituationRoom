// The files of one pinned revision: walk its directories or search its text. Read-only.
import {useState} from "react";
import {useRead} from "../changes/read.ts";
import type {HostBridge} from "../contracts/bridge.ts";
import type {Rev} from "../contracts/types.ts";

export function Browse({bridge, rev, open}: {bridge: HostBridge; rev: Rev; open: (path: string, line?: number) => void}) {
  const [dir, setDir] = useState("");
  const [query, setQuery] = useState("");
  const [sought, setSought] = useState("");
  const at = JSON.stringify(rev);
  const tree = useRead(`${at} ${dir}`, () => bridge.call("source.tree", dir ? {rev, path: dir} : {rev})).got;
  const search = useRead(sought ? `${at} ${sought}` : null, () => bridge.call("source.search", {rev, query: sought})).got;
  return (
    <div className="cb-browse">
      <form onSubmit={(event) => { event.preventDefault(); setSought(query); }}>
        <input value={query} placeholder="Search this revision" aria-label="Search this revision" onChange={(event) => setQuery(event.target.value)} />
        <button type="submit">Search</button>
      </form>
      {search?.state === "reading" && <p className="cb-note" role="status">Searching…</p>}
      {search?.state === "failed" && <p className="cb-fault" role="alert">The search failed: {search.detail}</p>}
      {search?.state === "read" && (
        <>
          <p className="cb-note" role="status">
            {search.value.matches.length} {search.value.matches.length === 1 ? "match" : "matches"} for “{sought}”{search.value.truncated && ", and more not listed"}
          </p>
          <ul className="cb-list">
            {search.value.matches.map((match) => (
              <li key={`${match.path}:${match.line}`}>
                <button type="button" onClick={() => open(match.path, match.line)}>{match.path}:{match.line} <code>{match.text}</code></button>
              </li>
            ))}
          </ul>
        </>
      )}
      <p className="cb-where">
        <code>{dir || "/"}</code>
        {dir && <button type="button" onClick={() => setDir(dir.split("/").slice(0, -1).join("/"))}>Up</button>}
      </p>
      {tree?.state === "reading" && <p className="cb-note" role="status">Reading the files…</p>}
      {tree?.state === "failed" && <p className="cb-fault" role="alert">The files could not be listed: {tree.detail}</p>}
      {tree?.state === "read" && (
        <>
          <ul className="cb-list">
            {tree.value.entries.map((entry) => {
              const name = entry.path.slice(entry.path.lastIndexOf("/") + 1);
              return (
                <li key={entry.path}>
                  {entry.type === "link" ? <span>{name} (a link, not followed)</span> : (
                    <button type="button" onClick={() => (entry.type === "dir" ? setDir(entry.path) : open(entry.path))}>
                      {name}{entry.type === "dir" && "/"}
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
          {tree.value.truncated && <p className="cb-note">Not every entry is listed.</p>}
        </>
      )}
    </div>
  );
}
