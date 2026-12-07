// Code map v2 mount: the one entry the Project map calls. mount(body, {openFile, context, fetchGraph}) -> {title, setActive, dispose}.
// It owns fetch, state, the camera cache and the lifecycle; graph.js, layout.js, render.js and controls.js do the rest.
// Nothing here starts a scan while inactive, and every async result is checked against (room, arc, repoKey, schema, generation).
import * as G from "./graph.js";
import {layout, LayoutStale} from "./layout.js";
import {createCanvas, CARD} from "./render.js";
import * as C from "./controls.js";

const CSS_HREF = "/web/codemap/codemap.css";
const PLAY_MS = 1800;

function loadStyle() {      // lazy and once: the map's selectors never reach a page that does not mount it
  if (document.querySelector('link[data-codemap-css]')) return;
  const link = document.createElement("link");
  link.rel = "stylesheet"; link.href = CSS_HREF; link.dataset.codemapCss = "1";
  document.head.append(link);
}

export function mount(body, {openFile, context, fetchGraph} = {}) {
  loadStyle();
  const shell = C.buildShell(body);
  const ctl = new AbortController(), signal = ctl.signal;
  const ctx = () => (context ? context() : {});
  const readArc = () => ctx().arc ?? "";
  let model = null, stale = false, generation = 0, active = false, disposed = false, inflight = null, laying = 0, laid = null, timer = null;
  const S = {scope: null, sel: null, edge: null, focus: null, flow: null, step: 0, results: null, query: "", changed: false, pathFrom: null, pathTo: null};
  const cams = new Map();      // viewer state per (arc, repoKey, schema, scope): camera and selection, restored on the way back

  const canvas = createCanvas(shell.stage, {
    onSelect: (id) => pick(id), onDrill: (id) => drill(id), onEdge: (id) => { S.edge = id; S.sel = null; paint(); },
    onClear: () => { if (S.sel || S.edge) { S.sel = null; S.edge = null; paint(); } },
  });
  canvas.onResize(() => { if (model && laid) fitIfUntouched(); });
  let touched = false;      // the user moved the camera: a resize keeps it instead of refitting

  const key = (scope) => `${readArc()}|${model.doc.project.repoKey}|${G.SCHEMA}|${scope ?? ""}`;
  const tuple = () => `${readArc()}|${model ? model.doc.project.repoKey : ""}|${G.SCHEMA}|${generation}`;
  const current = (t) => !disposed && t === tuple();
  const topScope = () => (model && model.roots.length === 1 && model.byId.get(model.roots[0]).kind === "project" ? model.roots[0] : null);
  const label = (id) => model.byId.get(id).label;

  // ---------- fetch ----------
  async function load() {
    if (inflight) return inflight;      // two refreshes coalesce into one request
    const arc = readArc(), gen = ++generation, before = model;
    shell.cover.textContent = before ? "Refreshing…" : "Reading the code map…";
    const run = (async () => {
      try {
        const doc = await (fetchGraph ? fetchGraph(arc) : defaultFetch(arc));
        if (disposed || gen !== generation || arc !== readArc()) return;
        const next = G.validate(doc);
        const known = model && model.doc.project.repoKey === next.doc.project.repoKey && readArc() === arc;
        model = next; stale = next.doc.snapshot.state === "stale"; laid = null;      // S1 serves a stale snapshot with a top-level error
        if (!known) { cams.clear(); resetView(); }
        if (S.scope && !model.byId.has(S.scope)) S.scope = topScope();
        if (S.sel && !model.byId.has(S.sel)) S.sel = null;
        if (S.flow && !model.flows.has(S.flow)) stopFlow();
        const why = model.doc.error;
        C.paintBanner(shell.banner, stale ? {text: `Showing a stale snapshot${why && why.message ? `: ${String(why.message).slice(0, 200)}` : ""}. It may be out of date.`, retry: () => refresh()} : null);
        C.paintFlows(shell.flow, model.doc.flows, S.flow);
        await relayout(true);
      } catch (e) {
        if (disposed || gen !== generation) return;
        const kept = !!model;
        stale = kept;
        C.paintBanner(shell.banner, {text: kept ? `Refresh failed: ${e.message}. Showing the last good snapshot, which may be out of date.` : `The code map could not be read: ${e.message}`, retry: () => refresh()});
        shell.cover.textContent = kept ? "Last good snapshot" : "";
        if (kept) paint();
      }
    })();
    const p = run.finally(() => { if (inflight === p) inflight = null; });      // a newer request may already have replaced this one
    inflight = p;
    return p;
  }
  async function defaultFetch(arc) {
    const {api} = await import("/web/room.js");
    return api.getPrivate(`/api/codemap?arc=${encodeURIComponent(arc)}`);
  }
  function refresh() { return load(); }
  function resetView() { S.scope = topScope(); S.sel = null; S.edge = null; S.focus = null; S.results = null; S.pathFrom = null; stopFlow(); S.changed = false; }

  // ---------- layout (async; selection and search never come through here) ----------
  async function relayout(fit) {
    if (!model) return;
    const t = tuple(), seq = ++laying, proj = G.project(model, S.scope);
    const input = {
      cards: proj.cards.map((id) => ({id, w: CARD.w, h: CARD.h})),
      edges: proj.edges.map((e) => ({source: e.source, target: e.target})),
      boundary: proj.boundary.map((b) => ({id: b.id, side: b.side, peer: b.peer, w: CARD.boundaryW, h: CARD.boundaryH})),
    };
    try {
      const result = await layout(input, {stale: () => !current(t) || seq !== laying});
      laid = {scope: S.scope, snapshot: model.doc.snapshot.id, proj, result};
      paint();
      const saved = cams.get(key(S.scope));
      if (saved && !fit) { canvas.setCamera(saved.cam); touched = true; } else { canvas.fit(); touched = false; }
    } catch (e) {
      if (e instanceof LayoutStale) return;
      C.paintBanner(shell.banner, {text: `The map could not be laid out: ${e.message}`, retry: () => relayout(true)});
    }
  }
  const fitIfUntouched = () => { if (!touched) canvas.fit(); };

  // ---------- derived view ----------
  function focusLift() {
    if (!S.focus) return null;
    const out = new Set(), shown = new Set(laid.proj.cards);
    for (const id of S.focus.ids) { const c = G.lift(model, id, shown); if (c) out.add(c); }
    return out;
  }
  function flowNow() {
    if (!S.flow) return null;
    const steps = G.flowSteps(model, S.flow, new Set(laid.proj.cards));
    return {flow: model.flows.get(S.flow), steps, step: steps[S.step]};
  }
  function scene() {
    const {proj, result} = laid, counts = S.changed ? G.changedCounts(model) : null, lifted = focusLift(), fl = flowNow();
    const active = fl && fl.step && !fl.step.unresolved ? new Set(fl.step.edgeIds) : null;
    const ends = fl && fl.step && !fl.step.unresolved ? new Set([fl.step.from, fl.step.to]) : null;
    const cards = proj.cards.map((id) => {
      const e = model.byId.get(id), n = counts ? counts.get(id) : 0;
      return {
        id, label: e.label, summary: e.summary, ident: e.location ? C.where(e.location) : C.KIND_WORD[e.kind], drill: G.drillable(model, id),
        status: e.status, internal: proj.internal.get(id) || 0, selected: S.sel === id || !!(ends && ends.has(id)),
        change: counts ? (n ? `${n} changed` : null) : (G.changeState(e) ? G.changeState(e) : null),
        dim: !!((lifted && !lifted.has(id)) || (counts && !n) || (ends && !ends.has(id))),
      };
    });
    const edges = proj.edges.map((d) => {
      const picked = S.edge === d.id || (S.sel && (d.source === S.sel || d.target === S.sel)) || (active && d.edgeIds.some((x) => active.has(x)));
      const outside = (lifted && !(S.focus.edgeIds.size && d.edgeIds.some((x) => S.focus.edgeIds.has(x)))) || (active && !picked) || (S.sel && !picked && !S.edge);
      return {key: `${d.source}>${d.target}`, id: d.id, kind: d.kind, provenance: d.provenance, label: `${d.kind}, ${d.provenance}, ${d.edgeIds.length} connection${d.edgeIds.length === 1 ? "" : "s"}`, on: !!picked, dim: !!outside};
    });
    for (const b of proj.boundary) {      // a boundary connector is wired to its card, so the outside story is visible from inside
      const [source, target] = b.side === "in" ? [b.id, b.peer] : [b.peer, b.id];
      edges.push({key: `${source}>${target}`, id: b.id, kind: b.kind, provenance: b.provenance, inert: true, label: `${b.kind}, ${b.provenance}, ${b.edgeIds.length} connection${b.edgeIds.length === 1 ? "" : "s"} across this group`, on: !!(S.sel === b.peer), dim: !!(lifted || active || (S.sel && S.sel !== b.peer))});
    }
    const boundary = proj.boundary.map((b) => ({
      id: b.id, side: b.side, label: label(b.far), target: () => goTo(b.far),
      note: b.side === "in" ? "Comes in from outside this group" : "Goes out to the rest of the map",
    }));
    return {layout: result, cards, edges, boundary};
  }

  // ---------- paint ----------
  function paint() {
    if (!model || !laid) return;
    canvas.draw(scene());
    paintCrumbs();
    paintSide();
    C.paintCover(shell.cover, model.doc.snapshot, model.doc.coverage, stale);
    shell.changed.setAttribute("aria-pressed", String(S.changed));
    if (model.doc.entities.length === 0) C.paintBanner(shell.banner, {text: "This repository has no source files to map."});
  }
  function paintCrumbs() {
    const top = topScope(), chain = S.scope ? [S.scope, ...G.ancestors(model, S.scope)].reverse() : [];
    const rest = top ? chain.filter((id) => id !== top) : chain;
    const trail = [{label: top ? label(top) : model.doc.project.label || "Project", go: S.scope == null || S.scope === top ? null : () => up(top)}];
    rest.forEach((id, i) => trail.push({label: label(id), go: i === rest.length - 1 ? null : () => up(id)}));
    const extra = S.focus ? {label: S.focus.label, exit: () => { S.focus = null; paint(); }} : null;
    C.paintCrumbs(shell.crumbs, trail, extra);
  }
  function uses(id, dir) {
    const index = dir === "out" ? model.out : model.into;
    return (index.get(id) || []).map((eid) => {
      const x = model.edgesById.get(eid), far = dir === "out" ? x.target : x.source;
      return {id: far, label: label(far), note: `${x.kind}, ${x.provenance}`, why: () => { S.edge = `base:${eid}`; paint(); }};
    });
  }
  function paintSide() {
    const fl = flowNow();
    if (fl) return paintFlowSide(fl);
    if (S.pathFrom && S.pathTo) return paintPathSide();
    if (S.results) return C.paintResults(shell.side, {...S.results, go: (i) => goTo(S.results.hits[i].id)});
    if (S.edge) return paintEdgeSide();
    if (S.sel) return paintEntitySide();
    C.paintHelp(shell.side, S.scope ? label(S.scope) : "Overview");
    if (S.pathFrom) shell.side.append(note(`Choose where the path from ${label(S.pathFrom)} should end.`));
  }
  const note = (t) => { const p = document.createElement("p"); p.className = "cmx-hint"; p.textContent = t; return p; };
  function paintEntitySide() {
    const e = model.byId.get(S.sel), proj = laid.proj, state = G.changeState(e);
    C.paintEntity(shell.side, {
      entity: e, uses: uses(e.id, "out"), usedBy: uses(e.id, "in"), drill: G.drillable(model, e.id), canReveal: !!(e.location && openFile && e.status !== "missing"),
      changeNote: state ? `Changed in the working tree: ${state}` : null, internal: proj.internal.get(e.id) || 0, go: (id) => goTo(id),
      act: {
        drill: () => drill(e.id), reveal: () => reveal(e.location.path),
        uses: () => focusOn(e.id, "out", `Uses of ${e.label}`), usedBy: () => focusOn(e.id, "in", `Users of ${e.label}`),
        path: () => { S.pathFrom = e.id; S.pathTo = null; S.sel = null; paint(); },
        copy: () => navigator.clipboard?.writeText(e.location.path).catch(() => {}),
      },
    });
  }
  function paintEdgeSide() {
    const one = S.edge.startsWith("base:") ? model.edgesById.get(S.edge.slice(5)) : null;      // one connection, opened from the inspector's list
    const d = one ? {source: one.source, target: one.target, kind: one.kind, provenance: one.provenance, edgeIds: [one.id]} : laid.proj.edges.find((x) => x.id === S.edge);
    if (!d) { S.edge = null; return paintSide(); }
    const bases = d.edgeIds.map((id) => model.edgesById.get(id));
    const evidence = bases.flatMap((x) => (x.evidence || []).map((ev) => ({...ev, open: ev.location && openFile && !String(ev.location.path).startsWith("~") ? () => reveal(ev.location.path) : null}))).slice(0, 40);
    C.paintEdge(shell.side, {source: model.byId.get(d.source), target: model.byId.get(d.target), kind: d.kind, provenance: d.provenance, label: bases[0].label, count: bases.length, evidence});
  }
  function paintFlowSide(fl) {
    const s = fl.step, steps = fl.steps;
    const evidence = s && !s.unresolved ? s.edgeIds.flatMap((id) => (model.edgesById.get(id).evidence || []).map((ev) => (ev.location ? C.where(ev.location) : ev.extractor))).slice(0, 6) : [];
    C.paintFlow(shell.side, {
      label: fl.flow.label || fl.flow.id, summary: fl.flow.summary, index: S.step, total: steps.length, unresolved: !s || s.unresolved,
      from: s && !s.unresolved ? label(s.source) : "", to: s && !s.unresolved ? label(s.target) : "", note: s ? s.note : "", evidence,
      prev: () => stepFlow(-1), next: () => stepFlow(1), play: playFlow, playing: !!timer, exit: () => { stopFlow(); paint(); },
    });
  }
  function paintPathSide() {
    const r = G.findPath(model, S.pathFrom, S.pathTo);
    const steps = r.edges.map((id) => { const x = model.edgesById.get(id); return `${label(x.source)} → ${label(x.target)} (${x.kind}, ${x.provenance})`; });
    C.paintPath(shell.side, {from: label(S.pathFrom), to: label(S.pathTo), result: r, steps, exit: () => { S.pathFrom = null; S.pathTo = null; paint(); }});
  }

  // ---------- actions ----------
  function pick(id) {
    if (S.pathFrom && !S.pathTo) { S.pathTo = id; paint(); return; }
    S.sel = id; S.edge = null; paint();
  }
  function saveCam() { if (model && laid) cams.set(key(S.scope), {cam: canvas.camera(), sel: S.sel}); }
  function enter(scope, sel) {
    saveCam();
    S.scope = scope; S.sel = sel ?? null; S.edge = null; S.focus = null; S.results = null; S.pathFrom = null; S.pathTo = null;
    return relayout(!cams.has(key(scope)));
  }
  function drill(id) { return G.drillable(model, id) ? enter(id) : pick(id); }
  function up(to) { const s = cams.get(key(to)); return enter(to, s ? s.sel : null); }
  function goTo(id) {      // a search hit, boundary connector or list row: show the entity among its siblings
    const scope = G.scopeOf(model, id);
    const next = scope === S.scope ? Promise.resolve() : enter(scope);
    S.results = null; shell.search.value = ""; S.query = "";
    return next.then(() => { S.sel = id; S.edge = null; S.focus = null; paint(); canvas.focus(id); });
  }
  function focusOn(id, dir, text) {
    const r = G.neighbors(model, id, dir);
    S.focus = {ids: r.ids, edgeIds: r.edgeIds, label: text + (r.truncated ? " (partial)" : "")}; S.sel = id; paint();
  }
  function reveal(path) {
    const t = tuple();
    if (current(t) && openFile) openFile(path);
  }
  function startFlow(id) {      // a flow is drawn on the top level, where its steps' ends are cards
    stopFlow(); shell.flow.value = id || "";
    S.flow = id || null; S.sel = null; S.edge = null; S.focus = null; S.results = null; S.pathFrom = null; S.pathTo = null;
    return S.flow && S.scope !== topScope() ? enter(topScope()) : paint();
  }
  function stopFlow() { clearInterval(timer); timer = null; S.flow = null; S.step = 0; shell.flow.value = ""; }
  function stepFlow(d) {
    const n = model.flows.get(S.flow).steps.length;
    S.step = (S.step + d + n) % n; paint();
  }
  function playFlow() {
    if (timer) { clearInterval(timer); timer = null; paint(); return; }
    timer = setInterval(() => { if (!active || disposed || !S.flow) { clearInterval(timer); timer = null; return; } stepFlow(1); }, PLAY_MS);
    paint();
  }

  // ---------- chrome events ----------
  shell.search.addEventListener("input", () => {
    S.query = shell.search.value;
    if (!model) return;
    if (!S.query.trim()) { S.results = null; paint(); return; }
    const r = G.search(model, S.query);
    S.results = {query: S.query.trim(), hits: r.hits.map((h) => ({...h, label: label(h.id)})), more: r.more}; S.sel = null; S.edge = null; paint();
  }, {signal});
  shell.search.addEventListener("keydown", (ev) => { if (ev.key === "Escape") { shell.search.value = ""; S.query = ""; S.results = null; if (model) paint(); ev.stopPropagation(); } }, {signal});
  shell.flow.addEventListener("change", () => { if (model) startFlow(shell.flow.value); }, {signal});
  shell.changed.addEventListener("click", () => { S.changed = !S.changed; paint(); }, {signal});
  shell.fit.addEventListener("click", () => { canvas.fit(); touched = false; }, {signal});
  shell.refresh.addEventListener("click", () => refresh(), {signal});
  body.addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape" || !model || !laid || ev.target.closest("input, select, textarea")) return;
    if (S.pathFrom) { S.pathFrom = null; S.pathTo = null; paint(); }
    else if (S.flow) { stopFlow(); paint(); }
    else if (S.focus) { S.focus = null; paint(); }
    else if (S.results) { S.results = null; paint(); }
    else if (S.sel || S.edge) { S.sel = null; S.edge = null; paint(); }
    else if (S.scope != null && S.scope !== topScope()) up(model.byId.get(S.scope).parent ?? null);
    else return;
    ev.preventDefault();
    canvas.stage.focus({preventScroll: true});
  }, {signal});
  shell.stage.addEventListener("pointerdown", () => { touched = true; }, {signal, capture: true});
  shell.stage.addEventListener("wheel", () => { touched = true; }, {signal, passive: true});

  // ---------- lifecycle ----------
  const onArc = () => {      // a project change clears the content; only a response for the new tuple can publish
    generation++; laying++; inflight = null; model = null; laid = null; stale = false; cams.clear(); resetView();      // the old request is dead: its result fails the tuple check
    shell.side.replaceChildren(); shell.cover.textContent = ""; C.paintBanner(shell.banner, null);
    if (active) load();
  };
  ctx().events?.addEventListener("arc", onArc, {signal});
  const observer = typeof IntersectionObserver === "function" ? new IntersectionObserver((entries) => {
    if (entries.some((e) => e.isIntersecting)) setActive(true);
  }) : null;
  if (observer) observer.observe(body);

  function setActive(on) {
    if (disposed) return;
    active = !!on;
    if (!active) { clearInterval(timer); timer = null; return; }
    if (!model && !inflight) load();
    else if (laid) { paint(); }
  }
  function dispose() {
    if (disposed) return;
    disposed = true; generation++; laying++;
    clearInterval(timer); timer = null;
    ctl.abort(); observer?.disconnect(); canvas.dispose();
    body.replaceChildren(); body.classList.remove("cmx");
  }
  return {title: "Code map", setActive, dispose};
}
