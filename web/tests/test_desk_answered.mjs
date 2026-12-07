// Phase 14: the Desk's answered view (oc room:124717, cxs2 room:124703). Open | Answered toggles the panel; Answered
// reads who answered each closed item and what they said, hides Send, and with every arc selected asks nothing.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: desk answered browser test requires fixtures=1");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let nextId = 0; const pending = new Map(), logs = [];
ws.addEventListener("message", (message) => {
  const item = JSON.parse(message.data);
  if (item.id && pending.has(item.id)) {
    const {resolve, reject} = pending.get(item.id); pending.delete(item.id);
    item.error ? reject(new Error(item.error.message)) : resolve(item.result);
  }
  if (item.method === "Runtime.exceptionThrown") logs.push(item.params.exceptionDetails.exception?.description || item.params.exceptionDetails.text);
});
await new Promise((resolve) => ws.addEventListener("open", resolve));
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++nextId; pending.set(id, {resolve, reject}); ws.send(JSON.stringify({id, method, params}));
});
await send("Runtime.enable");
await send("Page.navigate", {url: base}); await sleep(2500);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const {room, api} = await import('/web/room.js'), asked = [], priorGet = api.get;
  api.get = async (p) => { asked.push(p); return priorGet(p); };
  room.setArc('HARNESS_tsar');
  document.querySelector('[data-go="desk"]').click(); await wait(100);
  const views = document.querySelectorAll('.desk-views');
  const panel = views[0].closest('.panel') || views[0].parentElement.parentElement;
  const [openBtn, answeredBtn] = views[0].querySelectorAll('[data-view]'), sendBtn = panel.querySelector('[data-send]');
  const list = panel.querySelector('.desk-list'), count = panel.querySelector('.count');
  const oneToggle = views.length === 1;
  const openFirst = openBtn.getAttribute('aria-pressed') === 'true' && !sendBtn.hidden && list.querySelectorAll('.ask').length > 0;
  answeredBtn.click(); await wait(400);
  const cards = [...list.querySelectorAll('.ask')];
  const answeredShown = answeredBtn.getAttribute('aria-pressed') === 'true' && cards.length === 2 && cards[0].dataset.ask === 'room:8801'
    && /^2 answered items$/.test(count.textContent);
  const whoAndWhat = /answered by jake · done/.test(cards[0].querySelector('.answered-by')?.textContent || '')
    && cards[0].querySelector('.answer-text')?.textContent === 'After. Phase evidence rides the restart.\\nThe toast only needs the frame.'
    && /answered by oc · withdrawn/.test(cards[1].querySelector('.answered-by')?.textContent || '');
  const sendHidden = sendBtn.hidden && getComputedStyle(sendBtn).display === 'none';
  const oneRequest = asked.filter((p) => p.startsWith('/api/desk/answered')).length === 1 && asked.includes('/api/desk/answered?arc=HARNESS_tsar');
  asked.length = 0;
  room.setArc(''); await wait(300);
  const everyArcAsksNothing = /Choose an arc to see answered asks/.test(list.textContent) && !asked.some((p) => p.startsWith('/api/desk/answered'));
  room.setArc('HARNESS_tsar'); await wait(300);
  const arcChangeRefetches = asked.includes('/api/desk/answered?arc=HARNESS_tsar') && list.querySelectorAll('.ask').length === 2;
  // cxqc room:125902: an arc's fetch still in flight when the owner picks every arc must not land over "Choose an arc".
  let release; const held = new Promise((r) => { release = r; });
  api.get = async (p) => { const out = await priorGet(p); if (p.startsWith('/api/desk/answered')) await held; return out; };
  answeredBtn.click(); await wait(50);
  room.setArc(''); release(); await wait(300);
  const lateAnswerIgnored = /Choose an arc to see answered asks/.test(list.textContent) && !list.querySelector('.ask');
  api.get = async (p) => { asked.push(p); return priorGet(p); };
  room.setArc('HARNESS_tsar'); await wait(300);
  openBtn.click(); await wait(50);
  const backToOpen = openBtn.getAttribute('aria-pressed') === 'true' && !sendBtn.hidden && !list.querySelector('.answered-by')
    && list.querySelectorAll('.ask .reply').length > 0;
  api.get = priorGet;
  return {oneToggle, openFirst, answeredShown, whoAndWhat, sendHidden, oneRequest, everyArcAsksNothing, arcChangeRefetches, lateAnswerIgnored, backToOpen};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every(Boolean) && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} the Desk's answered view :: ${JSON.stringify(got)}`);
if (logs.length) console.error(logs.join("\n"));
process.exitCode = ok ? 0 : 1;
