// Run: node web/tests/run_page.mjs test_broadcast_page.mjs "http://127.0.0.1:<port>/web/index.html?fixtures=1"
// Records its result on the test board as web.broadcast_page (web/tools/testboard.mjs).
// The Broadcast page on FIXTURES, with api.get/api.post stubbed: what counts as a confirmed send, the supersede check
// before and after the POST, one send in flight, the draft and focus after a failure, and read receipts by arc and file.
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";
const [url = "http://127.0.0.1:8787/?fixtures=1", port = CDP_PORT] = process.argv.slice(2);
if (!/[?&]fixtures=1\b/.test(url)) { console.error("ABORT: not a fixtures URL"); process.exit(2); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let fails = 0, checks = 0;
const check = (name, ok, got) => { console.log(`${ok ? "PASS" : "FAIL"} ${name}${got !== undefined ? " :: " + JSON.stringify(got) : ""}`); checks++; if (!ok) fails++; };

const t = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(url)}`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl);
let id = 0; const pending = new Map(); const logs = [];
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id); msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  if (msg.method === "Runtime.exceptionThrown") logs.push("EXCEPTION " + (msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text));
  if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") logs.push("console.error " + msg.params.args.map((a) => a.value ?? a.description).join(" ")); });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
await send("Runtime.enable");
const ev = async (expr) => { const r = await send("Runtime.evaluate", {expression: expr, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
const group = async (name, fn) => { try { await fn(); } catch (e) { check(`${name}: the cases ran`, false, e.message.split("\n")[0]); } };
// A page that never gets ready says why: a module that failed to fetch or parse shows in Log and Network, not Runtime.
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.method === "Log.entryAdded" && msg.params.entry.level === "error" && !String(msg.params.entry.url).endsWith("/favicon.ico")) logs.push(`log ${msg.params.entry.text} ${msg.params.entry.url || ""}`);
  if (msg.method === "Network.loadingFailed" && !msg.params.canceled) logs.push(`load failed ${msg.params.type} ${msg.params.errorText}`); });
await send("Log.enable"); await send("Network.enable");
// A static server sends no cache headers, so Chrome may hand back the module from the run before: load it all again.
await send("Page.enable"); await send("Page.reload", {ignoreCache: true}); await sleep(1500);
const ready = () => ev(`import('/web/room.js').then(({room}) => !!room.state && !!document.querySelector('section[data-panel=broadcast] [data-body]'))`);
let up = false;
for (let i = 0; i < 100 && !up; i++) { up = await ready(); if (!up) await sleep(150); }
if (!up) { console.log(["the page never became ready", ...logs].join("\n")); record("broadcast_page", 0, 1); process.exit(1); }
logs.length = 0;                                        // an aborted first load is not the reloaded page's
await sleep(500);                                       // the fixtures' first state has painted every panel
await ev(`import('/web/room.js').then(({room, api}) => {
  const rig = window.rig = {room, posts: [], original: room.state};
  const arc = rig.arc = room.state.arcs[0].arc;
  room.setArc(arc); document.querySelector('[data-go="broadcast"]').click();
  rig.q = (s) => document.querySelector('section[data-panel=broadcast] .bc').querySelector(s);
  rig.arcs = (target, other = true) => [{arc, writable: true, supersede_target: target},
    ...(other ? [{arc: 'Other_Arc', writable: true, supersede_target: null}] : [])];
  rig.server = {...room.state, arcs: rig.arcs('from_jake_to_all_007.md')};
  rig.state = (arcs) => { rig.server = {...rig.original, arcs}; room.state = rig.server; room.emit('state', rig.server); };
  rig.relay = (n, extra = {}, on = arc) => ({filename: 'from_jake_to_all_0' + n + '.md', seq: n,
    path: 'C:\\\\relay\\\\' + on + '\\\\inbox\\\\from_jake_to_all_0' + n + '.md', supersedes: null, ...extra});
  const oldGet = api.get;
  api.get = (path) => path === '/api/state' ? (rig.getFails ? Promise.reject(new Error('state unreadable')) : Promise.resolve(rig.server)) : oldGet(path);
  api.post = async (path, payload) => {
    if (path !== '/api/broadcast') throw new Error('unexpected POST ' + path);
    rig.posts.push({...payload});
    if (rig.hold) await rig.hold;
    if (rig.error) throw rig.error;
    return rig.echo;
  };
  rig.wait = () => new Promise((r) => setTimeout(r, 60));
  rig.shown = () => ({text: rig.q('.result').textContent, tone: rig.q('.result').dataset.tone, draft: rig.q('[data-body]').value,
    priority: rig.q('[data-priority]').checked, supersedes: rig.q('[data-supersedes]').checked, posts: rig.posts.length,
    note: rig.q('[data-sup-text]').textContent, disabled: rig.q('[data-send]').disabled,
    focused: document.activeElement === rig.q('[data-body]')});
  // One send from a fresh box: {draft, priority, tick, echo, error, after} -> what the page shows.
  rig.send = async (o = {}) => {
    rig.error = null; rig.getFails = false; rig.hold = null; rig.posts = []; rig.state(rig.arcs('from_jake_to_all_007.md'));
    const box = rig.q('[data-body]'); box.value = o.draft ?? 'walk the bundled room'; box.dispatchEvent(new Event('input', {bubbles: true}));
    for (const [sel, want] of [['[data-priority]', !!o.priority], ['[data-supersedes]', !!o.tick]]) if (rig.q(sel).checked !== want) rig.q(sel).click();
    rig.echo = o.echo; rig.error = o.error ? new (o.network ? TypeError : Error)(o.error) : null;   // fetch rejects with a TypeError
    if (o.before) o.before();
    box.focus(); rig.q('[data-send]').click(); await rig.wait();
    return rig.shown();
  };
})`);

await group("echo", async () => {
  const relay = await ev(`rig.send({echo: rig.relay(60)})`);
  check("a relay receipt whose number, seq and path agree is confirmed and clears the box", relay.tone === "ok" && relay.draft === "" && /from_jake_to_all_060\.md/.test(relay.text) && relay.posts === 1, relay);
  const native = await ev(`rig.send({priority: true, echo: {room: 'room:12', seq: 12, to: ['room'], kind: 'order', filename: null, supersedes: null}})`);
  check("a room-log receipt is confirmed and resets the priority box", native.tone === "ok" && native.draft === "" && !native.priority && /room:12/.test(native.text), native);
  const bad = [["nothing", `{ok: true}`], ["a seq that is not the file number", `{...rig.relay(60), seq: 61}`],
    ["a path on another arc", `rig.relay(60, {}, 'Other_Arc')`], ["a room kind that is not the one sent", `{room: 'room:12', seq: 12, to: ['room'], kind: 'order'}`],
    ["a scalar to", `{room: 'room:12', seq: 12, to: 'room', kind: 'say'}`], ["a nested to", `{room: 'room:12', seq: 12, to: [['room']], kind: 'say'}`]];
  for (const [name, echo] of bad) {
    const got = await ev(`rig.send({echo: ${echo}})`);
    check(`an echo with ${name} is unconfirmed and keeps the draft`, got.tone === "warn" && got.draft === "walk the bundled room" && /check/i.test(got.text), got);
  }
  const guest = await ev(`rig.send({echo: rig.relay(60, {guests: {sent: [], failed: [{name: 'cowork', error: 'write refused'}]}})})`);
  check("a guest the send missed is named on a confirmed send", guest.tone === "warn" && guest.draft === "" && /cowork/.test(guest.text), guest);
});

await group("supersede", async () => {
  const named = await ev(`(rig.state(rig.arcs('from_jake_to_all_007.md')), rig.shown())`);
  check("the previous broadcast is named before it is ticked", /from_jake_to_all_007\.md/.test(named.note), named);
  const moved = await ev(`rig.send({tick: true, echo: rig.relay(60), before: () => { rig.server = {...rig.server, arcs: rig.arcs('from_jake_to_all_054.md')}; }})`);
  check("a target that moved before Send posts nothing, keeps the draft and unticks", moved.posts === 0 && moved.draft !== "" && !moved.supersedes && /from_jake_to_all_054\.md/.test(moved.note), moved);
  const unread = await ev(`rig.send({tick: true, echo: rig.relay(60), before: () => { rig.getFails = true; }})`);
  check("a target that cannot be re-read posts nothing and keeps the draft", unread.posts === 0 && unread.draft !== "" && unread.tone === "bad", unread);
  const same = await ev(`rig.send({tick: true, echo: rig.relay(60, {supersedes: 'from_jake_to_all_007.md'})})`);
  check("the selected file retired is confirmed", same.posts === 1 && same.tone === "ok" && same.draft === "" && /007/.test(same.text) && (await ev(`rig.posts[0].supersedes`)) === true, same);
  const other = await ev(`rig.send({tick: true, echo: rig.relay(60, {supersedes: 'from_jake_to_all_054.md'})})`);
  check("another file retired names both", other.tone === "warn" && /054/.test(other.text) && /007/.test(other.text), other);
  const none = await ev(`rig.send({tick: true, echo: rig.relay(60)})`);
  check("no retirement echo reads unconfirmed", none.tone === "warn" && none.draft === "" && /unconfirmed/i.test(none.text) && /007/.test(none.text), none);
});

await group("failure", async () => {
  const refused = await ev(`rig.send({priority: true, error: 'refused: body over 64 KB'})`);
  check("a refusal keeps the draft and the priority box and returns focus to the message", refused.tone === "bad" && refused.draft !== "" && refused.priority && refused.focused && /64 KB/.test(refused.text), refused);
  const partial = await ev(`rig.send({error: 'refused: partial: the relay file from_jake_to_all_061.md was written but its room event was not recorded'})`);
  check("a partial write is shown as such and asks for a look at the log first", partial.tone === "warn" && partial.draft !== "" && /061/.test(partial.text) && /check/i.test(partial.text) && !/Not sent/.test(partial.text), partial);
  const typed = await ev(`rig.send({error: 'OSError: [Errno 28] No space left on device'})`);
  check("a server error reads unconfirmed, not refused", typed.tone === "warn" && typed.draft !== "" && /check/i.test(typed.text) && !/Not sent/.test(typed.text), typed);
  const gone = await ev(`rig.send({error: 'Failed to fetch', network: true})`);
  check("no response reads unconfirmed, not refused", gone.tone === "warn" && /check/i.test(gone.text), gone);
  const none = await ev(`rig.send({draft: '   '})`);
  check("whitespace alone posts nothing and says why", none.posts === 0 && /Enter a message/.test(await ev(`rig.q('[data-feedback]').textContent`)), none);
});

await group("one in flight", async () => {
  const got = await ev(`(async () => {
    let release; rig.error = null; rig.getFails = false; rig.posts = []; rig.state(rig.arcs('from_jake_to_all_007.md'));
    rig.hold = new Promise((r) => { release = r; }); rig.echo = rig.relay(60);
    const box = rig.q('[data-body]'); box.value = 'held'; box.focus();
    const key = (extra) => box.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true, ...extra}));
    key({ctrlKey: true, repeat: true}); key({ctrlKey: true, isComposing: true}); const early = rig.posts.length;
    key({metaKey: true}); key({ctrlKey: true}); rig.q('[data-send]').click(); rig.state(rig.arcs('from_jake_to_all_007.md')); rig.room.emit('arc', 'Other_Arc');
    const during = {posts: rig.posts.length, readOnly: box.readOnly, value: box.value, arc: rig.q('[data-arc]').value,
      locked: ['[data-arc]', '[data-priority]', '[data-supersedes]', '[data-send]'].every((s) => rig.q(s).disabled)};
    release(); await rig.wait();
    return {early, during, arc: rig.arc, after: {posts: rig.posts.length, readOnly: box.readOnly, value: box.value}};
  })()`);
  check("a key repeat and a composing Enter send nothing", got.early === 0, got);
  check("Cmd+Enter sends once; the box stays readable and locked through a state update and an arc event",
    got.during.posts === 1 && got.during.readOnly && got.during.value === "held" && got.during.locked && got.during.arc === got.arc, got);
  check("it unlocks and clears when the receipt lands", got.after.posts === 1 && !got.after.readOnly && got.after.value === "", got);
});

await group("destination", async () => {
  const got = await ev(`(async () => {
    rig.state(rig.arcs(null)); const box = rig.q('[data-body]'); box.value = 'kept for later';
    rig.state([{arc: 'Other_Arc', writable: true, supersede_target: null}]);
    const dropped = {arc: rig.q('[data-arc]').value, disabled: rig.q('[data-send]').disabled, draft: box.value};
    const sel = rig.q('[data-arc]'); sel.value = 'Other_Arc'; sel.dispatchEvent(new Event('change', {bubbles: true}));
    const picked = {arc: sel.value, disabled: rig.q('[data-send]').disabled, draft: box.value};
    box.value = ''; rig.state(rig.arcs(null)); sel.value = rig.arc; sel.dispatchEvent(new Event('change', {bubbles: true}));
    return {dropped, picked};
  })()`);
  check("a chosen arc that drops out holds the draft until another is picked", got.dropped.arc === "" && got.dropped.disabled && got.dropped.draft === "kept for later"
    && got.picked.arc === "Other_Arc" && !got.picked.disabled && got.picked.draft === "kept for later", got);
});

await group("receipts", async () => {
  const got = await ev(`(async () => {
    await rig.send({echo: rig.relay(60)});
    const chips = () => [...rig.q('[data-chips]').querySelectorAll('.chip')].map((c) => c.textContent);
    const seat = rig.room.chairsOn(rig.arc).find((r) => r.declared && r.instance !== 'jake').instance;
    const file = 'from_jake_to_all_060.md', append = (e) => rig.room.emit('append', {from: 'jake', to: ['all'], read_by: [seat], ...e});
    const start = chips();
    append({arc: 'Other_Arc', id: 'relay:Other_Arc/' + file, seq: 901}); append({arc: rig.arc, id: 'room:902', seq: 60});
    const foreign = chips();
    append({arc: rig.arc, id: 'relay:' + rig.arc + '/' + file, seq: 903});
    return {seat, start, foreign, own: chips()};
  })()`);
  check("another arc's same file, and another event with the same seq, change no chip", got.start.join() === got.foreign.join(), got);
  check("the arc's own file marks its reader", got.own.some((c) => c.startsWith(got.seat) && c.includes("✓")), got);
});

await group("widths", async () => {
  for (const width of [320, 3440]) {
    await send("Emulation.setDeviceMetricsOverride", {width, height: 900, deviceScaleFactor: 1, mobile: false});
    await sleep(300);
    const got = await ev(`(() => { const b = document.querySelector('section[data-panel=broadcast] .bc-card'), r = b.getBoundingClientRect(), rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
      return {shown: r.width > 0, over: b.scrollWidth - b.clientWidth, width: r.width, cap: 45 * rem}; })()`);
    check(`at ${width}px the card does not overflow and stays within reading width`, got.shown && got.over <= 1 && got.width <= got.cap + 1, got);
  }
  await send("Emulation.clearDeviceMetricsOverride");
});

if (logs.length) { console.log(logs.join("\n")); fails++; } else console.log("page console: clean");
console.log(fails ? `\n${fails} FAILED of ${checks}` : `\nALL PASS (${checks})`);
record("broadcast_page", Math.max(0, checks - fails), checks);
await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close(); setTimeout(() => process.exit(fails ? 1 : 0), 300);
