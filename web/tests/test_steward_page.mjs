// Run: node web/tests/test_steward_page.mjs
// The Steward page (orch#66): pure views over /api/health, /api/projects and /api/steward/settings, escaped, with a malformed answer a
// named error and never an empty card; the agent card only opens the Steward room's own window, and a settings save counts only on its
// echo. No DOM: the page code is skipped.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {CARD_IDS, NOT_IN_EFFECT, agentView, cardParam, esc, fmtEt, queueCard, read, recoverVerdict, restartVerdict, restartView, resumeParam, roomsView, saveSettings, seatView,
            settingsView, startRecover, startRestart, stewardSettingsView, stewardView, watchRestart, watchSeat} from "../switchboard/steward.mjs";
import {queueView} from "../switchboard/queue.mjs";

const health = {service: "tsar-switchboard", version: "eef6dbe5af2e8cce7f762f30bd2c89ca8ecdff4f", installed: {ref: "eef6dbe5af2e8cce7f762f30bd2c89ca8ecdff4f", error: null},
                boot_id: "262ed66fbc8d", pid: 36144, started: 1792458541.6347742};
const reply = (status, body) => ({status, ok: status >= 200 && status < 300, json: async () => body});

// the Steward card shows only what health reports, short shas, Eastern time
{ const html = stewardView(health);
  for (const text of ["Running Version", "eef6dbe5af2e", "Installed Version", "Boot", "262ed66fbc8d", "Process", "36144", "Started"]) assert.ok(html.includes(text), text);
  assert.ok(!html.includes(health.version), "full sha is shortened");
  assert.equal(fmtEt(health.started, "America/New_York"), "10/19/26 21:09");          // 2026-10-20T01:09:01Z (EDT), the cockpit's mm/dd/yy HH:MM in New York
  assert.equal(fmtEt(Date.UTC(2026, 0, 5, 17, 4) / 1000, "America/New_York"), "01/05/26 12:04");      // EST, and a 24-hour clock
  assert.equal(fmtEt(health.started), "10/20/26 01:09");                                // no zone given: UTC, the daemon's default
  assert.equal(fmtEt(health.started, "America/Los_Angeles"), "10/19/26 18:09");           // P49-23: a Los Angeles machine's zone, not New York's
  assert.ok(stewardView({...health, time_zone: "America/Los_Angeles"}).includes("10/19/26 18:09"), "the card formats Started in health.time_zone");
  assert.ok(stewardView(health).includes("10/20/26 01:09"), "an answer with no time_zone reads UTC");
  assert.match(stewardView({...health, installed: {ref: null, error: "current.txt unreadable"}}), /unreadable: current\.txt unreadable/);
  assert.match(stewardView({...health, installed: {ref: null, error: null}}), /nothing installed/); }

// a malformed health answer is a named error, never an empty card
for (const bad of [null, {}, {...health, boot_id: 5}, {...health, started: "now"}, {...health, installed: null}])
  assert.throws(() => stewardView(bad), /health answer is missing or malformed/);

// the flags card: the four flags as this boot read them, labelled effective now; an older Steward with no flags is unavailable, never
// all-off; a malformed or unknown answer is a named error
{ const flags = {letters: {on: true, source: "file"}, telegram: {on: false, source: "default"}, universal: {on: true, source: "env"},
                 canon: {on: false, source: "unknown"}};
  const html = settingsView({...health, flags});
  for (const text of ["Switchboard Flags", "Effective since this Steward start", "next Steward start", "Letters Between Rooms", "Telegram",
                      "Universal Docs", "Canon MCP", "from the flags file", "from a test override", "default", "source unknown"]) assert.ok(html.includes(text), text);
  assert.equal(html.match(/class="up">on</g).length, 2); assert.equal(html.match(/class="down">off</g).length, 2);
  const old = settingsView(health);
  assert.match(old, /Unavailable: this Steward does not report its flags/); assert.doesNotMatch(old, /\b(on|off)</);
  for (const bad of [null, [], {...flags, extra: {on: true, source: "file"}}, {...flags, canon: {on: "no", source: "file"}},
                     {...flags, canon: {on: false, source: "C:/x/flags.json"}}, {...flags, canon: {on: false, source: "__proto__"}},
                     {letters: flags.letters, telegram: flags.telegram, universal: flags.universal, other: flags.canon}])
    assert.throws(() => settingsView({...health, flags: bad}), /flags answer is missing or malformed/); }

// the agent card, from health's components: the builtin Steward's own window when it is up, by its port and target _top; any other state is
// said with its reason and no link; a switchboard with no host says so; never "Create a room"; a malformed component is a named error
{ const at = (steward) => agentView({...health, components: {switchboard: {state: "up"}, steward}});
  const up = at({state: "up", port: 8781, reason: null, since: 1});
  assert.match(up, /<a class="button" data-steward-open href="http:\/\/127\.0\.0\.1:8781\/" target="_top">Open the Steward's window<\/a>/);
  const blocked = at({state: "blocked", port: 8781, reason: "port 8781 is <taken>", since: 1});
  assert.match(blocked, /The Steward is blocked: port 8781 is &lt;taken&gt;\./); assert.doesNotMatch(blocked, /<a /);
  assert.match(at({state: "starting", port: 8781, reason: null, since: 1}), /The Steward is starting\.</);
  const none = agentView(health);
  assert.match(none, /The Steward host isn't running/); assert.doesNotMatch(none, /<a /);
  for (const html of [up, blocked, none]) assert.doesNotMatch(html, /Create a room/);
  for (const bad of [{...health, components: null}, {...health, components: {}}, {...health, components: {steward: {state: "up", port: "8781"}}}])
    assert.throws(() => agentView(bad), /component answer is missing or malformed/); }

// the Steward settings card: both values as inputs in their bounds, defaults said as defaults, the not-in-effect line always shown; a
// malformed answer is a named error; a result line is escaped
{ const html = stewardSettingsView({checkin_min: 30, grace_min: 10, source: "default"});
  assert.match(html, /id="steward-checkin_min" data-setting="checkin_min" type="number" min="5" max="240" step="1" value="30"/);
  assert.match(html, /id="steward-grace_min" data-setting="grace_min" type="number" min="1" max="60" step="1" value="10"/);
  assert.match(html, /Defaults: nothing has been saved yet/); assert.ok(html.includes(esc(NOT_IN_EFFECT)));
  assert.match(html, /<button type="button" data-settings-save>Save<\/button>/);
  assert.match(stewardSettingsView({checkin_min: 45, grace_min: 5, source: "file"}), /Saved\./);
  assert.match(stewardSettingsView({checkin_min: 45, grace_min: 5, source: "file"}, {ok: false, text: "Save REFUSED: <x>"}),
               /class="msg warn" data-settings-result>Save REFUSED: &lt;x&gt;</);
  for (const bad of [null, {checkin_min: 30, grace_min: 10}, {checkin_min: 30, grace_min: 10, source: "env"}, {checkin_min: 4, grace_min: 10, source: "file"},
                     {checkin_min: 30, grace_min: 61, source: "file"}, {checkin_min: "30", grace_min: 10, source: "file"}])
    assert.throws(() => stewardSettingsView(bad), /settings answer is missing or malformed/); }

// a save is one POST of exactly the two values, and counts only when the echo reads back as sent, from the file
{ let sent;
  const echo = (answer) => async (path, init) => { sent = {path, init}; return reply(200, answer); };
  assert.deepEqual(await saveSettings(echo({checkin_min: 20, grace_min: 5, source: "file"}), {checkin_min: 20, grace_min: 5}),
                   {checkin_min: 20, grace_min: 5, source: "file"});
  assert.equal(sent.path, "/api/steward/settings"); assert.equal(sent.init.method, "POST");
  assert.deepEqual(JSON.parse(sent.init.body), {checkin_min: 20, grace_min: 5});
  for (const answer of [{checkin_min: 20, grace_min: 6, source: "file"}, {checkin_min: 20, grace_min: 5, source: "default"}, {}])
    await assert.rejects(saveSettings(echo(answer), {checkin_min: 20, grace_min: 5}), /read back differently/);
  await assert.rejects(saveSettings(async () => reply(400, {error: "grace_min must be a whole number of minutes from 1 to 60"}), {checkin_min: 20, grace_min: 90}),
                       /grace_min must be a whole number/); }

// the restart card (G54): ask, then a second confirm, then working with no live button; a result line is escaped
{ assert.match(restartView({step: "idle"}), /data-restart-ask>Restart the Steward<\/button>/);
  const confirm = restartView({step: "confirm"});
  assert.match(confirm, /data-restart-go>/); assert.match(confirm, /data-restart-cancel>/);
  assert.match(restartView({step: "working", text: "wait"}), /<button type="button" disabled>Restarting…<\/button>/);
  assert.match(restartView({step: "idle", ok: false, text: "bad <x>"}), /class="msg warn" data-restart-result>bad &lt;x&gt;</); }

// the restart POST is exactly {} and counts as started only when it names the operation and the boot it saw
{ let sent;
  const echo = (answer, status = 202) => async (path, init) => { sent = {path, init}; return reply(status, answer); };
  assert.deepEqual(await startRestart(echo({op_id: "o1", old_boot_id: "b0"})), {op_id: "o1", old_boot_id: "b0"});
  assert.equal(sent.path, "/api/steward/restart"); assert.equal(sent.init.method, "POST"); assert.deepEqual(JSON.parse(sent.init.body), {});
  await assert.rejects(startRestart(echo({})), /named no restart operation/);
  await assert.rejects(startRestart(echo({error: "the Steward restart helper is already running"}, 409)), /already running/); }

// the verdict: ok only from THIS op's receipt, state ok, its boot the live boot and a new one; everything else is pending or failed, loudly
{ const op = {op_id: "o1", old_boot_id: "b0"}, good = {op_id: "o1", state: "ok", boot_id: "b1", old_boot_id: "b0"};
  assert.match(restartVerdict({receipt: good, boot_id: "b1"}, op).text, /Restarted\. The Steward is on boot b1 \(was b0\)/);
  assert.equal(restartVerdict({receipt: good, boot_id: "b1"}, op).state, "ok");
  for (const answer of [{receipt: null, boot_id: "b1"}, {receipt: {...good, op_id: "o0"}, boot_id: "b1"}, {receipt: {...good, state: "running"}, boot_id: "b1"}])
    assert.equal(restartVerdict(answer, op).state, "pending");
  for (const answer of [{receipt: {...good, boot_id: "b0"}, boot_id: "b0"}, {receipt: {...good, old_boot_id: "bx", boot_id: "b0"}, boot_id: "b0"},
                        {receipt: good, boot_id: "b9"}, {receipt: {...good, boot_id: null}, boot_id: "b1"}])
    assert.equal(restartVerdict(answer, op).state, "failed");
  const failed = restartVerdict({receipt: {op_id: "o1", state: "failed", phase: "move", error: "boom", restored: false, restore_error: "no start"}, boot_id: "b0"}, op);
  assert.match(failed.text, /FAILED at move: boom\..*Starting it again FAILED: no start/);
  assert.match(restartVerdict({receipt: {op_id: "o1", state: "failed", phase: "move", error: "boom", restored: true}, boot_id: "b0"}, op).text, /started again/); }

// watching: a down host is expected and never a verdict; the new host's receipt settles it; a deadline is a loud "no result"
{ const op = {op_id: "o1", old_boot_id: "b0"}, good = {receipt: {op_id: "o1", state: "ok", boot_id: "b1", old_boot_id: "b0"}, boot_id: "b1"};
  let t = 0; const clock = {now: () => t, sleep: async (ms) => { t += ms; }};
  const script = [() => { throw new Error("connection refused"); }, () => reply(502, null), () => reply(200, good)];
  let i = 0;
  const done = await watchRestart(async () => script[i++](), op, clock);
  assert.equal(done.state, "ok"); assert.equal(i, 3);
  const never = await watchRestart(async () => { throw new Error("connection refused"); }, op, {...clock, waitMs: 5000, pollMs: 1000});
  assert.equal(never.state, "failed"); assert.match(never.text, /No result after 5 s\. Last seen: The Steward is down/); }

// the seat card (P38-23): the button only for a vacant or dead seat, never for an up or unknown one; a malformed answer is a named error; a
// result line is escaped, and one that claims a recovery is dropped once the seat no longer reads up
{ const seat = (state, generation = null) => ({seat: "stew", state, generation});
  for (const state of ["vacant", "dead"]) assert.match(seatView(seat(state)), /<button type="button" data-seat-recover>Recover the Steward seat<\/button>/);
  for (const state of ["up", "unknown"]) assert.doesNotMatch(seatView(seat(state, 3)), /<button/);
  assert.match(seatView(seat("up", 3)), /stew.*class="up">up<.*>3</s); assert.match(seatView(seat("vacant")), />none</);
  assert.match(seatView(seat("dead", 2), {working: true, text: "wait"}), /<button type="button" disabled>Recovering…<\/button>/);
  assert.doesNotMatch(seatView(seat("dead", 2), {working: true, text: "wait"}), /data-seat-recover/);
  assert.match(seatView(seat("vacant"), {ok: false, text: "bad <x>"}), /class="msg warn" data-seat-result>bad &lt;x&gt;</);
  // a result is shown only while the seat reads as it did: a recovery while up on the seat and generation it named, a failure while not up
  const won = {ok: true, text: "Recovered.", seat: "stew", generation: 3}, lost = {ok: false, text: "Recover REFUSED: x"};
  assert.match(seatView(seat("up", 3), won), /data-seat-result>Recovered\./);
  assert.doesNotMatch(seatView(seat("dead", 3), won), /data-seat-result/);
  assert.doesNotMatch(seatView(seat("up", 4), won), /data-seat-result/);                  // up again on another generation: the old "Recovered" is gone
  assert.doesNotMatch(seatView({...seat("up", 3), seat: "other"}, won), /data-seat-result/);
  assert.doesNotMatch(seatView(seat("up", 3), lost), /data-seat-result/);                // a failure the seat has outlived is gone, with no button to replace it
  for (const state of ["vacant", "dead", "unknown"]) assert.match(seatView(seat(state), lost), /class="msg warn" data-seat-result>Recover REFUSED: x</, state);
  for (const bad of [null, {}, {...seat("up", 1), state: "sideways"}, {...seat("up", 1), state: "__proto__"}, {...seat("up", 1), generation: "1"}, {...seat("up", 1), seat: ""}])
    assert.throws(() => seatView(bad), /seat answer is missing or malformed/); }

// the recover POST is exactly {} and counts as accepted only for a named seat, outcome started or recovered, how resume or fresh; a dropped request
// is UNRESOLVED and is not retried
{ let sent, calls = 0;
  const echo = (answer, status = 200) => async (path, init) => { calls++; sent = {path, init}; return reply(status, answer); };
  const good = {outcome: "recovered", seat: "stew", how: "fresh", receipt: {id: "r"}};
  assert.deepEqual(await startRecover(echo(good)), good);
  assert.equal(sent.path, "/api/steward/seat/recover"); assert.equal(sent.init.method, "POST"); assert.deepEqual(JSON.parse(sent.init.body), {});
  assert.equal((await startRecover(echo({...good, outcome: "started", how: "resume"}))).how, "resume");
  for (const answer of [{}, {...good, outcome: "seated"}, {...good, how: "other"}, {...good, how: undefined}, {...good, seat: 5}])
    await assert.rejects(startRecover(echo(answer)), /did not report a started seat/);
  // the dead seat was released and its start failed: the seat moved, so it is PARTIAL (not a refusal, not unresolved) and keeps the reason
  for (const answer of [{outcome: "released, not started", seat: "stew", how: "fresh", reason: "no origin"}, {outcome: "released, not started", seat: "stew"}])
    await assert.rejects(startRecover(echo(answer)), (e) => e.partial === true && e.unresolved === undefined && /released but its start failed \((no origin|no reason given)\)/.test(e.message));
  await assert.rejects(startRecover(echo({error: "OC is occupied and not proved dead: x"}, 409)), /not proved dead/);
  calls = 0;
  await assert.rejects(startRecover(async () => { calls++; throw new TypeError("Failed to fetch"); }), (e) => e.unresolved === true && /may or may not have been started/.test(e.message));
  assert.equal(calls, 1);
  // a 2xx whose body is null or fails to decode may already have started the seat: UNRESOLVED, never REFUSED; a non-2xx stays a refusal
  const cut = async () => ({status: 200, ok: true, json: async () => { throw new SyntaxError("Unexpected end of JSON input"); }});
  for (const fetchFn of [cut, async () => reply(200, null)])
    await assert.rejects(startRecover(fetchFn), (e) => e.unresolved === true && /HTTP 200 but its answer could not be read.*may or may not have been started/.test(e.message));
  await assert.rejects(startRecover(async () => ({status: 502, ok: false, json: async () => { throw new SyntaxError("x"); }})), (e) => e.unresolved === undefined && /HTTP 502/.test(e.message));
  await assert.rejects(startRecover(echo({error: "OC has 0 holders"}, 409)), (e) => e.unresolved === undefined && /0 holders/.test(e.message)); }

// the verdict: ok only for the same seat in before, post and after, read up with a generation, and a changed generation after a fresh start of a
// seat that had one; a resume may keep its generation; everything else is pending or failed, loudly
{ const state = (s, generation) => ({seat: "stew", state: s, generation}), post = (how) => ({outcome: "recovered", seat: "stew", how});
  assert.equal(recoverVerdict(state("dead", 2), post("resume"), state("up", 2)).state, "ok");
  assert.equal(recoverVerdict(state("dead", 2), post("fresh"), state("up", 3)).state, "ok");
  assert.equal(recoverVerdict(state("vacant", null), post("fresh"), state("up", 1)).state, "ok");
  assert.match(recoverVerdict(state("dead", 2), post("fresh"), state("up", 3)).text, /Recovered\. stew is up on generation 3 \(fresh\)/);
  assert.deepEqual([recoverVerdict(state("dead", 2), post("fresh"), state("up", 3)).seat, recoverVerdict(state("dead", 2), post("fresh"), state("up", 3)).generation], ["stew", 3]);   // what the page binds the result to
  for (const s of ["vacant", "dead", "unknown"]) assert.equal(recoverVerdict(state("dead", 2), post("fresh"), state(s, 2)).state, "pending", s);
  assert.equal(recoverVerdict(state("dead", 2), post("fresh"), state("up", 2)).state, "failed");
  assert.match(recoverVerdict(state("dead", 2), post("fresh"), state("up", 2)).text, /still on generation 2/);
  assert.equal(recoverVerdict(state("dead", 2), post("fresh"), state("up", null)).state, "failed");
  assert.equal(recoverVerdict(state("dead", 2), post("fresh"), {...state("up", 3), seat: "other"}).state, "failed");
  assert.equal(recoverVerdict(state("dead", 2), {...post("fresh"), seat: "other"}, state("up", 3)).state, "failed"); }

// watching: a failed or malformed read is named and never a verdict; up settles it; a failed verdict returns at once; a deadline is a loud "not recovered"
{ const before = {seat: "stew", state: "vacant", generation: null}, post = {outcome: "started", seat: "stew", how: "fresh"};
  let t = 0; const clock = {now: () => t, sleep: async (ms) => { t += ms; }};
  const answer = (state, generation) => reply(200, {seat: "stew", state, generation});
  const script = [() => { throw new Error("connection refused"); }, () => reply(200, {state: "up"}), () => answer("unknown", null), () => answer("up", 1)];
  let i = 0;
  const done = await watchSeat(async () => script[i++](), before, post, clock);
  assert.equal(done.state, "ok"); assert.equal(i, 4);
  i = 0;
  const stuck = await watchSeat(async () => answer("up", 2), {...before, generation: 2}, {...post, how: "fresh"}, clock);
  assert.equal(stuck.state, "failed"); assert.match(stuck.text, /still on generation 2/);
  const never = await watchSeat(async () => answer("vacant", null), before, post, {...clock, waitMs: 5000, pollMs: 1000});
  assert.equal(never.state, "failed"); assert.match(never.text, /Not recovered: the seat did not read up within 5 s\. Last seen: Accepted \(started, fresh\)\. Waiting for the seat to come up; it reads vacant/); }

// the rooms card: status, version, the room's own problem text, all escaped
{ const rows = [{id: "tsar", display_name: "tsar", port: 8787, up: true, code_ref: "eef6dbe5af2e8cce", hidden: false, error: null},
                {id: "x", display_name: "<b>X</b>", port: 8795, up: false, code_ref: null, hidden: true, error: "no answer <now>"}];
  const html = roomsView(rows);
  assert.match(html, /class="up">up</); assert.match(html, /class="down">down</);
  assert.ok(html.includes("&lt;b&gt;X&lt;/b&gt;") && html.includes("no answer &lt;now&gt;") && !html.includes("<b>X</b>"));
  assert.match(html, /hidden/); assert.match(html, /eef6dbe5af2e/);
  assert.match(roomsView([]), /No room is registered/);
  assert.throws(() => roomsView("nope"), /room list is missing or malformed/);
  assert.throws(() => roomsView([{port: 1}]), /room list is missing or malformed/); }

// reads: a 401 and an error body are named; a good body comes back
{ assert.deepEqual(await read(async () => reply(200, {a: 1}), "/x"), {a: 1});
  await assert.rejects(read(async () => reply(401, {error: "not under the cockpit frame"}), "/x"), /not under the cockpit frame/);
  await assert.rejects(read(async () => reply(200, {error: "registry: bad file"}), "/x"), /registry: bad file/);
  await assert.rejects(read(async () => reply(500, null), "/x"), /HTTP 500/); }

// the Telegram queue card: a 404 (flag off) hides it; a refusal, a failed read, malformed metadata or a failed renderer load is named, never an
// empty queue; good metadata renders through queue.mjs
{ const load = async () => queueView, snapshot = {bots: [{bot_id: "b1", saved_offset: 7, offset_updated_at: "2026-10-20T13:00:00Z",
    updates: [{update_id: 8, dest_room: "tsar", state: "queued", spool_updated_at: "2026-10-20T13:01:00Z"}]}]};
  assert.deepEqual(await queueCard(async () => reply(404, {error: "no such route"}), load), {hidden: true, html: ""});
  const ok = await queueCard(async () => reply(200, snapshot), load);
  assert.equal(ok.hidden, false); assert.match(ok.html, /Telegram Queue/); assert.match(ok.html, /Saved offset: 7/); assert.match(ok.html, /<td>tsar<\/td>/);
  for (const [name, fetchFn, pattern] of [["401", async () => reply(401, {error: "not under the cockpit frame"}), /Unavailable: not under the cockpit frame/],
      ["503", async () => reply(503, {error: "telegram queue unreadable"}), /Unavailable: telegram queue unreadable/],
      ["network", async () => { throw new Error("connection refused"); }, /Unavailable: connection refused/],
      ["malformed", async () => reply(200, {bots: "nope"}), /Unavailable: Telegram queue metadata is unavailable or malformed/]]) {
    const card = await queueCard(fetchFn, load);
    assert.equal(card.hidden, false, name); assert.match(card.html, pattern, name); assert.doesNotMatch(card.html, /No Telegram queue metadata is present/, name); }
  const nolib = await queueCard(async () => reply(200, snapshot), async () => { throw new Error("queue renderer failed to load"); });
  assert.equal(nolib.hidden, false); assert.match(nolib.html, /Unavailable: queue renderer failed to load/); }

// the page: its own module, no inline script (the CSP is script-src 'self'), the three links, the five cards; no form (the CSP's form-action
// is 'none') and no message box: the owner talks to the Steward in its own window
{ const here = new URL("../switchboard/", import.meta.url);
  const page = readFileSync(new URL("steward.html", here), "utf8"), consolePage = readFileSync(new URL("console.html", here), "utf8");
  const moduleTag = /<script type="module" blocking="render" src="\/steward\.mjs"><\/script>/;
  assert.match(page.match(/<head>[\s\S]*?<\/head>/)[0], moduleTag);
  assert.doesNotMatch(page.replace(moduleTag, ""), /<script/i);
  for (const href of ["/console", "/console#projects", "/steward"]) assert.match(page, new RegExp(`<a [^>]*href="${href}"[^>]*>`));
  // the pairs in order (P53-7): agent, seat | service, restart | settings, flags | rooms | queue, under the page's own title
  assert.deepEqual([...page.matchAll(/<section class="card" id="([\w-]+)"/g)].map((m) => m[1]),
                   ["agent-card", "steward-seat", "steward-card", "steward-restart", "steward-settings", "settings-card", "rooms-card", "telegram-queue"]);
  assert.match(page, /<main class="steward-grid">\s*<h1>Steward<\/h1>/);
  assert.match(stewardView(health), /^<h2>Steward Service<\/h2>/);
  assert.doesNotMatch(page, /<(form|textarea|input|button)\b/i);
  assert.doesNotMatch(readFileSync(new URL("steward.mjs", here), "utf8"), /<(form|textarea)\b/i);
  assert.match(consolePage, /<a [^>]*href="\/steward"[^>]*>Steward<\/a>/);
  assert.match(readFileSync(new URL("steward.mjs", here), "utf8"), /document\.body\.dataset\.stewardReady = "1"/); }

// ?card=<id> (orch#217): only an id of a card on this page picks one; anything else shows the whole page
{ for (const id of CARD_IDS) assert.equal(cardParam(`?card=${id}`), id);
  for (const bad of ["", "?card=", "?card=nope", "?card=__proto__", "?card=rooms-card%27", "?other=rooms-card"]) assert.equal(cardParam(bad), null, bad);
  assert.equal(cardParam("?embed=1&card=rooms-card"), "rooms-card");
  const page = readFileSync(new URL("../switchboard/steward.html", import.meta.url), "utf8");
  for (const id of CARD_IDS) assert.match(page, new RegExp(`<section class="card" id="${id}"`));
  assert.match(page, /<p class="dim" id="card-note" hidden>/); }

// ?op=&old= on the restart card resumes watching a submitted restart; only plain ids count, anything else is a fresh card; the page tells its
// parent the op after the POST answers and again at the verdict
{ assert.deepEqual(resumeParam("?card=steward-restart&op=op-1f&old=6fe2894e4f92"), {op_id: "op-1f", old_boot_id: "6fe2894e4f92"});
  for (const bad of ["", "?op=a", "?old=b", "?op=a%2Fb&old=b", "?op=&old=b", `?op=${"a".repeat(65)}&old=b`, "?op=a&old=b%20c"]) assert.equal(resumeParam(bad), null, bad);
  const mjs = readFileSync(new URL("../switchboard/steward.mjs", import.meta.url), "utf8");
  assert.match(mjs, /tell\(\{steward: "restart-op", op: \{op_id: op\.op_id, old_boot_id: op\.old_boot_id\}\}\);\s+await watch\(op\);/);
  assert.match(mjs, /tell\(\{steward: "restart-done", op_id: op\.op_id\}\);/);
  assert.match(mjs, /picked === "steward-restart" \? resumeParam\(location\.search\) : null;\s+if \(resumed\) watch\(resumed\);/);
  assert.match(mjs, /parent\.postMessage\(message, parentOrigin\)/); }

console.log("PASS steward page");
