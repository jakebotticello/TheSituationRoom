// P23-67: a chair pane's activity lines keep the newest 600 (chair.js MAX_ACTIVITY), as the Huddle's lane does. Past the
// cap the split Activity lane holds 600, says how many went, keeps a reader's place and keeps reading the transcript; the
// Conversation lane is untouched; a one-scroll pane trims activity lines only, never a conversation line. Transcript and
// stream reads are intercepted in the page; nothing here reads a live chair.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: activity cap pin requires fixtures=1");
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
await send("Page.navigate", {url: base}); await sleep(1800);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const {room, api} = await import('/web/room.js');
  const chair = await import('/web/panels/chair.js');
  const ARC = 'HARNESS_tsar', oldGet = api.get;
  const tool = (n) => ({n, type: 'assistant', role: 'assistant', ts: '2026-10-22T11:00:00Z', text: '[tool_use Read] {"file_path": "C:/x/f' + n + '.py"}'});
  const said = (n) => ({n, type: 'user', role: 'user', ts: '2026-10-22T11:00:00Z', text: 'hello ' + n});
  const reply = (n) => ({n, type: 'assistant', role: 'assistant', ts: '2026-10-22T11:00:00Z', text: 'reply ' + n});
  const mixed = (n) => n % 10 === 0 ? said(n) : n % 10 === 5 ? reply(n) : tool(n);
  const transcripts = {cap1: [], cap2: []};
  // cap3 has no transcript (a Codex chair): its pane falls back to its room events.
  const item = (n, kind, body) => ({id: 'room:' + (5000 + n), seq: 5000 + n, arc: ARC, from: 'cap3', kind: 'item', ts: '2026-10-22T11:00:00Z', body, meta: {item: kind, status: 'completed', chair: 'cap3'}});
  const evOf = (n) => n % 10 === 0 ? item(n, 'userMessage', 'asked ' + n) : n % 10 === 5 ? item(n, 'agentMessage', 'answered ' + n) : item(n, 'commandExecution', 'ls f' + n);
  const direct = [1, 2, 3].map((i) => ({id: 'room:' + (900 + i), seq: 900 + i, arc: ARC, from: 'jake', to: ['cap1'], kind: 'say', ts: '2026-10-22T11:00:0' + i + 'Z', body: 'direct ' + i}));
  api.get = async (path) => {
    const m = path.match(/^\\/api\\/chair\\/(cap\\d)\\/transcript\\?since=(\\d+)&limit=(\\d+)/);
    if (m) {
      if (m[1] === 'cap3') throw new Error('no transcript for cap3');
      const all = transcripts[m[1]], since = Number(m[2]), cursor = Math.min(all.length, since + Number(m[3]));
      return {chair: m[1], lines: all.slice(since, cursor), cursor, total: all.length};
    }
    if (/^\\/api\\/stream\\?arc=/.test(path)) return {events: direct};
    if (/^\\/api\\/stream\\?from=cap3/.test(path)) return {events: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9].map(evOf)};
    return oldGet(path);
  };
  const rows = [{chair: 'cap1', instance: 'cap1', arc: ARC, origin: 'room'}, {chair: 'cap2', instance: 'cap2', arc: ARC, origin: 'room'}];
  room.state.roster = [...(room.state.roster || []), ...rows];
  const host = (h) => { const el = document.createElement('div'); el.style.cssText = 'height:' + h + 'px;display:flex;flex-direction:column'; document.body.appendChild(el); return el; };
  const push = (name, from, to, make) => { for (let n = from; n < to; n++) transcripts[name].push(make(n)); };

  // Split pane (the OC centre and the agent overlay): 300 lines, park the reader mid-lane, then 400 more.
  push('cap1', 0, 50, tool);
  const splitEl = host(400);
  chair.mount(splitEl, {chair: 'cap1', split: true}).setChair('cap1');
  await wait(400);
  push('cap1', 50, 300, tool); await wait(2600);
  const lane = splitEl.querySelector('[data-activity]'), convo = splitEl.querySelector('[data-conversation]');
  const actRows = () => [...lane.querySelectorAll(':scope > [data-lane="activity"]')];
  const anchorRow = actRows().find((r) => /f200\\.py/.test(r.textContent));
  lane.scrollTop = anchorRow.offsetTop - lane.offsetTop; await wait(100);
  const was = anchorRow.getBoundingClientRect().top;
  push('cap1', 300, 700, tool); await wait(2600);
  const plateau = actRows().length === 600 && /f699\\.py/.test(actRows().at(-1).textContent) && /f100\\.py/.test(actRows()[0].textContent);
  const note = lane.querySelector(':scope > [data-trimmed]');
  const truncationShown = !!note && note === lane.firstElementChild && note.textContent === '100 older activity lines trimmed'
    && splitEl.querySelector('[data-activity-count]').textContent === '600 of 700';
  const cursorKept = /cursor 700 of 700/.test(splitEl.querySelector('[data-count]').textContent);
  const placeKept = anchorRow.isConnected && Math.abs(anchorRow.getBoundingClientRect().top - was) < 20
    || {connected: anchorRow.isConnected, was, now: anchorRow.getBoundingClientRect().top};
  const conversationUntouched = convo.querySelectorAll('.ln').length === 3 && !convo.querySelector('[data-trimmed]')
    && splitEl.querySelector('[data-conversation-count]').textContent === '3';

  // One-scroll pane (a pop-out shoulder-surf): both sides of the conversation, the owner's prompts and the chair's replies,
  // survive the cut; only tool rows are trimmed (P23-69, REV 598146). A reader at the bottom stays at the bottom.
  push('cap2', 0, 50, mixed);
  const oneEl = host(400);
  chair.mount(oneEl, {chair: 'cap2'}).setChair('cap2');
  await wait(400);
  push('cap2', 50, 700, tool); await wait(2600);
  const one = oneEl.querySelector('[data-conversation]');
  const words = (box, sel, re) => [...box.querySelectorAll(sel)].map((r) => r.textContent.match(re)?.[0]).join(',');
  const oneActivity = one.querySelectorAll(':scope > [data-lane="activity"]').length;
  const oneSaid = words(one, ':scope > .ln.user', /hello \\d+/), oneReplies = words(one, ':scope > .ln.assistant', /reply \\d+/);
  const oneScroll = oneActivity === 600 && oneSaid === 'hello 0,hello 10,hello 20,hello 30,hello 40'
    && oneReplies === 'reply 5,reply 15,reply 25,reply 35,reply 45'
    && one.querySelector(':scope > [data-trimmed]')?.textContent === '90 older activity lines trimmed'
    || {oneActivity, oneSaid, oneReplies, note: one.querySelector('[data-trimmed]')?.textContent};
  const followKept = one.scrollHeight - one.scrollTop - one.clientHeight < 80;

  // The room-event fallback in a one-scroll pane: 10 events, then 790 live appends (80 questions, 80 answers, 640 command
  // rows); every question and answer stays, the command rows cap at 600.
  const evEl = host(400);
  chair.mount(evEl, {chair: 'cap3', events: 'cap3'}).setChair('cap3');
  await wait(800);
  for (let n = 10; n < 800; n++) room.emit('append', evOf(n));
  await wait(400);
  const evBox = evEl.querySelector('[data-conversation]');
  const evActivity = evBox.querySelectorAll(':scope > [data-lane="activity"]').length;
  const evAsked = evBox.querySelectorAll(':scope > .ln.user').length, evAnswered = evBox.querySelectorAll(':scope > .ln.assistant').length;
  const eventsScroll = evActivity === 600 && evAsked === 80 && evAnswered === 80
    && evBox.querySelector(':scope > [data-trimmed]')?.textContent === '40 older activity lines trimmed'
    || {evActivity, evAsked, evAnswered, note: evBox.querySelector('[data-trimmed]')?.textContent};

  api.get = oldGet;
  return {plateau, truncationShown, cursorKept, placeKept, conversationUntouched, oneScroll, followKept, eventsScroll};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every((v) => v === true) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} activity lane cap :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
