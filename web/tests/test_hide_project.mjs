// Run after landing: node web/tests/test_hide_project.mjs [fixtures-url] [cdp-port].
// A hidden room stays out of the top-left picker until the owner chooses Show hidden.
import {CDP_PORT} from "./cdp_port.mjs";

const [url = "http://127.0.0.1:8787/?fixtures=1", port = CDP_PORT] = process.argv.slice(2);
if (!/[?&]fixtures=1\b/.test(url)) { console.error("ABORT: not a fixtures URL"); process.exit(2); }
const tab = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(url)}`, {method: "PUT"})).json();
const ws = new WebSocket(tab.webSocketDebuggerUrl);
let id = 0; const pending = new Map();
ws.addEventListener("message", (message) => {
  const result = JSON.parse(message.data);
  if (!pending.has(result.id)) return;
  const {resolve, reject} = pending.get(result.id); pending.delete(result.id);
  result.error ? reject(new Error(result.error.message)) : resolve(result.result);
});
await new Promise((resolve) => ws.addEventListener("open", resolve));
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const next = ++id; pending.set(next, {resolve, reject}); ws.send(JSON.stringify({id: next, method, params}));
});
await send("Runtime.enable");
const evaluate = async (expression) => {
  const result = await send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
  return result.result.value;
};
await new Promise((resolve) => setTimeout(resolve, 1000));
const result = await evaluate(`import('/web/room.js').then(async ({api, room}) => {
  if (room.roomsRequest) await room.roomsRequest;
  const get = api.get;
  api.get = (path) => path === '/api/rooms'
    ? Promise.resolve({current: 'tsar', rooms: [
        {id: 'tsar', display_name: 'TSaR', port: 8787, hidden: false, status: {up: true}},
        {id: 'project_b', display_name: 'Project B', port: 8788, hidden: true, status: {up: false}},
      ]}) : get.call(api, path);
  await room.refetchRooms();
  await new Promise((resolve) => setTimeout(resolve, 100));
  const before = [...document.querySelector('#arc').options].map((option) => option.value);
  const toggle = document.querySelector('#showHiddenRooms');
  toggle.checked = true; toggle.dispatchEvent(new Event('change'));
  const shown = [...document.querySelector('#arc').options].map((option) => option.value);
  const labels = [...document.querySelector('#arc').options].map((option) => option.textContent);
  toggle.checked = false; toggle.dispatchEvent(new Event('change'));
  const restored = [...document.querySelector('#arc').options].map((option) => option.value);
  return {before, shown, labels, restored, selected: document.querySelector('#arc').value};
})`);
const ok = result.before.join(",") === "tsar" && result.shown.join(",") === "tsar,project_b"
  && result.labels.join(",") === "TSaR,Project B · hidden"
  && result.restored.join(",") === "tsar" && result.selected === "tsar";
console.log(ok ? "PASS hidden room picker toggle" : "FAIL hidden room picker toggle", result);
await fetch(`http://127.0.0.1:${port}/json/close/${tab.id}`); ws.close();
setTimeout(() => process.exit(ok ? 0 : 1), 300);
