// The Steward window's cross-room Huddle (orch#140 S3 composer, G29), on fixture bytes and a real browser. In the Steward window
// (fixtures &as=steward) the Huddle lists a tick per ACTIVE room (up, not hidden, not the Steward itself); a room ticked alone
// enables Send with no chair ticked; the send goes to /api/huddle/cross and the box reads the daemon's rows as they are (a partial is
// a partial, nothing is "delivered"); the replies the daemon grouped show under their send as "room · chair" without the marker line.
// Any other window keeps the Huddle as the arc's own group chat, with no rooms row.
// Run through the runner against a STATIC server of the tree, never the live daemon:
//   python <worktree>/web/tests/serve.py 8799 --bind 127.0.0.1 --directory <worktree>
//   node web/tests/run_page.mjs test_huddle_cross.mjs "http://127.0.0.1:8799/web/index.html?fixtures=1&as=steward"
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1&as=steward", port = process.argv[3] || CDP_PORT;
if (!isFixturesUrl(base)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
const plain = base.replace(/&as=steward/, "");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let checks = 0, fails = 0;
const check = (name, ok, got) => { checks++; if (!ok) fails++; console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : ` (got ${JSON.stringify(got)})`}`); };
const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl), pending = new Map(), errors = [];
let id = 0;
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id);
    msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.text); });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
const ev = async (expression) => { const r = await send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
await send("Runtime.enable");
await send("Network.enable");
await send("Network.setCacheDisabled", {cacheDisabled: true});
const open = async (url) => {
  await send("Page.navigate", {url});
  for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`).catch(() => false)) break; await sleep(250); }
  await ev(`document.querySelector('[data-center-tab="huddle"]').click()`); await sleep(700);
};
try {
  await open(base);
  const rows = await ev(`[...document.querySelectorAll('.huddle-rooms input[data-xroom]')].map((i) => i.value).sort().join()`);
  check("the rooms row lists the active rooms only: not the Steward itself, not a room that is down", rows === "kestrel,tsar", rows);
  check("the rooms row and the cross-room threads show in the Steward window", await ev(`!document.querySelector('.huddle-rooms').hidden && !document.querySelector('.huddle-xthreads').hidden`), null);
  check("the threads box is bounded and the composer stays inside the Huddle", await ev(`(() => { const h = document.querySelector('.huddle').getBoundingClientRect(), x = document.querySelector('.huddle-xthreads'), c = document.querySelector('.huddle [data-send]').getBoundingClientRect();
    return x.clientHeight <= h.height * 0.31 && c.bottom <= h.bottom + 1 && c.top >= h.top; })()`), null);
  check("Send is off with no chair and no room ticked", await ev(`document.querySelector('.huddle [data-send]').disabled`), null);

  const tickRoom = async (room) => { await ev(`(() => { const i = document.querySelector('.huddle-rooms input[value="${room}"]'); i.checked = !i.checked; i.dispatchEvent(new Event('change', {bubbles: true})); })()`); await sleep(400); };
  await tickRoom("tsar");
  check("a room ticked alone, with no chair ticked, turns Send on", await ev(`document.querySelectorAll('.huddle-tick:not(.huddle-room) input:checked').length === 0 && !document.querySelector('.huddle [data-send]').disabled`), null);

  const thread = await ev(`(() => { const x = document.querySelector('[data-xhuddle="h-aaaaaaaaaaaa"]'); return x && {who: x.querySelector('.xhuddle-reply b')?.textContent, text: x.querySelector('.xhuddle-reply span')?.textContent, head: x.querySelector('.xhuddle-head').textContent}; })()`);
  check("a grouped reply shows as room · chair with its words and no marker line", thread && thread.who === "harness_tsar · oc" && thread.text === "On it." && !/\[huddle/.test(thread.text), thread);
  check("a send's head reads its rows, queued as queued", thread && /1 queued/.test(thread.head) && !/deliver/i.test(thread.head), thread);

  await tickRoom("kestrel");
  await ev(`(() => { document.querySelector('.huddle [data-msg]').value = 'status from both of you'; document.querySelector('.huddle [data-send]').click(); })()`); await sleep(900);
  const out = await ev(`({note: document.querySelector('.huddle .result').textContent, bad: document.querySelector('.huddle .result').classList.contains('bad'),
    left: document.querySelector('.huddle [data-msg]').value, sent: !!document.querySelector('[data-xhuddle="h-bbbbbbbbbbbb"]'),
    newHead: document.querySelector('[data-xhuddle="h-bbbbbbbbbbbb"] .xhuddle-head')?.textContent || ''})`);
  check("the box reads the daemon's rows as a partial, flagged, never delivered", out.note === "1 queued, 1 not sent: Kestrel (no OC holder)" && out.bad && !/deliver/i.test(out.note), out);
  check("the box clears and the new send is listed with no reply yet", out.left === "" && out.sent && /1 queued, 1 not sent/.test(out.newHead), out);

  await open(plain);
  check("any other window keeps the Huddle as the arc's own chat: no rooms row, no threads", await ev(`document.querySelector('.huddle-rooms').hidden && document.querySelector('.huddle-xthreads').hidden`), null);
  check("the hidden rooms row takes no space: its computed display is none", await ev(`getComputedStyle(document.querySelector('.huddle-rooms')).display === 'none' && getComputedStyle(document.querySelector('.huddle-xthreads')).display === 'none'`), null);
  check("no page exceptions", errors.length === 0, errors);
} finally { ws.close(); }
console.log(`${checks - fails}/${checks} passed`);
process.exit(fails ? 1 : 0);
