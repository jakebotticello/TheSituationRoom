// orch#159, Open OC from the Steward: the Steward frames a room's own page as /?agent=<pane>&embed=1 and that page opens its own agent modal
// on the roster row with exactly that session key. A known pane opens the modal once and hides the cockpit; Esc or a vanished seat leaves
// the cockpit, never a blank page, and a later roster event does not reopen it. An unknown pane leaves the cockpit with a note. A pane that
// is not a plain session key, or no embed=1, is ignored.
// Run: node web/tests/run_page.mjs test_embed_agent.mjs http://127.0.0.1:8799/web/index.html?fixtures=1 (a static server on the checkout).
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!isFixturesUrl(base)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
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
const load = async (query) => {
  await send("Page.navigate", {url: base + query});
  for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`).catch(() => false)) break; await sleep(250); }
  await sleep(500);
};
const shape = () => ev(`(() => { const m = document.querySelector('.agent-modal'), shell = document.querySelector('.app-shell');
  return {embed: document.documentElement.dataset.embed || null, modalOpen: Boolean(m && !m.hidden), who: m?.querySelector('.agent-modal-identity')?.textContent || "",
    shell: shell ? getComputedStyle(shell).display : null, note: document.getElementById('embedNote')?.textContent || null}; })()`);
await send("Runtime.enable");
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 900, deviceScaleFactor: 1, mobile: false});
try {
  const pane = "8c1d0b7e-1111-4a2b-9c3d-0f0e0d0c0b0a";      // eng_cc1's session in the fixtures
  await load(`&agent=${pane}&embed=1`);
  let s = await shape();
  check("a known pane opens that seat's modal with the cockpit hidden", s.embed === "agent" && s.modalOpen && /eng_cc1/.test(s.who) && s.shell === "none" && !s.note, s);
  await ev(`import('/web/room.js').then(({room}) => room.emit("roster"))`);
  await sleep(200);
  check("a later roster event keeps it open (it opened once)", (await shape()).modalOpen, await shape());
  await ev(`document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))`);
  s = await shape();
  check("Esc leaves the room's own cockpit, not a blank page", !s.embed && !s.modalOpen && s.shell !== "none", s);
  await ev(`import('/web/room.js').then(({room}) => room.emit("roster"))`);
  await sleep(200);
  check("and it is not reopened by the query", !(await shape()).modalOpen, await shape());

  await load(`&agent=00000000-0000-4000-8000-000000000000&embed=1`);
  s = await shape();
  check("an unknown pane shows the cockpit with a note and no modal", !s.embed && !s.modalOpen && s.shell !== "none" && /not in this room's roster/.test(s.note || ""), s);

  await load(`&agent=%3Cscript%3E&embed=1`);
  s = await shape();
  check("a pane that is not a plain session key is ignored", !s.embed && !s.modalOpen && !s.note, s);

  await load(`&agent=${pane}`);
  s = await shape();
  check("without embed=1 the page is the ordinary cockpit", !s.embed && !s.modalOpen && !s.note && s.shell !== "none", s);
  check("no page exceptions", !errors.length, errors);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("embed_agent", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
