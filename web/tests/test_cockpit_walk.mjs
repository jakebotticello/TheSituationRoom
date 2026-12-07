// walk2.mjs — the Phase 2 cockpit on FIXTURES: spawn control (3 branches), chair in the cockpit, walk strip.
// Run: node web/tests/test_cockpit_walk.mjs [url] [cdp-port]   (headless Chrome first; see web/tools/shot.mjs)
// Records its result on the test board as web.cockpit_walk (web/tools/testboard.mjs).
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";
// Every assertion counts DOM ELEMENTS, never text grep over HTML (tsar_Project_Canon §0.1).
// 🔴 Aborts unless every URL it opens carries fixtures=1: nothing here may POST to the live daemon.
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let fails = 0, checks = 0;
const check = (name, ok, got) => { console.log(`${ok ? "PASS" : "FAIL"} ${name}${got !== undefined ? " :: " + JSON.stringify(got) : ""}`); checks++; if (!ok) fails++; };

const ROSTER_C1 = 'section[data-panel=roster] button[data-spawn="c1"]';
// A fixed sleep was enough on a warm profile and not on a fresh one (oc#174: the first page's c1 button was not there yet
// at 4.5 s), so the page is ready when its anchor element is, up to 20 s.
async function open(url, ready = ROSTER_C1) {
  if (!/[?&]fixtures=1\b/.test(url)) { console.error("ABORT: not a fixtures URL: " + url); process.exit(2); }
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
  await sleep(1500);
  const anchors = JSON.stringify([].concat(ready));
  for (let i = 0; i < 40 && !(await ev(`${anchors}.every((s) => !!document.querySelector(s))`)); i++) await sleep(500);
  const close = async () => { await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close(); };
  return {ev, logs, close};
}
const clickSpawn = `(() => { const b = document.querySelector('section[data-panel=roster] button[data-spawn="c1"]'); if (!b) return "no button"; b.click(); return b.dataset.verb; })()`;
const spawnRes = `(() => { const r = document.querySelector('section[data-panel=roster] [data-spawnres]'); return {cls: r.className, text: r.textContent, hidden: r.hidden}; })()`;
// oc#242: the click only admits the start; the result line settles when the spawn_result event lands (about 1 s on fixtures).
async function spawnDone(p) {
  let r;
  for (let i = 0; i < 40; i++) { r = await p.ev(spawnRes); if (!r.hidden && !/starting…/.test(r.text)) return r; await sleep(250); }
  return r;
}

// ---- A. mute: a 200 that reports nothing done must be RED ----
{
  const p = await open(base + "&spawn=mute");
  check("A button present on the vacant room chair", (await p.ev(clickSpawn)) === "spawn");
  const r = await spawnDone(p);
  check("A 200-with-empty-echo paints red, names what is missing", /\bbad\b/.test(r.cls) && /reported nothing done/.test(r.text) && /pid/.test(r.text), r);
  if (p.logs.length) { console.log(p.logs.join("\n")); fails++; }
  await p.close();
}
// ---- B. refuse: a named refusal is AMBER, in the daemon's words ----
{
  const p = await open(base + "&spawn=refuse");
  await p.ev(clickSpawn);
  const r = await spawnDone(p);
  check("B named refusal paints amber with the daemon's detail", /\bwarn\b/.test(r.cls) && /REFUSED/.test(r.text) && /hook missing/.test(r.text), r);
  if (p.logs.length) { console.log(p.logs.join("\n")); fails++; }
  await p.close();
}
// ---- T. terminal: the diagnostic WT-pane spawn still names its window ----
{
  const p = await open(base + "&spawn=terminal");
  await p.ev(clickSpawn);
  const r = await spawnDone(p);
  check("T a WT-pane spawn paints ok and names its Terminal window", /\bok\b/.test(r.cls) && /pane up in Terminal window 'room', pid \d+/.test(r.text), r);
  if (p.logs.length) { console.log(p.logs.join("\n")); fails++; }
  await p.close();
}
// ---- C. the walk ----
const p = await open(base + "&spawn=ok", [ROSTER_C1, "#walk .progress-node"]);       // the walk strip fills after the roster
const strip = await p.ev(`(() => { const w = document.getElementById("walk"); return {kicker: w.querySelector(".telemetry-kicker")?.textContent,
  count: w.querySelector(".progress-gauge b")?.textContent, nodes: w.querySelectorAll(".progress-node").length}; })()`);
check("walk strip: phase 2 derived, a node per build item", strip.kicker === "Phase 2" && /^\d+ of 6 Build Items/.test(strip.count) && strip.nodes === 6, strip);

await p.ev(clickSpawn);
const ok = await spawnDone(p);
// The default spawn is headless (oc#16 b2): its echo names no window, and that is a success, never the red "nothing done".
check("headless spawn echo painted ok with pid and session, no Terminal window", /\bok\b/.test(ok.cls) && /up headless, on its Screen tab, pid \d+/.test(ok.text) && !/Terminal window/.test(ok.text), ok);

// The Stream draws nothing while its view is hidden (P23-67, stream.js setActive), and it opens on Signals (edfcd023): the walk
// opens Messages, waits for real rows, then reads them in the MINE tab, as elements.
await p.ev(`document.querySelector('button.nav-item[data-go="stream"]').click()`);
for (let i = 0; i < 40 && !(await p.ev(`!!document.querySelector('section[data-panel=stream] .scroll article.ev')`)); i++) await sleep(250);
await p.ev(`document.querySelector('section[data-panel=stream] [data-tab="mine"]').click()`);
const rows = `[...document.querySelectorAll('section[data-panel=stream] .scroll article.ev')].map((a) => ({cls: a.className, tag: a.querySelector('.tag')?.textContent, text: a.textContent.replace(/\\s+/g, ' ').slice(0, 200), seq: a.dataset.seq, id: a.dataset.id}))`;
const has = async (pred) => (await p.ev(rows)).filter(pred);
check("obs 1: spawn is a system event in MINE", (await has((r) => /\bsys\b/.test(r.cls) && /c1 spawned/.test(r.text))).length === 1);
const tab = await p.ev(`document.querySelector('section[data-panel=stream] [role=tab][aria-selected=true], section[data-panel=stream] [role=tab].on')?.dataset.tab || "(tab state not exposed)"`);
console.log("  stream tab:", tab);

// c1 is a real test chair, so it stays out of the live-seat/role surfaces; the Roster still exposes its
// shoulder-surf and controls for the Phase walk.
const c1Surface = await p.ev(`(() => ({tile: [...document.querySelectorAll('section.tile')].some((t) => t.dataset.seat === "c1"),
  roster: document.querySelector('section[data-panel=roster] a[href*="label=c1"]')?.getAttribute('href') || ""}))()`);
check("test chair c1 stays out of live tiles but remains reachable from the Roster", !c1Surface.tile && /\/web\/chair\.html\?chair=.+label=c1&fixtures=1/.test(c1Surface.roster), c1Surface);
{
  const q = await open(base.replace("/?", "/web/chair.html?chair=c1&"), "[data-say]");
  const box = await q.ev(`(() => { const r = document.querySelector('[data-say]'); return {orderShown: !r.querySelector('[data-orderwrap]').hidden, disabled: r.querySelector('[data-msg]').disabled, ph: r.querySelector('[data-msg]').placeholder}; })()`);
  check("pop-out for c1: order checkbox shown, box enabled", box.orderShown && !box.disabled, box);
  if (q.logs.length) { console.log(q.logs.join("\n")); fails++; }
  await q.close();
}
// The walk itself runs in the cockpit page, through the POST that box makes; the ECHO is still the check.
const say = (text, order) => p.ev(`(async () => { const {api} = await import('/web/room.js');
  const out = await api.post("/api/say", {chair: "c1", kind: ${order} ? "order" : "say", body: ${JSON.stringify(text)}});
  return out && out.seq != null ? out.kind + " #" + out.seq + " → " + [].concat(out.to).join(", ") : "no echo: " + JSON.stringify(out); })()`);
const r1 = await say("wake up and read the brief", false);
check("say echo shown", /^say #\d+ → c1$/.test(r1), r1);
await sleep(1500);
check("obs 2: the owner's say to c1 and c1's reply that refs it", (await has((r) => r.tag === "say" && /jake/.test(r.text) && /wake up/.test(r.text))).length === 1
  && (await has((r) => /Awake/.test(r.text) && /re #room:\d+/.test(r.text))).length === 1);
const busy = await p.ev(`[...document.querySelectorAll('section[data-panel=roster] tbody tr')].map((t) => t.textContent.replace(/\\s+/g, ' ').trim()).find((t) => t.startsWith("c1"))`);
check("roster: c1 is busy after the wake", /busy/.test(busy || ""), busy);

const r2 = await say("stop and switch to the endpoint", true);
check("order echo shown", /^order #\d+ → c1$/.test(r2), r2);
await sleep(1500);
check("obs 3: the order is marked (prio) and c1 acknowledges mid-turn", (await has((r) => r.tag === "order" && /\bprio\b/.test(r.cls))).length === 1
  && (await has((r) => /Order received mid-turn/.test(r.text))).length === 1);
await sleep(3500);
const ask = await has((r) => r.tag === "ask" && /@OC/.test(r.text));
const ans = await has((r) => r.tag === "answer" && /oc/.test(r.text));
check("obs 4: escalation ask to @OC, and OC's answer refs that ask", ask.length === 1 && ans.length === 1 && ans[0].text.includes(`re #${ask[0].id}`), {ask: ask.map((a) => a.id), ans: ans.map((a) => a.text.slice(0, 90))});
await sleep(2500);
check("obs 5: AskUserQuestion denied by rule (red), and c1 asks the room instead", (await has((r) => /\bdeny\b/.test(r.cls) && /builtin\.ask_user_question/.test(r.text))).length === 1
  && (await has((r) => r.tag === "ask" && /endpoint live under/.test(r.text))).length === 1);
await sleep(3500);
check("obs 6a: death is a system event", (await has((r) => /\bsys\b/.test(r.cls) && /c1 died/.test(r.text))).length === 1);
check("obs 6b: roster now offers resume", (await p.ev(clickSpawn)) === "resume");
const rr = await spawnDone(p);
check("obs 6c: resume echo ok and a resume event lands", /\bok\b/.test(rr.cls) && /^resume c1/.test(rr.text) && (await has((r) => /c1 resumed/.test(r.text))).length === 1, rr);

// the ref chip jumps
const jumped = await p.ev(`(async () => { const a = [...document.querySelectorAll('section[data-panel=stream] a.ref')].pop(); if (!a) return "no ref chip";
  a.click(); await new Promise((z) => setTimeout(z, 100)); const row = [...document.querySelectorAll('section[data-panel=stream] article.ev')].find((r) => r.dataset.id === a.dataset.ref);
  return row ? row.classList.contains("flash") : "target row missing"; })()`);
check("a ref chip jumps to and flashes its target", jumped === true, jumped);
// the strip opens the phase's build items in a modal, and Escape closes it
const modal = await p.ev(`(async () => { document.getElementById("walk").click(); await new Promise((z) => setTimeout(z, 100));
  const m = document.querySelector(".progress-modal"), open = !m.hidden, items = m.querySelectorAll(".phase-build-item").length;
  document.dispatchEvent(new KeyboardEvent("keydown", {key: "Escape"})); return {open, items, closed: m.hidden}; })()`);
check("walk strip opens its 6 build items and Escape closes them", modal.open && modal.items === 6 && modal.closed, modal);

if (p.logs.length) { console.log("PAGE CONSOLE:\n" + p.logs.join("\n")); fails++; } else console.log("page console: clean");
await p.close();
console.log(fails ? `\n${fails} FAILED` : "\nALL PASS");
record("cockpit_walk", checks - fails, checks);
setTimeout(() => process.exit(fails ? 1 : 0), 300);
