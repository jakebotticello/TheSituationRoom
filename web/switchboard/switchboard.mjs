// switchboard.mjs v1.2 — the Projects page: list, create, hide, configure, unregister, start, stop, park and restart a room, as the
// machine administrator. It holds no token: it loads in the cockpit frame, and the switchboard judges each request by the frame
// that owns its connection and this page's exact Origin (P21-60/62). Every write is judged by its echo and a fresh list, never by
// a status code. Theme and the room's own name stay in that room's cockpit (arc identity is the room's).
export const POLL_MS = 2000, POLL_LIMIT_MS = 150000;

export class Refused extends Error {}

// P49-39: a down room's last refused boot (a saved record, not proof of the current attempt), as plain text; "" for an up room or none.
export const bootFailureLine = (row) => !row.up && row.boot_failure ? `last failed start ${row.boot_failure.since}: ${row.boot_failure.reason}` : "";
export const roomUrl = (row) => `http://127.0.0.1:${row.port}/`;     // where a registered room's cockpit is served (Open)
const same = (a, b) => (a ?? null) === (b ?? null);
const firstLine = (text) => String(text || "").trim().split("\n")[0].slice(0, 300);

// The restart success rule (the cockpit's restartpoll.js, which this page cannot import): the helper's receipt for THIS
// operation says ok AND the room's own answer carries that receipt's new boot.
export function restartVerdict({id, opId, receipt, live}) {
  if (!receipt || receipt.op_id !== opId) return {done: false, tone: "", text: "Waiting for the restart to start…"};
  if (receipt.state === "failed") return {done: true, tone: "warn", text: `Restart failed. ${firstLine(receipt.error)}`};
  if (receipt.state !== "ok") return {done: false, tone: "", text: "Restarting…"};
  const confirmed = live && live.room_id === id && live.boot_id && live.boot_id === receipt.boot_id
    && (!receipt.old_boot_id || live.boot_id !== receipt.old_boot_id);
  return confirmed ? {done: true, tone: "ok", text: `Restarted. New boot ${String(live.boot_id).slice(0, 8)}.`}
    : {done: false, tone: "", text: "Restarted; confirming the new boot…"};
}

// P45-9: a row's Stop control. Only a room that is up has one. Armed (first click), it names the room and what stops; the second
// click only fires if a fresh list still says the room is up (the page checks, see the click handler).
export function stopControl(r, armed) {
  if (!r.up) return null;
  return armed ? {label: "Confirm stop", warn: `Stop ${r.display_name || r.id}? Every seat in it stops, and the room stays down until Start.`}
               : {label: "Stop", warn: ""};
}

// P55-9 S3: Park, like Stop, only on a room that is up. The page does not guess who may be parked: the room's own gate refuses by name.
export function parkControl(r, armed) {
  if (!r.up) return null;
  return armed ? {label: "Confirm park", warn: `Park ${r.display_name || r.id}? Every seat stops and the room's process ends. It stays down, with no seats, until Wake. A turn that starts after the check is stopped like any Stop.`}
               : {label: "Park", warn: ""};
}

// A parked row's time, in Eastern like the cockpit (steward.mjs exports one too, but importing that file boots its page).
const ET = {timeZone: "America/New_York", month: "2-digit", day: "2-digit", year: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23"};
const etStamp = (epochSeconds) => new Date(epochSeconds * 1000).toLocaleString("en-US", ET).replace(",", "");

// What a row says and what its Start button reads. A down room with a park marker is parked, and Start IS Wake on the switchboard.
export const parkedView = (r) => !r.up && r.parked ? {state: `parked since ${etStamp(r.parked.since)}`, start: "Wake"}
  : {state: r.up ? "up" : "down", start: "Start"};

// F10: an armed restart reads "Confirm restart" on every paint, so a repaint inside the 5 s can never leave one click as the whole confirmation.
export const restartControl = (armed) => ({label: armed ? "Confirm restart" : "Restart"});

// The folder choice is independent of the optional GitHub remote.
export const MODE_HINTS = {
  new: "New empty folder: the switchboard builds the project folder (a new or empty folder is created, an unfinished scaffold resumes, an existing Git repo only gets what is missing added).",
  existing: "Existing Git root: the folder is your local Git project root; the room keeps its files and adds only the missing project setup files (CLAUDE.md, AGENTS.md, canon folders, .gitignore lines).",
};
// What genuinely differs by mode (room/create_steps.py Registry, scaffold_step): the folder rule, and the canon foundation, which a New Repo always fills
// with the project's own (revw 1007280: so the box is hidden in New and its value is never posted from there).
export const MODE_LABELS = {
  new: "New project folder (absolute path)",
  existing: "Project folder (absolute path of the Git root)",
};

// The Create form's request body, from its FormData (the account and the GitHub confirmation are added by the submit handler).
export function createRequest(data) {
  const request = {display_name: String(data.get("display_name") || "").trim(), project_dir: String(data.get("project_dir") || "").trim()};
  const newRepo = data.get("repo_mode") === "new";            // a New Repo never posts a canon foundation: the hidden box's old value must not override the project's own
  // A local create must name no git setting, even if hidden fields still hold values: any such key opts into the server's git step.
  for (const key of [...(newRepo ? [] : ["canon_foundation"]), "arc", "guest", "guest_thread", ...(data.get("remote_mode") === "github" ? ["repo", "git_name", "git_email"] : [])]) { const v = String(data.get(key) || "").trim(); if (v) request[key] = v; }
  if (newRepo) request.scaffold = true;                       // New builds the folder first; Existing omits the key so the server's fill runs (keeps the repo's files, adds what is missing, sets the foundation). scaffold false is the API's opt-out, never the form's
  if (!data.get("start_now")) request.start_now = false;      // the one flow starts the room unless this box is cleared
  request.roster = data.getAll("roster");                     // always sent: no seat checked is [] (the OC alone); omitting it would mean the default seats
  if (request.roster.includes("DESK")) request.desk_grants = data.getAll("desk_grants");      // owner D2: [] when both are unticked; with no DESK the field is left out (the server refuses grants without one)
  return request;
}

// P46-5: the Create Room flow's progress, as the page shows it. It reads the server's own record: the page never decides that a create is
// green, it prints the outcome the switchboard computed from the steps.
export const CREATE_POLL_MS = 3000, CREATE_KEEP = 5;
export const resumeLabel = (id, bundledId) => id === bundledId ? "Start TSaR" : "Resume";      // P49-27: the seeded TSaR room's Resume reads as its start (a display string only)
const HIDDEN_KEY = /path|dir|home|token|secret|password|credential_file/i;      // an echo key the page never prints, whatever the server sends

const ECHO_CHARS = 500;     // past the longest line a seat's echo composes (seats_step: a gap's reason plus a refusal of up to 300 characters)
// A value past ECHO_CHARS is cut at the last word boundary and ends with an ellipsis, never mid-word (a seat's refusal reason lives in these).
const clipValue = (text) => text.length <= ECHO_CHARS ? text : text.slice(0, ECHO_CHARS).replace(/\s+\S*$/, "").replace(/[ ,;:]+$/, "") + "…";

// One line of "key: value" pairs from a step's echo: scalars only, nested objects flattened to three levels, at most 8 pairs.
export function echoSummary(echo) {
  const pairs = [];
  const walk = (value, prefix, depth) => {
    if (!value || typeof value !== "object" || Array.isArray(value)) return;
    for (const [key, item] of Object.entries(value)) {
      if (pairs.length >= 8 || HIDDEN_KEY.test(key)) continue;
      const name = prefix ? `${prefix}.${key}` : key;
      if (["string", "number", "boolean"].includes(typeof item)) pairs.push(`${name}: ${clipValue(String(item))}`);
      else if (depth < 3) walk(item, name, depth + 1);
    }
  };
  walk(echo, "", 1);
  return pairs.join(" · ");
}

// P54-5: the plain words the server sends with each step (title, one line, how long a waiting step has waited and what it waits on). A record from a
// server without them prints as before: the step name and its raw reason.
export const clock = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
export const waitLine = (s) => s.hint ? `${Number.isFinite(s.elapsed_s) ? `${clock(s.elapsed_s)} so far. ` : ""}${s.hint}` : null;

// The banner: the server's outcome in words, never a client-side verdict (green only when the switchboard says green).
export function createBanner(view) {
  const steps = view.steps || [];                          // a discarded create's receipt carries no steps
  const open = steps.find((s) => s.state === "failed") || steps.find((s) => s.state === "waiting");
  const name = open ? open.title || open.step : "", why = open ? `${name}: ${open.reason || open.state}.` : "", prompt = open?.prompt ? ` (${open.prompt})` : "";
  if (view.discarding === true) return {tone: "warn", text: `Discard stopped part-way${view.discard?.blocked ? `: ${view.discard.blocked}` : ""}. Discard again to finish.`};
  switch (view.outcome) {
    case "discarded": return view.undone?.room === "unregistered"
      ? {tone: "ok", text: "Discarded: the room's registration is removed. What stays is listed below."}
      : {tone: "ok", text: "Discarded: this create had registered no room, so none was removed. What stays is listed below."};
    case "discarded_partial": return {tone: "warn", text: "Discarded, but leftovers still need someone (listed below). This is not clean."};
    case "discarded_interrupted": return {tone: "warn", text: "Discard was interrupted after the room's row went; its tasks, credentials and link are unconfirmed (listed below)."};
    case "green": return {tone: "ok", text: "Room ready: every step finished."};
    case "failed": return {tone: "warn", text: `Stopped. ${why} Nothing after it ran.`};
    case "waiting": return {tone: "", text: `Waiting. ${open && waitLine(open) ? `${name}: ${waitLine(open)}` : why}${prompt}`};
    case "paused": return {tone: "warn", text: `Paused. ${why}${prompt} Resume to continue.`};      // the server pauses at once on a named prompt: it is still the thing to answer
    default: return {tone: "", text: "Working…"};
  }
}

// Which buttons a create offers: Resume whenever it stopped; "Resume and adopt" only when a failed step's own reason names adopt.
export function resumeControls(view) {
  return {resume: view.discarding !== true && ["failed", "waiting", "paused"].includes(view.outcome),
          adopt: view.discarding !== true && (view.steps || []).some((s) => s.state === "failed" && /adopt/i.test(s.reason || ""))};
}
// P46-12: Discard is offered on a create that stopped (failed, waiting, paused) and on one whose discard stopped part-way; never on green, running or a finished receipt.
export const discardControl = (view) => view.discarding === true || ["failed", "waiting", "paused"].includes(view.outcome);
// A discarded create's receipt as lines: each residual with its owner and next step, then what stays in place. The server wrote them; the page only lists.
export const receiptLines = (view) => [...(view.residuals || []).map((r) => `Needs ${r.owner}: ${r.what}. Next: ${r.next}`), ...(view.kept || []).map((k) => `Left in place: ${k}`)];
// F8, F9: a create is dropped from the tracked list only when it is in it (indexOf -1 would splice a different one); a refused (401) poll is not retried.
export function forgetCreate(list, id) { const at = list.indexOf(id); if (at < 0) return false; list.splice(at, 1); return true; }
export const retryable = (e) => !(e instanceof Refused);
export const isOpen = (view) => view.discarding !== true && (view.outcome === "running" || view.outcome === "waiting");   // polled; green, failed, paused and a discard stopped part-way (nothing can advance it) are read once and stop

export function makeClient({fetchFn, base = ""}) {
  async function call(method, path, body) {
    const response = await fetchFn(base + path, {method, headers: body === undefined ? {} : {"Content-Type": "application/json"},
      body: body === undefined ? undefined : JSON.stringify(body)});
    let data = null;
    try { data = await response.json(); } catch (_) { /* not JSON: the status below names it */ }
    if (response.status === 401) throw new Refused(data?.error || "the switchboard refused this request");
    if (!response.ok || data?.error) throw Object.assign(new Error(data?.error || `HTTP ${response.status}`), typeof data?.create_id === "string" ? {createId: data.create_id} : {});
    if (data === null || typeof data !== "object") throw new Error("the switchboard returned no JSON object");
    return data;
  }

  async function list() {
    const out = await call("GET", "/api/projects");
    if (!Array.isArray(out.projects) || out.projects.some((row) => !row || typeof row.id !== "string"))
      throw new Error("the switchboard returned no project list");
    return out.projects;
  }

  // Run one write, then judge it: `echoOk(out)` on the write's own echo, `listOk(rows)` on a fresh read. -> {out, rows, warning}:
  // `warning` names a partial result the echo carries (`warn(out)`), so a write that only half landed is never shown as success.
  async function write(path, body, echoOk, listOk, what, warn = () => null) {
    const out = await call("POST", path, body);
    try {                                                  // a failure after the POST keeps the id the server made: the page still tracks that create (F3)
      if (!echoOk(out)) throw new Error(`the switchboard returned no matching ${what} echo`);
      const rows = await list();
      if (!listOk(rows, out)) throw new Error(`${what}: echoed, but the registry does not confirm it`);
      return {out, rows, warning: warn(out)};
    } catch (e) { if (typeof out.create_id === "string" && !e.createId) e.createId = out.create_id; throw e; }
  }

  // The server answers a create's record as the bare view (engi3 985533); it must be THIS create and carry its steps and an outcome.
  // A discarded create answers its receipt instead (outcome discarded*, no steps): P46-12.
  const asView = (out, id, what) => {
    const receipt = typeof out?.outcome === "string" && out.outcome.startsWith("discarded");
    if (out?.create_id !== id || typeof out.outcome !== "string" || !(receipt || Array.isArray(out.steps))) throw new Error(`the switchboard returned no matching ${what} echo`);
    return out;
  };

  const row = (rows, id) => rows.find((r) => r.id === id);
  return {
    list,
    // The account the daemon's gh would act as (one read-only G2): the Create form shows it and posts it back as gh_confirm.
    ghAccount: async () => {
      const out = await call("GET", "/api/rooms/gh_account");
      if (typeof out.login !== "string" || !out.login) throw new Error("the switchboard returned no GitHub account");
      return {login: out.login, credential: out.credential};
    },
    // The broker's enrolled accounts, label and owner only (read through the steward room's own push client): the Create form's dropdown.
    accounts: async () => {
      const out = await call("GET", "/api/rooms/accounts");
      if (!Array.isArray(out.accounts) || out.accounts.some((a) => typeof a?.label !== "string" || typeof a.owner !== "string" || Object.keys(a).length !== 2)) throw new Error("the switchboard returned no usable account list");
      return out.accounts;
    },
    // P49-27: the bundled TSaR room's seed trigger ({state, create_id}); the page follows that create so its Resume shows on a fresh cockpit.
    bundled: async () => {
      const out = await call("GET", "/api/rooms/bundled");
      if (typeof out.state !== "string" || !(out.create_id === null || typeof out.create_id === "string")) throw new Error("the switchboard returned no bundled-room state");
      return {state: out.state, create_id: out.create_id};
    },
    createStatus: async (id) => asView(await call("GET", `/api/rooms/create?id=${encodeURIComponent(id)}`), id, "create status"),
    resume: async (id, adopt = false) => asView(await call("POST", "/api/rooms/create/resume", adopt ? {create_id: id, adopt: true} : {create_id: id}), id, "resume"),
    // Unwind a stuck or failed create's registrations (the server refuses a live room, a push in flight and a room that is not provably this create's).
    discard: async (id) => asView(await call("POST", "/api/rooms/create/discard", {create_id: id}), id, "discard"),
    create: (request) => write("/api/rooms/create", request,
      (out) => out.room?.display_name === request.display_name && out.room.id && out.room.port,
      (rows, out) => Boolean(row(rows, out.room.id)), "creation",
      (out) => out.task_error ? `${out.room.display_name} is registered, but its task was NOT installed: ${out.task_error}` : null),
    hide: (id, hidden) => write("/api/rooms/hide", {id, hidden},
      (out) => out.room?.id === id && out.room.hidden === hidden,
      (rows) => row(rows, id)?.hidden === hidden, "visibility"),
    configure: (id, display_name, canon_foundation) => write("/api/rooms/configure", {id, display_name, canon_foundation},
      (out) => out.room?.id === id && out.room.display_name === display_name,
      (rows, out) => row(rows, id)?.display_name === display_name && same(row(rows, id)?.canon_foundation, out.room.canon_foundation),
      "configuration"),
    unregister: (id) => write("/api/rooms/unregister", {id},
      (out) => out.room?.id === id, (rows) => !row(rows, id), "unregister",
      (out) => {
        const warnings = [];
        if (!["revoked", "absent"].includes(out.credential)) warnings.push(`credential: its token file is not confirmed removed: ${out.credential}`);
        for (const [task, result] of Object.entries(out.tasks || {}))
          if (task !== "id" && !["removed", "absent"].includes(result)) warnings.push(`tasks.${task}: ${result}`);
        if (out.steward_link?.left?.length) warnings.push(`steward_link.left: ${out.steward_link.left.join(", ")}`);
        if (out.created?.refused) warnings.push(`created.refused: ${out.created.refused}`);
        return warnings.length ? `${out.room.display_name} is unregistered, but ${warnings.join("; ")}${out.note ? `. ${out.note}` : ""}` : null;
      }),
    start: (id) => write("/api/rooms/start", {id}, (out) => out.room?.id === id, (rows) => row(rows, id)?.up === true, "start"),
    // P45-9: stopped is claimed only from the echo (this room, stopped:true, the proof text) AND a fresh list that says the room is down.
    stop: (id) => write("/api/rooms/stop", {id}, (out) => out.room?.id === id && out.stopped === true && Boolean(out.proof),
      (rows) => row(rows, id)?.up === false, "stop"),
    // P55-9 S3: parked is claimed only from the echo (this room, its marker as read back, stopped:true, the proof) AND a fresh list that
    // says the room is down and parked. The echo's `note` names a partial result (retry records left behind).
    park: (id) => write("/api/rooms/park", {id},
      (out) => out.room?.id === id && Boolean(out.parked) && out.stopped === true && Boolean(out.proof),
      (rows) => row(rows, id)?.up === false && Boolean(row(rows, id).parked), "park", (out) => out.note || null),
    async restart(id, onStatus = () => {}, {pollMs = POLL_MS, limitMs = POLL_LIMIT_MS, sleep = (ms) => new Promise((r) => setTimeout(r, ms))} = {}) {
      const out = await call("POST", "/api/rooms/restart", {id});
      if (out.room?.id !== id || out.restarting !== true || !out.op_id) throw new Error("the switchboard returned no matching restart echo");
      let last = null;
      for (let waited = 0; waited < limitMs; waited += pollMs) {
        await sleep(pollMs);
        let got;
        try { got = await call("GET", `/api/rooms/restart?id=${encodeURIComponent(id)}`); }
        catch (e) { if (e instanceof Refused) throw e; continue; }         // the gap while the room restarts
        last = got.receipt;
        const verdict = restartVerdict({id, opId: out.op_id, receipt: got.receipt, live: got.live});
        onStatus(verdict);
        if (verdict.done) return verdict;
      }
      return {done: false, tone: "warn", text: `Restart unconfirmed after ${limitMs / 1000} s: ` +
        (last ? `the helper last reported "${last.state}".` : "the helper wrote no receipt.") + " Check the room."};
    },
  };
}

import {startAppearance} from "./appearance.mjs";
export {themeParam, appearanceSnapshot, initialAppearance, parentOriginFor, appearanceFromMessage, applyAppearance, startAppearance} from "./appearance.mjs";

// ---- the page (browser only; the tests above run without a document) ---------------------------------------------------
if (typeof document !== "undefined") {
  const $ = (id) => document.getElementById(id), form = $("create-form");
  startAppearance(window);
  const esc = (text) => String(text ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const client = makeClient({fetchFn: (...a) => fetch(...a)});
  const messages = new Map(), nodes = new Map(), armed = new Map();
  let rows = [], busy = false, registryState = "loading", registryError = "", registryRead = 0;
  const pageMessage = (tone, text) => { $("page-error").className = "msg " + tone; $("page-error").textContent = text; };
  const say = (id, tone, text) => { messages.set(id, {tone, text}); paint(); };
  const label = (act) => ({open: "Open", start: "Start", stop: "Stop", park: "Park", restart: "Restart", hide: "Hide", unregister: "Unregister"})[act];
  const button = (act, id) => `<button type="button" data-act="${act}" data-id="${esc(id)}">${label(act)}</button>`;

  function makeRow(r) {
    const li = document.createElement("li"); li.className = "project-item"; li.dataset.id = r.id;
    li.innerHTML = `<div class="project-row"><div class="project-identity"><strong data-name></strong><p class="dim" data-meta></p></div>`
      + `<div class="project-status"><span class="project-state"></span><p class="dim" data-park-time></p><p class="project-bad" data-error></p><p class="dim" data-boot-failure></p></div>`
      + `<div class="project-version"><code></code></div><div class="project-buttons project-actions">${button("open", r.id)}${button("start", r.id)}`
      + `<button type="button" data-act="manage" data-id="${esc(r.id)}" aria-expanded="false">Manage</button></div></div>`
      + `<div class="project-details" hidden><h3></h3><form data-configure="${esc(r.id)}"><div class="fields">`
      + `<label class="field"><span>Display name</span><input name="display_name" required></label>`
      + `<label class="field"><span>Canon foundation</span><input name="canon_foundation"></label></div><button>Save</button></form>`
      + `<div class="project-buttons">${button("start-more", r.id)}${["stop", "park", "restart", "hide", "unregister"].map((act) => button(act, r.id)).join("")}</div>`
      + `<div class="project-confirm" hidden role="status"><p></p><div class="project-buttons"><button type="button" data-act="confirm" data-id="${esc(r.id)}"></button>`
      + `<button type="button" data-act="cancel" data-id="${esc(r.id)}">Cancel</button></div></div></div>`
      + `<div class="msg project-result" role="status"></div>`;
    const q = (s) => li.querySelector(s), controls = Object.fromEntries([...li.querySelectorAll("[data-act]")].map((b) => [b.dataset.act, b]));
    controls["start-more"].textContent = "Start";
    const details = q(".project-details"), manage = controls.manage;
    details.id = "project-manage-" + r.id; manage.setAttribute("aria-controls", details.id);
    return {li, q, controls, details, dirty: false};
  }

  function paint() {
    const list = $("rows"), active = document.activeElement;
    $("rooms-card").hidden = rows.length === 0;
    $("room-counts").textContent = registryState === "ready"
      ? `${rows.length} rooms · ${rows.filter((r) => r.up).length} running · ${rows.filter((r) => !r.up && r.parked).length} parked`
      : rows.length ? "Registry unavailable · showing the last returned rooms" : "Registry status unavailable";
    const note = $("registry-note");
    note.textContent = registryState === "loading" ? "Reading registered rooms…" : registryState === "refused"
      ? `Room management requires the authorized cockpit window. ${registryError}` : registryState === "error"
      ? `The room registry could not be read. ${registryError}${rows.length ? " The rows shown are the last returned." : ""}`
      : rows.length ? "" : "No rooms are registered.";
    note.hidden = !note.textContent;
    note.className = "project-note" + (["error", "refused"].includes(registryState) ? " project-bad" : "");
    const ids = new Set(rows.map((r) => r.id));
    for (const [id, node] of nodes) if (!ids.has(id)) {
      if (node.li.contains(active)) $("rooms-heading").focus({preventScroll: true});
      node.li.remove(); nodes.delete(id); armed.delete(id);
    }
    rows.forEach((r, index) => {
      let node = nodes.get(r.id);
      if (!node) { node = makeRow(r); nodes.set(r.id, node); }
      const {li, q, controls} = node, view = parkedView(r), intent = armed.get(r.id);
      q("[data-name]").textContent = r.display_name || r.id;
      q("[data-meta]").textContent = `${r.id} · port ${r.port} · ${r.arc || ""}${r.hidden ? " · Hidden" : ""}`;
      q(".project-state").textContent = r.up ? "Running" : r.parked ? "Parked" : "Down";
      q(".project-state").className = "project-state " + (r.up ? "project-ok" : r.parked ? "project-warn" : "");
      q("[data-park-time]").textContent = !r.up && r.parked ? view.state : "";
      q("[data-error]").textContent = r.error || "";
      q("[data-boot-failure]").textContent = bootFailureLine(r);
      q(".project-version code").textContent = r.code_ref || "Unknown";
      q("h3").textContent = `Manage ${r.display_name || r.id}`;
      controls.manage.setAttribute("aria-label", `Manage ${r.display_name || r.id}`);
      if (!node.dirty) for (const name of ["display_name", "canon_foundation"]) {
        const input = q(`[name="${name}"]`), value = r[name] || "";
        if (input.value !== value) input.value = value;
      }
      controls.open.hidden = !r.up; controls.open.className = "project-primary";
      controls.start.hidden = !!r.up; controls.start.textContent = view.start; controls.start.className = "project-primary";
      controls["start-more"].hidden = !r.up;
      controls.stop.hidden = !stopControl(r, false); controls.park.hidden = !parkControl(r, false);
      controls.hide.textContent = r.hidden ? "Show" : "Hide";
      const confirmation = q(".project-confirm");
      confirmation.hidden = !intent;
      if (intent) {
        q(".project-confirm p").textContent = intent.act === "stop" ? stopControl({...r, up: true}, true).warn
          : intent.act === "park" ? parkControl({...r, up: true}, true).warn
          : intent.act === "restart" ? `Restart ${r.display_name || r.id}? The room and its seats restart.`
          : `Unregister ${r.display_name || r.id}? This removes its registration. If this page created the room, its project folder may move to the Steward's trash with a deletion request. The result will report what happened.`;
        controls.confirm.textContent = `Confirm ${intent.act}`;
      }
      for (const b of li.querySelectorAll("button")) b.disabled = busy && b !== controls.manage;
      const m = messages.get(r.id), result = q(".project-result");
      result.className = "msg project-result " + (m?.tone || ""); result.textContent = m?.text || "";
      if (list.children[index] !== li) {
        const focused = li.contains(document.activeElement) ? document.activeElement : null;
        list.insertBefore(li, list.children[index] || null); focused?.focus({preventScroll: true});
      }
      if (li.contains(active) && (active.hidden || active.closest("[hidden]"))) controls.manage.focus({preventScroll: true});
    });
    syncCreate();
    paintCreates();
  }

  function acceptRows(value) { ++registryRead; rows = value; registryState = "ready"; registryError = ""; paint(); }
  async function refresh() {
    const read = ++registryRead;
    try { const value = await client.list(); if (read === registryRead) acceptRows(value); }
    catch (e) {
      if (read === registryRead) { registryState = e instanceof Refused ? "refused" : "error"; registryError = e.message; paint(); }
      throw e;
    }
  }

  async function run(id, doing, action, success = "") {
    if (busy) { pageMessage("warn", "Another action is still running; try again when it finishes."); return; }
    busy = true; if (id) say(id, "", doing); else paint();
    try {
      const result = await action();
      if (result?.rows) acceptRows(result.rows);
      const target = id || result?.out?.room?.id, text = result?.warning || result?.message || success;
      if (text) {
        const tone = result?.warning ? "warn" : "ok";
        if (target && rows.some((r) => r.id === target)) say(target, tone, text);
        else { pageMessage(tone, text); if (id) $("rooms-heading").focus({preventScroll: true}); }
      }
    } catch (e) {
      if (id && rows.some((r) => r.id === id)) say(id, "warn", e.message);
      else pageMessage("warn", e.message);
    } finally { busy = false; paint(); }
  }

  // P46-5: the GitHub account the form shows (one read-only G2); the creates this page follows (their ids survive a reload) are declared below.
  let account = null, accounts = null, accountRead = 0;
  let bundledId = null, preview = null, previewLib = null, previewClient = null, previewTimer = null, previewBusy = false, previewAuto = false;
  const wantsGitHub = () => form.querySelector('input[name="remote_mode"]:checked')?.value === "github";
  function syncCreate() {
    const picked = $("account-pick").selectedOptions[0];
    form.querySelector("button:not([type])").disabled = busy || registryState !== "ready"
      || (wantsGitHub() && (!account || !accounts || !picked?.value || !picked.dataset.owner?.trim()));
    $("gh-recheck").disabled = busy;
  }
  async function checkAccount(read) {
    const line = $("gh-account");
    account = null; line.className = "msg"; line.textContent = "Checking the GitHub account…"; syncCreate();
    try {
      const got = await client.ghAccount(); if (read !== accountRead) return;
      account = got; line.className = "msg ok";
      line.textContent = `GitHub account ${account.login} (gh credential: ${account.credential}). Clicking Create confirms it for the new PRIVATE repo.`;
    } catch (e) { if (read === accountRead) { line.className = "msg warn"; line.textContent = `GitHub creation is off until the GitHub account reads: ${e.message}`; } }
    if (read === accountRead) syncCreate();
  }
  async function loadAccounts(read) {
    const pick = $("account-pick"), note = $("account-note"), prior = pick.selectedOptions[0];
    const selected = prior && {label: prior.value, owner: prior.dataset.owner};
    accounts = null; pick.disabled = true; note.className = "msg"; note.textContent = "Reading broker push accounts…"; syncCreate();
    try {
      const list = await client.accounts(); if (read !== accountRead) return;
      accounts = list;
      pick.replaceChildren(new Option(list.length ? "Pick the push account…" : "No accounts are enrolled", ""),
        ...list.map((a) => { const o = new Option(`${a.label} (${a.owner})`, a.label); o.dataset.owner = a.owner; return o; }));
      const retained = selected?.label && list.some((a) => a.label === selected.label && a.owner === selected.owner && a.owner.trim());
      if (retained) pick.value = selected.label;
      note.textContent = !list.length ? "No broker accounts are enrolled. Enroll a push account before Create."
        : selected?.label && !retained ? "The selected account or owner changed. Select a push account again." : "The selected label and owner will be used for the push.";
    } catch (e) {
      if (read !== accountRead) return;
      pick.replaceChildren(new Option("Accounts unavailable", "")); note.className = "msg warn";
      note.textContent = `GitHub creation is off until the broker's accounts read: ${e.message}`;
    }
    if (read === accountRead) { pick.disabled = false; syncCreate(); }
  }
  function checkAccounts() { const read = ++accountRead; checkAccount(read); loadAccounts(read); }
  const syncForm = () => {
    const picked = form.querySelector('input[name="repo_mode"]:checked'), mode = picked ? picked.value : "existing";
    $("mode-note").textContent = MODE_HINTS[mode]; $("folder-label").textContent = MODE_LABELS[mode]; $("canon-field").hidden = mode === "new";
    $("github-fields").hidden = $("github-fields").disabled = !wantsGitHub();
    const desk = form.querySelector('input[name="roster"][value="DESK"]').checked;                // no DESK, no grants to give: the boxes go grey
    for (const box of form.querySelectorAll('input[name="desk_grants"]')) box.disabled = !desk;
    syncCreate();
  };
  $("create-toggle").addEventListener("click", () => {
    const open = $("create-section").hidden; $("create-section").hidden = !open;
    $("create-toggle").setAttribute("aria-expanded", String(open));
    if (open) $("create-heading").focus({preventScroll: true});
  });
  form.addEventListener("change", syncForm);
  form.addEventListener("reset", () => setTimeout(syncForm));       // reset restores the defaults after this event, so the form is read a tick later
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = new FormData(form), request = createRequest(data);
    if (registryState !== "ready") return pageMessage("warn", "The room registry must read before Create.");
    if (data.get("remote_mode") === "github") {
      if (!account) return pageMessage("warn", "The GitHub account has not read; Create stays off until it does.");
      const picked = $("account-pick").selectedOptions[0];
      if (!accounts || !picked?.value || !picked.dataset.owner?.trim())
        return pageMessage("warn", "Pick the push account; the broker's list has not read or none is chosen.");
      request.account = picked.value; request.owner = picked.dataset.owner;      // the pick names the owner: they cannot disagree
      request.gh_confirm = {login: account.login};                // this click confirms the account the form showed, for this create's PRIVATE repo
    }
    const draft = JSON.stringify([...data]);
    await run(null, "", async () => {
      let done;
      try { done = await client.create(request); }
      catch (e) { if (e.createId) track(e.createId); throw e; }
      if (JSON.stringify([...new FormData(form)]) === draft) form.reset();
      pageMessage("", ""); if (done.out.create_id) track(done.out.create_id); return done;
    });
  });
  $("registry-refresh").addEventListener("click", () => refresh().catch(() => {}));
  $("rows").addEventListener("input", (event) => {
    const config = event.target.closest("form[data-configure]");
    if (config) nodes.get(config.dataset.configure).dirty = true;
  });
  $("rows").addEventListener("submit", async (event) => {
    const config = event.target.closest("form[data-configure]"); if (!config) return;
    event.preventDefault();
    const id = config.dataset.configure, data = new FormData(config), draft = JSON.stringify([...data]);
    await run(id, "Saving…", async () => {
      const done = await client.configure(id, String(data.get("display_name") || "").trim(), String(data.get("canon_foundation") || "").trim() || null);
      if (JSON.stringify([...new FormData(config)]) === draft && nodes.has(id)) nodes.get(id).dirty = false;
      return done;
    }, "Configuration confirmed.");
  });

  function arm(id, act) {
    const intent = {act}; armed.set(id, intent);
    const node = nodes.get(id); node.details.hidden = false; node.controls.manage.setAttribute("aria-expanded", "true");
    paint(); node.controls.confirm.focus({preventScroll: true});
    setTimeout(() => {
      if (armed.get(id) !== intent) return;
      const focused = document.activeElement === node.controls.confirm || document.activeElement === node.controls.cancel;
      armed.delete(id); paint(); if (focused) node.controls[act]?.focus({preventScroll: true});
    }, 5000);
  }
  $("rows").addEventListener("click", async (event) => {
    const control = event.target.closest("button[data-act]"); if (!control) return;
    let {act, id} = control.dataset;
    const entry = rows.find((r) => r.id === id), node = nodes.get(id); if (!entry || !node) return;
    if (act === "manage") {
      const open = node.details.hidden; node.details.hidden = !open; control.setAttribute("aria-expanded", String(open)); return;
    }
    if (act === "cancel") { armed.delete(id); paint(); node.controls.manage.focus({preventScroll: true}); return; }
    if (act === "open" && (window.top !== window || location.pathname === "/console")) {
      const link = Object.assign(document.createElement("a"), {href: roomUrl(entry), target: "_top"});
      document.body.append(link); link.click(); return link.remove();
    }
    if (act === "open") {
      const frame = window.pywebview && window.pywebview.api;
      if (!frame || !frame.popout) return say(id, "warn", "Open the cockpit window to open a room.");
      const opened = await frame.popout(roomUrl(entry));
      return say(id, opened ? "ok" : "warn", opened ? `${entry.display_name} opened.` : "The cockpit window did not open this room.");
    }
    if (busy) return pageMessage("warn", "Another action is still running; try again when it finishes.");
    if (act === "confirm") { const intent = armed.get(id); if (!intent) return; act = intent.act; armed.delete(id); }
    else if (["stop", "park", "restart", "unregister"].includes(act)) return arm(id, act);
    if (act === "start-more") act = "start";
    const doing = {stop: "Stopping…", park: "Parking…", start: parkedView(entry).start === "Wake" ? "Waking…" : "Starting…",
      restart: "Asking for the restart…", hide: "Changing visibility…", unregister: "Unregistering…"}[act];
    await run(id, doing, async () => {
      if (act === "stop" || act === "park") {
        const past = act === "stop" ? "stopped" : "parked", fresh = (await client.list()).find((r) => r.id === id);
        if (!fresh?.up) { await refresh(); say(id, "warn", `${entry.display_name} is not up; nothing was ${past}.`); return; }
        const done = await client[act](id);
        return {...done, message: `${entry.display_name} ${past}. ${done.out.proof}`};
      }
      if (act === "restart") {
        const verdict = await client.restart(id, (v) => say(id, v.tone, v.text));
        await refresh(); say(id, verdict.tone, verdict.text); return;
      }
      if (act === "hide") return client.hide(id, !entry.hidden);
      const done = await client[act](id);
      if (act === "unregister") return {...done, message: done.out.note || `${entry.display_name || id}: registration removed.`};
      if (done.out?.woke) return {...done, message: done.out.note || `${entry.display_name} is up after Wake.`};
      return done;
    }, act === "restart" || act === "stop" || act === "park" ? "" : `${entry.display_name || id}: ${act === "start" ? parkedView(entry).start : label(act)} confirmed.`);
  });

  const created = JSON.parse(localStorage.getItem("tsar.creates") || "[]"), views = new Map(), timers = new Map();
  const epochs = new Map(), createNodes = new Map(), createErrors = new Map(), createArmed = new Map();
  $("creates").innerHTML = '<div id="creates-active"></div><details id="create-history" class="create-history" hidden><summary></summary><div id="creates-history"></div></details>';
  const keep = () => localStorage.setItem("tsar.creates", JSON.stringify(created.slice(-CREATE_KEEP)));
  function paintCreates() {
    $("creates-card").hidden = created.length === 0;
    const active = document.activeElement;
    for (const [id, node] of createNodes) if (!created.includes(id)) {
      if (node.contains(active)) $("rooms-heading").focus({preventScroll: true});
      node.remove(); createNodes.delete(id);
    }
    for (const id of created) {
      let node = createNodes.get(id);
      if (!node) {
        node = document.createElement("div"); node.className = "create"; node.dataset.create = id;
        node.innerHTML = `<h3></h3><div class="msg" data-banner role="status"></div><div class="msg warn" data-create-error role="status"></div>`
          + `<ul class="steps" data-receipt></ul><ol class="steps" data-steps></ol><p class="project-warn" data-intent></p><div class="project-buttons">`
          + ["resume", "adopt", "discard"].map((act) => `<button type="button" data-create-act="${act}" data-id="${esc(id)}"></button>`).join("") + `</div>`;
        createNodes.set(id, node);
      }
      const q = (s) => node.querySelector(s), view = views.get(id);
      const target = view && !isOpen(view) ? $("creates-history") : $("creates-active");
      if (node.parentNode !== target) {
        target.hidden = false;
        target.append(node);
        if (node.contains(active)) { $("create-history").hidden = false; $("create-history").open = true; active.focus({preventScroll: true}); }
      }
      q("h3").textContent = `Create ${id.slice(0, 8)}${view?.room_id ? ` · Room ${view.room_id}` : ""}`;
      const banner = view ? createBanner(view) : {tone: "", text: "Reading create progress…"};
      q("[data-banner]").className = "msg " + banner.tone; q("[data-banner]").textContent = banner.text;
      q("[data-create-error]").textContent = createErrors.get(id) || "";
      q("[data-receipt]").innerHTML = view ? receiptLines(view.discard || view).map((line) => `<li>${esc(line)}</li>`).join("") : "";
      q("[data-steps]").innerHTML = (view?.steps || []).map((s) => {
        const echo = echoSummary(s.echo), wait = waitLine(s);
        return `<li class="${esc(s.state)}" data-step="${esc(s.step)}"><b>${esc(s.title || s.step)}</b> ${esc(s.state)}${s.blurb ? `<br><span>${esc(s.blurb)}</span>` : ""}`
          + `${wait ? `<br><span>${esc(wait)}</span>` : ""}${s.reason ? (s.title ? `<br><span class="dim">${esc(s.reason)}</span>` : ` · ${esc(s.reason)}`) : ""}`
          + `${echo ? `<br><span class="dim">${esc(echo)}</span>` : ""}</li>`;
      }).join("");
      const controls = view ? resumeControls(view) : {}, intent = createArmed.get(id)?.act;
      q("[data-intent]").textContent = intent ? `${intent === "discard" ? "Discard" : "Adopt"} create ${id.slice(0, 8)}? ${intent === "discard" ? "Unwind the registrations this create made; the server lists what stays." : "Use the existing repository for this create."}` : "";
      for (const act of ["resume", "adopt", "discard"]) {
        const b = q(`[data-create-act="${act}"]`);
        b.hidden = act === "discard" ? !view || !discardControl(view) : !controls[act];
        if (act === "resume" && id === bundledId && previewLib?.hideStart(preview)) b.hidden = true;      // the bundled create's Start TSaR waits behind the setup card
        b.disabled = busy;
        b.textContent = intent === act ? `Confirm ${act}` : act === "adopt" ? "Resume and adopt" : act === "discard" ? "Discard" : resumeLabel(id, bundledId);
        if (b === active && b.hidden) $("rooms-heading").focus({preventScroll: true});
      }
    }
    const history = $("create-history"), past = $("creates-history").children.length;
    const warnings = created.filter((id) => views.has(id) && !isOpen(views.get(id))
      && (createBanner(views.get(id)).tone === "warn" || createErrors.has(id))).length;
    history.hidden = past === 0;
    history.querySelector("summary").textContent = `Create History (${past})${warnings ? ` · ${warnings} Need Attention` : ""}`;
    history.querySelector("summary").classList.toggle("project-warn", warnings > 0);
    $("creates-active").hidden = $("creates-active").children.length === 0;
  }
  const bump = (id) => { clearTimeout(timers.get(id)); const n = (epochs.get(id) || 0) + 1; epochs.set(id, n); return n; };
  async function verifyCreate(id, view, epoch) {
    if (!view.room_id) return;
    try {
      const fresh = await client.list(); if (epochs.get(id) !== epoch) return;
      acceptRows(fresh);
      const exists = fresh.some((r) => r.id === view.room_id), removed = view.outcome.startsWith("discarded");
      if (removed ? exists : !exists) createErrors.set(id, removed
        ? `The discard receipt is kept, but the registry still shows room ${view.room_id}.`
        : `The create record is kept, but the registry does not confirm room ${view.room_id}.`);
    } catch (e) {
      if (epochs.get(id) === epoch) createErrors.set(id, `The server record is kept, but the registry could not confirm room ${view.room_id}: ${e.message}`);
    }
  }
  async function follow(id) {
    const epoch = bump(id);
    try {
      const view = await client.createStatus(id); if (epochs.get(id) !== epoch) return;
      views.set(id, view); createErrors.delete(id); paintCreates();
      await verifyCreate(id, view, epoch); if (epochs.get(id) !== epoch) return;
      paintCreates(); if (isOpen(view)) timers.set(id, setTimeout(() => follow(id), CREATE_POLL_MS));
    } catch (e) {
      if (epochs.get(id) !== epoch) return;
      if (/no create record/.test(e.message)) { forgetCreate(created, id); keep(); return paintCreates(); }
      createErrors.set(id, `Create ${id.slice(0, 8)}: ${e.message}`); paintCreates();
      if (retryable(e)) timers.set(id, setTimeout(() => follow(id), CREATE_POLL_MS * 3));
    }
  }
  function track(id) { if (!created.includes(id)) created.push(id); keep(); follow(id); }
  // P49-27: the create the switchboard made for the bundled TSaR room is followed like one this page started, so its Resume shows on a fresh cockpit.
  async function loadBundled() {
    try {
      const {create_id: id} = await client.bundled();
      // read even when already followed: a start made before bundledId was known has no later change for takePreview to catch
      if (id) { bundledId = id; track(id); }
    } catch (e) { $("page-error").textContent = `bundled TSaR room: ${e.message}`; }
  }

  $("creates").addEventListener("click", async (event) => {
    const control = event.target.closest("button[data-create-act]"); if (!control) return;
    const {createAct, id} = control.dataset;
    if (busy) return pageMessage("warn", "Another action is still running; try again when it finishes.");
    if (createAct !== "resume" && createArmed.get(id)?.act !== createAct) {
      const intent = {act: createAct}; createArmed.set(id, intent); paintCreates();
      setTimeout(() => { if (createArmed.get(id) === intent) { createArmed.delete(id); paintCreates(); } }, 5000); return;
    }
    createArmed.delete(id);
    const restoreFocus = document.activeElement === control;
    await run(null, "", async () => {
      const epoch = bump(id);
      try {
        const got = createAct === "discard" ? await client.discard(id) : await client.resume(id, createAct === "adopt");
        if (epochs.get(id) !== epoch) return;
        views.set(id, got); createErrors.delete(id); paintCreates();
        await verifyCreate(id, got, epoch);
        if (epochs.get(id) !== epoch) return;
        if (isOpen(got)) timers.set(id, setTimeout(() => follow(id), CREATE_POLL_MS));
      } catch (e) {
        if (epochs.get(id) === epoch) createErrors.set(id, `${createAct} ${id.slice(0, 8)}: ${e.message}`);
      } finally { paintCreates(); }
    });
    if (restoreFocus && document.activeElement === document.body) {
      const target = control.hidden || !control.isConnected ? $("rooms-heading") : control;
      const history = target.closest("details"); if (history) history.open = true;
      target.focus({preventScroll: true});
    }
  });
  // orch#480: the preview's setup card. The server owns every state (room/switchboard_preview.py); the page words it (preview.mjs), offers the one action
  // each state has and, when the room it waited for runs, opens it in this window. An install with no preview setup answers 404 and the card stays hidden.
  async function openPreviewRoom(roomId) {
    try { await refresh(); } catch (e) { return void ($("page-error").textContent = `setup: the room list would not read: ${e.message}`); }
    const entry = rows.find((r) => r.id === roomId);
    if (!entry) return void ($("page-error").textContent = `setup: room ${roomId} is not in the list`);
    const link = Object.assign(document.createElement("a"), {href: roomUrl(entry), target: "_top"});      // one plain navigation, as Open does inside a window
    document.body.append(link); link.click(); link.remove();
  }
  function paintPreview() {
    $("preview-card").hidden = preview === null;
    if (preview === null) return paintCreates();
    const view = previewLib.setupView(preview);
    $("preview-body").innerHTML = `<div class="msg ${esc(view.tone)}">${esc(view.headline)}</div>${view.disclosure ? `<p class="dim">${esc(view.disclosure)}</p>` : ""}`
      + `<ul class="steps">${view.rows.map((r) => `<li>${esc(r.text)}${r.action ? ` <button data-preview-act="${esc(r.action.act)}" data-provider="${esc(r.provider)}">${esc(r.action.label)}</button>` : ""}</li>`).join("")}</ul>`
      + `${view.repair ? `<button data-preview-act="repair">Try starting again</button>` : ""}`;
    paintCreates();                                                    // the bundled create's own Start TSaR is hidden while setup waits
  }
  async function takePreview(next) {
    const before = preview; preview = next; paintPreview();
    if (bundledId && previewLib.startMoved(before, next)) follow(bundledId);      // a read: follow() polls it while it is open, and nothing is resumed
    // the first answer only, and never over a view the person's address already names
    if (before === null && location.pathname === "/console" && !location.hash && previewLib.needsCard(next)) location.hash = "projects";
    if (next !== null && previewLib.shouldNavigate(before, next)) await openPreviewRoom(next.room_id);
  }
  async function pollPreview() {
    clearTimeout(previewTimer);
    try {
      const next = await previewClient.status(); await takePreview(next);
      const auto = next !== null && !previewBusy && !previewAuto ? previewLib.autoConnect(next) : null;      // once per page; the server claims it once per setup
      if (auto) {
        previewAuto = true; previewBusy = true;
        try { $("page-error").textContent = ""; await takePreview(await previewClient.connect(auto, true)); }
        catch (e) { $("page-error").textContent = `setup: ${e.message}`; }
        finally { previewBusy = false; }
      }
      if (next !== null && previewLib.isPolled(next)) previewTimer = setTimeout(pollPreview, previewLib.POLL_MS);
    } catch (e) {
      $("page-error").textContent = `setup: ${e.message}`;
      if (!(e instanceof previewLib.Refused)) previewTimer = setTimeout(pollPreview, previewLib.POLL_MS * 3);
    }
  }
  $("preview-body").addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-preview-act]"); if (!button || previewBusy) return;
    const {previewAct, provider} = button.dataset;
    previewBusy = true; button.disabled = true;
    try {
      const out = await (previewAct === "repair" ? previewClient.repair() : previewClient[previewAct](provider));
      $("page-error").textContent = ""; await takePreview(out);
    } catch (e) { $("page-error").textContent = `setup: ${e.message}`; }
    finally { previewBusy = false; pollPreview(); }
  });
  async function startPreview() {
    try { previewLib = await import("./preview.mjs"); }
    catch (e) { return void ($("page-error").textContent = `setup card: ${e.message}`); }
    previewClient = previewLib.makePreviewClient({fetchFn: (...a) => fetch(...a)});
    pollPreview();
  }

  $("gh-recheck").addEventListener("click", checkAccounts);
  syncForm(); checkAccounts(); created.forEach(follow); paintCreates(); loadBundled(); startPreview();       // syncForm at load: a webview that restores the radio fires no change event

  refresh().catch(() => {});
  document.body.dataset.stewardReady = "1";      // the frame's render check (frame/host.py PAGE_MARK_JS): last, so a page whose wiring threw never reads as rendered
}
