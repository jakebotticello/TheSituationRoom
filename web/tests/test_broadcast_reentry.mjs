// P37-5 #2: Ctrl+Enter in the Broadcast box must not post twice. Two keydowns land before the first POST resolves (a double press
// or key repeat); the Send button is disabled by then, and a keydown does not go through the button, so send() itself must refuse.
// Counted by the fixture daemon's own file number (ownerSeq): one baseline send, the double press, one more send; the numbers say how many posts the double press made.
// Run: node web/tests/run_page.mjs test_broadcast_reentry.mjs "http://127.0.0.1:<port>/web/index.html?fixtures=1"
import {CDP_PORT} from "./cdp_port.mjs";

const url = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1";
const port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(url)) { console.error("ABORT: not a fixtures URL"); process.exit(2); }
const t = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(url)}`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl);
let id = 0; const pending = new Map(); const logs = [];
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id); msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  if (msg.method === "Runtime.exceptionThrown") logs.push("EXCEPTION " + (msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text));
});
await new Promise((r) => ws.addEventListener("open", r));
await send("Runtime.enable");
const ev = async (expr) => { const r = await send("Runtime.evaluate", {expression: expr, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let ready = false;
for (let i = 0; i < 40 && !ready; i++) { ready = await ev(`!!document.querySelector("[data-sup-text]") && !document.querySelector("[data-send]")?.disabled`); if (!ready) await sleep(250); }
if (!ready) throw new Error("the Broadcast box never became ready");

const box = `document.querySelector("[data-sup-text]").closest(".bc")`;
const seqOf = (text) => Number((String(text).match(/from_jake_to_all_(\d+)\.md/) || [])[1]);     // the fixture daemon's own ownerSeq, one per accepted POST
const sendOnce = async (body) => {
  await ev(`(() => { const b = ${box}; b.querySelector("[data-body]").value = ${JSON.stringify(body)}; b.querySelector("[data-send]").click(); })()`);
  await sleep(1500);
  return ev(`${box}.querySelector(".result").textContent`);
};
let fails = 0;
const check = (name, ok, got) => { console.log(`${ok ? "PASS" : "FAIL"} ${name} :: ${JSON.stringify(got)}`); if (!ok) fails++; };

const first = await sendOnce("reentry baseline");
const doubled = await ev(`(async () => {
  const b = ${box}, area = b.querySelector("[data-body]");
  area.value = "reentry double";
  const key = () => area.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", ctrlKey: true, bubbles: true}));
  key(); key();                    // both before the first POST resolves
  const disabledDuring = b.querySelector("[data-send]").disabled;
  await new Promise((r) => setTimeout(r, 1500));
  return {disabledDuring, result: b.querySelector(".result").textContent, bodyCleared: area.value === ""};
})()`);
const third = await sendOnce("reentry after");
const [a, b, c] = [seqOf(first), seqOf(doubled.result), seqOf(third)];
check("baseline send reports a file number", Number.isFinite(a), first);
check("the double press posts exactly once (the next send is two files later)", c - a === 2 && b === a + 1, {a, b, c, doubled});
check("the button was disabled while the first send was in flight", doubled.disabledDuring === true, doubled);
check("the box is cleared and the button is live again after", doubled.bodyCleared && (await ev(`!${box}.querySelector("[data-send]").disabled`)), doubled);
const refreshed = await ev(`(async () => {
  const {room, api} = await import('/web/room.js');
  const box = ${box}, area = box.querySelector('[data-body]'), button = box.querySelector('[data-send]');
  const originalState = room.state, oldGet = api.get, oldPost = api.post, requests = [];
  const firstArc = box.querySelector('[data-arc]').value;
  let currentState = originalState, release;
  const held = new Promise((resolve) => { release = resolve; });
  api.get = (path) => path === '/api/state' ? Promise.resolve(currentState) : oldGet(path);
  api.post = async (path, payload) => {
    if (path !== '/api/broadcast') return oldPost(path, payload);
    requests.push({...payload});
    if (requests.length === 1) await held;
    return oldPost(path, payload);
  };
  const state = (arcs) => { currentState = {...originalState, arcs}; room.state = currentState; room.emit('state', currentState); };
  const key = () => area.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', ctrlKey: true, bubbles: true}));
  try {
    area.value = 'reentry held across state'; key();
    state(originalState.arcs); key();
    const during = {count: requests.length, disabled: button.disabled, payload: {...requests[0]}, text: area.value};
    state([]); release();
    await new Promise((resolve) => setTimeout(resolve, 1500));
    const unavailableAfter = button.disabled, clearedAfter = area.value === '';
    state(originalState.arcs);
    const availableAgain = !button.disabled;
    area.value = 'reentry deliberate after state'; button.click();
    await new Promise((resolve) => setTimeout(resolve, 1500));
    return {firstArc, during, unavailableAfter, clearedAfter, availableAgain, requests,
      readyAfter: !button.disabled && area.value === ''};
  } finally {
    release(); api.get = oldGet; api.post = oldPost; room.state = originalState; room.emit('state', originalState);
  }
})()`);
check('a state refresh keeps the held send disabled and the second key makes no request', refreshed.during.disabled && refreshed.during.count === 1, refreshed);
check('the held request preserves its body and arc', refreshed.during.payload.body === 'reentry held across state' && refreshed.during.payload.arc === refreshed.firstArc && refreshed.during.text === 'reentry held across state', refreshed);
check('completion keeps Send disabled when the current state has no writable arcs', refreshed.unavailableAfter && refreshed.clearedAfter, refreshed);
check('writable arcs restore the next deliberate send exactly once', refreshed.availableAgain && refreshed.requests.length === 2 && refreshed.requests[1].body === 'reentry deliberate after state' && refreshed.requests[1].arc === refreshed.firstArc && refreshed.readyAfter, refreshed);
if (logs.length) { console.log(logs.join("\n")); fails++; } else console.log("page console: clean");
console.log(fails ? `\n${fails} FAILED` : "\nALL PASS");
await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close(); setTimeout(() => process.exit(fails ? 1 : 0), 300);
