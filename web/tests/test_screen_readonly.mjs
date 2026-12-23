// orch#240: the Screen offers input only once the first feed event says a terminal sits behind the seat (readonly_screen).
// A pane seat (writable): the screen takes focus once, on that first event, and typed keys reach /api/chair/keys. A stream or
// Codex seat (read-only): no tabindex, no key buttons, a read-only line, and typed keys send nothing; Stop turn stays. Before
// the first event nothing is offered. Rebinding resets all of it. A read-only seat gets a say box instead: Send / Enter posts
// exactly {chair, kind:"say", body} to /api/say; the draft clears only on an echo with seq and kind "say" and is kept on a failure or
// a bare 200; a rebind hides and clears the box and a late answer from the old seat touches neither it nor the new draft. A fake stream (room.stream) feeds the real panels/screen.js.
// Run against a STATIC server of the tree, never the live daemon:
//   python <worktree>/web/tests/serve.py 8799 --bind 127.0.0.1 --directory <worktree>
//   node web/tests/test_screen_readonly.mjs http://127.0.0.1:8799/web/index.html?fixtures=1 <cdp port>
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: screen test requires fixtures=1");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let id = 0; const pending = new Map();
ws.addEventListener("message", (m) => { const it = JSON.parse(m.data); if (it.id && pending.has(it.id)) { const p = pending.get(it.id); pending.delete(it.id); it.error ? p.reject(new Error(JSON.stringify(it.error))) : p.resolve(it.result); } });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((resolve, reject) => { const n = ++id; pending.set(n, {resolve, reject}); ws.send(JSON.stringify({id: n, method, params})); });
const js = async (expression) => (await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true})).result.value;
await send("Runtime.enable");
await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
await send("Page.navigate", {url: base}); await sleep(2500);

const checks = [];
const check = (name, ok, got) => checks.push({name, ok: !!ok, got});

// One screen mounted on a fake room.stream and a recording fetch; every probe runs in the page.
await js(`(async () => {
  const {mount} = await import('/web/panels/screen.js'); const {api, room} = await import('/web/room.js');
  window.__posts = []; window.__sources = []; window.__says = []; window.__sayReply = null;
  api.post = (path, body) => {   // fixtures mode never reaches fetch
    if (path === '/api/say') { window.__says.push(body); return window.__sayReply ? window.__sayReply(body) : Promise.resolve({seq: 7, kind: 'say', to: [body.chair]}); }
    if (path === '/api/chair/keys') window.__posts.push(body);
    return Promise.resolve({bytes: String(body.keys).length});
  };
  room.stream = (url) => new (class { constructor(url) { this.url = url; this.l = {}; window.__sources.push(this); } addEventListener(n, f) { this.l[n] = f; } close() {} })(url);
  document.body.replaceChildren(); const host = document.createElement('div'); host.id = 'probe-screen'; document.body.appendChild(host);
  window.__screen = mount(host);
  window.__feed = (src, ro) => src.l.feed({data: JSON.stringify({cursor: '0:1', data: btoa('hi'), reset: true, cols: 80, rows: 24, generation: 1, ...(ro === undefined ? {} : {readonly_screen: ro})})});
  window.__state = () => { const r = host.querySelector('[data-chair-screen]'); return {tab: r.hasAttribute('tabindex'), focused: document.activeElement === r, keysHidden: host.querySelector('.screen-keys').hidden, hint: host.querySelector('[data-screen-hint]').textContent, stop: host.querySelector('[data-screen-stop]').disabled}; };
  window.__say = () => ({hidden: host.querySelector('.screen-say').hidden, value: host.querySelector('[data-screen-say]').value, result: host.querySelector('[data-screen-say-result]').textContent, bad: host.querySelector('[data-screen-say-result]').classList.contains('bad'), sendDisabled: host.querySelector('[data-screen-send]').disabled});
  window.__draft = (text) => { host.querySelector('[data-screen-say]').value = text; };
  window.__enter = (shift) => host.querySelector('[data-screen-say]').dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', shiftKey: !!shift, bubbles: true, cancelable: true}));
  window.__click = () => host.querySelector('[data-screen-send]').click();
  window.__type = (ch) => host.querySelector('[data-chair-screen]').dispatchEvent(new KeyboardEvent('keydown', {key: ch, bubbles: true, cancelable: true}));
  return 1;
})()`);

const bind = (name) => js(`window.__screen.start({instance: ${JSON.stringify(name)}}); window.__sources.length - 1`);

// ---- before the first event: nothing offered ----
let i = await bind("cc9");
let st = await js(`window.__state()`);
check("unknown: no tabindex, keys hidden, nothing typed sends", !st.tab && st.keysHidden && /Waiting/.test(st.hint), st);
await js(`window.__type('a')`); await sleep(150);
check("unknown: a key sends nothing", (await js(`window.__posts.length`)) === 0);
check("unknown: no say box", (await js(`window.__say().hidden`)) === true);

// ---- pane seat ----
await js(`window.__feed(window.__sources[${i}], false)`); await sleep(100);
st = await js(`window.__state()`);
check("pane: focused once, tabindex, keys shown", st.tab && st.focused && !st.keysHidden && /type/.test(st.hint), st);
await js(`window.__type('a')`); await sleep(200);
const posts = await js(`window.__posts`);
check("pane: a typed key posts to /api/chair/keys for that chair and generation", posts.length === 1 && posts[0].chair === "cc9" && posts[0].generation === 1 && posts[0].keys === "a", posts);
await js(`document.activeElement.blur()`); await js(`window.__feed(window.__sources[${i}], false)`); await sleep(100);
check("pane: a later chunk does not steal focus again", !(await js(`window.__state().focused`)));
check("pane: no say box", (await js(`window.__say().hidden`)) === true);

// ---- stream / Codex seat ----
i = await bind("st9");
await js(`window.__feed(window.__sources[${i}], true)`); await sleep(100);
st = await js(`window.__state()`);
check("read-only: no tabindex, keys hidden, read-only line, Stop turn still enabled", !st.tab && st.keysHidden && /Read-only/.test(st.hint) && st.stop === false, st);
const before = await js(`window.__posts.length`);
await js(`window.__type('b')`); await sleep(200);
check("read-only: a typed key sends nothing", (await js(`window.__posts.length`)) === before);

// ---- say box on the read-only seat ----
check("say: box shown for a read-only seat", (await js(`window.__say().hidden`)) === false);
await js(`window.__draft('   '); window.__click(); window.__draft(''); window.__enter(false)`); await sleep(100);
check("say: empty and whitespace-only sends post nothing", (await js(`window.__says.length`)) === 0);
await js(`window.__draft('line one'); window.__enter(true)`); await sleep(100);
check("say: Shift+Enter sends nothing and keeps the draft", (await js(`window.__says.length`)) === 0 && (await js(`window.__say().value`)) === "line one");
await js(`window.__enter(false)`); await sleep(150);
let say = await js(`window.__say()`), says = await js(`window.__says`);
check("say: Enter posts exactly {chair, kind:'say', body}, the box clears and the echo shows", says.length === 1 && JSON.stringify(says[0]) === JSON.stringify({chair: "st9", kind: "say", body: "line one"}) && say.value === "" && /say #7/.test(say.result) && !say.bad && !say.sendDisabled, {says, say});
await js(`window.__draft('via button'); window.__click()`); await sleep(150);
says = await js(`window.__says`);
check("say: the Send button posts the same shape", says.length === 2 && says[1].body === "via button" && says[1].kind === "say" && says[1].chair === "st9", says);
await js(`window.__sayReply = () => Promise.reject(new Error('seat gone')); window.__draft('keep me'); window.__click()`); await sleep(150);
say = await js(`window.__say()`);
check("say: a failed send keeps the draft and names the error", say.value === "keep me" && /NOT SENT · seat gone/.test(say.result) && say.bad && !say.sendDisabled, say);
await js(`window.__sayReply = () => Promise.resolve({ok: true}); window.__click()`); await sleep(150);
say = await js(`window.__say()`);
check("say: a bare 200 with no seq keeps the draft and says do not assume", say.value === "keep me" && /no seq/.test(say.result) && /Do not assume st9/.test(say.result) && say.bad, say);
await js(`window.__sayReply = () => Promise.resolve({seq: 9, kind: 'order', to: ['st9']}); window.__click()`); await sleep(150);
say = await js(`window.__say()`);
check("say: an answer of the wrong kind keeps the draft", say.value === "keep me" && /matching kind/.test(say.result) && say.bad, say);
await js(`window.__sayReply = null`);
// A send still out when the Screen rebinds: its answer must not clear the new draft or show the old seat's result.
await js(`window.__sayReply = () => new Promise((r) => { window.__late = r; }); window.__draft('for st9'); window.__click()`); await sleep(100);
check("say: while a send is out the button is disabled", (await js(`window.__say().sendDisabled`)) === true);
const sentBefore = await js(`window.__says.length`);
await js(`window.__click()`); await sleep(100);
check("say: a second click while one is out posts nothing", (await js(`window.__says.length`)) === sentBefore);
i = await bind("st10");
await js(`window.__feed(window.__sources[${i}], true)`); await sleep(100);
await js(`window.__draft('for st10')`);
await js(`window.__late({seq: 11, kind: 'say', to: ['st9']})`); await sleep(150);
say = await js(`window.__say()`);
check("say: a late answer from the old seat leaves the new draft and shows no result", say.value === "for st10" && say.result === "" && !say.hidden && !say.sendDisabled, say);
await js(`window.__sayReply = null; window.__click()`); await sleep(150);
says = await js(`window.__says`);
check("say: the rebound box sends to the new seat", says[says.length - 1].chair === "st10" && says[says.length - 1].body === "for st10", says);

// ---- rebind resets the capability ----
await js(`window.__draft('stale draft')`);
i = await bind("cc9");
st = await js(`window.__state()`);
check("rebind: back to unknown", !st.tab && st.keysHidden && /Waiting/.test(st.hint), st);
say = await js(`window.__say()`);
check("rebind: say box hidden and cleared", say.hidden === true && say.value === "" && say.result === "", say);

const failed = checks.filter((c) => !c.ok);
for (const c of checks) console.log(`${c.ok ? "ok  " : "FAIL"} ${c.name}${c.ok ? "" : " :: " + JSON.stringify(c.got)}`);
console.log(`${checks.length - failed.length}/${checks.length} checks passed`);
const closed = new Promise((r) => { if (ws.readyState === WebSocket.CLOSED) r(); else ws.addEventListener("close", r); });   // armed before the tab close, which can close this socket
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`).catch(() => {});
ws.close();
await closed;   // await socket shutdown before allowing exit
process.exitCode = failed.length ? 1 : 0;
