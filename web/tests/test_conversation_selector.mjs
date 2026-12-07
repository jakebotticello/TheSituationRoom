// Pin the browser's direct-conversation selector to room/conversation.py's shared fixture.
import {readFileSync} from "node:fs";
import {CDP_PORT} from "./cdp_port.mjs";

const fixture = JSON.parse(readFileSync(new URL("./fixtures/conversation_selector.json", import.meta.url), "utf8"));
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: selector browser test requires fixtures=1");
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
  const cases = ${JSON.stringify(fixture.cases)};
  const {room, api} = await import('/web/room.js');
  const chair = await import('/web/panels/chair.js');
  const originalGet = api.get, originalRoster = room.state.roster;
  const results = [];
  try {
    for (const item of cases) {
      const row = {arc: item.arc, chair: item.chair, instance: item.chair, session_id: 'selector-' + item.name,
        generation: 3, role: 'OC', seat: 'OC', declared: true, origin: 'room'};
      room.state.roster = [row];
      api.get = async (path) => {
        if (path.startsWith('/api/stream?arc=')) return {events: item.events, cursor: item.events.at(-1)?.seq || 0, more: false};
        if (path.startsWith('/api/chair/')) throw new Error('fixture transcript unavailable');
        if (path.startsWith('/api/stream?from=')) return {events: []};
        return originalGet(path);
      };
      const host = document.createElement('div'); document.body.appendChild(host);
      const panel = chair.mount(host, {chair: row.session_id, events: item.chair, split: true});
      panel.setChair(row.session_id, item.chair);
      await new Promise((resolve) => setTimeout(resolve, 170));
      const conversation = host.querySelector('[data-conversation]');
      const ids = [...conversation.querySelectorAll('[data-id]')].map((node) => node.dataset.id);
      const selected = ids.slice(-item.n);
      const matched = JSON.stringify(selected) === JSON.stringify(item.expected_store || item.expected);
      const excluded = item.excluded.every((id) => !ids.includes(id));
      const subjectOnly = item.subject_only.every((id) => {
        const event = item.events.find((entry) => entry.id === id);
        return ids.includes(id) && event?.subject && conversation.textContent.includes(event.subject);
      });
      const autoFinal = item.auto_final.every((id) => ids.includes(id));
      results.push({name: item.name, matched, excluded, subjectOnly, autoFinal});
      panel.stop(); host.remove();
    }
  } finally { api.get = originalGet; room.state.roster = originalRoster; }
  return results;
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = got.length === fixture.cases.length && got.every((x) => x.matched && x.excluded && x.subjectOnly && x.autoFinal) && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} shared OC conversation selector :: ${JSON.stringify(got)}`);
if (logs.length) console.error(logs.join("\n"));
process.exitCode = ok ? 0 : 1;
