// Code map chrome: toolbar, banner, breadcrumbs, inspector, flow player. Builders return DOM filled with textContent only;
// they hold no state, the mount passes what to show and the callbacks to call.
const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
const button = (text, fn, cls = "", label) => {
  const b = el("button", cls, text); b.type = "button";
  if (label) b.setAttribute("aria-label", label);
  b.addEventListener("click", fn);
  return b;
};
export const KIND_WORD = {project: "Project", subsystem: "Part", group: "Group", file: "File", symbol: "Definition", endpoint: "Endpoint", external: "Outside"};
const LIST_SHOWN = 8;

export function buildShell(root) {
  root.replaceChildren();
  root.classList.add("cmx");
  const bar = el("div", "cmx-bar"), search = el("input", "cmx-search"), flow = el("select", "cmx-flow");
  search.type = "search"; search.placeholder = "Find a part, file or endpoint"; search.setAttribute("aria-label", "Search the code map");
  flow.setAttribute("aria-label", "Follow a flow");
  const changed = button("Changed code", () => {}, "cmx-changed"), fit = button("Fit", () => {}, "cmx-fit"), refresh = button("Refresh", () => {}, "cmx-refresh");
  changed.setAttribute("aria-pressed", "false");
  const cover = el("span", "cmx-cover");
  cover.setAttribute("aria-live", "polite");
  bar.append(search, flow, changed, fit, refresh, cover);
  const banner = el("div", "cmx-banner"), crumbs = el("nav", "cmx-crumbs"), main = el("div", "cmx-main"), stage = el("div", "cmx-stagehost"), side = el("aside", "cmx-side");
  banner.hidden = true; banner.setAttribute("role", "status");
  crumbs.setAttribute("aria-label", "Where you are in the map");
  side.setAttribute("aria-live", "polite");
  main.append(stage, side);
  root.append(bar, banner, crumbs, main);
  return {bar, search, flow, changed, fit, refresh, cover, banner, crumbs, main, stage, side};
}

export function paintFlows(select, flows, current) {
  select.replaceChildren(new Option("Follow a flow…", ""), ...flows.map((f) => new Option(f.label || f.id, f.id)));
  select.value = flows.some((f) => f.id === current) ? current : "";
}

export function paintCover(span, snapshot, coverage, stale) {
  const done = snapshot.complete ? "Complete within policy" : "Partial";
  const files = coverage && Number.isFinite(coverage.parsed) ? ` · ${coverage.parsed} files read` : "";
  span.textContent = `${done}${files}${snapshot.dirty ? " · uncommitted changes" : ""}${stale ? " · last good snapshot" : ""}`;
}

export function paintBanner(banner, note) {
  banner.replaceChildren();
  banner.hidden = !note;
  if (!note) return;
  banner.append(el("span", null, note.text));
  if (note.retry) banner.append(button("Retry", note.retry));
}

export function paintCrumbs(nav, trail, extra) {
  nav.replaceChildren();
  trail.forEach((t, i) => {
    if (i) nav.append(el("span", "sep", "/"));
    const b = button(t.label, t.go || (() => {}));
    if (!t.go) b.setAttribute("aria-current", "page");
    nav.append(b);
  });
  if (extra) { nav.append(el("span", "sep", "/"), button(`${extra.label} · exit`, extra.exit, "cmx-exit")); }
}

function section(title) { return el("h4", null, title); }
function list(rows, empty) {
  const ul = el("ul");
  if (!rows.length) ul.append(el("li", "empty", empty));
  rows.forEach((r) => ul.append(r));
  return ul;
}
// A long list shows LIST_SHOWN rows and discloses the rest in a details element, never a solid block.
function disclosed(rows, empty) {
  if (rows.length <= LIST_SHOWN) return list(rows, empty);
  const wrap = el("div"), more = el("details");
  more.append(el("summary", null, `${rows.length - LIST_SHOWN} more`), list(rows.slice(LIST_SHOWN), ""));
  wrap.append(list(rows.slice(0, LIST_SHOWN), empty), more);
  return wrap;
}
// A row that goes to an entity; `why`, when given, adds a keyboard-reachable button that opens that connection's evidence.
const link = (text, fn, note, why) => {
  const li = el("li");
  li.append(button(text, fn, "link"));
  if (note) li.append(el("span", "ev", note));
  if (why) li.append(button("Evidence", why, "link why", `Evidence for the connection to ${text}`));
  return li;
};
export const where = (loc) => (loc ? `${loc.path}${loc.line ? `:${loc.line}` : ""}` : "");

export function paintHelp(side, scopeLabel) {
  side.replaceChildren(el("h3", null, scopeLabel), el("p", "empty", "Select a part to see what it does and what it connects to. Open it (double-click or Enter) to look inside."));
}

export function paintEntity(side, v) {
  // v: {entity, uses: [{id, label, note}], usedBy: [...], drill, canReveal, changeNote, go(id), act: {drill, reveal, uses, usedBy, path, copy}}
  const e = v.entity;
  side.replaceChildren(el("span", "cmx-eyebrow", `${KIND_WORD[e.kind] || e.kind}${e.status && e.status !== "present" ? ` · ${e.status}` : ""}`), el("h3", null, e.label));
  if (e.location) side.append(el("code", "cmx-ident", where(e.location)));
  if (e.summary) side.append(el("p", null, e.summary));
  if (v.changeNote) side.append(el("p", "cmx-changenote", v.changeNote));
  const acts = el("div", "cmx-actions");
  if (v.drill) acts.append(button("Open inside", v.act.drill, "primary"));
  if (v.canReveal) acts.append(button("Show in Files", v.act.reveal));
  acts.append(button("What it uses", v.act.uses), button("What uses it", v.act.usedBy), button("Trace a path…", v.act.path));
  if (e.location) acts.append(button("Copy path", v.act.copy));
  side.append(acts);
  side.append(section("Uses"), disclosed(v.uses.map((r) => link(r.label, () => v.go(r.id), r.note, r.why)), "Nothing in this snapshot"));
  side.append(section("Used by"), disclosed(v.usedBy.map((r) => link(r.label, () => v.go(r.id), r.note, r.why)), "Nothing in this snapshot"));
  if (v.internal) side.append(el("p", "empty", `${v.internal} connection${v.internal === 1 ? "" : "s"} stay inside this part.`));
}

export function paintEdge(side, v) {
  // v: {source, target, kind, provenance, label, count, evidence: [{extractor, location, certainty, open}], go}
  side.replaceChildren(el("span", "cmx-eyebrow", `Connection · ${v.kind} · ${v.provenance}`), el("h3", null, `${v.source.label} to ${v.target.label}`));
  if (v.label) side.append(el("p", null, v.label));
  if (v.count > 1) side.append(el("p", "empty", `${v.count} underlying connections are drawn as this one.`));
  side.append(section("Supporting locations"));
  const rows = v.evidence.map((x) => {
    const li = el("li"), text = x.location ? where(x.location) : x.extractor;
    li.append(x.location && x.open ? button(text, x.open, "link") : el("span", null, text), el("span", "ev", `${x.extractor} · ${x.certainty}`));
    return li;
  });
  side.append(disclosed(rows, "No source location recorded for this connection"));
  if (v.provenance === "inferred") side.append(el("p", "empty", "Inferred from a pattern match, not a declared call. Treat it as a pointer to check."));
}

export function paintResults(side, v) {
  // v: {query, hits: [{label, trail, field}], more, go(index)}
  side.replaceChildren(el("h3", null, "Search results"));
  if (!v.hits.length) { side.append(el("p", "empty", `No part, file or endpoint matches “${v.query}”. Try a file name or a word from its purpose.`)); return; }
  side.append(list(v.hits.map((h, i) => link(h.label, () => v.go(i), `${h.trail.length ? `in ${h.trail.join(" / ")} · ` : ""}matched ${h.field}`)), ""));
  if (v.more) side.append(el("p", "empty", "More matches exist. Narrow the search to see them."));
}

export function paintFlow(side, v) {
  // v: {label, summary, index, total, from, to, note, evidence, unresolved, prev, next, play, playing, exit}
  side.replaceChildren(el("span", "cmx-eyebrow", `Flow · step ${v.index + 1} of ${v.total}`), el("h3", null, v.label));
  if (v.summary) side.append(el("p", null, v.summary));
  const now = el("div", "cmx-step");
  if (v.unresolved) now.append(el("strong", null, "No evidence for this step"), el("p", null, v.note || "The map found no declared connection here."));
  else now.append(el("strong", null, `${v.from} → ${v.to}`), el("p", null, v.note));
  if (v.evidence && v.evidence.length) now.append(list(v.evidence.map((t) => el("li", "ev", t)), ""));
  side.append(now);
  const acts = el("div", "cmx-actions");
  acts.append(button("Previous", v.prev), button(v.playing ? "Pause" : "Play", v.play), button("Next", v.next, "primary"), button("Exit flow", v.exit));
  side.append(acts);
}

export function paintPath(side, v) {
  // v: {from, to, result: {status, edges, kinds, provenance}, steps: [label], exit}
  side.replaceChildren(el("span", "cmx-eyebrow", "Path"), el("h3", null, `${v.from} to ${v.to}`));
  if (v.result.status === "found") {
    side.append(el("p", null, `Found through ${v.result.edges.length} connection${v.result.edges.length === 1 ? "" : "s"} (${v.result.kinds.join(", ")}; ${v.result.provenance.join(", ")}). This is a static path, not a trace of a run.`));
    side.append(list(v.steps.map((t) => el("li", null, t)), ""));
  } else if (v.result.status === "bounded") side.append(el("p", null, "The search stopped at its size limit before it could say. No claim is made either way."));
  else side.append(el("p", null, "No path was found within this snapshot's declared connections."));
  side.append(button("Exit path", v.exit));
}
