// test_projects_page.mjs v1.2 — real Projects documents/client with fixture-only API traffic.
import {readFileSync, mkdirSync, writeFileSync} from "node:fs";
import {resolve} from "node:path";
import {CDP_PORT} from "./cdp_port.mjs";
const [base = "http://127.0.0.1:8799/web/index.html?fixtures=1", port = CDP_PORT, out = "_scratch/projects-proof"] = process.argv.slice(2);
if (new URL(base).searchParams.get("fixtures") !== "1") throw new Error("REFUSED: fixtures=1 required");
const origin = new URL(base).origin, checks = [], errors = [], shots = [];
const requestUrls = new Map(), networkFailures = [], diagnostics = [];
const html = (name) => readFileSync(new URL("../switchboard/" + name + ".html", import.meta.url), "utf8")
  .replace('href="/switchboard.css"', 'href="/web/switchboard/switchboard.css"')
  .replace('src="/switchboard.mjs"', 'src="/web/switchboard/switchboard.mjs"');
const documents = {direct: html("index"), console: html("console"),
  steward: html("steward").replace('<script type="module" blocking="render" src="/steward.mjs"></script>', '')};
function fixture() {
  if (!location.pathname.startsWith("/__projects") && location.pathname !== "/console") return;
  const alpha = {id: "alpha", display_name: "Alpha", arc: "HARNESS_alpha", port: 8791, up: true, code_ref: "sample-version", hidden: false, canon_foundation: null};
  const cid = "c".repeat(32), step = {step: "remote", title: "Creating the private repository", state: "waiting", hint: "Waiting for sample approval.", elapsed_s: 45, reason: "sample wait", echo: {ok: true, project_dir: "redacted sample"}};
  const record = {create_id: cid, room_id: null, outcome: "waiting", steps: [step]};
  if (new URLSearchParams(location.search).has("history")) Object.assign(record, {outcome: "failed",
    steps: [{...step, state: "failed", reason: "Fixture stopped; resume with adopt"}]});
  const rig = window.rig = {rows: [alpha, {...alpha, id: "down", display_name: "Down", up: false, error: "sample stop error"},
    {...alpha, id: "parked", display_name: "Parked", up: false, parked: {since: 1735689600}}],
    accounts: [{label: "sample-push", owner: "sample-owner"}], ghCode: 200, accountsCode: 200, registryCode: 200,
    requests: [], unexpected: [], records: {[cid]: record}, blockers: new Set(), waiting: new Map(),
    release(key) { this.blockers.delete(key); for (const done of this.waiting.get(key) || []) done(); this.waiting.delete(key); }};
  if (location.pathname.startsWith("/__projects/child")) localStorage.setItem("tsar.creates", JSON.stringify([cid]));
  else if (!new URLSearchParams(location.search).has("keep")) localStorage.setItem("tsar.creates", "[]");
  const realFetch = window.fetch.bind(window);
  window.fetch = async (input, init = {}) => {
    const url = new URL(input, location.href);
    if (url.origin !== location.origin || !url.pathname.startsWith("/api/")) return realFetch(input, init);
    const method = init.method || "GET", key = method + " " + url.pathname, body = init.body ? JSON.parse(init.body) : null;
    rig.requests.push({method, path: url.pathname, body});
    let code = 200, answer;
    if (key === "GET /api/projects") { code = rig.registryCode; answer = code === 200 ? {projects: rig.rows} : {error: "sample registry failure"}; }
    else if (key === "GET /api/rooms/gh_account") { code = rig.ghCode; answer = code === 200 ? {login: "sample-cli", credential: "fixture"} : {error: "sample CLI unavailable"}; }
    else if (key === "GET /api/rooms/accounts") { code = rig.accountsCode; answer = code === 200 ? {accounts: rig.accounts} : {error: "sample enrollment unavailable"}; }
    else if (key === "GET /api/rooms/create") answer = rig.records[url.searchParams.get("id")] || {error: "no create record"};
    else if (key === "POST /api/rooms/create") {
      const room = {...alpha, id: "made", display_name: body.display_name, up: false};
      rig.rows.push(room); rig.records[cid] = {...record, room_id: "made"}; answer = {room, create_id: cid, steps: [step], outcome: "waiting"};
    } else if (key === "POST /api/rooms/create/resume") {
      answer = {...record, create_id: rig.wrongCreate ? "other-create" : body.create_id, outcome: rig.resumeOutcome || "paused", steps: [{...step, reason: "Resume result"}]};
      if (!rig.wrongCreate) rig.records[body.create_id] = answer;
    } else if (key === "POST /api/rooms/create/discard") {
      answer = {create_id: body.create_id, room_id: rig.discardRoom || null, outcome: "discarded_partial",
        residuals: [{what: "sample cleanup", owner: "Sample operator", next: "read receipt"}], kept: ["sample folder"], undone: {room: "none was registered"}};
      rig.records[body.create_id] = answer;
    } else if (key === "POST /api/rooms/restart") answer = {room: rig.rows.find((r) => r.id === body.id), restarting: true, op_id: "sample-op"};
    else if (key === "GET /api/rooms/restart") answer = {receipt: {op_id: "sample-op", state: "ok", boot_id: "new", old_boot_id: "old"}, live: {room_id: url.searchParams.get("id"), boot_id: "new"}};
    else if (method === "POST" && ["/api/rooms/hide", "/api/rooms/configure", "/api/rooms/start", "/api/rooms/stop", "/api/rooms/park", "/api/rooms/unregister"].includes(url.pathname)) {
      const act = url.pathname.split("/").pop(), before = rig.rows.find((r) => r.id === body.id);
      const room = {...before, ...(act === "hide" ? {hidden: body.hidden} : act === "configure" ? {display_name: body.display_name, canon_foundation: body.canon_foundation}
        : ["start", "stop", "park"].includes(act) ? {up: act === "start", parked: act === "park" ? {since: 1735689600} : null} : {})};
      answer = {room: rig.mismatch ? {...room, id: "other-room"} : room,
        ...(act === "unregister" ? {credential: "NOT revoked: sample partial", ...rig.unregisterExtra} : {}),
        ...(["stop", "park"].includes(act) ? {stopped: true, proof: "sample stop proof"} : {}),
        ...(act === "park" ? {parked: {since: 1735689600}} : {}),
        ...(act === "start" && before.parked ? {woke: true, note: "Sample Wake observed up."} : {})};
      if (!rig.mismatch && !rig.stale) rig.rows = act === "unregister" ? rig.rows.filter((r) => r.id !== body.id) : rig.rows.map((r) => r.id === body.id ? room : r);
    } else { code = 405; answer = {error: "Unexpected fixture API " + key}; rig.unexpected.push(key); }
    const snapshot = JSON.stringify(answer);
    if (rig.blockers.has(key)) await new Promise((done) => rig.waiting.set(key, [...(rig.waiting.get(key) || []), done]));
    return new Response(snapshot, {status: code, headers: {"Content-Type": "application/json"}});
  };
}
const parentHtml = '<!doctype html><html><head><meta charset="utf-8"><link rel="stylesheet" href="/web/room.css"></head><body>'
  + '<section data-view="projects" class="detail-view" style="display:flex;height:100vh"><div class="detail-head"><h2>Projects</h2></div><div class="detail-host" id="view-projects"><section class="panel"><div class="body"></div></section></div></section>'
  + '<script type="module">import {room} from "/web/room.js";import {mount} from "/web/panels/projects.js";'
  + 'room.rooms={steward:location.origin+"/__projects/child"};window.panel=mount(document.querySelector(".body"));</script></body></html>';
const target = await (await fetch("http://127.0.0.1:" + port + "/json/new?about:blank", {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl), pending = new Map();
let next = 0;
const send = (method, params = {}) => new Promise((res, rej) => {
  const id = ++next, timer = setTimeout(() => { pending.delete(id); rej(new Error(method + " timed out")); }, 15000);
  pending.set(id, {res, rej, timer}); ws.send(JSON.stringify({id, method, params}));
});
ws.addEventListener("message", (event) => {
  const msg = JSON.parse(event.data);
  if (msg.id && pending.has(msg.id)) {
    const p = pending.get(msg.id); clearTimeout(p.timer); pending.delete(msg.id);
    msg.error ? p.rej(new Error(msg.error.message)) : p.res(msg.result);
  }
  if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text);
  if (msg.method === "Network.requestWillBeSent") requestUrls.set(msg.params.requestId, msg.params.request.url);
  if (msg.method === "Network.loadingFailed") networkFailures.push({url: requestUrls.get(msg.params.requestId),
    type: msg.params.type, error: msg.params.errorText, canceled: msg.params.canceled, blocked: msg.params.blockedReason});
  if (msg.method === "Fetch.requestPaused") {
    const url = new URL(msg.params.request.url), body = url.pathname === "/console" ? documents.console : url.pathname === "/__projects/parent" ? parentHtml
      : url.pathname === "/__projects/steward" ? documents.steward : documents.direct;
    send("Fetch.fulfillRequest", {requestId: msg.params.requestId, responseCode: 200, responseHeaders: [{name: "Content-Type", value: "text/html"}],
      body: Buffer.from(body.replace("<head>", "<head><script>(" + fixture.toString() + ")()</script>")).toString("base64")}).catch((e) => errors.push(e.message));
  }
});
const ev = async (code) => {
  const r = await send("Runtime.evaluate", {expression: code, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
  return r.result.value;
};
const pause = (ms) => new Promise((r) => setTimeout(r, ms));
function pageState() {
  const state = (d) => {
    if (!d) return null;
    const rig = d.defaultView?.rig, requests = {};
    for (const r of rig?.requests || []) { const key = r.method + " " + r.path; requests[key] = (requests[key] || 0) + 1; }
    return {url: d.location.href, readyState: d.readyState, stewardReady: d.body?.dataset.stewardReady,
      roomCounts: d.getElementById("room-counts")?.textContent, registryNote: d.getElementById("registry-note")?.textContent,
      fixture: rig ? {rows: rig.rows.length, requests, unexpected: rig.unexpected} : null};
  };
  const frame = document.querySelector("iframe");
  return {parent: state(document), child: frame ? {src: frame.src, state: state(frame.contentDocument)} : null};
}
async function until(code) {
  for (let n = 0; n < 120; n++) { if (await ev(code)) return; await pause(60); }
  try { diagnostics.push({condition: code, ...await ev("(" + pageState.toString() + ")()")}); }
  catch (e) { diagnostics.push({condition: code, snapshotError: e.message}); }
  throw new Error("Condition not reached: " + code);
}
const check = (id, ok, detail) => checks.push({id, ok: !!ok, ...(detail === undefined ? {} : {detail})});
async function navigate(path) {
  await send("Page.navigate", {url: origin + path});
  await until("document.body?.dataset.stewardReady==='1' && document.getElementById('room-counts')?.textContent.includes('3 rooms')");
}

async function cases() {
  const results = [], ck = (id, ok, detail) => results.push({id, ok: !!ok, detail});
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const wait = async (fn) => { for (let n = 0; n < 120; n++) { if (fn()) return; await sleep(60); } throw new Error("Fixture condition did not settle"); };
  const $ = (id) => document.getElementById(id), row = (id) => document.querySelector(`.project-item[data-id="${id}"]`);
  const act = (id, name) => row(id).querySelector(`[data-act="${name}"]`), outcome = (id) => row(id).querySelector(".project-result").textContent;
  const change = (input, value) => { input.value = value; input.dispatchEvent(new Event("input", {bubbles: true})); input.dispatchEvent(new Event("change", {bubbles: true})); };
  const recheck = async () => { $("gh-recheck").click(); await wait(() => !$("account-pick").disabled && !$("gh-account").textContent.startsWith("Checking")); };
  try {
    ck("state.primary-actions", !act("alpha", "open").hidden && act("alpha", "start").hidden && act("down", "start").textContent === "Start" && act("parked", "start").textContent === "Wake");
    ck("state.error-and-park-time", row("down").textContent.includes("sample stop error") && row("parked").textContent.includes("parked since"));
    act("alpha", "manage").click();
    const config = row("alpha").querySelector('[name="display_name"]'); change(config, "Unsent room name"); config.focus(); config.setSelectionRange(2, 7);
    const originalRow = row("alpha"), originalForm = config.form;
    $("registry-refresh").click(); await sleep(100);
    ck("row.refresh-retains-editor", row("alpha") === originalRow && config.form === originalForm && config.value === "Unsent room name" && document.activeElement === config && config.selectionStart === 2 && config.selectionEnd === 7 && !row("alpha").querySelector(".project-details").hidden);
    act("alpha", "stop").click(); const confirm = act("alpha", "confirm"); confirm.focus();
    const posts = rig.requests.filter((r) => r.method === "POST").length;
    $("registry-refresh").click(); await sleep(100);
    ck("confirm.refresh-stays-bound", document.activeElement === confirm && confirm.textContent === "Confirm stop" && row("alpha").querySelector(".project-confirm").textContent.includes("Stop Alpha?") && rig.requests.filter((r) => r.method === "POST").length === posts);
    await wait(() => row("alpha").querySelector(".project-confirm").hidden); ck("confirm.expires-with-focus", document.activeElement === act("alpha", "stop"));
    act("alpha", "hide").click(); await wait(() => outcome("alpha").includes("confirmed"));
    $("registry-refresh").click(); await sleep(100); ck("row.outcome-retained", outcome("alpha").includes("confirmed") && config.value === "Unsent room name");
    rig.mismatch = true; act("alpha", "hide").click(); await wait(() => outcome("alpha").includes("no matching")); ck("row.mismatched-echo", outcome("alpha").includes("no matching visibility echo"));
    rig.mismatch = false; rig.stale = true; act("alpha", "hide").click(); await wait(() => outcome("alpha").includes("registry does not confirm")); ck("row.fresh-read-required", outcome("alpha").includes("registry does not confirm")); rig.stale = false;
    act("parked", "start").click(); await wait(() => outcome("parked").includes("Wake observed")); ck("row.wake-server-outcome", row("parked").querySelector(".project-state").textContent === "Running");
    act("down", "manage").click(); act("down", "unregister").click();
    const unregisterText = row("down").querySelector(".project-confirm").textContent;
    ck("row.unregister-names-folder-effect", unregisterText.includes("project folder may move to the Steward's trash with a deletion request") && !unregisterText.includes("files stay"));
    act("down", "confirm").click(); await wait(() => !row("down"));
    ck("row.removed-partial-visible-focus", $("page-error").textContent.includes("not confirmed removed") && $("page-error").classList.contains("warn") && document.activeElement === $("rooms-heading"));
    const retiredNote = "registration removed; home kept; the project folder was moved to the Steward's trash (see `created` for its delete request); the scheduled tasks' outcome is in `tasks`";
    rig.rows.push({...rig.rows[0], id: "retired", display_name: "Retired", up: false});
    rig.unregisterExtra = {credential: "revoked", tasks: {id: "retired", run: "removed", helper: "absent"}, steward_link: {left: []}, note: retiredNote,
      created: {create_id: "d".repeat(32), room_id: "retired", outcome: "discarded", state: "done", residuals: [], kept: [], folder: {outcome: "trashed", entry: "sample-trash", request: "sample-delete"}}};
    $("registry-refresh").click(); await wait(() => row("retired"));
    act("retired", "manage").click(); act("retired", "unregister").click(); act("retired", "confirm").click(); await wait(() => !row("retired"));
    ck("row.unregister-success-echo-note", $("page-error").textContent === retiredNote && $("page-error").classList.contains("ok"));
    delete rig.unregisterExtra;
    $("create-toggle").click();
    const form = $("create-form"), draft = form.elements.display_name;
    change(draft, "Sample Create"); change(form.elements.project_dir, "C:/sample/project"); await wait(() => !$("account-pick").disabled);
    ck("account.selection-required", $("create-submit").disabled); change($("account-pick"), "sample-push"); ck("account.both-ready", !$("create-submit").disabled);
    rig.ghCode = 502; await recheck(); ck("account.cli-failure", $("create-submit").disabled && $("gh-account").textContent.includes("sample CLI unavailable"));
    rig.ghCode = 200; rig.accountsCode = 502; await recheck(); ck("account.broker-failure", $("create-submit").disabled && $("account-note").textContent.includes("sample enrollment unavailable"));
    rig.accountsCode = 200; rig.accounts = []; await recheck(); ck("account.empty-enrollment", $("create-submit").disabled && $("account-note").textContent.includes("No broker accounts"));
    rig.accounts = [{label: "sample-push", owner: "sample-owner"}]; await recheck(); change($("account-pick"), "sample-push"); await recheck();
    ck("account.unchanged-pair-retained", $("account-pick").value === "sample-push" && !$("create-submit").disabled && draft.value === "Sample Create");
    rig.accounts = [{label: "sample-push", owner: "new-owner"}]; await recheck(); ck("account.changed-owner-reselect", $("create-submit").disabled && !$("account-pick").value && $("account-note").textContent.includes("changed"));
    rig.accounts = [{label: "sample-push", owner: ""}]; await recheck(); change($("account-pick"), "sample-push"); ck("account.empty-owner-refused", $("create-submit").disabled);
    rig.accounts = [{label: "sample-push", owner: "sample-owner"}]; await recheck(); change($("account-pick"), "sample-push");
    form.querySelector('[name="repo_mode"][value="new"]').click(); form.elements.canon_foundation.value = "C:/old/foundation"; form.querySelector('[name="roster"][value="DESK"]').click();
    ck("form.mode-and-desk", $("canon-field").hidden && [...form.querySelectorAll('[name="desk_grants"]')].every((b) => b.disabled));
    rig.blockers.add("POST /api/rooms/create"); form.requestSubmit(); await wait(() => rig.waiting.has("POST /api/rooms/create"));
    const req = rig.requests.find((r) => r.path === "/api/rooms/create" && r.method === "POST").body;
    ck("form.new-payload", req.scaffold === true && !("canon_foundation" in req) && !("desk_grants" in req) && req.account === "sample-push" && req.owner === "sample-owner" && req.gh_confirm.login === "sample-cli");
    form.dispatchEvent(new Event("submit", {bubbles: true, cancelable: true})); ck("form.busy-drop-visible", $("page-error").textContent.includes("Another action"));
    change(draft, "Newer unsent draft"); draft.focus(); draft.setSelectionRange(1, 5); rig.release("POST /api/rooms/create"); await wait(() => document.querySelector("[data-create]") && !$("gh-recheck").disabled);
    ck("form.late-create-keeps-newer-draft", draft.value === "Newer unsent draft" && document.activeElement === draft && draft.selectionStart === 1 && draft.selectionEnd === 5);
    form.querySelector('[name="repo_mode"][value="existing"]').click(); const existing = (await import("/web/switchboard/switchboard.mjs")).createRequest(new FormData(form));
    ck("form.existing-payload", !("scaffold" in existing) && existing.canon_foundation === "C:/old/foundation" && !$("canon-field").hidden);
    const cid = "c".repeat(32), progress = () => document.querySelector(`[data-create="${cid}"]`);
    draft.focus(); await wait(() => progress().textContent.includes("0:45")); ck("progress.server-wait-redaction-focus", progress().textContent.includes("Waiting for sample approval.") && !progress().textContent.includes("redacted sample") && document.activeElement === draft);
    rig.blockers.add("GET /api/rooms/create"); await wait(() => rig.waiting.has("GET /api/rooms/create"));
    progress().querySelector('[data-create-act="resume"]').click(); await wait(() => progress().textContent.includes("Resume result") && !$("gh-recheck").disabled); rig.release("GET /api/rooms/create"); await sleep(100);
    ck("progress.stale-poll-after-resume", progress().textContent.includes("Paused.") && progress().textContent.includes("Resume result"));
    $("create-history").querySelector("summary").click();
    rig.wrongCreate = true; progress().querySelector('[data-create-act="resume"]').click(); await wait(() => progress().textContent.includes("no matching resume echo")); ck("progress.wrong-id-refused", progress().textContent.includes("Paused.")); rig.wrongCreate = false;
    const discard = progress().querySelector('[data-create-act="discard"]'); discard.click(); ck("progress.discard-confirmation-bound", discard.textContent === "Confirm discard" && progress().querySelector("[data-intent]").textContent.includes(cid.slice(0, 8)));
    discard.click(); await wait(() => progress().textContent.includes("Discarded, but leftovers")); ck("progress.partial-receipt", progress().textContent.includes("Needs Sample operator") && progress().textContent.includes("Left in place: sample folder") && discard.hidden);
    rig.registryCode = 401; $("registry-refresh").click(); await wait(() => $("registry-note").textContent.includes("authorized cockpit")); ck("state.refused-distinct", !$("registry-note").textContent.includes("No rooms") && $("create-submit").disabled);
    rig.registryCode = 500; $("registry-refresh").click(); await wait(() => $("registry-note").textContent.includes("could not be read")); ck("state.failed-retains-caveat", $("registry-note").textContent.includes("last returned") && row("alpha") === originalRow);
    rig.registryCode = 200; rig.rows = []; $("registry-refresh").click(); await wait(() => $("registry-note").textContent === "No rooms are registered."); ck("state.empty-distinct", $("rooms-card").hidden && $("room-counts").textContent.startsWith("0 rooms"));
    ck("fixture.no-unexpected-API", rig.unexpected.length === 0, rig.unexpected);
  } catch (e) { ck("behavior.completed", false, e.stack); }
  return results;
}

await new Promise((r) => ws.addEventListener("open", r));
try {
  await send("Runtime.enable"); await send("Page.enable"); await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
  await send("Fetch.enable", {patterns: ["/__projects*", "/console*"].map((p) => ({urlPattern: origin + p, resourceType: "Document"}))});
  await navigate("/__projects/direct?fixtures=1");
  checks.push(...await ev("(" + cases.toString() + ")()"));
  await navigate("/__projects/direct?fixtures=1&keep=1&history=1");
  await until("document.querySelector('#creates-history [data-create]')?.textContent.includes('Fixture stopped')");
  const history = await ev(`(async () => {
    const q = (s) => document.querySelector(s), wait = async (fn) => {
      for (let n=0;n<120;n++) { if (fn()) return; await new Promise(r=>setTimeout(r,60)); } throw new Error('History action did not settle');
    };
    const history=q('#create-history'), node=q('[data-create]'), id=node.dataset.create, summary=history.querySelector('summary');
    const before={open:history.open,summary:summary.textContent,summaryHeight:summary.getBoundingClientRect().height,
      nodeRectCount:node.getClientRects().length,inHistory:node.parentNode===q('#creates-history')};
    const collapsed=!before.open && before.summary.includes('1 Need Attention') && before.summaryHeight>0 && before.inHistory;
    history.open=true;
    const adopt=node.querySelector('[data-create-act=adopt]'), discard=node.querySelector('[data-create-act=discard]');
    const actions=!adopt.hidden && !discard.hidden;
    adopt.click(); const armed=adopt.textContent==='Confirm adopt'; adopt.click();
    await wait(()=>node.textContent.includes('Resume result') && !q('#gh-recheck').disabled);
    const adopted=rig.requests.some(r=>r.path==='/api/rooms/create/resume' && r.body.adopt===true && r.body.create_id===id);
    const resume=node.querySelector('[data-create-act=resume]'); resume.focus(); rig.resumeOutcome='waiting'; resume.click();
    await wait(()=>node.parentNode===q('#creates-active') && !q('#gh-recheck').disabled);
    return {before,collapsed,actions,armed,adopted,same:q('[data-create]')===node,focus:document.activeElement===resume,
      activeTag:document.activeElement.tagName,activeId:document.activeElement.id,activeAction:document.activeElement.dataset.createAct,disabled:resume.disabled,
      active:!q('#creates-active').hidden && history.hidden,kept:JSON.parse(localStorage.getItem('tsar.creates')).includes(id)};
  })()`);
  check("history.collapsed-attention-summary", history.collapsed, history);
  check("history.existing-adopt-confirmation-and-request", history.actions && history.armed && history.adopted, history);
  check("history.resume-keeps-node-focus-and-record", history.same && history.focus && history.active && history.kept, history);
  await navigate("/__projects/direct?fixtures=1&keep=1");
  await until("document.querySelector('[data-create]')?.textContent.includes('0:45')");
  check("progress.ids-survive-reload", await ev("JSON.parse(localStorage.getItem('tsar.creates')).includes('c'.repeat(32))"));
  const discardBefore = await ev(`(() => {
    const q = (s) => document.querySelector(s), node = q('[data-create]'), history = q('#create-history');
    const control = node.querySelector('[data-create-act=discard]');
    const before = {id: node.dataset.create, active: node.parentNode === q('#creates-active'),
      waiting: node.querySelector('[data-banner]').textContent.startsWith('Waiting.'), historyOpen: history.open,
      historyHidden: history.hidden, discardVisible: !control.hidden, enabled: !control.disabled};
    control.focus(); control.click(); before.armed = control.textContent === 'Confirm discard';
    control.focus(); before.focused = document.activeElement === control; control.click();
    return before;
  })()`);
  check("discard.waiting-active-history-closed", discardBefore.active && discardBefore.waiting && !discardBefore.historyOpen
    && discardBefore.discardVisible && discardBefore.enabled && discardBefore.armed && discardBefore.focused, discardBefore);
  await until("document.querySelector('[data-create] [data-receipt]')?.textContent.includes('Needs Sample operator') && !document.getElementById('gh-recheck').disabled");
  const discardAfter = await ev(`(() => {
    const q = (s) => document.querySelector(s), node = q('[data-create]'), history = q('#create-history');
    const receipt = node.querySelector('[data-receipt]'), details = node.closest('details'), box = receipt.getBoundingClientRect();
    return {id: node.dataset.create, inHistory: node.parentNode === q('#creates-history'), historyOpen: history.open,
      historyHidden: history.hidden, receiptText: receipt.textContent, width: box.width, height: box.height,
      rendered: (!details || (details.open && !details.hidden)) && box.width > 0 && box.height > 0,
      activeTag: document.activeElement.tagName, activeId: document.activeElement.id,
      activeAction: document.activeElement.dataset.createAct, focusInCreate: node.contains(document.activeElement)};
  })()`);
  check("discard.active-final-receipt-visible", discardAfter.rendered && discardAfter.receiptText.includes('Left in place: sample folder'),
    {before: discardBefore, after: discardAfter});
  await navigate("/console?fixtures=1#projects");
  check("console.direct-heading-and-form", await ev("window.parent===window && !document.body.dataset.framed && !!document.querySelector('.projects-heading').getClientRects().length && !!document.querySelector('#create-form')"));
  for (const width of [1366, 1920, 2560, 3840]) {
    await send("Emulation.setDeviceMetricsOverride", {width, height: 1009, deviceScaleFactor: 1, mobile: false});
    const consoleBox = await ev(`(() => { const stage=document.querySelector('.stage'), page=document.querySelector('.projects-page');
      const style=getComputedStyle(stage), available=stage.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight);
      return {available,page:page.getBoundingClientRect().width,spill:document.scrollingElement.scrollWidth-innerWidth}; })()`);
    check(`console.fluid.${width}`, consoleBox.page >= consoleBox.available - 2 && consoleBox.spill <= 1, consoleBox);
  }
  await send("Page.navigate", {url: origin + "/__projects/parent?fixtures=1"});
  await until("document.querySelector('iframe')?.contentDocument?.getElementById('room-counts')?.textContent.includes('3 rooms')");
  const themeCase = await ev(`(async () => {
    const f=document.querySelector('iframe'),d=f.contentDocument,src=f.src;
    d.getElementById('create-toggle').click();const input=d.querySelector('#create-form [name="display_name"]');
    input.value='Retained through bridge';input.focus();input.setSelectionRange(2,8);
    document.documentElement.dataset.theme='light';document.documentElement.style.setProperty('--arc-theme','#2EAE73');
    for(let n=0;n<100&&(d.documentElement.dataset.theme!=='light'||d.documentElement.style.getPropertyValue('--room-marker')!=='#2EAE73');n++)await new Promise(r=>setTimeout(r,30));
    return {same:f.contentDocument===d&&f.src===src,draft:input.value==='Retained through bridge'&&d.activeElement===input&&input.selectionStart===2&&input.selectionEnd===8,
      mode:d.documentElement.dataset.theme,marker:d.documentElement.style.getPropertyValue('--room-marker'),
      heading:getComputedStyle(d.querySelector('.projects-heading')).display,frameHeight:f.clientHeight,bodyScroll:getComputedStyle(document.querySelector('#view-projects .body')).overflowY};
  })()`);
  check("frame.bridge-keeps-document-and-draft", themeCase.same && themeCase.draft && themeCase.mode === "light" && themeCase.marker === "#2EAE73", themeCase);
  check("frame.one-heading-and-scroll-owner", themeCase.heading === "none" && themeCase.frameHeight > 100 && themeCase.bodyScroll === "hidden", themeCase);
  mkdirSync(out, {recursive: true});
  for (const width of [320, 430, 768, 1366, 1920, 2560, 3840]) for (const theme of ["dark", "light"]) for (const seed of ["#2EAE73", "#377EE1"]) {
    await send("Emulation.setDeviceMetricsOverride", {width, height: 900, deviceScaleFactor: 1, mobile: false});
    const result = await ev(`(async () => {
      const f=document.querySelector('iframe'),d=f.contentDocument;
      document.documentElement.dataset.theme=${JSON.stringify(theme)};document.documentElement.style.setProperty('--arc-theme',${JSON.stringify(seed)});
      for(let n=0;n<100&&(d.documentElement.dataset.theme!==${JSON.stringify(theme)}||d.documentElement.style.getPropertyValue('--room-marker')!==${JSON.stringify(seed)});n++)await new Promise(r=>setTimeout(r,20));
      const manage=d.querySelector('.project-item [data-act="manage"]');if(manage.getAttribute('aria-expanded')==='false')manage.click();
      if(d.getElementById('create-section').hidden)d.getElementById('create-toggle').click();
      d.querySelector('[data-meta]').textContent='long_project_identity_'.repeat(12);
      d.querySelector('[data-error]').textContent='A real error remains readable across narrow windows. '.repeat(4);
      const root=d.scrollingElement;root.scrollTop=0;
      const main=d.querySelector('.projects-page'),css=getComputedStyle(main),available=main.clientWidth-parseFloat(css.paddingLeft)-parseFloat(css.paddingRight);
      // P54-41: two cards a line from 39rem of container (the first, open card spans both, so the pair below it is the sample).
      const rem=parseFloat(getComputedStyle(d.documentElement).fontSize),two=available>=39*rem,cards=[...d.querySelectorAll('.project-item')],pair=cards.slice(1,3).map(c=>c.getBoundingClientRect());
      const side=Math.abs(pair[0].top-pair[1].top)<1 && pair[1].left>pair[0].left,spans=cards[0].getBoundingClientRect().width>pair[0].width*1.5;
      const rowsOk=cards.slice(1,3).every(c=>{const tops=new Set([...c.querySelectorAll('.project-actions button')].filter(b=>b.offsetParent).map(b=>Math.round(b.getBoundingClientRect().top)));
        const labels=['.project-status','.project-version','.project-actions'].map(s=>getComputedStyle(c.querySelector(s),'::before').content);
        return tops.size===1 && c.scrollWidth<=c.clientWidth+1 && (labels.join()==='"Status","Version","Actions"')===two;});
      return {width:root.clientWidth,scroll:root.scrollWidth,mode:d.documentElement.dataset.theme,marker:d.documentElement.style.getPropertyValue('--room-marker'),
        host:document.scrollingElement.scrollHeight<=innerHeight+1,scrolls:root.scrollHeight>root.clientHeight,
        fluid:d.getElementById('create-section').getBoundingClientRect().width>=available-2 && d.getElementById('creates-card').getBoundingClientRect().width>=available-2,
        container:Math.round(available/rem*10)/10,two,side,spans,rowsOk};
    })()`);
    check(`layout.${width}.${theme}.${seed.slice(1)}`, result.scroll <= result.width + 1 && result.host && result.scrolls && result.mode === theme && result.marker === seed
      && result.fluid && result.side === result.two && result.spans === result.two && result.rowsOk && (width >= 1366 ? result.two : width > 430 || !result.two), result);
    for (const position of (width === 320 || width === 1366) ? ["top", "bottom"] : ["top"]) {
      if (position === "bottom") await ev("document.querySelector('iframe').contentDocument.scrollingElement.scrollTop=100000");
      const name = `${width}-${theme}-${seed.slice(1)}-${position}.png`;
      const shot = await send("Page.captureScreenshot", {format: "png", captureBeyondViewport: false});
      writeFileSync(resolve(out, name), Buffer.from(shot.data, "base64")); shots.push(resolve(out, name));
    }
  }
  await send("Page.navigate", {url: origin + "/__projects/steward?fixtures=1"});
  await until("document.querySelector('.steward-grid') && getComputedStyle(document.querySelector('.steward-grid')).display === 'grid'");
  for (const width of [1366, 1920, 2560, 3840]) for (const theme of ["dark", "light"]) {
    await send("Emulation.setDeviceMetricsOverride", {width, height: 1009, deviceScaleFactor: 1, mobile: false});
    const stewardBox = await ev(`(() => { document.body.dataset.framed='1';document.documentElement.dataset.theme=${JSON.stringify(theme)};
      const stage=document.querySelector('.stage'), grid=document.querySelector('.steward-grid'), style=getComputedStyle(stage);
      const cards=[...grid.querySelectorAll('.card:not(#rooms-card):not(#telegram-queue)')];
      return {available:stage.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight),width:grid.getBoundingClientRect().width,
        columns:new Set(cards.map(c=>Math.round(c.getBoundingClientRect().left))).size,spill:document.scrollingElement.scrollWidth-innerWidth}; })()`);
    check(`steward.fluid-columns.${width}.${theme}`, stewardBox.width >= stewardBox.available - 2 && stewardBox.spill <= 1
      && stewardBox.columns >= (width >= 2560 ? 6 : 3), stewardBox);
  }
  check("runtime.no-exceptions", errors.length === 0, errors);
} catch (e) { check("harness.completed", false, e.stack); }
finally {
  const failed = checks.filter((c) => !c.ok), result = {status: failed.length || errors.length ? "FAIL" : "PASS", checks: checks.length, failed, errors, shots, networkFailures, diagnostics};
  mkdirSync(out, {recursive: true}); writeFileSync(resolve(out, "result.json"), JSON.stringify(result, null, 2));
  console.log(JSON.stringify(result)); process.exitCode = failed.length || errors.length ? 1 : 0;
  await fetch("http://127.0.0.1:" + port + "/json/close/" + target.id);
  ws.close();
}
