// The switchboard's Projects page (P21-2): list, create, hide, configure, unregister, start, stop and restart a room, as the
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

// The banner: the server's outcome in words, never a client-side verdict (green only when the switchboard says green).
export function createBanner(view) {
  const steps = view.steps || [];                          // a discarded create's receipt carries no steps
  const open = steps.find((s) => s.state === "failed") || steps.find((s) => s.state === "waiting");
  const why = open ? `${open.step}: ${open.reason || open.state}.` : "", prompt = open?.prompt ? ` (${open.prompt})` : "";
  if (view.discarding === true) return {tone: "warn", text: `Discard stopped part-way${view.discard?.blocked ? `: ${view.discard.blocked}` : ""}. Discard again to finish.`};
  switch (view.outcome) {
    case "discarded": return view.undone?.room === "unregistered"
      ? {tone: "ok", text: "Discarded: the room's registration is removed. What stays is listed below."}
      : {tone: "ok", text: "Discarded: this create had registered no room, so none was removed. What stays is listed below."};
    case "discarded_partial": return {tone: "warn", text: "Discarded, but leftovers still need someone (listed below). This is not clean."};
    case "discarded_interrupted": return {tone: "warn", text: "Discard was interrupted after the room's row went; its tasks, credentials and link are unconfirmed (listed below)."};
    case "green": return {tone: "ok", text: "Room ready: every step finished."};
    case "failed": return {tone: "warn", text: `Stopped. ${why} Nothing after it ran.`};
    case "waiting": return {tone: "", text: `Waiting. ${why}${prompt}`};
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
      (out) => ["revoked", "absent"].includes(out.credential) ? null
        : `${out.room.display_name} is unregistered, but its token file is not confirmed removed: ${out.credential}`),
    start: (id) => write("/api/rooms/start", {id}, (out) => out.room?.id === id, (rows) => row(rows, id)?.up === true, "start"),
    // P45-9: stopped is claimed only from the echo (this room, stopped:true, the proof text) AND a fresh list that says the room is down.
    stop: (id) => write("/api/rooms/stop", {id}, (out) => out.room?.id === id && out.stopped === true && Boolean(out.proof),
      (rows) => row(rows, id)?.up === false, "stop"),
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

// ---- the page (browser only; the tests above run without a document) ---------------------------------------------------
if (typeof document !== "undefined") {
  const $ = (id) => document.getElementById(id);
  const esc = (text) => String(text ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const client = makeClient({fetchFn: (...a) => fetch(...a)});
  const messages = new Map(), armed = new Set();
  let rows = [], busy = false;

  const say = (id, tone, text) => { messages.set(id, {tone, text}); paint(); };

  function paint() {
    $("rows").innerHTML = rows.map((r) => {
      const m = messages.get(r.id), unregisterArmed = armed.has(r.id), stop = stopControl(r, armed.has(`s:${r.id}`));
      return `<tr data-id="${esc(r.id)}"><td><b>${esc(r.display_name)}</b><br><span class="dim">${esc(r.id)} · port ${esc(r.port)} · ${esc(r.arc)}</span>`
        + `${r.hidden ? ' <span class="tag">hidden</span>' : ""}</td>`
        + `<td><span class="${r.up ? "up" : "down"}">${r.up ? "up" : "down"}</span><br><span class="dim">${esc(r.code_ref || "")}${r.error ? " · " + esc(r.error) : ""}</span>${bootFailureLine(r) ? `<br><span class="dim">${esc(bootFailureLine(r))}</span>` : ""}</td>`
        + `<td><form data-configure="${esc(r.id)}"><input name="display_name" value="${esc(r.display_name)}" aria-label="name">`
        + `<input name="canon_foundation" value="${esc(r.canon_foundation || "")}" placeholder="canon foundation (absolute path)" aria-label="canon foundation">`
        + `<button>Save</button></form></td>`
        + `<td class="actions">${r.up ? `<button data-act="open" data-id="${esc(r.id)}">Open</button>` : ""}<button data-act="start" data-id="${esc(r.id)}">Start</button>`
        + `${stop ? `<button data-act="stop" data-id="${esc(r.id)}">${stop.label}</button>` : ""}<button data-act="restart" data-id="${esc(r.id)}">${restartControl(armed.has(`r:${r.id}`)).label}</button><button data-act="hide" data-id="${esc(r.id)}">${r.hidden ? "Show" : "Hide"}</button>`
        + `<button data-act="unregister" data-id="${esc(r.id)}">${unregisterArmed ? "Confirm unregister" : "Unregister"}</button>`
        + `<div class="msg ${m ? esc(m.tone) : stop?.warn ? "warn" : ""}">${m ? esc(m.text) : stop?.warn ? esc(stop.warn) : ""}</div></td></tr>`;
    }).join("");
  }

  async function refresh() { rows = await client.list(); paint(); }

  // One guarded action: a refusal or any other error is shown against its row (or the page).
  async function run(id, label, action) {
    if (busy) { $("page-error").textContent = "Another action is still running; try again when it finishes."; return; }
    busy = true; if (id) say(id, "", label);
    try {
      const result = await action();
      if (result?.rows) rows = result.rows;
      if (id && !result?.keepMessage) messages.delete(id);
      if (result?.warning) {                                           // a partial result is shown by name, never as success
        const target = id || result.out?.room?.id;
        if (target && rows.some((r) => r.id === target)) say(target, "warn", result.warning);
        else $("page-error").textContent = result.warning;
      }
    }
    catch (e) {
      if (id) say(id, "warn", e.message); else $("page-error").textContent = e.message;
    } finally { busy = false; paint(); }
  }

  // P46-5: the GitHub account the form shows (one read-only G2) and the creates this page is following (their ids survive a reload).
  let account = null, bundledId = null, preview = null, previewLib = null, previewClient = null, previewTimer = null, previewBusy = false, previewAuto = false;
  const created = JSON.parse(localStorage.getItem("tsar.creates") || "[]"), views = new Map(), timers = new Map(), adoptArmed = new Set(), discardArmed = new Set();
  const keep = () => localStorage.setItem("tsar.creates", JSON.stringify(created.slice(-CREATE_KEEP)));
  const wantsGitHub = () => $("create-form").querySelector('input[name="remote_mode"]:checked')?.value === "github";
  const syncCreateButton = () => {
    $("create-form").querySelector("button:not([type])").disabled = wantsGitHub() && (!account || !$("account-pick").value);
  };
  async function checkAccount() {
    const line = $("gh-account");
    account = null; syncCreateButton(); line.className = "msg"; line.textContent = "Checking the GitHub account…";
    try {
      account = await client.ghAccount(); line.className = "msg ok";
      line.textContent = `GitHub account ${account.login} (gh credential: ${account.credential}). Clicking Create confirms it for the new PRIVATE repo.`;
    } catch (e) { line.className = "msg warn"; line.textContent = `GitHub creation is off until the GitHub account reads: ${e.message}`; }
    finally { syncCreateButton(); }
  }

  // orch 990315: the push account is a choice from the broker's enrolled list ("label (owner)"); picking one sets the owner. An unreadable list leaves
  // nothing to pick, so Create cannot go (and the server rechecks the label against the owner's current enrollment before anything is sent).
  async function loadAccounts() {
    const pick = $("account-pick"), note = $("account-note");
    pick.replaceChildren(new Option("Loading accounts…", "")); note.className = "msg"; note.textContent = "";
    try {
      const list = await client.accounts();
      pick.replaceChildren(new Option(list.length ? "Pick the push account…" : "No accounts are enrolled", ""), ...list.map((a) => { const o = new Option(`${a.label} (${a.owner})`, a.label); o.dataset.owner = a.owner; return o; }));
    } catch (e) { pick.replaceChildren(new Option("Accounts unavailable", "")); note.className = "msg warn"; note.textContent = `GitHub creation is off until the broker's accounts read: ${e.message}`; }
    finally { syncCreateButton(); }
  }

  const syncForm = () => {
    const form = $("create-form"), picked = form.querySelector('input[name="repo_mode"]:checked'), mode = picked ? picked.value : "existing";
    $("mode-note").textContent = MODE_HINTS[mode]; $("folder-label").textContent = MODE_LABELS[mode]; $("canon-field").hidden = mode === "new";
    $("github-fields").hidden = $("github-fields").disabled = !wantsGitHub();
    syncCreateButton();
    const desk = form.querySelector('input[name="roster"][value="DESK"]').checked;                // no DESK, no grants to give: the boxes go grey
    for (const box of form.querySelectorAll('input[name="desk_grants"]')) box.disabled = !desk;
  };
  $("create-form").addEventListener("change", (event) => { if (["repo_mode", "remote_mode", "account", "roster"].includes(event.target.name)) syncForm(); });
  $("create-form").addEventListener("reset", () => setTimeout(syncForm));       // reset restores the defaults after this event, so the form is read a tick later
  $("create-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = new FormData(event.target), request = createRequest(data);
    if (data.get("remote_mode") === "github") {
      if (!account) return void ($("page-error").textContent = "The GitHub account has not read; Create stays off until it does.");
      const picked = $("account-pick").selectedOptions[0];
      if (!picked?.value) return void ($("page-error").textContent = "Pick the push account; the broker's list has not read or none is chosen.");
      request.account = picked.value; request.owner = picked.dataset.owner;      // the pick names the owner: they cannot disagree
      request.gh_confirm = {login: account.login};                // this click confirms the account the form showed, for this create's PRIVATE repo
    }
    await run(null, "", async () => {
      let done;
      try { done = await client.create(request); }
      catch (e) { if (e.createId) track(e.createId); throw e; }       // a refused or half-landed create still has a record: Resume and adopt need its id
      event.target.reset(); $("page-error").textContent = ""; if (done.out.create_id) track(done.out.create_id); return done;
    });
  });
  $("rows").addEventListener("submit", async (event) => {
    const form = event.target.closest("form[data-configure]"); if (!form) return;
    event.preventDefault();
    const data = new FormData(form), id = form.dataset.configure;
    await run(id, "Saving…", () => client.configure(id, String(data.get("display_name") || "").trim(), String(data.get("canon_foundation") || "").trim() || null));
  });
  $("rows").addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-act]"); if (!button) return;
    const {act, id} = button.dataset, entry = rows.find((r) => r.id === id);
    if (!entry) return;
    if (act === "open" && (window.top !== window || location.pathname === "/console")) {   // in a room's console (D) or the empty one (F): the room replaces this window
      const link = Object.assign(document.createElement("a"), {href: roomUrl(entry), target: "_top"});
      document.body.append(link); link.click(); return link.remove();    // attached like the probe's measured click
    }
    if (act === "open") {                                                // the cockpit window opens the room as its own frame window
      const frame = window.pywebview && window.pywebview.api;
      if (!frame || !frame.popout) return say(id, "warn", "Open the cockpit window to open a room.");
      const opened = await frame.popout(roomUrl(entry));
      return opened ? messages.delete(id) && paint() : say(id, "warn", "The cockpit window did not open this room.");
    }
    if (act === "unregister" && !armed.has(id)) {                       // two clicks, no browser dialog
      armed.add(id); paint(); setTimeout(() => { armed.delete(id); paint(); }, 5000); return;
    }
    armed.delete(id);
    if (act === "stop" && !armed.has(`s:${id}`)) {                      // stop is two clicks, and the armed row says what stops
      armed.add(`s:${id}`); messages.delete(id); paint(); setTimeout(() => { armed.delete(`s:${id}`); paint(); }, 5000); return;
    }
    if (act === "stop") {                                                // confirmed: only while a fresh list still says the room is up
      armed.delete(`s:${id}`);
      await run(id, "Stopping…", async () => {
        const fresh = (await client.list()).find((r) => r.id === id);
        if (!fresh?.up) { await refresh(); say(id, "warn", `${entry.display_name} is not up; nothing was stopped.`); return {keepMessage: true}; }
        const done = await client.stop(id);
        say(id, "ok", `${entry.display_name} stopped. ${done.out.proof}`);
        return {...done, keepMessage: true};
      });
      return;
    }
    if (act === "restart" && !armed.has(`r:${id}`)) {                    // restart is two clicks as well
      armed.add(`r:${id}`); paint(); setTimeout(() => { armed.delete(`r:${id}`); paint(); }, 5000); return;
    }
    armed.delete(`r:${id}`);
    const doing = {start: "Starting…", restart: "Asking for the restart…", hide: "Changing visibility…", unregister: "Unregistering…"}[act];
    await run(id, doing, async () => {
      if (act === "restart") {
        const verdict = await client.restart(id, (v) => say(id, v.tone, v.text));
        await refresh(); say(id, verdict.tone, verdict.text);
        return {keepMessage: true};
      }
      return act === "hide" ? client.hide(id, !entry.hidden) : client[act](id);
    });
  });

  function paintCreates() {
    $("creates-card").hidden = created.length === 0;
    $("creates").innerHTML = created.map((id) => {
      const view = views.get(id), head = `<div class="create" data-create="${esc(id)}"><b>Create ${esc(id.slice(0, 8))}</b>`;
      if (!view) return `${head} <span class="dim">reading…</span></div>`;
      const banner = createBanner(view), {resume, adopt} = resumeControls(view), discard = discardControl(view);
      const lines = receiptLines(view.discard || view).map((line) => `<li>${esc(line)}</li>`).join("");     // a receipt, or a half-done discard's nested one, names what needs someone and what stays
      const steps = (view.steps || []).map((s) => { const echo = echoSummary(s.echo);
        return `<li class="${esc(s.state)}"><b>${esc(s.step)}</b> ${esc(s.state)}${s.reason ? ` · ${esc(s.reason)}` : ""}${echo ? `<br><span class="dim">${esc(echo)}</span>` : ""}</li>`; }).join("");
      return `${head}${view.room_id ? ` · room ${esc(view.room_id)}` : ""} <span class="tag">${esc(view.outcome)}</span>`
        + `<div class="msg ${esc(banner.tone)}">${esc(banner.text)}</div>${lines ? `<ul class="steps">${lines}</ul>` : ""}<ol class="steps">${steps}</ol>`
        + `${resume && !(id === bundledId && previewLib?.hideStart(preview)) ? `<button data-create-act="resume" data-id="${esc(id)}">${resumeLabel(id, bundledId)}</button>` : ""}`
        + `${discard ? `<button data-create-act="discard" data-id="${esc(id)}">${discardArmed.has(id) ? "Confirm discard" : "Discard"}</button>` : ""}`
        + `${adopt ? `<button data-create-act="adopt" data-id="${esc(id)}">${adoptArmed.has(id) ? "Confirm adopt" : "Resume and adopt"}</button>` : ""}</div>`;
    }).join("");
  }

  async function follow(id) {
    clearTimeout(timers.get(id));
    try {
      const view = await client.createStatus(id); views.set(id, view); paintCreates();
      if (isOpen(view)) timers.set(id, setTimeout(() => follow(id), CREATE_POLL_MS));
    } catch (e) {
      if (/no create record/.test(e.message)) { forgetCreate(created, id); keep(); return paintCreates(); }
      $("page-error").textContent = `create ${id.slice(0, 8)}: ${e.message}`;
      if (retryable(e)) timers.set(id, setTimeout(() => follow(id), CREATE_POLL_MS * 3));
    }
  }
  // The receipt says what the server did; the Projects table is judged by a fresh list, never by that answer alone. A create that made no room has nothing to check.
  async function confirmRemoved(receipt) {
    if (!receipt.room_id) return;
    const note = (text) => { $("page-error").textContent = `discard ${receipt.create_id.slice(0, 8)}: ${text}`; };
    try { await refresh(); } catch (e) { return note(`the receipt is kept, but the room list would not read to confirm room ${receipt.room_id} is gone: ${e.message}`); }
    if (rows.some((r) => r.id === receipt.room_id)) note(`the receipt says room ${receipt.room_id} was removed, but the list still shows it`);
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
    const button = event.target.closest("button[data-create-act]"); if (!button) return;
    const {createAct, id} = button.dataset;
    if (createAct === "adopt" && !adoptArmed.has(id)) {            // adopting uses what is already there: two clicks, like Unregister
      adoptArmed.add(id); paintCreates(); setTimeout(() => { adoptArmed.delete(id); paintCreates(); }, 5000); return;
    }
    adoptArmed.delete(id);
    if (createAct === "discard") {                                 // unwinding a create's registrations: two clicks, and the page prints the receipt it gets back
      if (!discardArmed.has(id)) { discardArmed.add(id); paintCreates(); setTimeout(() => { discardArmed.delete(id); paintCreates(); }, 5000); return; }
      discardArmed.delete(id);
      let got;
      try { got = await client.discard(id); views.set(id, got); paintCreates(); $("page-error").textContent = ""; }
      catch (e) { $("page-error").textContent = `discard ${id.slice(0, 8)}: ${e.message}`; follow(id); return; }
      await confirmRemoved(got);
      return;
    }
    try { views.set(id, await client.resume(id, createAct === "adopt")); paintCreates(); follow(id); }
    catch (e) { $("page-error").textContent = `resume ${id.slice(0, 8)}: ${e.message}`; }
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

  $("gh-recheck").addEventListener("click", () => { checkAccount(); loadAccounts(); });
  syncForm(); checkAccount(); loadAccounts(); created.forEach(follow); paintCreates(); loadBundled(); startPreview();       // syncForm at load: a webview that restores the radio fires no change event

  run(null, "", async () => { await refresh(); });
  document.body.dataset.stewardReady = "1";      // the frame's render check (frame/host.py PAGE_MARK_JS): last, so a page whose wiring threw never reads as rendered
}
