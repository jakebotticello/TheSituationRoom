// panels/projectmap.js — the Project map (P6-4): one screen, four tabs. Code is the schema-2 map, web/codemap/mount.js (G64).
// Workspace is the Code Map replacement, web/codeboard/mount.js (P52-14): a temporary tab beside Code until it opens on a
// repository overview. Files (oc#58) and Git (oc#62) read /api/projectmap?view=tree|git, which asks git on each request.
// Read-only: a tab reads the first time it is opened and again on Redraw, never on a timer. A git failure is painted in the
// tab, never an empty view.
import {api, room, esc, ageLabel, showError, clearError, registerDismissible} from "/web/room.js";
import {mount as mountCodemap} from "/web/codemap/mount.js";
import {mount as mountWorkspace} from "/web/codeboard/mount.js";

const TABS = [["code", "Code"], ["workspace", "Workspace"], ["files", "Files"], ["git", "Git"]];

// `held(d)` is told each read's result, and told null the moment a read starts (an arc switch or Redraw), so the quick-open
// box never offers the previous repo's paths.
function readView(pane, view, paint, held) {
  pane.innerHTML = `<div class="toolbar"><span class="note" data-sum>reading git…</span><span class="spacer"></span>`
    + `<button type="button" class="quiet" data-redraw>Redraw</button></div>`
    + `<div class="projmap-errors" data-errors hidden></div><div class="scroll projmap-out" data-out></div>`;
  const sum = pane.querySelector("[data-sum]"), out = pane.querySelector("[data-out]"), errs = pane.querySelector("[data-errors]");
  let request = 0, flight = null, last = null;
  // Single-flight (oc#91): a Redraw while the latest read is of this same arc and still under way waits on it, so repeated
  // Redraws do not stack git reads. An arc switch starts a fresh read and the superseded one's answer is dropped in
  // fetchView; switching A to B and back to A while A's first read is still running can start A twice (paint stays correct).
  function read() {
    const arc = room.arc || "";
    if (flight?.arc === arc) return flight.done;
    const run = {arc};
    run.done = fetchView().finally(() => { if (flight === run) flight = null; });
    flight = run;
    return last = run.done;
  }
  async function fetchView() {
    const current = ++request, arc = room.arc || "";
    sum.textContent = "reading git…";
    held(null);
    out.replaceChildren(); errs.hidden = true; errs.replaceChildren(); clearError(pane);
    try {
      const d = await api.get(`/api/projectmap?view=${view}&arc=${encodeURIComponent(arc)}`);
      if (current !== request || arc !== (room.arc || "")) return;
      clearError(pane);
      held({arc, d});
      sum.textContent = `${paint(out, d)} · read from git just now`;
      errs.hidden = !d.errors?.length;
      errs.innerHTML = (d.errors || []).map((e) => `<div>⚠ ${esc(e)}</div>`).join("");
    } catch (raw) {
      if (current !== request || arc !== (room.arc || "")) return;
      const e = raw instanceof Error ? raw : new Error(String(raw?.message ?? raw));   // a non-Error rejection must still paint
      sum.textContent = "not read";
      held({arc, d: null});                                // read, and nothing came of it: quick-open stops saying "still being read"
      if (e.message.includes("no repo configured for")) out.textContent = e.message;
      else showError(pane, e, `${view} view unavailable`);
    }
  }
  pane.querySelector("[data-redraw]").addEventListener("click", read);
  room.on("arc", read);
  read();
  // The newest read's promise, once it and any read that replaced it while it ran have settled: what a caller that must see
  // the painted result (reveal) waits on, not the first read's promise.
  return async () => { for (let p = last; ; p = last) { await p; if (p === last) return; } };
}

// Files: the flat path list nested into folders; a folder shows how many files under it git marks as changed.
function paintTree(out, d) {
  if (!d.files.length) {
    out.innerHTML = `<p class="note">No files were returned by git.</p>`;
    return `${d.count} files · ${d.changed} changed`;
  }
  const root = {dirs: new Map(), files: [], changed: 0, count: 0};
  for (const f of d.files) {
    const parts = f.path.split("/");
    let node = root;
    node.count++;
    for (const p of parts.slice(0, -1)) {
      if (!node.dirs.has(p)) node.dirs.set(p, {dirs: new Map(), files: [], changed: 0, count: 0});
      node = node.dirs.get(p);
      node.count++;
      if (f.mark) node.changed++;
    }
    node.files.push({name: parts.at(-1), mark: f.mark, path: f.path});
  }
  // Left to right: a folder's summary, then its children as one column to its right (.projmap-kids): nested folders first, then
  // the direct files in balanced columns of at most 12 rows (.projmap-filecols), each wired to the folder by CSS rails.
  const files = (node) => {
    if (!node.files.length) return "";
    const columns = Math.ceil(node.files.length / 12), size = Math.ceil(node.files.length / columns), cols = [];
    for (let i = 0; i < node.files.length; i += size) {
      cols.push(`<div class="projmap-filecol">${node.files.slice(i, i + size).map((f) =>
        `<div class="projmap-file" data-path="${esc(f.path)}" title="${esc(f.path)}"><span class="projmap-file-name">${esc(f.name)}</span>`
        + (f.mark ? `<span class="projmap-mark" aria-label="Git status ${esc(f.mark)}">${esc(f.mark)}</span>` : "") + `</div>`).join("")}</div>`);
    }
    return `<div class="projmap-files projmap-branch${columns > 1 ? " dense" : ""}"><div class="projmap-filecols">${cols.join("")}</div></div>`;
  };
  const dir = (name, node, path, depth, category = false) => {
    const title = `${category ? "Files at repository root" : path + "/"} · ${node.count} files · ${node.changed} changed`;
    return `<details class="projmap-dir projmap-branch"${category ? " data-root-files" : ` data-dir="${esc(path)}"`}${depth === 0 ? " open" : ""}>`
      + `<summary title="${esc(title)}"><span class="projmap-folder-name">${esc(name)}${category ? "" : "/"}</span>`
      + (node.changed ? `<span class="projmap-changed">${node.changed} changed</span>` : "") + `</summary>`
      + `<div class="projmap-kids">${[...node.dirs].map(([n, c]) => dir(n, c, path ? path + "/" + n : n, depth + 1)).join("")}${files(node)}</div></details>`;
  };
  const groups = [...root.dirs].map(([name, node]) => `<section class="projmap-group">${dir(name, node, name, 0)}</section>`);
  if (root.files.length) {
    const node = {dirs: new Map(), files: root.files, count: root.files.length, changed: root.files.filter((f) => f.mark).length};
    groups.push(`<section class="projmap-group">${dir("Repository files", node, "", 0, true)}</section>`);
  }
  out.innerHTML = `<div class="projmap-tree"><div class="projmap-root-label">Repository</div><div class="projmap-roots">${groups.join("")}</div></div>`;
  return `${d.count} files · ${d.changed} changed`;
}

// Git: every worktree (this repo's own checkout first, then newest head first), and git's own commit graph.
function paintGit(out, d) {
  const now = Date.now() / 1000;
  const rows = d.worktrees.map((w) => `<tr data-wt="${esc(w.path)}"><td><button type="button" class="quiet" data-diff="${esc(w.path)}">Diff</button></td>`
    + `<td>${esc(w.path === "." ? "(this checkout)" : w.path)}</td>`
    + `<td>${w.branch ? esc(w.branch) : '<span class="note">detached</span>'}${w.flags.length ? ` <span class="projmap-mark">${esc(w.flags.join(" "))}</span>` : ""}</td>`
    + `<td><code>${esc(w.head.slice(0, 7))}</code></td><td class="projmap-subject" title="${esc(w.subject)}">${esc(w.subject)}</td><td>${w.time ? ageLabel(now - w.time) : ""}</td></tr>`).join("");
  out.innerHTML = `<h3>Worktrees</h3><table class="projmap-wt"><thead><tr><th></th><th>path</th><th>branch</th><th>head</th>`
    + `<th>subject</th><th>age</th></tr></thead><tbody>${rows}</tbody></table>`
    + `<h3>Commits</h3><pre class="projmap-graph">${esc(d.graph)}</pre>`;
  return `${d.worktrees.length} worktrees`;
}

// Diff comments (oc#148): a worktree's working-tree diff in a modal. Each ADDED line takes a comment, which the daemon
// sends to the chair the Desk bound to that worktree. The modal names that chair, or says nobody is bound and offers no
// comment box. The result line is the daemon's echo (the logged say's id and its chair), and a refusal is shown as sent.
const diffModal = {root: null, body: null, worktree: null, snapshot: null, request: 0};
const diffLine = (f, l, chair) => `<div class="dl dl-${l.k === "+" ? "add" : l.k === "-" ? "del" : "ctx"}" data-file="${esc(f.path)}" data-line="${l.n ?? ""}">`
  + `<span class="dn">${l.n ?? ""}</span><span class="dt">${esc(l.k + l.t)}</span>`
  + (l.k === "+" && chair ? `<button type="button" class="quiet dl-comment" data-comment>Comment</button>` : "") + `</div>`;
function paintDiff(d) {
  const owner = d.chair ? `Comments go to <strong>${esc(d.chair)}</strong>.` : `<span class="bad">No chair is bound to this worktree, so it takes no comments.</span> The Desk binds one when it cuts the worktree.`;
  const notes = [`${d.files.length} changed file${d.files.length === 1 ? "" : "s"}`,
    d.untracked_omitted ? `${d.untracked_omitted} untracked file${d.untracked_omitted === 1 ? "" : "s"} omitted` : "", d.truncated ? "diff cut at its size limit" : ""].filter(Boolean);
  diffModal.body.innerHTML = `<p class="projmap-diff-owner">${owner}</p><p class="note">${esc(notes.join(" · "))}</p>`
    + (d.errors?.length ? `<p class="bad">${d.errors.map(esc).join("<br>")}</p>` : "")
    + d.files.map((f) => `<h4>${esc(f.path)}${f.binary ? ' <span class="note">binary, not shown</span>' : ""}</h4>`
      + f.hunks.map((h) => `<div class="projmap-hunk"><div class="dh">${esc(h.header)}</div>${h.lines.map((l) => diffLine(f, l, d.chair)).join("")}</div>`).join("")).join("");
}
async function openDiff(worktree) {
  if (!diffModal.root) {
    const root = document.createElement("div");
    root.className = "projmap-diff"; root.hidden = true;
    root.innerHTML = `<section class="projmap-diff-card" role="dialog" aria-modal="true" aria-label="Worktree diff"><header><strong data-diff-title></strong>`
      + `<button type="button" class="quiet" data-diff-close aria-label="Close the diff">×</button></header><div class="projmap-diff-body"></div></section>`;
    document.body.appendChild(root);
    diffModal.root = root; diffModal.body = root.querySelector(".projmap-diff-body");
    const close = () => { root.hidden = true; };
    root.addEventListener("click", (e) => {
      if (e.target === root || e.target.closest("[data-diff-close]")) return close();
      const btn = e.target.closest("[data-comment]");
      if (btn) return openCommentForm(btn.closest(".dl"));
      if (e.target.closest("[data-diff-reload]")) openDiff(diffModal.worktree);
    });
    root.addEventListener("submit", (e) => { e.preventDefault(); sendComment(e.target.closest("form")); });
    registerDismissible(root, close);
  }
  const mine = ++diffModal.request;                  // only the newest open's answer paints (an older one can land last)
  diffModal.worktree = worktree; diffModal.snapshot = null;
  diffModal.root.querySelector("[data-diff-title]").textContent = `Diff · ${worktree === "." ? "(this checkout)" : worktree}`;
  diffModal.body.textContent = "reading the diff…"; diffModal.root.hidden = false;
  try {
    const d = await api.get(`/api/projectmap?view=diff&arc=${encodeURIComponent(room.arc || "")}&worktree=${encodeURIComponent(worktree)}`);
    if (mine !== diffModal.request) return;
    diffModal.snapshot = d.snapshot; paintDiff(d);
  } catch (e) { if (mine === diffModal.request) diffModal.body.innerHTML = `<p class="bad">${esc(e.message)}</p>`; }
}
function openCommentForm(line) {
  const open = line.nextElementSibling?.matches("form.dl-form");
  diffModal.body.querySelectorAll("form.dl-form").forEach((f) => f.remove());
  if (open) return;
  line.insertAdjacentHTML("afterend", `<form class="dl-form"><textarea rows="3" aria-label="Comment on ${esc(line.dataset.file)}:${esc(line.dataset.line)}" required></textarea>`
    + `<div class="toolbar"><button type="submit">Send</button><span class="note" data-status></span></div></form>`);
  line.nextElementSibling.querySelector("textarea").focus();
}
async function sendComment(form) {
  const line = form.previousElementSibling, status = form.querySelector("[data-status]"), text = form.querySelector("textarea");
  if (form.dataset.busy || !text.value.trim()) return;
  form.dataset.busy = "1"; status.className = "note"; status.textContent = "sending…";
  try {
    const out = await api.post("/api/diff/comment", {arc: room.arc || "", worktree: diffModal.worktree, file: line.dataset.file,
      line: Number(line.dataset.line), snapshot: diffModal.snapshot, body: text.value});
    if (!out?.id || !(out.to || []).length) throw new Error("the room returned no id or chair for the comment; do not assume it was sent");
    status.className = "note ok"; status.textContent = `Sent to ${out.to.join(", ")} as ${out.id}.`; text.value = "";
  } catch (e) {
    status.className = "note bad"; status.textContent = e.message;
    if (/diff changed/.test(e.message)) status.insertAdjacentHTML("beforeend", ` <button type="button" class="quiet" data-diff-reload>Reload the diff</button>`);
  } finally { delete form.dataset.busy; }
}

// Quick-open (oc#149): the hits for `q` from what the page already holds. Nothing is fetched here.
const QO_PER_KIND = 6;
function quickHits(q, held, chairs) {
  const has = (...parts) => parts.some((s) => String(s || "").toLowerCase().includes(q));
  const arc = room.arc || "", mine = (h) => h && h.arc === arc ? h.d : null;
  const pick = (rows) => rows.slice(0, QO_PER_KIND);
  const seats = pick(chairs.filter((r) => has(r.display_name, r.seat_label, r.chair, r.instance)).map((r) => ({kind: "chair", row: r,
    label: r.display_name || r.seat_label || r.chair || r.instance, sub: [r.instance, r.arc].filter(Boolean).join(" · ")})));
  const trees = pick(mine(held.git)?.worktrees.filter((w) => has(w.path === "." ? "(this checkout)" : w.path, w.branch, w.subject))
    .map((w) => ({kind: "worktree", path: w.path, label: w.path === "." ? "(this checkout)" : w.path, sub: w.branch || "detached"})) || []);
  const files = pick(mine(held.tree)?.files.filter((f) => has(f.path)).map((f) => ({kind: "file", path: f.path, label: f.path, sub: ""})) || []);
  return [...seats, ...trees, ...files];
}

export function mount(body, {chairs = () => [], openChair = () => {}} = {}) {
  body.innerHTML = `<div class="projmap-qo"><input type="search" data-qo placeholder="Quick open: a file, worktree or chair   ( / )" aria-label="Quick open" autocomplete="off">`
    + `<div class="projmap-qo-list" data-qo-list role="listbox" hidden></div></div>`
    + `<div class="projmap-tabs" role="tablist">`
    + TABS.map(([k, label]) => `<button type="button" role="tab" data-tab="${k}" aria-selected="false">${label}</button>`).join("")
    + `</div>` + TABS.map(([k]) => `<div class="projmap-pane" data-pane="${k}" role="tabpanel" hidden></div>`).join("");
  const mounted = new Set(), reads = {}, held = {tree: null, git: null};
  let codeMap = null, workspace = null;      // the two map views' lifecycle handles: told when a tab shows or hides, disposed with this panel
  const qo = body.querySelector("[data-qo]"), qoList = body.querySelector("[data-qo-list]");
  let hits = [], active = 0;
  function ensure(k) {
    if (mounted.has(k)) return;
    mounted.add(k);
    const pane = body.querySelector(`[data-pane="${k}"]`);
    if (k === "code") codeMap = mountCodemap(pane, {openFile: reveal, context: () => ({arc: room.arc || "", events: room})});   // draws itself the first time it is on screen
    else if (k === "workspace") workspace = mountWorkspace(pane);
    else if (k === "files") reads.files = readView(pane, "tree", paintTree, (h) => { held.tree = h; paintHits(); });
    else reads.git = readView(pane, "git", paintGit, (h) => { held.git = h; paintHits(); });
  }
  function show(k) {
    body.querySelectorAll("[data-tab]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === k)));
    body.querySelectorAll("[data-pane]").forEach((p) => { p.hidden = p.dataset.pane !== k; });
    ensure(k);
    codeMap?.setActive(k === "code");
    workspace?.setActive(k === "workspace");
  }
  const unhit = (pane) => pane.querySelectorAll(".projmap-hit").forEach((el) => el.classList.remove("projmap-hit"));
  // The Code view's file links and quick-open's files: Files, opened down to that file, which is highlighted.
  async function reveal(path) {
    const arc = room.arc || "";                      // the project this click was made in: an arc switch while Files reads must not act
    show("files");
    await reads.files();
    if (arc !== (room.arc || "")) return;
    const pane = body.querySelector('[data-pane="files"]');
    unhit(pane);
    const row = [...pane.querySelectorAll("[data-path]")].find((el) => el.dataset.path === path);
    if (!row) return showError(pane, new Error(`${path} is not in git's file list`), "file not found");
    for (let d = row.closest("details"); d; d = d.parentElement.closest("details")) d.open = true;
    row.classList.add("projmap-hit");
    row.scrollIntoView({block: "center", inline: "center"});      // the tree is wide: a deep file must come into view across, too
  }
  async function revealWorktree(path) {
    show("git");
    await reads.git();
    const pane = body.querySelector('[data-pane="git"]');
    unhit(pane);
    const row = [...pane.querySelectorAll("[data-wt]")].find((el) => el.dataset.wt === path);
    if (!row) return showError(pane, new Error(`${path} is not in git's worktree list`), "worktree not found");
    row.classList.add("projmap-hit");
    row.scrollIntoView({block: "center"});
  }
  function paintHits() {
    const q = qo.value.trim().toLowerCase();
    hits = q ? quickHits(q, held, chairs()) : [];
    active = Math.min(active, Math.max(hits.length - 1, 0));
    qoList.hidden = !q;
    qoList.innerHTML = !q ? "" : hits.length ? hits.map((h, i) =>
      `<button type="button" role="option" class="projmap-qo-hit${i === active ? " active" : ""}" data-qo-i="${i}" aria-selected="${i === active}">`
      + `<span class="projmap-qo-kind">${h.kind}</span><span>${esc(h.label)}</span><small>${esc(h.sub)}</small></button>`).join("")
      : `<p class="note">${held.tree && held.git ? "Nothing matches." : "Nothing matches yet; the file and worktree lists are still being read."}</p>`;
  }
  function openHit(i) {
    const h = hits[i]; if (!h) return;
    qo.value = ""; paintHits();
    if (h.kind === "file") reveal(h.path);
    else if (h.kind === "worktree") revealWorktree(h.path);
    else openChair(h.row);
  }
  const closeQuickOpen = () => { qo.value = ""; paintHits(); qo.blur(); };
  registerDismissible(qoList, closeQuickOpen);
  qo.addEventListener("focus", () => { ensure("files"); ensure("git"); });   // the reads the two tabs make anyway, once
  qo.addEventListener("input", () => { active = 0; paintHits(); });
  qo.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeQuickOpen(); }
    else if (e.key === "Enter") { e.preventDefault(); openHit(active); }
    else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault(); active = Math.max(0, Math.min(hits.length - 1, active + (e.key === "ArrowDown" ? 1 : -1))); paintHits();
    }
  });
  qoList.addEventListener("click", (e) => { const b = e.target.closest("[data-qo-i]"); if (b) openHit(Number(b.dataset.qoI)); });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "/" || document.body.dataset.view !== "map" || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.target.closest?.("input, textarea, select, [contenteditable]")) return;
    e.preventDefault(); qo.focus();
  });
  body.addEventListener("click", (e) => { const b = e.target.closest("[data-diff]"); if (b) openDiff(b.dataset.diff); });
  body.querySelector(".projmap-tabs").addEventListener("click", (e) => {
    const b = e.target.closest("[data-tab]");
    if (b) show(b.dataset.tab);
  });
  // A diff belongs to the arc it was read under: an arc switch closes it, and drops a read still in flight.
  room.on("arc", () => { diffModal.request++; diffModal.snapshot = null; if (diffModal.root) diffModal.root.hidden = true; });
  show("code");
  return {title: "Project map", dispose: () => { codeMap?.dispose(); workspace?.dispose(); }};
}
