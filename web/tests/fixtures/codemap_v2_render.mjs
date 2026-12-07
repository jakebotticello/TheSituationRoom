// Synthetic Code map v2 document for the renderer tests. Not read from any repo. engi2 owns the schema fixture (codemap_v2.json);
// this one only exercises the viewer: hierarchy, a cycle, a shared boundary, repeated flow nodes, a missing file, hostile text.
export const HOSTILE = `<img src=x onerror="window.__pwned=1">`;

const ent = (id, kind, label, parent, extra = {}) => ({id, kind, label, parent, status: "present", provenance: "observed", ...extra});
const file = (path, parent, label, extra = {}) => ent(`file:${path}`, "file", label || path.split("/").pop(), parent, {location: {path}, ...extra});
const edge = (id, source, target, kind, provenance = "observed", line = 10) =>
  ({id, source, target, kind, label: `${kind} ${id}`, provenance, evidence: [{extractor: "import-scan/1", location: {path: source.replace(/^file:/, ""), line}, certainty: provenance === "inferred" ? "pattern" : "exact"}]});

export function doc(over = {}) {
  const entities = [
    ent("proj", "project", "TSaR", null),
    ent("part:web", "subsystem", "Cockpit", "proj", {summary: "The page the owner works in", provenance: "maintained"}),
    ent("part:core", "subsystem", "Room core", "proj", {summary: "The daemon that owns every seat", provenance: "maintained"}),
    ent("part:rules", "subsystem", "Approvals", "proj", {summary: "Judges every command and file change", provenance: "maintained"}),
    ent("part:lonely", "subsystem", "Tools", "proj", {summary: "Standalone helpers with no wires", provenance: "maintained"}),
    file("web/room.js", "part:web", "room.js"),
    file("room/server.py", "part:core", "server.py"),
    file("room/mcp.py", "part:core", "mcp.py"),
    file("room/db.py", "part:core", "db.py"),
    file("room/ghost.py", "part:core", "ghost.py", {status: "missing"}),
    file("room/rules.py", "part:rules", "rules.py", {git: {status: "M"}}),
    file("tools/x.py", "part:lonely", "x.py"),
    ent("symbol:room/rules.py:Judge.decide", "symbol", "Judge.decide", "file:room/rules.py", {location: {path: "room/rules.py", line: 731, endLine: 800}}),
    ent("file:evil", "file", HOSTILE, "part:core", {location: {path: "room/evil.py"}, summary: HOSTILE}),
  ];
  const edges = [
    edge("e1", "file:web/room.js", "file:room/server.py", "http", "inferred", 212),
    edge("e2", "file:room/server.py", "file:room/mcp.py", "imports"),
    edge("e3", "file:room/mcp.py", "file:room/rules.py", "approval"),
    edge("e4", "file:room/rules.py", "file:room/db.py", "imports"),
    edge("e5", "file:room/mcp.py", "file:room/db.py", "imports"),
    edge("e6", "file:room/db.py", "file:room/server.py", "imports"),      // a cycle: server -> mcp -> db -> server
    edge("e7", "file:room/mcp.py", "file:room/server.py", "imports"),      // the same two cards in both directions
    edge("e8", "file:room/server.py", "file:room/db.py", "imports"),      // a second base edge folded into one display edge
  ];
  const flows = [{
    id: "approval", label: "Approval", summary: "How a tool call is judged", provenance: "maintained", steps: [
      {source: "file:room/mcp.py", target: "file:room/rules.py", edge: "e3", note: "A chair asks the rules to judge its call"},
      {source: "file:room/rules.py", target: "file:room/db.py", edge: "e4", note: "The verdict is recorded"},
      {source: "file:room/db.py", target: "file:room/server.py", edge: "e6", note: "The cockpit reads it back"},
      {source: "file:room/server.py", target: "file:room/mcp.py", edge: "e2", note: "The reply returns to the chair"},
      {source: "file:room/mcp.py", target: "file:room/server.py", unresolved: true, note: "Return to the chair has no declared edge"},      // S1: ends and note, no edge key
    ],
  }];
  return {
    schema: 2,
    project: {arc: "A", label: "TSaR", repoKey: "rk-1", profile: "tsar"},
    snapshot: {id: "snap-1", head: "abc", dirty: true, builtAt: "2026-10-28T00:00:00Z", extractorVersion: "x/1", consistent: true, complete: true},
    coverage: {parsed: 9},
    entities, edges, flows, issues: [],
    ...over,
  };
}
