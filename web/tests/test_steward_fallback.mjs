// Run: node web/tests/test_steward_fallback.mjs <base url of a static server over the tree> <cdp port>
// The Steward status page (P53-7) in a real browser: the page's files come from <base>, its API is stubbed here, and no request leaves
// the machine. Layout at four widths, single-card and framed titles, its own status ink, focus, and a failed settings save.
import {CDP_PORT} from "./cdp_port.mjs";
import assert from "node:assert/strict";
import {createServer} from "node:http";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
const FILES = {"/steward": ["steward.html", "text/html"], "/switchboard.css": ["switchboard.css", "text/css"],
  "/steward.mjs": ["steward.mjs", "text/javascript"], "/appearance.mjs": ["appearance.mjs", "text/javascript"]};
const health = {version: "a".repeat(40), installed: {ref: "a".repeat(40), error: null}, boot_id: "b".repeat(12), pid: 100, started: 1792458541,
  flags: {letters: {on: true, source: "file"}, telegram: {on: false, source: "default"}, universal: {on: true, source: "env"}, canon: {on: false, source: "default"}},
  components: {steward: {state: "up", port: 8781, reason: null}}};
const projects = {projects: [{id: "tsar", display_name: "The Situation Room", port: 8787, up: true, code_ref: "a".repeat(40), hidden: false, error: null},
  {id: "a-long-room-id-that-has-to-wrap", display_name: "Another room with a long name", port: 8795, up: false, code_ref: null, hidden: true,
   error: "no_answer_from_the_room_at_its_registered_port_after_five_tries"}]};

// what the next settings POST and GET answer, and what was asked of them
let save = "ok", failRead = false, reads = 0, restarts = 0, stored = {checkin_min: 15, grace_min: 5};
const server = createServer(async (request, response) => {
  const path = new URL(request.url, "http://stub").pathname, send = (status, body, type = "application/json") => {
    response.writeHead(status, {"Content-Type": type, "Cache-Control": "no-store"}); response.end(body); };
  const json = (status, body) => send(status, JSON.stringify(body));
  if (path === "/framed") return send(200, "<!doctype html><body style='margin:0'><iframe src='/steward' style='width:900px;height:600px;border:0'></iframe>", "text/html");
  if (FILES[path]) {
    const [name, type] = FILES[path], file = await fetch(new URL(`/web/switchboard/${name}`, base));
    return send(file.status, Buffer.from(await file.arrayBuffer()), type);
  }
  if (path === "/api/health") return json(200, health);
  if (path === "/api/projects") return json(200, projects);
  if (path === "/api/steward/seat") return json(200, {seat: "stew", state: "vacant", generation: null});
  if (path === "/api/steward/seat/recover") return json(409, {error: "the seat is occupied"});
  if (path === "/api/steward/restart") { restarts++; return json(409, {error: "the Steward restart helper is already running"}); }
  if (path === "/api/steward/settings" && request.method === "GET") {
    reads++; return failRead ? json(500, {error: "settings file unreadable"}) : json(200, {...stored, source: "file"}); }
  if (path === "/api/steward/settings") {
    let text = ""; for await (const chunk of request) text += chunk;
    const sent = JSON.parse(text);
    if (save === "refuse") return json(400, {error: "grace_min must be a whole number of minutes from 1 to 60"});
    if (save === "mismatch") return json(200, {...stored, source: "file"});
    stored = sent; return json(200, {...stored, source: "file"});
  }
  return json(404, {error: "no such route"});
});
await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
const origin = `http://127.0.0.1:${server.address().port}`;

const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl), pending = new Map(), errors = [];
let next = 0;
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++next; pending.set(id, {resolve, reject}); ws.send(JSON.stringify({id, method, params}));
});
ws.addEventListener("message", (message) => {
  const item = JSON.parse(message.data), p = pending.get(item.id);
  if (p) { pending.delete(item.id); item.error ? p.reject(new Error(item.error.message)) : p.resolve(item.result); }
  if (item.method === "Runtime.exceptionThrown") errors.push(item.params.exceptionDetails.exception?.description || item.params.exceptionDetails.text);
});
await new Promise((resolve) => ws.addEventListener("open", resolve));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const evaluate = async (expression) => {
  const out = await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true});
  if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
  return out.result.value;
};
const until = async (expression, what) => {
  for (let n = 0; n < 100; n++) { if (await evaluate(expression)) return; await sleep(50); }
  throw new Error(`timed out waiting for ${what}`);
};
const width = (px) => send("Emulation.setDeviceMetricsOverride", {width: px, height: 900, deviceScaleFactor: 1, mobile: false});
const LOADED = `!!document.querySelector("[data-setting]") && !!document.querySelector("#rooms-card table") && !!document.querySelector("[data-seat-recover]")`;
const open = async (path) => { await send("Page.navigate", {url: origin + path}); await sleep(100); await until(LOADED, `${path} to load`); };
const box = (selector) => `(() => { const r = document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect(); return {x: r.x, y: r.y, w: r.width}; })()`;
const shown = (selector) => evaluate(`document.querySelector(${JSON.stringify(selector)}).getClientRects().length > 0`);
const click = (selector) => evaluate(`(() => { const e = document.querySelector(${JSON.stringify(selector)}); e.focus(); e.click(); })()`);
const focused = (selector) => `!!document.activeElement?.matches(${JSON.stringify(selector)})`;
const enter = async () => { for (const kind of ["keyDown", "keyUp"]) await send("Input.dispatchKeyEvent", {type: kind, key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, text: "\r"}); };
const type = (value) => evaluate(`document.querySelector('[data-setting="checkin_min"]').value = ${JSON.stringify(value)}`);
const settings = () => evaluate(`({value: document.querySelector('[data-setting="checkin_min"]').value,
  source: document.querySelector("[data-settings-source]").textContent, result: document.querySelector("[data-settings-result]")?.textContent ?? null,
  disabled: document.querySelector("[data-settings-save]").disabled})`);

let failed = false;
try {
  await send("Runtime.enable"); await send("Page.enable");

  for (const [px, columns] of [[320, 1], [900, 1], [1366, 2], [1920, 2]]) {   // at 900 the direct rail leaves under two 20rem halves
    await width(px); await open("/steward");
    assert.equal(await evaluate("document.documentElement.scrollWidth <= window.innerWidth"), true, `no sideways scroll at ${px}`);
    const agent = await evaluate(box("#agent-card")), seat = await evaluate(box("#steward-seat")), rooms = await evaluate(box("#rooms-card"));
    if (columns === 2) { assert.equal(seat.y, agent.y, `agent and seat pair at ${px}`); assert.ok(rooms.w > agent.w * 1.9, `rooms spans both at ${px}`); }
    else { assert.ok(seat.y > agent.y && seat.x === agent.x, `one column at ${px}`); }
    assert.equal(await shown("main h1"), true, "direct page keeps its title");
  }

  await width(900); await open("/steward?card=steward-seat");
  assert.equal(await shown("main h1"), false, "a single card keeps only its own title");
  assert.equal(await shown("#agent-card"), false);
  assert.ok((await evaluate(box("#steward-seat"))).w > 700, "the picked card takes the whole width");

  await send("Page.navigate", {url: origin + "/framed"}); await sleep(200);
  await until(`document.querySelector("iframe")?.contentDocument?.body?.dataset.stewardReady === "1"`, "the framed page");
  assert.equal(await evaluate(`document.querySelector("iframe").contentDocument.querySelector("main h1").getClientRects().length`), 0, "framed: the cockpit's heading");

  for (const [query, ink] of [["", "rgb(149, 219, 179)"], ["?theme=light", "rgb(33, 97, 64)"]]) {
    await open("/steward" + query);
    assert.equal(await evaluate(`getComputedStyle(document.querySelector("#rooms-card .up")).color`), ink, `status ink ${query || "dark"}`);
  }

  await open("/steward");
  await evaluate(`document.querySelector("[data-restart-ask]").focus()`);    // real Enter keys: the second one must not confirm
  await enter(); await until(focused("[data-restart-cancel]"), "focus on Cancel in the confirmation");
  await enter(); await until(focused("[data-restart-ask]"), "focus back on Restart");
  assert.equal(restarts, 0, "a repeated Enter does not restart");
  await click("[data-restart-ask]"); await click("[data-restart-go]"); await until(focused("[data-restart-result]"), "focus on the restart result");
  await click("[data-seat-recover]"); await until(focused("[data-seat-result]"), "focus on the recover result");
  await sleep(5600);                                                      // past one poll
  assert.equal(await evaluate(focused("[data-seat-result]")), true, "the poll leaves focus on an unchanged seat card");

  // every failed save keeps what was typed, marked unconfirmed, without reading (or depending on) anything else
  await open("/steward");
  for (const [mode, unreadable, said] of [["refuse", false, /Save REFUSED: grace_min must be/], ["mismatch", false, /read back differently/],
                                          ["refuse", true, /Save REFUSED/]]) {
    save = mode; failRead = unreadable; const before = reads;
    await type("37"); await click("[data-settings-save]");
    await until(`document.querySelector("[data-settings-result]")?.textContent.startsWith("Save REFUSED") && !document.querySelector("[data-settings-save]").disabled`, `${mode} save`);
    await sleep(200);
    const after = await settings();
    assert.equal(after.value, "37", `${mode}: the typed value stays`); assert.match(after.source, /^Unconfirmed/); assert.match(after.result, said);
    assert.equal(reads, before, `${mode}: no read after a failed save`);
    assert.equal(await evaluate(focused("[data-settings-save]")), true, "focus back on Save");
  }
  save = "ok"; failRead = true;                                           // a confirmed save paints from its own echo
  await type("42"); await click("[data-settings-save]");
  await until(`document.querySelector("[data-settings-result]")?.textContent.startsWith("Saved.")`, "a confirmed save");
  const done = await settings();
  assert.deepEqual([done.value, done.source, done.disabled], ["42", "Saved.", false]);

  assert.deepEqual(errors, []);
  console.log("PASS steward fallback page");
} catch (error) {
  failed = true; console.error(error);
} finally {
  await send("Page.close").catch(() => {});
  ws.close(); server.closeAllConnections(); server.close();
}
process.exit(failed ? 1 : 0);
