// P23-110: Copy join prompt on the Roster card and on the Roster page list, through the real click, the real api.post (fixtures) and a
// stubbed clipboard. Each surface: one click makes one prompt (a second click while it is made does nothing; the guard is shared
// across surfaces by the module, pinned in test_guests_settings.mjs), the surface shows its own copied note without the one-time
// prompt in it, and a post whose echo is another guest says "Not invited", never "copied". Fixtures only: the fixture answers
// /api/guests invite, "cursor" with a wrong echo.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1";
const port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: guest join copy test requires fixtures=1");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
try { if (!(await fetch(base, {signal: AbortSignal.timeout(3000)})).ok) throw new Error("not ok"); }
catch (e) { throw new Error(`REFUSED: nothing serves ${base} (${e.message}); start the server or pass a base`); }

async function drive(url, expression) {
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
  try {
    await send("Runtime.enable"); await send("Page.enable");
    await send("Emulation.setDeviceMetricsOverride", {width: 3440, height: 1100, deviceScaleFactor: 1, mobile: false});
    await send("Page.navigate", {url}); await sleep(1800);
    const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression});
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
    return {got: result.result.value, errors};
  } finally {
    await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
    await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
  }
}

// One page-side script for both surfaces: `rowOf(name)` finds that surface's guest row, `click(name)` presses its button.
const script = (rowSel, nav) => `(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const wrote = []; Object.defineProperty(navigator, 'clipboard', {value: {writeText: async (t) => { wrote.push(t); }}, configurable: true});
  ${nav}
  for (let i = 0; i < 40 && !document.querySelector('${rowSel} button[data-invite="cowork"]'); i++) await sleep(250);
  const btn = (name) => document.querySelector('${rowSel} button[data-invite="' + name + '"]');
  const note = (name) => document.querySelector('${rowSel} [data-invite-note="' + name + '"]');
  const out = {present: Boolean(btn('cowork') && btn('cursor'))};
  btn('cowork').click(); await sleep(20); btn('cowork')?.click();           // the second click lands while the first is being made
  out.disabledWhileMaking = Boolean(btn('cowork')?.disabled);
  await sleep(700);
  out.copies = wrote.length;
  out.copiedNote = note('cowork')?.textContent || null;
  out.noPromptInNote = !(note('cowork')?.textContent || '').includes('FIXTURE-ONLY');
  out.enabledAfter = btn('cowork') && !btn('cowork').disabled;
  btn('cursor').click(); await sleep(700);
  out.badNote = note('cursor')?.textContent || null;
  out.badNoteClass = note('cursor')?.classList.contains('bad') || false;
  out.copiesAfterBad = wrote.length;                                           // a mismatched echo never reaches the clipboard
  return out;
})()`;
const verdict = (name, got, errors) => {
  const ok = got.present && got.disabledWhileMaking && got.copies === 1 && /copied/.test(got.copiedNote || "") && got.noPromptInNote
    && got.enabledAfter && /^Not invited/.test(got.badNote || "") && !/copied/.test(got.badNote || "") && got.badNoteClass
    && got.copiesAfterBad === 1 && !errors.length;
  console.log(`${ok ? "PASS" : "FAIL"} Guest join copy, ${name} :: ${JSON.stringify(got)}`);
  if (errors.length) console.error(errors.join("\n"));
  return ok;
};

const card = await drive(base, script(".team-guest", `document.querySelector('.nav-item[data-go="dashboard"]')?.click(); await sleep(300);`));
const list = await drive(base.replace("index.html", "roster.html"), script("tr.guest", ""));
process.exitCode = verdict("Roster card", card.got, card.errors) & verdict("Roster page list", list.got, list.errors) ? 0 : 1;
