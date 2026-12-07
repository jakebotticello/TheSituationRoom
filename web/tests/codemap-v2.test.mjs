import assert from "node:assert/strict";
import {existsSync, readFileSync} from "node:fs";
import test from "node:test";
import * as G from "../codemap/graph.js";
import {layout, layoutNow, LayoutStale} from "../codemap/layout.js";
import {doc} from "./fixtures/codemap_v2_render.mjs";

const model = (over) => G.validate(doc(over));
const refuses = (fn, re) => assert.throws(fn, (e) => e instanceof G.GraphError && re.test(e.message), String(re));
const mut = (fn) => { const d = doc(); fn(d); return () => G.validate(d); };

test("a good document validates and indexes", () => {
  const m = model();
  assert.equal(m.roots.length, 1);
  assert.deepEqual(G.ancestors(m, "file:room/rules.py"), ["part:rules", "proj"]);
  assert.equal(G.drillable(m, "part:core"), true);
  assert.equal(G.drillable(m, "file:room/db.py"), false);
});

test("validation names the first defect", () => {
  refuses(() => G.validate({...doc(), schema: 1}), /unsupported code map schema 1/);
  refuses(mut((d) => { d.edges[0].target = "nope"; }), /dangling endpoint/);
  refuses(mut((d) => { d.entities.push({...d.entities[1]}); }), /duplicate entity id/);
  refuses(mut((d) => { d.entities[1].parent = "part:core"; d.entities[2].parent = "part:web"; }), /hierarchy cycle/);
  refuses(mut((d) => { d.entities[5].location.path = "/etc/passwd"; }), /project-relative/);
  refuses(mut((d) => { d.entities[5].location.path = "a/../b"; }), /project-relative/);
  refuses(mut((d) => { d.entities[5].location.line = 0; }), /positive integer/);
  refuses(mut((d) => { d.entities[5].kind = "blob"; }), /unknown kind/);
  refuses(mut((d) => { d.edges[0].kind = "css"; }), /unknown kind/);
  refuses(mut((d) => { d.flows[0].steps[0].edge = "e4"; }), /does not join the step's endpoints/);
  refuses(mut((d) => { d.flows[0].steps[0].edge = "zz"; }), /does not exist/);
  refuses(mut((d) => { delete d.flows[0].steps[0].edge; }), /names no edge/);
  refuses(mut((d) => { d.flows[0].steps[0].edges = ["e3"]; }), /ONE edge as "edge"/);
  refuses(mut((d) => { d.flows[0].steps[4].edge = "e3"; }), /unresolved step names no edge/);
  refuses(mut((d) => { delete d.project.repoKey; }), /repoKey/);
});

test("the core level lifts file edges to cards and keeps the contributing edge ids", () => {
  const m = model(), p = G.project(m, "part:core");
  assert.deepEqual(p.cards.slice().sort(), ["file:evil", "file:room/db.py", "file:room/ghost.py", "file:room/mcp.py", "file:room/server.py"]);
  const find = (a, b, kind) => p.edges.find((e) => e.source === `file:room/${a}` && e.target === `file:room/${b}` && e.kind === kind);
  assert.deepEqual(find("server.py", "mcp.py", "imports").edgeIds, ["e2"]);
  assert.deepEqual(find("mcp.py", "server.py", "imports").edgeIds, ["e7"], "the return direction is its own wire");
  assert.deepEqual(find("db.py", "server.py", "imports").edgeIds, ["e6"], "a cycle is kept, not dropped");
});

test("an edge across the group edge becomes a boundary connector named for the outside part", () => {
  const p = G.project(model(), "part:core");
  const inn = p.boundary.find((b) => b.side === "in" && b.far === "part:web");
  assert.equal(inn.peer, "file:room/server.py");
  assert.deepEqual(inn.edgeIds, ["e1"]);
  assert.equal(inn.provenance, "inferred");
  assert.ok(p.boundary.some((b) => b.side === "out" && b.far === "part:rules" && b.peer === "file:room/mcp.py"));
  assert.ok(p.boundary.some((b) => b.side === "in" && b.far === "part:rules" && b.peer === "file:room/db.py"));
});

test("the top level folds parallel edges and counts internal ones instead of drawing self wires", () => {
  const d = doc();
  d.edges.push({id: "e9", source: "file:room/db.py", target: "file:room/rules.py", kind: "approval", label: "x", provenance: "observed", evidence: []});
  d.edges.push({id: "e10", source: "file:room/server.py", target: "file:room/rules.py", kind: "approval", label: "y", provenance: "observed", evidence: []});
  const p = G.project(G.validate(d), "proj");
  assert.deepEqual(p.cards, ["part:web", "part:core", "part:rules", "part:lonely"]);
  const coreToRules = p.edges.find((e) => e.source === "part:core" && e.target === "part:rules");
  assert.deepEqual(coreToRules.edgeIds.sort(), ["e10", "e3", "e9"]);
  assert.equal(p.edges.filter((e) => e.source === e.target).length, 0);
  assert.equal(p.internal.get("part:core"), 5, "e2, e5, e6, e7, e8 stay inside Room core");
  assert.equal(p.boundary.length, 0);
});

test("an inferred edge is never merged into an observed one", () => {
  const d = doc();
  d.edges.push({id: "e11", source: "file:web/room.js", target: "file:room/server.py", kind: "http", label: "z", provenance: "observed", evidence: []});
  const p = G.project(G.validate(d), "proj");
  assert.equal(p.edges.filter((e) => e.source === "part:web" && e.target === "part:core").length, 2);
});

test("search is plain text, ranked label, path, summary, and bounded", () => {
  const m = model();
  const r = G.search(m, "rules");
  assert.equal(r.hits[0].id, "file:room/rules.py", "a label match outranks a path or summary match");
  assert.equal(r.hits[0].field, "label");
  assert.deepEqual(G.search(m, "   ").hits, []);
  assert.deepEqual(G.search(m, ".*").hits, [], "a regex is just characters");
  const hit = G.search(m, "Judge.decide").hits[0];
  assert.deepEqual(hit.trail, ["TSaR", "Approvals", "rules.py"]);
  assert.ok(G.search(m, "e", 3).hits.length <= 3);
  assert.equal(G.search(m, "e", 3).more, true);
});

test("dependency and path queries are bounded and say so", () => {
  const m = model();
  const out = G.neighbors(m, "file:room/mcp.py", "out");
  assert.ok(out.ids.has("file:room/rules.py") && out.ids.has("file:room/db.py"));
  assert.equal(G.neighbors(m, "file:room/mcp.py", "out", {nodes: 2}).truncated, true);
  const found = G.findPath(m, "file:web/room.js", "file:room/db.py");
  assert.equal(found.status, "found");
  assert.deepEqual(found.edges, ["e1", "e8"], "the shortest route, server.py to db.py directly");
  assert.deepEqual(found.provenance.sort(), ["inferred", "observed"]);
  assert.equal(G.findPath(m, "file:room/db.py", "file:web/room.js").status, "none");
  assert.equal(G.findPath(m, "file:web/room.js", "file:room/db.py", {depth: 1}).status, "bounded");
  assert.equal(G.findPath(m, "file:room/db.py", "file:room/db.py").status, "found");
});

test("change marks read S1's porcelain code and say it in words", () => {
  const m = model();
  assert.equal(G.changeState(m.byId.get("file:room/rules.py")), "modified");
  assert.equal(G.changeState({git: {status: "??"}}), "untracked");
  assert.equal(G.changeState({git: {status: "Z"}}), "Z", "an unknown code is shown as it came");
  assert.equal(G.changeState({}), null);
  assert.equal(G.changeState({git: {state: "modified"}}), null, "the old field name is not read");
});

test("change marks roll up to parents by file count", () => {
  const counts = G.changedCounts(model());
  assert.equal(counts.get("part:rules"), 1);
  assert.equal(counts.get("proj"), 1);
  assert.equal(counts.has("part:core"), false);
});

test("a flow keeps its order, its repeated nodes and its unresolved step", () => {
  const m = model(), steps = G.flowSteps(m, "approval", new Set(G.project(m, "proj").cards));
  assert.equal(steps.length, 5);
  assert.deepEqual(steps.slice(0, 4).map((s) => `${s.from}>${s.to}`), ["part:core>part:rules", "part:rules>part:core", "part:core>part:core", "part:core>part:core"]);
  assert.equal(steps[4].unresolved, true);
  assert.throws(() => G.flowSteps(m, "nope"), G.GraphError);
});

// The producer's own fixture (S1, engi2): the viewer must accept exactly what the server emits. Skipped only where S1 has not landed.
const S1 = new URL("./fixtures/codemap_v2.json", import.meta.url);
test("S1's shared fixture validates and projects", {skip: !existsSync(S1) && "S1 fixture not in this tree"}, () => {
  const m = G.validate(JSON.parse(readFileSync(S1, "utf8")));
  assert.ok(m.doc.entities.length > 0 && m.doc.flows.length > 0);
  const top = m.roots.length === 1 ? m.roots[0] : null, p = G.project(m, top);
  assert.ok(p.cards.length > 0);
  for (const f of m.doc.flows) assert.equal(G.flowSteps(m, f.id, new Set(p.cards)).length, f.steps.length);
  assert.ok(m.doc.entities.some((e) => G.changeState(e)), "the fixture carries at least one git mark the viewer reads");
});

test("hostile strings are only data here", () => {
  const e = model().byId.get("file:evil");
  assert.equal(e.label, '<img src=x onerror="window.__pwned=1">');
});

const sizes = (ids) => ids.map((id) => ({id, w: 232, h: 104}));
const overlap = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

test("layout puts sources left of targets, boundaries at the edges, and no card on another", () => {
  const m = model(), p = G.project(m, "part:core");
  const input = {cards: sizes(p.cards), edges: p.edges, boundary: p.boundary.map((b) => ({id: b.id, side: b.side, peer: b.peer, w: 168, h: 64}))};
  const r = layoutNow(input), pos = r.positions;
  const inX = Math.min(...p.boundary.filter((b) => b.side === "in").map((b) => pos.get(b.id).x));
  const outX = Math.max(...p.boundary.filter((b) => b.side === "out").map((b) => pos.get(b.id).x));
  const cardsX = p.cards.filter((id) => !r.loose.includes(id)).map((id) => pos.get(id).x);      // the loose strip is below, not a column
  assert.ok(inX < Math.min(...cardsX) && outX > Math.min(...cardsX));
  const all = [...pos.values()];
  for (let i = 0; i < all.length; i++) for (let j = i + 1; j < all.length; j++) assert.ok(!overlap(all[i], all[j]), `cards ${i} and ${j} overlap`);
  for (const q of all) assert.ok(q.x >= 0 && q.y >= 0 && q.x + q.w <= r.width && q.y + q.h <= r.height, "everything, boundaries included, is inside the canvas");
  assert.deepEqual(r.loose, ["file:evil", "file:room/ghost.py"].sort());
  for (const e of p.edges) assert.ok(r.routes.has(`${e.source}>${e.target}`), `a route for ${e.source}>${e.target}`);
});

test("layout is deterministic and survives cycles", () => {
  const m = model(), p = G.project(m, "part:core");
  const input = {cards: sizes(p.cards), edges: p.edges};
  const a = layoutNow(input), b = layoutNow(input);
  assert.deepEqual([...a.positions], [...b.positions]);
  assert.deepEqual([...a.routes], [...b.routes]);
});

test("a superseded layout never publishes", async () => {
  const input = {cards: sizes(["a", "b"]), edges: [{source: "a", target: "b"}]};
  await assert.rejects(layout(input, {stale: () => true}), LayoutStale);
  let calls = 0;
  await assert.rejects(layout(input, {stale: () => ++calls > 1}), LayoutStale);
  const r = await layout(input);
  assert.equal(r.positions.size, 2);
});
