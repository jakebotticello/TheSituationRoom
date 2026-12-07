// P23-67: the dashboard's Team and Control cards repaint once per frame on appends, not once per append, and skip a card
// whose markup would not change. A burst of appends replaces each card at most once; an append that changes neither card
// replaces neither; a press held in Control keeps Control as it is until the release repaints it; a selection made between
// an append and its frame holds the paint until the copy's flush. Runs on fixtures.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: card coalesce pin requires fixtures=1");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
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
await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
// P36-26 C: this room's push card runs a LIVE grant (an hour left), so its countdown text changes every second under every check below; the card's clock must never reach Control's compare.
await send("Page.enable");
await send("Page.addScriptToEvaluateOnNewDocument", {source: `globalThis.__pushT0 = Date.now() / 1000; globalThis.__fixturePush = () => ({state: "observed", reason: null, age_s: 0, room_id: "tsar", asks: {},
  data: {room_id: "tsar", broker_now: Date.now() / 1000, grant: {destination: "o/r", approved_utc: globalThis.__pushT0 - 100, expires_utc: globalThis.__pushT0 + 3600}, pending: []}});`});
await send("Page.navigate", {url: base}); await sleep(2500);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const frames = (n = 3) => new Promise((r) => { const step = () => (n-- ? requestAnimationFrame(step) : r()); step(); });
  const {room} = await import('/web/room.js');
  document.querySelector('.nav-item[data-go="dashboard"]').click(); await frames();
  const team = document.querySelector('.team-pulse'), control = document.querySelector('.control-overview');
  // One innerHTML write is one childList record with nodes removed: count those per card.
  const counts = {team: 0, control: 0};
  const watch = (el, key) => new MutationObserver((list) => { for (const m of list) if (m.target === el && m.removedNodes.length) counts[key]++; }).observe(el, {childList: true});
  watch(team, 'team'); watch(control, 'control');
  const reset = async () => { await frames(); counts.team = counts.control = 0; };
  const arc = room.arc, base = 'room:' + (9000000 + Math.floor(Math.random() * 1000)) * 100;
  let n = 0;
  const say = (body) => room.append({id: base + '-' + (++n), seq: 0, arc, from: 'jake', to: ['room'], kind: 'say', ts: new Date().toISOString(), body});

  // A burst of 20 says that change the signal list: each card is replaced at most once.
  await reset();
  for (let i = 0; i < 20; i++) say('coalesce burst ' + i + ' ' + base);
  await frames();
  const burst = counts.team <= 1 && counts.control === 1 || {...counts};
  const newest = control.textContent.includes('coalesce burst 19 ' + base);

  // An append whose markup is unchanged (tool noise stays off both cards): neither card is replaced.
  await reset();
  room.append({id: base + '-tool', seq: 0, arc, from: 'cx9', to: ['room'], kind: 'tool_call', ts: new Date().toISOString(), body: 'noise'});
  await frames();
  const identical = counts.team === 0 && counts.control === 0 || {...counts};

  // The live grant's card body changes under the clock, and an unchanged append still replaces nothing: the body is written in place, never compared.
  await reset();
  const bodyBefore = control.querySelector('[data-push-control] .pb-body')?.textContent;
  await wait(2200);
  room.append({id: base + '-tool2', seq: 0, arc, from: 'cx9', to: ['room'], kind: 'tool_call', ts: new Date().toISOString(), body: 'noise again'});
  await frames();
  const bodyAfter = control.querySelector('[data-push-control] .pb-body')?.textContent;
  const identicalLive = counts.control === 0 && /left/.test(bodyBefore || '') && bodyBefore !== bodyAfter || {...counts, bodyBefore, bodyAfter};

  // A press held in Control: the frame's repaint leaves Control alone; the release repaints it with the held change.
  await reset();
  control.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true}));
  say('held under the press ' + base);
  await frames();
  const heldWhilePressed = counts.control === 0 && !control.textContent.includes('held under the press ' + base) || {...counts};
  document.dispatchEvent(new PointerEvent('pointerup', {bubbles: true}));
  await wait(50); await frames();
  const releaseRepaints = counts.control === 1 && control.textContent.includes('held under the press ' + base) || {...counts};

  // REV 597079: an append queues a paint with no selection, then the owner selects before the frame. The paint is held, the
  // selection survives, the held pill shows, and the copy's flush paints the update under the selection.
  await reset();
  say('queued before the select ' + base);
  const kicker = control.querySelector('.summary-kicker'), range = document.createRange(), sel = getSelection();
  range.selectNodeContents(kicker); sel.removeAllRanges(); sel.addRange(range);
  const picked = sel.toString();
  await frames();
  const pill = document.getElementById('heldPill');
  const selectionSurvives = counts.control === 0 && kicker.isConnected && getSelection().toString() === picked && picked.length > 3
    && !!pill && !pill.hidden || {...counts, connected: kicker.isConnected, picked, pill: pill?.textContent};
  document.dispatchEvent(new Event('copy'));
  await wait(50); await frames();
  const copyPaints = counts.control === 1 && control.textContent.includes('queued before the select ' + base) || {...counts};
  getSelection().removeAllRanges(); await wait(50);
  return {burst, newest, identical, identicalLive, heldWhilePressed, releaseRepaints, selectionSurvives, copyPaints};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every((v) => v === true) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} team and control coalesce :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
