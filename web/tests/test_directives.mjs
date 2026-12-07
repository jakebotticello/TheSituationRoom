// P22-3/4, the Standing Orders and Current Goals cards of the Control grid, on fixture bytes. Both boards draw from
// GET /api/directives, sit in one row under the three-card row with Signals/Lists below, and change only after the daemon's
// echo: an add clears its box and shows the entry marked Owner, an edit saves in place, the left checkbox (Revoke on an order,
// Completed on a goal the Orch has marked done) takes the entry away, and a refusal shows its cause, adds nothing and keeps what the owner typed. Run: node web/tests/test_directives.mjs [fixtures-url] [cdp-port].
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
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
const board = (b) => ev(`(() => { const c = document.querySelector('.directive-${b}'); if (!c) return null;
  return {title: c.querySelector('.summary-kicker').firstChild.textContent.trim(), count: c.querySelector('.directive-count')?.textContent,
    rows: [...c.querySelectorAll('.directive-entry .directive-text')].map((x) => x.textContent), owners: [...c.querySelectorAll('.directive-owner')].map((x) => x.textContent),
    by: [...c.querySelectorAll('.directive-by')].map((x) => x.textContent), head: c.querySelector('.directive-colhead')?.textContent,
    boxes: [...c.querySelectorAll('.directive-entry')].map((li) => ({done: li.classList.contains('done'), off: li.querySelector('.directive-check')?.disabled, edit: Boolean(li.querySelector('[data-dir-start]')),
      struck: li.classList.contains('done') && getComputedStyle(li.querySelector('.directive-text')).textDecorationLine.includes('line-through')})), error: c.querySelector('.lists-error')?.textContent || "",
    box: c.querySelector('[data-dir-new]')?.value, editing: Boolean(c.querySelector('[data-dir-edit]'))}; })()`);
const type = (b, text) => ev(`(() => { const i = document.querySelector('.directive-${b} [data-dir-new]'); i.value = ${JSON.stringify(text)}; i.dispatchEvent(new Event('input', {bubbles: true})); })()`);
const click = (sel) => ev(`document.querySelector(${JSON.stringify(sel)}).click()`);
const settle = () => sleep(700);
await send("Runtime.enable");
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 900, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base});
for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`)) break; await sleep(250); }
try {
  await ev(`import('/web/room.js').then(({room}) => room.setArc('HARNESS_tsar'))`);
  await sleep(500);

  let o = await board("orders"), g = await board("goals");
  check("Standing Orders draws the daemon's entries with its count", o?.title === "Standing Orders" && o.count === "1" && o.rows[0] === "Nothing existing is sacred.", o);
  check("Current Goals draws its entries with the owner chip", g?.title === "Current Goals" && g.rows[0] === "Finish P21" && g.owners[0] === "engi5", g);
  check("the two cards share one row, Orders wider, with Signals below them", await ev(`(() => { const r = (s) => document.querySelector(s).getBoundingClientRect();
    const a = r('.directive-orders'), b = r('.directive-goals'), s = r('.signal-summary');
    return Math.abs(a.top - b.top) < 2 && a.width > b.width * 1.5 && s.top >= a.bottom - 1 && b.left >= a.right - 1; })()`), null);

  await type("orders", "Never block on the owner.");
  await click('.directive-orders [data-dir-add]');
  await settle();
  o = await board("orders");
  check("an add shows the entry after the echo, marked Owner, and clears the box", o.rows.length === 2 && o.rows[1] === "Never block on the owner." && o.by.includes("Owner") && o.box === "" && o.count === "2", o);

  await click('.directive-orders [data-dir-start="o1"]');
  check("Edit swaps the entry for a box holding its text", (await board("orders")).editing === true, null);
  await ev(`(() => { const i = document.querySelector('[data-dir-edit="o1"]'); i.value = 'Nothing existing is sacred. Ever.'; i.dispatchEvent(new Event('input', {bubbles: true})); })()`);
  await click('.directive-orders [data-dir-save="o1"]');
  await settle();
  o = await board("orders");
  check("Save writes the edit, shows it in place and closes the box", o.rows[0] === "Nothing existing is sacred. Ever." && o.editing === false, o);

  g = await board("goals");
  check("the two cards head their left checkbox column Revoke and Completed", o.head === "Revoke" && g.head === "Completed", [o.head, g.head]);
  check("an open goal's Completed box is disabled; the struck goal stays, struck, with its box live and no Edit",
    g.rows.join("|") === "Finish P21|Ship the SOP card" && g.count === "1" && g.boxes[0].off === true && g.boxes[0].edit === true
    && g.boxes[1].done && g.boxes[1].off === false && g.boxes[1].edit === false && g.boxes[1].struck && !g.boxes[0].struck, g);
  await click('.directive-goals [data-dir-check="G1"]');
  await settle();
  g = await board("goals");
  check("The owner's Completed check removes the struck goal and leaves the open one", g.rows.join("|") === "Finish P21" && g.count === "1", g);
  await click('.directive-orders [data-dir-check="o1"]');
  await settle();
  check("Revoke removes the order", (await board("orders")).rows.join("|") === "Never block on the owner.", await board("orders"));

  await type("orders", "x".repeat(400));
  await click('.directive-orders [data-dir-add]');
  await settle();
  o = await board("orders");
  check("a refusal shows its cause, adds nothing and keeps what the owner typed", /over the 450 bound/.test(o.error) && o.rows.length === 1 && o.box === "x".repeat(400), o);

  // P23-69 (QCA 597856 F1): Escape in an edit box the owner is typing in closes it; the typing guard no longer holds that repaint.
  await click('.directive-orders [data-dir-start]');
  await ev(`(() => { const i = document.querySelector('[data-dir-edit]'); i.focus(); i.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true})); })()`);
  await settle();
  o = await board("orders");
  check("Escape in a focused edit box closes the editor and shows the entry", o.editing === false && o.rows[0] === "Never block on the owner.", o);
  // F2: a refused Enter from the box he typed in shows its cause and puts him back in that box, his text kept.
  await type("goals", "y".repeat(400));
  await ev(`(() => { const i = document.querySelector('.directive-goals [data-dir-new]'); i.focus(); i.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true})); })()`);
  await settle();
  g = await board("goals");
  const refocused = await ev(`document.activeElement?.matches('.directive-goals [data-dir-new]') === true`);
  check("a refused Enter shows its cause and returns focus to the box, text kept", /over the 450 bound/.test(g.error) && g.box === "y".repeat(400) && refocused, {g, refocused});
  check("no page exceptions", !errors.length, errors);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("directives", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
