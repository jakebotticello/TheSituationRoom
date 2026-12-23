// Run: node web/tests/test_switchboard_page.mjs
// The switchboard Projects page's client: it sends no credential (the frame's connection is the proof), a 401 is a named refusal,
// and every write is judged by its echo and a fresh list, never by a status code. No DOM: the page code is skipped.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {bootFailureLine, clock, createBanner, createRequest, waitLine, discardControl, echoSummary, receiptLines, MODE_HINTS, MODE_LABELS, forgetCreate, isOpen, makeClient, parkControl, parkedView, Refused, restartControl, restartVerdict, resumeControls, resumeLabel, retryable, roomUrl, stopControl} from "../switchboard/switchboard.mjs";

const reply = (status, body) => ({status, ok: status >= 200 && status < 300, json: async () => body});
const alpha = {id: "alpha", display_name: "Alpha", arc: "alpha", port: 8791, hidden: false, canon_foundation: null, up: true, boot_id: "b1", code_ref: "x", error: null};

// A scripted switchboard: handlers by "METHOD path"; records every request.
function board(handlers) {
  const seen = [];
  const fetchFn = async (url, init = {}) => {
    seen.push({url, method: init.method, headers: init.headers, body: init.body && JSON.parse(init.body)});
    const handler = handlers[`${init.method} ${url}`];
    if (!handler) return reply(404, {error: `no such route: ${url}`});
    return handler(init.body && JSON.parse(init.body));
  };
  return {fetchFn, seen};
}
const withFrame = (handlers) => { const b = board(handlers); return {...b, client: makeClient({fetchFn: b.fetchFn})}; };
const rejects = async (promise, type, pattern) => { try { await promise; } catch (e) { assert.ok(e instanceof type, `${e}`); assert.match(e.message, pattern); return; } assert.fail("did not reject"); };

// the frame's render marker is set by the page module itself (host.py PAGE_MARK_JS reads it), and the static markup carries none
{ const here = new URL("../switchboard/", import.meta.url);
  assert.match(readFileSync(new URL("switchboard.mjs", here), "utf8"), /document\.body\.dataset\.stewardReady = "1"/);
  assert.doesNotMatch(readFileSync(new URL("index.html", here), "utf8"), /steward-?ready/i); }

// Open: a room's cockpit is its registered port on loopback, the exact origin the frame's room list admits
assert.equal(roomUrl(alpha), "http://127.0.0.1:8791/");

// P49-39: a down room shows its last refused boot with when it was written; an up room, or none, shows nothing
{ const failed = {reason: "room: not booting: bad <room.toml>", since: "2026-11-25T01:02:03+00:00"};
  assert.equal(bootFailureLine({...alpha, up: false, boot_failure: failed}), "last failed start 2026-11-25T01:02:03+00:00: room: not booting: bad <room.toml>");
  assert.equal(bootFailureLine({...alpha, up: true, boot_failure: failed}), "");            // never on an up row
  assert.equal(bootFailureLine({...alpha, up: false}), "");
  assert.equal(bootFailureLine({...alpha, up: false, boot_failure: null}), ""); }

// no credential goes out: a read and a write carry no Authorization header
{ const t = withFrame({"GET /api/projects": () => reply(200, {projects: [alpha]}), "POST /api/rooms/hide": () => reply(200, {room: {...alpha, hidden: true}})});
  assert.deepEqual(await t.client.list(), [alpha]);
  assert.equal(t.seen[0].headers.Authorization, undefined);
  assert.equal(t.client.token, undefined); }

// a 401 is a named refusal, in the switchboard's own words
{ const t = withFrame({"GET /api/projects": () => reply(401, {error: "machine request refused: the calling process is not under the cockpit frame"})});
  await rejects(t.client.list(), Refused, /not under the cockpit frame/); }

// a non-JSON or error-bearing answer is a named failure, not a silent success
{ const t = withFrame({"GET /api/projects": () => reply(200, {error: "registry: bad file"})});
  await rejects(t.client.list(), Error, /registry: bad file/);
  const u = withFrame({"GET /api/projects": () => reply(200, {projects: "nope"})});
  await rejects(u.client.list(), Error, /no project list/); }

// a write needs its echo AND a fresh list that confirms it
{ let rows = [alpha];
  const t = withFrame({
    "GET /api/projects": () => reply(200, {projects: rows}),
    "POST /api/rooms/hide": (b) => { rows = [{...alpha, hidden: b.hidden}]; return reply(200, {room: {...alpha, hidden: b.hidden}}); }});
  const done = await t.client.hide("alpha", true);
  assert.equal(done.rows[0].hidden, true);
  assert.deepEqual(t.seen.map((r) => `${r.method} ${r.url}`), ["POST /api/rooms/hide", "GET /api/projects"]);
  // an echo for another room is refused before any list read
  const wrong = withFrame({"POST /api/rooms/hide": () => reply(200, {room: {...alpha, id: "beta", hidden: true}})});
  await rejects(wrong.client.hide("alpha", true), Error, /no matching visibility echo/);
  assert.equal(wrong.seen.length, 1);
  // the echo is right but the registry does not show it: not confirmed
  const stale = withFrame({"POST /api/rooms/hide": () => reply(200, {room: {...alpha, hidden: true}}),
                           "GET /api/projects": () => reply(200, {projects: [alpha]})});
  await rejects(stale.client.hide("alpha", true), Error, /registry does not confirm/); }

// a refusal from the switchboard reaches the page as its own text, status code or not
{ const t = withFrame({"POST /api/rooms/unregister": () => reply(409, {error: "room alpha is not provably down (up=True)"})});
  await rejects(t.client.unregister("alpha"), Error, /not provably down/); }

// unregister is confirmed by the room being gone from the fresh list; start by the registry's up
{ const t = withFrame({"POST /api/rooms/unregister": () => reply(200, {room: alpha}), "GET /api/projects": () => reply(200, {projects: []})});
  assert.deepEqual((await t.client.unregister("alpha")).rows, []);
  const s = withFrame({"POST /api/rooms/start": () => reply(200, {room: alpha}), "GET /api/projects": () => reply(200, {projects: [{...alpha, up: false}]})});
  await rejects(s.client.start("alpha"), Error, /registry does not confirm/); }

// P45-9 (owner room:955753): Stop returns, judged by its echo AND a fresh list, never the status code. (R13b removed the old command-line
// matching Stop; this one is the switchboard's listener-pid stop plus the six-check proof.)
{ const proof = "task Disabled, port refuses, no daemon";
  const down = {...alpha, up: false};
  const t = withFrame({"POST /api/rooms/stop": () => reply(200, {room: alpha, stopped: true, proof}), "GET /api/projects": () => reply(200, {projects: [down]})});
  const done = await t.client.stop("alpha");
  assert.equal(done.out.proof, proof); assert.equal(done.rows[0].up, false);
  assert.deepEqual(t.seen.map((r) => `${r.method} ${r.url}`), ["POST /api/rooms/stop", "GET /api/projects"]);
  assert.deepEqual(t.seen[0].body, {id: "alpha"});
  // no stopped:true, no proof, or another room's echo: refused before any list read
  for (const echo of [{room: alpha}, {room: alpha, stopped: true}, {room: alpha, stopped: false, proof}, {room: {...alpha, id: "beta"}, stopped: true, proof}]) {
    const bad = withFrame({"POST /api/rooms/stop": () => reply(200, echo)});
    await rejects(bad.client.stop("alpha"), Error, /no matching stop echo/);
    assert.equal(bad.seen.length, 1); }
  // a good echo but the registry still says up: not confirmed
  const still = withFrame({"POST /api/rooms/stop": () => reply(200, {room: alpha, stopped: true, proof}), "GET /api/projects": () => reply(200, {projects: [{...alpha, up: true}]})});
  await rejects(still.client.stop("alpha"), Error, /registry does not confirm/);
  // a refused proof is the switchboard's own named 409
  const refused = withFrame({"POST /api/rooms/stop": () => reply(409, {error: "room alpha was told to stop but is not proved stopped (a Claude pane is still running)"})});
  await rejects(refused.client.stop("alpha"), Error, /not proved stopped/);
  // the row's control: only while up; armed, it names the room and what stops
  assert.equal(stopControl({...alpha, up: false}, false), null);
  assert.equal(stopControl({...alpha, up: true}, false).label, "Stop");
  const armedRow = stopControl({...alpha, up: true, display_name: "Alpha"}, true);
  assert.equal(armedRow.label, "Confirm stop"); assert.match(armedRow.warn, /Stop Alpha\? Every seat in it stops/);
  // The separate confirmation remains visible alongside earlier outcomes; test_projects_page exercises the DOM.
}

// P55-9 S3: Park is claimed like Stop: its echo (the marker read back, stopped, the proof) AND a fresh list saying down and parked
{ const proof = "task Disabled, port refuses, no daemon";
  const echo = {room: alpha, parked: {v: 1}, stopped: true, proof};
  const down = {...alpha, up: false, parked: {since: 1735689600, by: "jake"}};         // 2025-01-01T00:00:00Z
  const listed = (row) => () => reply(200, {projects: [row]});
  const parking = (body, row = down) => withFrame({"POST /api/rooms/park": () => reply(200, body), "GET /api/projects": listed(row)});
  const t = parking(echo), done = await t.client.park("alpha");
  assert.equal(done.warning, null); assert.deepEqual(t.seen[0].body, {id: "alpha"});
  for (const bad of [{...echo, parked: null}, {...echo, stopped: false}, {...echo, proof: ""}, {...echo, room: {...alpha, id: "beta"}}]) {
    const b = parking(bad);
    await rejects(b.client.park("alpha"), Error, /no matching park echo/);
    assert.equal(b.seen.length, 1); }
  // a good echo but the list shows the room up, or down with no marker: not confirmed
  for (const row of [alpha, {...alpha, up: false}]) await rejects(parking(echo, row).client.park("alpha"), Error, /registry does not confirm/);
  // the room's gate refusal is the page's own text; a partial park's note is a warning
  const refused = withFrame({"POST /api/rooms/park": () => reply(409, {error: "Not parked: its mode is 'live'; Park needs Dormant. Nothing was changed"})});
  await rejects(refused.client.park("alpha"), Error, /Park needs Dormant/);
  assert.match((await parking({...echo, note: "parked, but 1 retry record(s) were not removed (x.try)"}).client.park("alpha")).warning, /x\.try/);
  // the row: Park only while up; a parked row reads its time in Eastern and offers Wake
  assert.equal(parkControl({...alpha, up: false}, false), null);
  assert.equal(parkControl(alpha, false).label, "Park");
  assert.equal(parkControl(alpha, true).label, "Confirm park"); assert.match(parkControl(alpha, true).warn, /Park Alpha\? Every seat stops/);
  assert.deepEqual(parkedView(alpha), {state: "up", start: "Start"});
  assert.deepEqual(parkedView({...alpha, up: false}), {state: "down", start: "Start"});
  assert.deepEqual(parkedView(down), {state: "parked since 12/31/24 19:00", start: "Wake"}); }

// a write that only half landed is a named warning beside the echoed row, never a bare success (REV 479645)
{ const beta = {...alpha, id: "beta", display_name: "Beta"};
  const made = (extra) => withFrame({"POST /api/rooms/create": () => reply(200, {room: beta, ...extra}),
                                     "GET /api/projects": () => reply(200, {projects: [alpha, beta]})});
  const clean = await made({task_error: null}).client.create({display_name: "Beta", project_dir: "C:/p/beta"});
  assert.equal(clean.warning, null);
  const half = await made({task_error: "RuntimeError: no scheduler"}).client.create({display_name: "Beta", project_dir: "C:/p/beta"});
  assert.match(half.warning, /Beta is registered, but its task was NOT installed: RuntimeError: no scheduler/);
  assert.deepEqual(half.rows.map((r) => r.id), ["alpha", "beta"]);               // the row that did land is kept
  assert.equal(half.out.room.id, "beta");
  const gone = (credential) => withFrame({"POST /api/rooms/unregister": () => reply(200, {room: alpha, credential, note: "registration removed"}),
                                          "GET /api/projects": () => reply(200, {projects: []})});
  for (const ok of ["revoked", "absent"]) assert.equal((await gone(ok).client.unregister("alpha")).warning, null);
  const left = await gone("NOT revoked: PermissionError").client.unregister("alpha");
  assert.match(left.warning, /Alpha is unregistered, but credential: its token file is not confirmed removed: NOT revoked: PermissionError/);
  assert.deepEqual(left.rows, []); }

// Unregister can remove the row while cleanup is incomplete; use the server's named echo shapes.
{ const clean = {room: alpha, credential: "revoked", tasks: {id: "alpha", run: "removed", helper: "absent"},
    steward_link: {left: []}, created: null, note: "registration removed; files kept; the scheduled tasks' outcome is in `tasks`"};
  const gone = (extra) => withFrame({"POST /api/rooms/unregister": () => reply(200, {...clean, ...extra}),
    "GET /api/projects": () => reply(200, {projects: []})});
  assert.equal((await gone({}).client.unregister("alpha")).warning, null);
  for (const [extra, reason] of [
    [{tasks: {id: "alpha", run: "NOT removed: Access denied", helper: "absent"},
      note: "registration removed; home kept; the project folder was moved to the Steward's trash (see `created` for its delete request); the scheduled tasks' outcome is in `tasks`",
      created: {create_id: "c".repeat(32), room_id: "alpha", outcome: "discarded", state: "done", residuals: [], kept: [], folder: {outcome: "trashed", entry: "sample-trash", request: "sample-delete"}}}, /tasks.run: NOT removed: Access denied.*project folder was moved to the Steward's trash/],
    [{tasks: {id: "alpha", run: "removed", helper: "NOT removed: Access denied"}}, /tasks.helper: NOT removed: Access denied/],
    [{tasks: {id: "alpha", run: "kept: tsar-alpha is not the exact installed form", helper: "absent"}}, /tasks.run: kept: tsar-alpha is not the exact installed form/],
    [{steward_link: {left: ["room_out"]}}, /steward_link.left: room_out/],
    [{created: {create_id: "c".repeat(32), refused: "the project folder is not provably this create's", status: 409}}, /created.refused: the project folder is not provably/],
  ]) assert.match((await gone(extra).client.unregister("alpha")).warning, reason); }

// orch#11 / owner 1005578: a new project. The create-form's New Repo / Existing Repo selector sends scaffold true for New and omits it for Existing (P46-11: the folder decides, a fill)
{ const beta = {...alpha, id: "beta", display_name: "Beta"};
  const t = withFrame({"POST /api/rooms/create": () => reply(200, {room: beta, task_error: null, scaffold: {group: "Beta", canon_group: "added"}}),
                       "GET /api/projects": () => reply(200, {projects: [alpha, beta]})});
  await t.client.create({display_name: "Beta", project_dir: "C:/p/beta", scaffold: true});
  assert.deepEqual(t.seen[0].body, {display_name: "Beta", project_dir: "C:/p/beta", scaffold: true});
  const here = new URL("../switchboard/", import.meta.url), source = readFileSync(new URL("switchboard.mjs", here), "utf8");
  for (const file of ["index.html", "console.html"]) {
    const html = readFileSync(new URL(file, here), "utf8");
    assert.match(html, /<input type="radio" name="repo_mode" value="new"> New empty folder/);
    assert.match(html, /<input type="radio" name="repo_mode" value="existing" checked> Existing Git root/);
    assert.doesNotMatch(html, /name="scaffold"/, `${file}: the checkbox is gone; the selector posts scaffold`); }
  assert.match(source, /const newRepo = data\.get\("repo_mode"\) === "new";/); assert.match(source, /if \(newRepo\) request\.scaffold = true;/);
  assert.doesNotMatch(source, /request\.scaffold = newRepo/);                                          // the old line posted scaffold false for Existing, which skipped the fill and left no foundation (P46-11)
  assert.deepEqual(Object.keys(MODE_HINTS), ["new", "existing"]);
  assert.match(MODE_HINTS.new, /new or empty folder is created.*unfinished scaffold resumes.*existing Git repo only gets what is missing added/);   // the server's own scaffold rule (scaffold_step.prepare), not a refusal it does not make
  assert.doesNotMatch(MODE_HINTS.new, /must not exist/); assert.match(MODE_HINTS.existing, /local Git project root.*keeps its files and adds only the missing project setup files/);
  assert.deepEqual(Object.keys(MODE_LABELS), ["new", "existing"]);
  assert.equal(MODE_LABELS.new, "New project folder (absolute path)");
  for (const file of ["index.html", "console.html"]) {
    const html = readFileSync(new URL(file, here), "utf8");                                           // the page's initial (Existing) text is the Existing label, so a reset and a first paint agree
    assert.ok(html.includes(`<span id="folder-label">${MODE_LABELS.existing}</span>`), `${file} folder label`);
    assert.match(html, /<label class="field" id="canon-field"><span>Canon foundation \(optional\)<\/span><input name="canon_foundation">/, `${file}: the canon box can be hidden`);
    assert.match(html, /<div class="subseats" id="desk-subseats">\s*<label class="seat"><input type="checkbox" name="desk_grants" value="configs" checked>/, `${file}: the grants sit under DESK`); }
  assert.match(source, /\$\("canon-field"\)\.hidden = mode === "new";/);                                // revw 1007280: hidden in New ...
  assert.match(source, /\.\.\.\(newRepo \? \[\] : \["canon_foundation"\]\)/);                          // ... and never posted from New, so a value typed under Existing cannot override the project's own
  assert.match(source, /box\.disabled = !desk;/);
  // revw 1007280 / orch 1007320: a canon foundation typed under Existing and carried over by a mode switch is never posted from New
  const form = (fields) => { const f = new FormData(); for (const [k, v] of fields) f.append(k, v); return f; };
  const typed = [["display_name", "Beta"], ["project_dir", "C:/p/beta"], ["canon_foundation", "C:/old/foundation"], ["repo", "beta"], ["roster", "DESK"], ["start_now", "on"]];
  assert.equal(createRequest(form([...typed, ["repo_mode", "existing"]])).canon_foundation, "C:/old/foundation");
  const fresh = createRequest(form([...typed, ["repo_mode", "new"]]));
  assert.equal("canon_foundation" in fresh, false); assert.equal(fresh.scaffold, true); assert.equal("scaffold" in createRequest(form([...typed, ["repo_mode", "existing"]])), false);   // Existing omits the key: the folder decides, so an existing repo is filled, never skipped
  assert.deepEqual(createRequest(form([...typed, ["desk_grants", "delete"], ["repo_mode", "new"]])).desk_grants, ["delete"]);
  assert.equal("desk_grants" in createRequest(form([["display_name", "B"], ["project_dir", "C:/p"], ["roster", "VAL"], ["repo_mode", "new"]])), false);
  assert.match(source, /querySelector\('input\[name="repo_mode"\]:checked'\)/);                      // the note follows the picked mode, and a reset puts it back
  assert.match(source, /addEventListener\("reset", \(\) => setTimeout\(syncForm\)\)/); }

// configure sends the registry fields only, and confirms the name and the foundation the switchboard echoed (it resolves the path)
{ const resolved = "C:\\f\\alpha";
  const t = withFrame({
    "POST /api/rooms/configure": () => reply(200, {room: {...alpha, display_name: "New", canon_foundation: resolved}, canon_effect: "next ignition"}),
    "GET /api/projects": () => reply(200, {projects: [{...alpha, display_name: "New", canon_foundation: resolved}]})});
  await t.client.configure("alpha", "New", "C:/f/alpha");
  assert.deepEqual(t.seen[0].body, {id: "alpha", display_name: "New", canon_foundation: "C:/f/alpha"}); }

// restart: the 202 echo, then the receipt for THIS operation plus the room's own new boot; never the status code
{ const ok = {op_id: "op1", state: "ok", boot_id: "b2", old_boot_id: "b1"};
  let polls = 0;
  const t = withFrame({
    "POST /api/rooms/restart": () => reply(202, {restarting: true, op_id: "op1", room: alpha}),
    "GET /api/rooms/restart?id=alpha": () => { polls += 1; return reply(200, polls < 2 ? {receipt: {...ok, state: "running"}, live: null} : {receipt: ok, live: {room_id: "alpha", boot_id: "b2"}}); }});
  const verdict = await t.client.restart("alpha", () => {}, {pollMs: 1, limitMs: 50, sleep: async () => {}});
  assert.equal(verdict.done, true); assert.equal(verdict.tone, "ok");
  const lost = withFrame({"POST /api/rooms/restart": () => reply(202, {restarting: true, op_id: "op1", room: alpha}),
                          "GET /api/rooms/restart?id=alpha": () => reply(200, {receipt: null, live: null})});
  const gave = await lost.client.restart("alpha", () => {}, {pollMs: 10, limitMs: 30, sleep: async () => {}});
  assert.equal(gave.done, false); assert.match(gave.text, /unconfirmed/);
  const noecho = withFrame({"POST /api/rooms/restart": () => reply(200, {room: alpha})});
  await rejects(noecho.client.restart("alpha"), Error, /no matching restart echo/);
  // an earlier operation's ok, or a boot that is not the receipt's, never counts
  assert.equal(restartVerdict({id: "alpha", opId: "op1", receipt: {...ok, op_id: "old"}, live: {room_id: "alpha", boot_id: "b2"}}).done, false);
  assert.equal(restartVerdict({id: "alpha", opId: "op1", receipt: ok, live: {room_id: "alpha", boot_id: "b1"}}).done, false); }

// the empty console (P21-67 F): the page's own module and ids under a CSS-only menu, no inline script (the CSP is script-src 'self'), a link to Projects
{ const here = new URL("../switchboard/", import.meta.url);
  const consolePage = readFileSync(new URL("console.html", here), "utf8"), page = readFileSync(new URL("index.html", here), "utf8");
  assert.match(consolePage, /<script type="module" src="\/switchboard\.mjs"><\/script>/);
  assert.doesNotMatch(consolePage.replace(/<script type="module" src="[^"]*"><\/script>/, ""), /<script/i);
  for (const id of ["page-error", "rows", "create-form"]) {
    assert.match(page, new RegExp(`id="${id}"`)); assert.match(consolePage, new RegExp(`id="${id}"`)); }      // the module's three ids, same as the Projects page
  assert.match(consolePage, /No Room Is Running/);
  assert.match(consolePage, /<a [^>]*href="#projects"[^>]*>Projects<\/a>/);
  assert.doesNotMatch(consolePage, /steward-?ready/i); }

// Open inside a room's console (framed) or on the empty console (/console) navigates the TOP window by a _top link, so the room replaces the
// window instead of opening a second one; the standalone Steward page keeps the popout
{ const source = readFileSync(new URL("../switchboard/switchboard.mjs", import.meta.url), "utf8");
  assert.match(source, /act === "open" && \(window\.top !== window \|\| location\.pathname === "\/console"\)[\s\S]*target: "_top"[\s\S]*link\.click\(\)/);
  assert.ok(source.indexOf('location.pathname === "/console"') < source.indexOf("frame.popout(roomUrl(entry))")); }

// P46-5: the Create form's account line is one read-only G2 through the switchboard; a failure keeps its own named words
{ const t = withFrame({"GET /api/rooms/gh_account": () => reply(200, {login: "octo", credential: "stored"})});
  assert.deepEqual(await t.client.ghAccount(), {login: "octo", credential: "stored"});
  assert.equal(t.seen[0].method, "GET"); assert.equal(t.seen[0].body, undefined);
  await rejects(withFrame({"GET /api/rooms/gh_account": () => reply(200, {credential: "stored"})}).client.ghAccount(), Error, /no GitHub account/);
  await rejects(withFrame({"GET /api/rooms/gh_account": () => reply(409, {error: "gh_not_logged_in: gh exited 1"})}).client.ghAccount(), Error, /gh_not_logged_in/); }

// the account dropdown's list: label and owner strings only; anything else, or an error, is no list (the form then has nothing to pick)
{ const rows = [{label: "acct1", owner: "acme"}];
  const t = withFrame({"GET /api/rooms/accounts": () => reply(200, {accounts: rows})});
  assert.deepEqual(await t.client.accounts(), rows);
  assert.equal(t.seen[0].method, "GET");
  assert.deepEqual(await withFrame({"GET /api/rooms/accounts": () => reply(200, {accounts: []})}).client.accounts(), []);
  for (const bad of [{}, {accounts: "x"}, {accounts: [{label: "a"}]}, {accounts: [{label: "a", owner: 3}]}, {accounts: [{label: "a", owner: "o", fp: "f"}]}, {accounts: [null]}])
    await rejects(withFrame({"GET /api/rooms/accounts": () => reply(200, bad)}).client.accounts(), Error, /no usable account list/);
  await rejects(withFrame({"GET /api/rooms/accounts": () => reply(502, {error: "accounts: not-enrolled"})}).client.accounts(), Error, /not-enrolled/); }

// the create status and resume answer the bare view; each must be THIS create, with its steps and an outcome, or it is refused
{ const id = "a".repeat(32), view = {create_id: id, room_id: null, outcome: "running", watch: null, steps: [{step: "check", state: "done", reason: null, echo: {checked: true}, prompt: null}]};
  const t = withFrame({[`GET /api/rooms/create?id=${id}`]: () => reply(200, view),
                       "POST /api/rooms/create/resume": (b) => reply(200, {...view, outcome: b.adopt ? "waiting" : "running"})});
  assert.deepEqual(await t.client.createStatus(id), view);
  assert.equal((await t.client.resume(id)).outcome, "running");
  assert.equal((await t.client.resume(id, true)).outcome, "waiting");
  assert.deepEqual(t.seen.slice(1).map((r) => r.body), [{create_id: id}, {create_id: id, adopt: true}]);
  for (const bad of [{...view, create_id: "b".repeat(32)}, {...view, steps: "nope"}, {create_id: id, steps: []}]) {
    await rejects(withFrame({[`GET /api/rooms/create?id=${id}`]: () => reply(200, bad)}).client.createStatus(id), Error, /no matching create status echo/);
    await rejects(withFrame({"POST /api/rooms/create/resume": () => reply(200, bad)}).client.resume(id), Error, /no matching resume echo/); }
  await rejects(withFrame({}).client.createStatus(id), Error, /no such route/); }

// P49-27: the bundled TSaR room's trigger is {state, create_id}, a pure read; anything else is no state. Only that create's Resume reads "Start TSaR".
{ const id = "d".repeat(32);
  const t = withFrame({"GET /api/rooms/bundled": () => reply(200, {state: "seeded", create_id: id})});
  assert.deepEqual(await t.client.bundled(), {state: "seeded", create_id: id});
  assert.equal(t.seen[0].method, "GET"); assert.equal(t.seen[0].body, undefined);
  assert.deepEqual(await withFrame({"GET /api/rooms/bundled": () => reply(200, {state: "none", create_id: null})}).client.bundled(), {state: "none", create_id: null});
  for (const bad of [{}, {state: 3, create_id: null}, {state: "seeded"}, {state: "seeded", create_id: 5}])
    await rejects(withFrame({"GET /api/rooms/bundled": () => reply(200, bad)}).client.bundled(), Error, /no bundled-room state/);
  await rejects(withFrame({"GET /api/rooms/bundled": () => reply(500, {error: "bundled_room.json will not read"})}).client.bundled(), Error, /will not read/);
  assert.equal(resumeLabel(id, id), "Start TSaR");
  assert.equal(resumeLabel("e".repeat(32), id), "Resume");
  assert.equal(resumeLabel(id, null), "Resume"); }

// a create's request carries the new keys exactly as given; the page's own gh_confirm is the account the form showed
{ const beta = {...alpha, id: "beta", display_name: "Beta"};
  const body = {display_name: "Beta", project_dir: "C:/p/beta", owner: "acme", repo: "beta", git_name: "Pat", git_email: "p@example.com",
                roster: ["DESK", "VAL"], start_now: false, gh_confirm: {login: "octo"}};
  const t = withFrame({"POST /api/rooms/create": () => reply(200, {room: beta, task_error: null, create_id: "c".repeat(32), outcome: "waiting", steps: []}),
                       "GET /api/projects": () => reply(200, {projects: [alpha, beta]})});
  const done = await t.client.create(body);
  assert.deepEqual(t.seen[0].body, body);
  assert.equal(done.out.create_id, "c".repeat(32)); }

// F2/F3 (Fable 996529): a create that is refused or half-landed still carries the server's create_id on the thrown error, so the page can track it
{ const id = "d".repeat(32), beta = {...alpha, id: "beta", display_name: "Beta"}, request = {display_name: "Beta", project_dir: "C:/p/beta"};
  const refused = withFrame({"POST /api/rooms/create": () => reply(409, {error: "git: origin is taken (create " + id + ")", create_id: id})});
  await refused.client.create(request).then(() => assert.fail("did not reject"), (e) => { assert.equal(e.createId, id); assert.match(e.message, /origin is taken/); });
  const bare = withFrame({"POST /api/rooms/create": () => reply(500, {error: "boom"})});
  await bare.client.create(request).then(() => assert.fail("did not reject"), (e) => assert.equal(e.createId, undefined));
  const bad = withFrame({"POST /api/rooms/create": () => reply(409, {error: "x", create_id: 7})});
  await bad.client.create(request).then(() => assert.fail("did not reject"), (e) => assert.equal(e.createId, undefined));
  const listFails = withFrame({"POST /api/rooms/create": () => reply(200, {room: beta, create_id: id, outcome: "running", steps: []}), "GET /api/projects": () => reply(500, {error: "db"})});
  await listFails.client.create(request).then(() => assert.fail("did not reject"), (e) => { assert.equal(e.createId, id); assert.match(e.message, /db/); });
  const echoMismatch = withFrame({"POST /api/rooms/create": () => reply(200, {room: {...beta, display_name: "Other"}, create_id: id}), "GET /api/projects": () => reply(200, {projects: [alpha]})});
  await echoMismatch.client.create(request).then(() => assert.fail("did not reject"), (e) => assert.equal(e.createId, id));
  const listLacks = withFrame({"POST /api/rooms/create": () => reply(200, {room: beta, create_id: id}), "GET /api/projects": () => reply(200, {projects: [alpha]})});
  await listLacks.client.create(request).then(() => assert.fail("did not reject"), (e) => assert.equal(e.createId, id));
  const hide = withFrame({"POST /api/rooms/hide": () => reply(200, {room: {...alpha, hidden: false}, create_id: id}), "GET /api/projects": () => reply(200, {projects: [alpha]})});
  await hide.client.hide("alpha", true).then(() => assert.fail("did not reject"), (e) => assert.equal(e.createId, id), "a write's error tags the id the same way"); }

// F8, F9, F10 (Fable 996529)
{ const list = ["a", "b", "c"];
  assert.equal(forgetCreate(list, "zz"), false); assert.deepEqual(list, ["a", "b", "c"]);        // never splice(-1): that removed the last, a different create
  assert.equal(forgetCreate(list, "b"), true); assert.deepEqual(list, ["a", "c"]);
  assert.equal(retryable(new Refused("no")), false); assert.equal(retryable(new Error("HTTP 500")), true);
  assert.equal(restartControl(false).label, "Restart"); assert.equal(restartControl(true).label, "Confirm restart");
  const source = readFileSync(new URL("../switchboard/switchboard.mjs", import.meta.url), "utf8");
  // Row confirmations and a dropped submit are exercised against mounted controls in test_projects_page.
  assert.match(source, /catch \(e\) \{ if \(e\.createId\) track\(e\.createId\); throw e; \}/);          // F2/F3: the create submit tracks the id of a failed create
  assert.match(source, /if \(retryable\(e\)\) timers\.set\(id, setTimeout/); }

// the banner prints the server's outcome and nothing else: every step done but an outcome of running is never "ready"
{ const step = (state, over = {}) => ({step: "x", state, reason: null, echo: null, prompt: null, ...over});
  const view = (outcome, steps) => ({create_id: "a".repeat(32), room_id: null, outcome, watch: null, steps});
  assert.deepEqual(createBanner(view("green", [step("done")])), {tone: "ok", text: "Room ready: every step finished."});
  assert.equal(createBanner(view("running", [step("done"), step("done")])).text, "Working…");
  assert.notEqual(createBanner(view("running", [step("done")])).tone, "ok");
  assert.match(createBanner(view("failed", [step("done"), step("failed", {step: "git", reason: "origin is already x"})])).text, /^Stopped\. git: origin is already x\. Nothing after it ran\.$/);
  assert.match(createBanner(view("waiting", [step("waiting", {step: "push", reason: "approval pending: tap, then Resume", prompt: "J3: tap the push approval"})])).text,
               /Waiting\. push: approval pending: tap, then Resume\. \(J3: tap the push approval\)/);
  assert.match(createBanner(view("paused", [step("waiting", {step: "boot", reason: "start-now off"})])).text, /^Paused\. boot: start-now off\. Resume to continue\.$/);
  assert.match(createBanner(view("paused", [step("waiting", {step: "push", reason: "approval pending", prompt: "J3: tap the push approval"})])).text,
               /^Paused\. push: approval pending\. \(J3: tap the push approval\) Resume to continue\.$/);          // F4: the prompt to answer survives the pause
  // controls: Resume when stopped; adopt only on a failed step that names it; a running create offers neither
  assert.deepEqual(resumeControls(view("running", [step("running")])), {resume: false, adopt: false});
  assert.deepEqual(resumeControls(view("failed", [step("failed", {reason: "repo_exists_unstamped: Resume with adopt to use it"})])), {resume: true, adopt: true});
  assert.deepEqual(resumeControls(view("waiting", [step("waiting", {reason: "adopt later"})])), {resume: true, adopt: false});
  assert.deepEqual([isOpen(view("running", [])), isOpen(view("waiting", [])), isOpen(view("green", [])), isOpen(view("failed", [])), isOpen(view("paused", []))],
                   [true, true, false, false, false]); }

// P54-5: a waiting step prints how long it has waited and what it waits on, the banner uses the same line, and a record without the new fields reads as before
{ const step = (state, over = {}) => ({step: "boot", state, reason: "the credentials and Steward link are not issued yet", echo: null, prompt: null, ...over});
  const view = (outcome, steps) => ({create_id: "a".repeat(32), room_id: "beta", outcome, watch: null, steps});
  const young = step("waiting", {title: "Waiting for the room to wake up", elapsed_s: 45, hint: "A new room usually takes several minutes."});
  const late = step("waiting", {title: "Waiting for the room to wake up", elapsed_s: 372, hint: "Taking longer than expected: check the room's task on the Projects page, then Resume."});
  assert.equal(clock(45), "0:45"); assert.equal(clock(372), "6:12"); assert.equal(clock(0), "0:00");
  assert.equal(waitLine(young), "0:45 so far. A new room usually takes several minutes.");
  assert.equal(waitLine(late), "6:12 so far. Taking longer than expected: check the room's task on the Projects page, then Resume.");
  assert.equal(waitLine({...young, elapsed_s: null}), "A new room usually takes several minutes.");               // an old record has no elapsed: the hint alone
  assert.equal(waitLine(step("waiting")), null);                                                                // no hint: the raw reason is what there is to read
  assert.equal(createBanner(view("waiting", [young])).text, "Waiting. Waiting for the room to wake up: 0:45 so far. A new room usually takes several minutes.");
  assert.match(createBanner(view("waiting", [late])).text, /6:12 so far\. Taking longer than expected: check the room's task on the Projects page, then Resume\.$/);
  assert.doesNotMatch(createBanner(view("waiting", [young])).text, /not valid|credential/);                      // the raw reason stays under the step, not in the banner
  assert.equal(createBanner(view("waiting", [step("waiting")])).text, "Waiting. boot: the credentials and Steward link are not issued yet.");   // no hint, no title: as before
  assert.match(createBanner(view("failed", [step("failed", {title: "Setting up git", reason: "origin is already x"})])).text, /^Stopped\. Setting up git: origin is already x\. Nothing after it ran\.$/);
  const source = readFileSync(new URL("../switchboard/switchboard.mjs", import.meta.url), "utf8");
  assert.match(source, /<b>\$\{esc\(s\.title \|\| s\.step\)\}<\/b>/);                                            // the step list prints the title, falling back to the step name
  assert.match(source, /wait \? `<br><span>\$\{esc\(wait\)\}<\/span>`/);
  assert.match(source, /s\.title \? `<br><span class="dim">\$\{esc\(s\.reason\)\}<\/span>`/); }                // the raw reason is kept, dim, under a titled step

// P46-12: Discard is offered on a stopped create and a half-done discard, never on green, running or a receipt; the page prints the server's receipt words
{ const id = "a".repeat(32), step = (state, over = {}) => ({step: "x", state, reason: null, echo: null, prompt: null, ...over});
  const view = (outcome, over = {}) => ({create_id: id, room_id: "alpha", outcome, watch: null, steps: [step("failed")], ...over});
  assert.deepEqual(["failed", "waiting", "paused"].map((o) => discardControl(view(o))), [true, true, true]);
  assert.deepEqual(["green", "running", "discarded", "discarded_partial", "discarded_interrupted"].map((o) => discardControl({...view(o), steps: undefined})), [false, false, false, false, false]);
  assert.equal(discardControl(view("failed", {discarding: true})), true);
  // a discarding create cannot be resumed or adopted (the server refuses it too), but offers Discard again
  assert.deepEqual(resumeControls(view("failed", {discarding: true, steps: [step("failed", {reason: "Resume with adopt"})]})), {resume: false, adopt: false});
  assert.match(createBanner(view("failed", {discarding: true, discard: {blocked: "its steward link verifier did not go"}})).text, /^Discard stopped part-way: its steward link verifier did not go\. Discard again to finish\.$/);
  const receipt = (outcome, over = {}) => ({create_id: id, room_id: "alpha", outcome, state: outcome.replace("discarded_", ""), residuals: [], kept: ["project folder C:/p/alpha (holds .git)"], ...over});
  assert.equal(createBanner(receipt("discarded", {undone: {room: "unregistered"}})).tone, "ok");
  assert.match(createBanner(receipt("discarded", {undone: {room: "unregistered"}})).text, /registration is removed/);
  // F6: a create that made no room says so, never that a registration was removed
  for (const undone of [{room: "none was registered"}, undefined]) {
    const banner = createBanner(receipt("discarded", {room_id: null, undone}));
    assert.equal(banner.tone, "ok");
    assert.match(banner.text, /registered no room, so none was removed/);
    assert.doesNotMatch(banner.text, /registration is removed/); }
  assert.equal(createBanner(receipt("discarded_partial")).tone, "warn");
  assert.match(createBanner(receipt("discarded_partial")).text, /not clean/);
  assert.match(createBanner(receipt("discarded_interrupted")).text, /interrupted .* unconfirmed/);
  assert.deepEqual(receiptLines(receipt("discarded_partial", {residuals: [{what: "the room's run task: NOT removed", owner: "Stew or the Desk", next: "remove it"}]})),
                   ["Needs Stew or the Desk: the room's run task: NOT removed. Next: remove it", "Left in place: project folder C:/p/alpha (holds .git)"]);
  // the client: the receipt is THIS create's, with an outcome; the request is exactly {create_id}; a refusal keeps the server's words
  const t = withFrame({"POST /api/rooms/create/discard": () => reply(200, receipt("discarded")), [`GET /api/rooms/create?id=${id}`]: () => reply(200, receipt("discarded_partial"))});
  assert.equal((await t.client.discard(id)).outcome, "discarded");
  assert.deepEqual(t.seen[0].body, {create_id: id});
  assert.equal((await t.client.createStatus(id)).outcome, "discarded_partial");            // a reload still shows the receipt: no steps needed
  for (const bad of [receipt("discarded", {create_id: "b".repeat(32)}), {create_id: id, steps: []}, {create_id: id, outcome: "failed"}])
    await rejects(withFrame({"POST /api/rooms/create/discard": () => reply(200, bad)}).client.discard(id), Error, /no matching discard echo/);
  await rejects(withFrame({"POST /api/rooms/create/discard": () => reply(409, {error: "room alpha is up or not provably down; stop the room first, then discard", create_id: id})}).client.discard(id), Error, /stop the room first/);
  // F5: a discard stopped part-way cannot advance, so it is read once, whatever its steps say
  assert.deepEqual([view("waiting", {discarding: true}), view("running", {discarding: true}), view("waiting"), view("running")].map(isOpen), [false, false, true, true]);
  const source = readFileSync(new URL("../switchboard/switchboard.mjs", import.meta.url), "utf8");
  // F1: a flagged live record carries its receipt nested under `discard`; the page lists that one
  assert.match(source, /receiptLines\(view\.discard \|\| view\)/);
  // F3: a finished discard clears the stale error of the blocked attempt, and F2: the table is judged by a fresh list, not the receipt alone
  // Receipt/registry disagreement, no-room discard and stale polling are checked in the browser cases.
}

// a step's echo is printed as scalars only; a path-, token- or secret-named key is never shown whatever the server sends
{ assert.equal(echoSummary({group: "p", done: true, count: 3}), "group: p · done: true · count: 3");
  assert.equal(echoSummary({project_dir: "C:/x", room_home: "C:/h", token: "t", path: "p", secret_key: "s", ok: "yes"}), "ok: yes");
  assert.equal(echoSummary({identity: {"user.name": {action: "set", value: "Pat"}}, origin: {action: "kept", url: "git@github.com:a/b.git"}}),
               "identity.user.name.action: set · identity.user.name.value: Pat · origin.action: kept · origin.url: git@github.com:a/b.git");
  assert.equal(echoSummary({list: [1, 2], nothing: null}), "");
  assert.equal(echoSummary(null), "");
  assert.equal(echoSummary(Object.fromEntries(Array.from({length: 12}, (_, i) => [`k${i}`, i]))).split(" · ").length, 8); }

// walk-005: a seat's refusal line was cut at 60 characters inside "refused". A value is printed whole to 500 characters; past that it ends at a word with an ellipsis
{ const seat = "not started: it has not acked its boot (its start was refused, spawn failed because the room could not find the seat's folder)";
  assert.ok(seat.length > 60);
  assert.equal(echoSummary({others: {desk: seat}}), `others.desk: ${seat}`);
  assert.equal(echoSummary({token: seat, ok: seat}), `ok: ${seat}`);                      // the hidden-key filter still holds on a long value
  const word = "the room refused the start because", long = Array(20).fill(word).join(" ");   // 719 characters
  const cut = echoSummary({desk: long}).slice("desk: ".length);
  assert.ok(cut.endsWith("…") && cut.length <= 501, cut.length);
  assert.ok(long.startsWith(cut.slice(0, -1)) && long[cut.length - 1] === " ", cut);       // a whole word is the last thing kept
  assert.equal(echoSummary({desk: "x".repeat(600)}), `desk: ${"x".repeat(500)}…`); }     // no space to cut at: the cap itself, still marked

// Local is the default; the optional GitHub path still requires an account and confirms the identity it showed.
{ const here = new URL("../switchboard/", import.meta.url), source = readFileSync(new URL("switchboard.mjs", here), "utf8");
  for (const file of ["index.html", "console.html"]) {
    const html = readFileSync(new URL(file, here), "utf8");
    for (const name of ["account", "repo", "git_name", "git_email", "guest", "guest_thread", "start_now"]) assert.match(html, new RegExp(`name="${name}"`), `${file} ${name}`);
    assert.doesNotMatch(html, /name="owner"/, `${file}: the owner comes from the account pick, never typed`);
    assert.match(html, /<select name="account" id="account-pick" required/);
    assert.match(html, /<span>Select GitHub SSH key for the repo<\/span><select name="account"/);
    for (const label of ["GitHub repo name", "Git name", "Git email", "Display name", "Guest name \\(optional\\)"]) assert.match(html, new RegExp(`<span>${label}</span>`), `${file} label ${label}`);
    assert.match(html, /Fill these in to create the remote GitHub repo\./);
    // G120-4: on an existing repo the server fills these three, so the page must not block them blank; the account still decides the owner
    for (const name of ["repo", "git_name", "git_email"]) assert.match(html, new RegExp(`<input name="${name}"( type="email")?></label>`), `${file} ${name}: no required`);
    assert.match(html, /<input name="git_email" type="email">/, `${file}: typed email stays an email`);
    assert.match(html, /can be left blank; they are read from the folder's own origin and Git settings when available/, `${file}: the hint says so`);
    assert.doesNotMatch(html, /placeholder=/, `${file}: a label, not a placeholder that vanishes once filled`);
    for (const start of ["roster", "start_now"]) assert.match(html, new RegExp(`<label class="seat"><input type="checkbox" name="${start}"`), `${file} ${start}: the box sits inside its label`);
    for (const role of ["DESK", "REVW", "VAL", "QCA"]) assert.match(html, new RegExp(`name="roster" value="${role}" checked`));
    for (const grant of ["configs", "delete"]) assert.match(html, new RegExp(`name="desk_grants" value="${grant}" checked`), `${file} ${grant}`);      // Owner D2: both pre-ticked
    assert.equal((html.match(/name="desk_grants"/g) || []).length, 2, `${file}: only the two grants`);
    for (const id of ["gh-account", "gh-recheck", "creates-card", "creates"]) assert.match(html, new RegExp(`id="${id}"`));
    assert.match(html, /<input type="radio" name="remote_mode" value="local" checked>/);
    assert.match(html, /<input type="radio" name="remote_mode" value="github">/);
    assert.match(html, /<fieldset class="grp" id="github-fields" disabled hidden>/);
    assert.match(html, /<button>Create<\/button>/);
    assert.match(html, /created PRIVATE and empty/); }
  const css = readFileSync(new URL("switchboard.css", here), "utf8");
  assert.match(css, /input\[type="checkbox"\], input\[type="radio"\] \{ min-width: 0; width: auto;/);   // the 220px text-input floor never reaches a box
  assert.match(source, /request\.roster = data\.getAll\("roster"\);/);                                  // always sent: every seat unchecked is [] (the OC alone), never omitted (qc_a 994927, orch 994986)
  assert.match(source, /if \(request\.roster\.includes\("DESK"\)\) request\.desk_grants = data\.getAll\("desk_grants"\);/);   // [] when both are unticked, omitted with no DESK
  assert.doesNotMatch(source, /roster\.length/);                                                      // the old guard dropped an empty pick and so re-added the default seats
  assert.match(source, /!picked\?\.value \|\| !picked\.dataset\.owner\?\.trim\(\)\)\s+return pageMessage\("warn", "Pick the push account;/);   // G120-4: an unpicked account is still refused before any post
  assert.match(source, /request\.gh_confirm = \{login: account\.login\};/);
  assert.match(source, /request\.account = picked\.value; request\.owner = picked\.dataset\.owner;/);       // the chosen label and its owner travel together
  assert.doesNotMatch(source, /CREATE_ROLES/);
  assert.match(source, /if \(!data\.get\("start_now"\)\) request\.start_now = false;/);
  assert.match(source, /if \(isOpen\(view\)\) timers\.set\(id, setTimeout\(\(\) => follow\(id\), CREATE_POLL_MS\)\);/);
  assert.doesNotMatch(source, /outcome\s*=\s*["']green["']/); }                     // the page never makes a create green

// Local requests ignore retained GitHub/identity fields, including keys the form never copies directly.
{ const data = (mode, remote) => {
    const form = new FormData();
    for (const [key, value] of Object.entries({display_name: "Local", project_dir: "C:/fixture", repo_mode: mode,
      remote_mode: remote, canon_foundation: "C:/foundation", arc: "fixture", repo: "old-repo", git_name: "Old identity",
      git_email: "invalid email", owner: "old-owner", account: "old-account", gh_confirm: "old-confirmation", start_now: "on"})) form.set(key, value);
    return form;
  };
  for (const mode of ["new", "existing"]) {
    const local = createRequest(data(mode, "local"));
    assert.deepEqual(local, {display_name: "Local", project_dir: "C:/fixture", ...(mode === "new" ? {} : {canon_foundation: "C:/foundation"}),
      arc: "fixture", ...(mode === "new" ? {scaffold: true} : {}), roster: []});
    const github = createRequest(data(mode, "github"));
    for (const [key, value] of Object.entries({repo: "old-repo", git_name: "Old identity", git_email: "invalid email"})) assert.equal(github[key], value);
    for (const key of ["owner", "account", "gh_confirm"]) assert.equal(key in github, false);  // submit supplies only the checked account and its paired owner
    const blank = data(mode, "github");
    for (const key of ["repo", "git_name", "git_email"]) blank.set(key, "  ");
    for (const key of ["repo", "git_name", "git_email"]) assert.equal(key in createRequest(blank), false);
  }
}

console.log("PASS switchboard page");
