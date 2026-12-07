// Code map v2 graph model: validation, hierarchy projection, search, bounded queries. Pure data in, data out, no DOM.
// The server's base graph (Code_Map_Graph_Contract.md) is never altered; every view here is derived from it.
export const SCHEMA = 2;
export const KINDS = ["project", "subsystem", "group", "file", "symbol", "endpoint", "external"];
export const EDGE_KINDS = ["imports", "declares", "http", "sse", "event", "approval", "process"];
export const STATUSES = ["present", "missing", "deleted", "unparsed", "unsupported"];
const PROVENANCE = ["maintained", "observed", "inferred"];
export const LIMITS = {results: 40, nodes: 400, depth: 12};

export class GraphError extends Error {}
const bad = (msg) => { throw new GraphError(msg); };
const isObj = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
const need = (cond, msg) => { if (!cond) bad(msg); };

function checkLocation(loc, where) {
  if (loc === undefined || loc === null) return;
  need(isObj(loc) && typeof loc.path === "string" && loc.path, `${where}: location needs a path`);
  const parts = loc.path.split("/");
  need(!/^([a-zA-Z]:|[\\/])/.test(loc.path) && !loc.path.includes("\\") && !parts.some((p) => p === ".." || p === "" || p === "."),
    `${where}: location path must be project-relative, got ${JSON.stringify(loc.path)}`);
  for (const k of ["line", "endLine"]) need(loc[k] === undefined || (Number.isInteger(loc[k]) && loc[k] > 0), `${where}: ${k} must be a positive integer`);
}

// Validate a /api/codemap v2 document and index it. Throws GraphError naming the first defect: the viewer shows it, never a half graph.
export function validate(doc) {
  need(isObj(doc), "the code map response is not an object");
  need(doc.schema === SCHEMA, `unsupported code map schema ${JSON.stringify(doc.schema)} (this viewer reads ${SCHEMA})`);
  for (const k of ["project", "snapshot", "coverage"]) need(isObj(doc[k]), `the code map response has no ${k}`);
  for (const k of ["entities", "edges", "flows", "issues"]) need(Array.isArray(doc[k]), `the code map response has no ${k} list`);
  need(typeof doc.project.repoKey === "string" && doc.project.repoKey, "the code map response has no project.repoKey");
  need(typeof doc.snapshot.id === "string" && doc.snapshot.id, "the code map response has no snapshot.id");

  const byId = new Map(), children = new Map();
  for (const e of doc.entities) {
    need(isObj(e) && typeof e.id === "string" && e.id, "an entity has no id");
    need(!byId.has(e.id), `duplicate entity id ${e.id}`);
    need(KINDS.includes(e.kind), `entity ${e.id}: unknown kind ${JSON.stringify(e.kind)}`);
    need(typeof e.label === "string" && e.label, `entity ${e.id}: no label`);
    need(e.status === undefined || STATUSES.includes(e.status), `entity ${e.id}: unknown status ${JSON.stringify(e.status)}`);
    need(e.provenance === undefined || PROVENANCE.includes(e.provenance), `entity ${e.id}: unknown provenance`);
    checkLocation(e.location, `entity ${e.id}`);
    need(e.kind !== "file" || e.location, `file entity ${e.id} has no location`);
    byId.set(e.id, e);
  }
  for (const e of doc.entities) {
    if (e.parent === undefined || e.parent === null) continue;
    need(byId.has(e.parent), `entity ${e.id}: parent ${e.parent} does not exist`);
    if (!children.has(e.parent)) children.set(e.parent, []);
    children.get(e.parent).push(e.id);
  }
  const depth = new Map();
  for (const e of doc.entities) {      // a parent chain longer than the entity count is a cycle
    let n = 0, at = e;
    while (at.parent != null) { at = byId.get(at.parent); need(++n <= doc.entities.length, `hierarchy cycle through ${e.id}`); }
    depth.set(e.id, n);
  }

  const edgesById = new Map(), out = new Map(), into = new Map();
  for (const x of doc.edges) {
    need(isObj(x) && typeof x.id === "string" && x.id, "an edge has no id");
    need(!edgesById.has(x.id), `duplicate edge id ${x.id}`);
    need(EDGE_KINDS.includes(x.kind), `edge ${x.id}: unknown kind ${JSON.stringify(x.kind)}`);
    need(byId.has(x.source) && byId.has(x.target), `edge ${x.id}: dangling endpoint`);
    need(PROVENANCE.includes(x.provenance), `edge ${x.id}: unknown provenance ${JSON.stringify(x.provenance)}`);
    need(x.evidence === undefined || Array.isArray(x.evidence), `edge ${x.id}: evidence must be a list`);
    for (const ev of x.evidence || []) checkLocation(ev && ev.location, `edge ${x.id} evidence`);
    edgesById.set(x.id, x);
    for (const [map, key] of [[out, x.source], [into, x.target]]) { if (!map.has(key)) map.set(key, []); map.get(key).push(x.id); }
  }
  const flows = new Map();
  for (const f of doc.flows) {
    need(isObj(f) && typeof f.id === "string" && f.id && Array.isArray(f.steps), "a flow needs an id and steps");
    need(!flows.has(f.id), `duplicate flow id ${f.id}`);
    f.steps.forEach((s, i) => {
      const where = `flow ${f.id} step ${i + 1}`;
      need(!("edges" in s), `${where}: a step names ONE edge as "edge", not a list "edges"`);      // the producer's shape; an unhandled key is refused by name
      if (s.unresolved) { need(!("edge" in s), `${where}: an unresolved step names no edge`); return; }      // a visible unresolved step needs no edge
      need(byId.has(s.source) && byId.has(s.target), `${where}: dangling endpoint`);
      need(typeof s.edge === "string" && s.edge, `${where}: names no edge`);
      const x = edgesById.get(s.edge);
      need(x, `${where}: edge ${s.edge} does not exist`);
      need(x.source === s.source && x.target === s.target, `${where}: edge ${s.edge} does not join the step's endpoints`);
    });
    flows.set(f.id, f);
  }
  return {doc, byId, children, depth, edgesById, out, into, flows, roots: doc.entities.filter((e) => e.parent == null).map((e) => e.id)};
}

export const entity = (m, id) => m.byId.get(id);
export function ancestors(m, id) {      // nearest parent first
  const list = [];
  for (let at = m.byId.get(id); at && at.parent != null; at = m.byId.get(at.parent)) list.push(at.parent);
  return list;
}
export const kidsOf = (m, id) => (id == null ? m.roots : m.children.get(id) || []);
export const drillable = (m, id) => (m.children.get(id) || []).length > 0;
// The scope to show for an entity: the group that holds it, so a search hit or a path's end is seen among its siblings.
export const scopeOf = (m, id) => m.byId.get(id)?.parent ?? null;

// Where an endpoint lands in a view whose visible cards are `visible`: the nearest visible ancestor-or-self, else null (outside).
export function lift(m, id, visible) {
  for (let at = id; at != null; at = m.byId.get(at)?.parent) if (visible.has(at)) return at;
  return null;
}

// Project the base edges onto the cards of one level. `scope` is the entity drilled into (null at the top); its children are the cards.
// An edge between two cards becomes one display edge per (source, target, kind, provenance), keeping its contributing base edge ids.
// An edge with one end inside a card and the other outside the scope becomes a boundary connector, grouped by the outside entity's
// topmost ancestor below the lowest common ancestor. An edge inside one card only adds to that card's internal count.
export function project(m, scope) {
  const cards = kidsOf(m, scope), visible = new Set(cards), edges = new Map(), boundary = new Map(), internal = new Map();
  const chain = new Set(scope == null ? [] : [scope, ...ancestors(m, scope)]);
  const outsideAnchor = (id) => {      // the outside entity shown on the connector: the child of the shared ancestor on id's side
    const up = [id, ...ancestors(m, id)];
    const k = up.findIndex((a) => chain.has(a));
    return k <= 0 ? up[0] : up[k - 1];
  };
  for (const x of m.doc.edges) {
    const a = lift(m, x.source, visible), b = lift(m, x.target, visible);
    if (a && b) {
      if (a === b) { internal.set(a, (internal.get(a) || 0) + 1); continue; }
      const key = `${a}\u0000${b}\u0000${x.kind}\u0000${x.provenance}`;
      const hit = edges.get(key) || {id: `d:${a}>${b}:${x.kind}:${x.provenance}`, source: a, target: b, kind: x.kind, provenance: x.provenance, edgeIds: []};
      hit.edgeIds.push(x.id); edges.set(key, hit);
    } else if (a || b) {
      const inner = a || b, far = outsideAnchor(a ? x.target : x.source), side = a ? "out" : "in";
      const key = `${side}\u0000${inner}\u0000${far}\u0000${x.kind}\u0000${x.provenance}`;
      const hit = boundary.get(key) || {id: `b:${side}:${inner}:${far}:${x.kind}:${x.provenance}`, side, peer: inner, far, kind: x.kind, provenance: x.provenance, edgeIds: []};
      hit.edgeIds.push(x.id); boundary.set(key, hit);
    }
  }
  return {scope, cards, edges: [...edges.values()], boundary: [...boundary.values()], internal};
}

// Plain-text search: case-folded substring over label, summary and path. No regex, no eval of the query. Ranked label, path, summary.
export function search(m, query, limit = LIMITS.results) {
  const q = String(query).trim().toLowerCase();
  if (!q) return {hits: [], more: false};
  const hits = [];
  let more = false;
  for (const e of m.doc.entities) {
    const field = e.label.toLowerCase().includes(q) ? 0 : (e.location?.path || "").toLowerCase().includes(q) ? 1 : (e.summary || "").toLowerCase().includes(q) ? 2 : -1;
    if (field < 0) continue;
    if (hits.length >= limit * 4) { more = true; break; }      // collection bound; ranking below sees at most this many
    hits.push({id: e.id, field: ["label", "path", "summary"][field], rank: field});
  }
  hits.sort((a, b) => a.rank - b.rank || m.byId.get(a.id).label.localeCompare(m.byId.get(b.id).label));
  if (hits.length > limit) more = true;
  return {hits: hits.slice(0, limit).map((h) => ({...h, trail: ancestors(m, h.id).reverse().map((id) => m.byId.get(id).label)})), more};
}

// Dependencies (dir "out") or dependents ("in") of an entity over the base edges, breadth first with a visited set and explicit bounds.
export function neighbors(m, id, dir, {depth = LIMITS.depth, nodes = LIMITS.nodes} = {}) {
  need(m.byId.has(id), `unknown entity ${id}`);
  const seen = new Set([id]), edgeIds = new Set(), index = dir === "out" ? m.out : m.into;
  let frontier = [id], truncated = false;
  for (let d = 0; d < depth && frontier.length && !truncated; d++) {
    const next = [];
    for (const at of frontier) for (const eid of index.get(at) || []) {
      const x = m.edgesById.get(eid), far = dir === "out" ? x.target : x.source;
      edgeIds.add(eid);
      if (seen.has(far)) continue;
      if (seen.size >= nodes) { truncated = true; break; }
      seen.add(far); next.push(far);
    }
    frontier = next;
  }
  return {ids: seen, edgeIds, truncated: truncated || frontier.length > 0};
}

// The shortest directed path of base edges from a to b within bounds. {status: "found" | "none" | "bounded", edges: [edge ids], kinds, provenance}.
// "none" means the search ran dry inside the bounds; "bounded" means a bound stopped it first, so no claim is made either way.
export function findPath(m, from, to, {depth = LIMITS.depth, nodes = LIMITS.nodes} = {}) {
  need(m.byId.has(from) && m.byId.has(to), "path endpoints must be known entities");
  if (from === to) return {status: "found", edges: [], kinds: [], provenance: []};
  const via = new Map([[from, null]]);
  let frontier = [from], hitBound = false;
  for (let d = 0; d < depth && frontier.length; d++) {
    const next = [];
    for (const at of frontier) for (const eid of m.out.get(at) || []) {
      const far = m.edgesById.get(eid).target;
      if (via.has(far)) continue;
      if (via.size >= nodes) { hitBound = true; continue; }
      via.set(far, eid);
      if (far === to) return pathResult(m, via, to);
      next.push(far);
    }
    frontier = next;
  }
  return {status: hitBound || frontier.length ? "bounded" : "none", edges: [], kinds: [], provenance: []};
}
function pathResult(m, via, to) {
  const edges = [];
  for (let at = to; via.get(at); at = m.edgesById.get(via.get(at)).source) edges.unshift(via.get(at));
  const xs = edges.map((id) => m.edgesById.get(id));
  return {status: "found", edges, kinds: [...new Set(xs.map((x) => x.kind))], provenance: [...new Set(xs.map((x) => x.provenance))]};
}

// Git change marks sit on file entities as entity.git = {status: <porcelain v1 code>} (S1's shape); a clean file has no git key. A parent counts the changed files below it.
export const GIT_WORDS = {M: "modified", A: "added", D: "deleted", R: "renamed", C: "copied", U: "unmerged", "??": "untracked"};
export const changeState = (e) => (e.git?.status ? GIT_WORDS[e.git.status] || e.git.status : null);      // porcelain code in, a word out
export function changedCounts(m) {
  const counts = new Map();
  for (const e of m.doc.entities) if (changeState(e)) for (const id of [e.id, ...ancestors(m, e.id)]) counts.set(id, (counts.get(id) || 0) + (e.kind === "file" ? 1 : 0));
  return counts;
}

// A flow's steps in order, each with its base edges resolved, and the endpoints lifted to a level's cards. Order and repeats are kept.
export function flowSteps(m, flowId, visible) {
  const f = m.flows.get(flowId);
  need(f, `unknown flow ${flowId}`);
  return f.steps.map((s, index) => s.unresolved
    ? {index, note: s.note || "", unresolved: true}
    : {index, note: s.note || "", edgeIds: [s.edge], source: s.source, target: s.target,
       from: visible ? lift(m, s.source, visible) : s.source, to: visible ? lift(m, s.target, visible) : s.target});
}
