// P36-34 Stew activity feed (owner 819150, orch 827548): in the Steward window, when the center has no transcript to read, its Activity
// lane shows the seat's ring (GET /api/activity: text, tool, result) instead of its room mail. Ring items REPLACE the room-event rows once
// the ring returns any; an empty or failed ring read leaves the room events; a new boot_id restarts the cursor and repaints; an ordinary
// window never asks for the ring. Each scenario fails the transcript read, pins the center's session, and reads the Activity lane.
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!isFixturesUrl(base)) throw new Error("REFUSED: steward activity test requires fixtures=1");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
try { if (!(await fetch(base, {signal: AbortSignal.timeout(3000)})).ok) throw new Error("not ok"); }
catch (e) { throw new Error(`REFUSED: nothing serves ${base} (${e.message}); start the server or pass a base`); }
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let nextId = 0; const pending = new Map(), errors = [];
ws.addEventListener("message", (message) => {
  const item = JSON.parse(message.data);
  if (item.id && pending.has(item.id)) {
    const {resolve, reject} = pending.get(item.id); pending.delete(item.id);
    item.error ? reject(new Error(item.error.message)) : resolve(item.result);
  }
  if (item.method === "Runtime.exceptionThrown") errors.push(item.params.exceptionDetails.exception?.description || item.params.exceptionDetails.text);
});
await new Promise((resolve) => ws.addEventListener("open", resolve));
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++nextId; pending.set(id, {resolve, reject}); ws.send(JSON.stringify({id, method, params}));
});
await send("Runtime.enable");
const evaluate = async (expression) => (await send("Runtime.evaluate", {returnByValue: true, awaitPromise: true, expression})).result.value;
const probe = (mode) => `(async () => {
  const mode = ${JSON.stringify(mode)}, asked = [];
  const {api} = await import('/web/room.js');
  const get = api.get;
  api.get = async (path, ...rest) => {
    if (/[/]transcript/.test(path)) throw new Error('no transcript: no spawn event for session 01a19301');
    if (/[/]api[/]activity/.test(path)) {
      asked.push(path);
      if (mode === 'fail') throw new Error('activity ring unreadable');
      if (mode === 'empty') return {boot_id: 'boot-A', cursor: 0, ring: 300, items: []};
      const old = {id: 1, chair: 'stew', kind: 'tool', body: 'RING-OLD'}, fresh = {id: 1, chair: 'stew', kind: 'text', body: 'RING-NEW'};
      // ring: one item, then quiet. boot: one item, quiet, then the daemon restarts (new boot_id, ids start over) and the same read is repeated from since=0.
      // restart: the same, but the restarted daemon's ring is still empty (a Codex seat has completed no item yet), so the room events must come back.
      const script = mode === 'boot' ? [['boot-A', [old]], ['boot-A', []], ['boot-B', [fresh]], ['boot-B', [fresh]], ['boot-B', []]]
        : mode === 'restart' ? [['boot-A', [old]], ['boot-A', []], ['boot-B', []]] : [['boot-A', [old]], ['boot-A', []]];
      const [boot_id, items] = script[Math.min(asked.length, script.length) - 1];
      return {boot_id, cursor: 1, ring: 300, items};
    }
    return get.call(api, path, ...rest);
  };
  const center = document.querySelector('[data-panel="center"] [data-chair]');
  const sessions = [...center.options].map((o) => o.value).filter(Boolean);
  if (!sessions.length) return {sessions: 0};
  center.value = sessions[sessions.length - 1]; center.dispatchEvent(new Event('change', {bubbles: true}));
  const panel = document.querySelector('[data-panel="center"]');
  const lane = () => panel.querySelector('[data-activity]')?.textContent || '';
  const done = () => mode === 'restart' ? /ring restarted/.test(panel.querySelector('[data-sid]')?.textContent || '') : mode === 'boot' ? /RING-NEW/.test(lane()) : mode === 'ring' ? /RING-OLD/.test(lane()) : /room events/.test(panel.querySelector('[data-sid]')?.textContent || '');
  for (let waited = 0; waited < 14000; waited += 250) { if (done()) break; await new Promise((r) => setTimeout(r, 250)); }
  if (mode === 'empty' || mode === 'fail' || mode === 'plain' || mode === 'restart') await new Promise((r) => setTimeout(r, 2600));   // let a ring tick or two fire before judging
  const out = {sessions: sessions.length, sid: panel.querySelector('[data-sid]')?.textContent || '', lane: lane().slice(0, 400),
    rows: panel.querySelectorAll('[data-activity] > *').length, count: panel.querySelector('[data-count]')?.textContent || '',
    asked, loud: !!panel.querySelector('.err')};
  api.get = get;
  return out;
})()`;
const out = {};
for (const [name, url, mode] of [["ring", "&as=steward", "ring"], ["empty", "&as=steward", "empty"], ["fail", "&as=steward", "fail"], ["boot", "&as=steward", "boot"], ["restart", "&as=steward", "restart"], ["plain", "", "plain"]]) {
  await send("Page.navigate", {url: base + url}); await sleep(2500);
  out[name] = await evaluate(probe(mode));
}
console.log(JSON.stringify(out));
const failures = [], ring = out.ring, empty = out.empty, fail = out.fail, boot = out.boot, plain = out.plain;
const must = (cond, msg) => { if (!cond) failures.push(msg); };
for (const [name, o] of Object.entries(out)) must(o?.sessions, `${name}: the center picker offered no session to pin`);
if (ring?.sessions) {
  must(/RING-OLD/.test(ring.lane) && ring.rows === 1, `ring: the Activity lane must hold exactly the ring item: ${JSON.stringify(ring)}`);
  must(/1 activity items/.test(ring.count), `ring: the count must name the ring items: ${ring.count}`);
  must(ring.asked.length >= 1 && /chair=/.test(ring.asked[0]) && /since=0/.test(ring.asked[0]), `ring: the first read must name the chair and start at since=0: ${ring.asked[0]}`);
  must(ring.asked.length < 2 || /since=1/.test(ring.asked[1]), `ring: the next read must continue from the cursor: ${ring.asked[1]}`);
}
for (const [name, o] of [["empty", empty], ["fail", fail]]) if (o?.sessions) {
  must(/room events/.test(o.sid) && !/RING/.test(o.lane) && o.rows > 0, `${name}: the room events must stay in the Activity lane: ${JSON.stringify(o)}`);
  must(!/activity items/.test(o.count), `${name}: no ring count: ${o.count}`);
}
if (boot?.sessions) {
  must(/RING-NEW/.test(boot.lane) && !/RING-OLD/.test(boot.lane), `boot: a new boot_id must repaint with the new items only: ${JSON.stringify(boot)}`);
  must(boot.asked.some((p, i) => i >= 3 && /since=0/.test(p)), `boot: a new boot_id must restart the cursor at since=0: ${boot.asked.join(" ")}`);
}
if (out.restart?.sessions) {
  const o = out.restart;
  must(/ring restarted/.test(o.sid) && !/RING/.test(o.lane) && o.rows > 0, `restart: a restarted daemon's empty ring must bring the room events back, not a blank lane: ${JSON.stringify(o)}`);
  must(/room events/.test(o.count) && !/activity items/.test(o.count), `restart: the count must be the room events': ${o.count}`);
}
if (plain?.sessions) must(plain.asked.length === 0 && plain.loud, `plain: the ordinary window must keep its loud error and never read the ring: ${JSON.stringify(plain)}`);
if (errors.length) failures.push("page errors: " + errors.join(" | "));
ws.close(); await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`).catch(() => {});
if (failures.length) { console.error("FAIL\n" + failures.join("\n")); process.exit(1); }
console.log("OK");
