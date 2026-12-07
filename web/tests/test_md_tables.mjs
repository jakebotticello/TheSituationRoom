// P33-1: Markdown pipe tables in chat. md() is room.js's one renderer for every chat surface; room.js touches `document` at load, so this runs
// md() inside the fixtures page, through run_page.mjs, never against the live daemon:
//   node web/tests/run_page.mjs test_md_tables.mjs
import assert from "node:assert/strict";
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: the md table test requires fixtures=1");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let id = 0; const pending = new Map();
ws.addEventListener("message", (m) => { const it = JSON.parse(m.data); if (it.id && pending.has(it.id)) { const p = pending.get(it.id); pending.delete(it.id); it.error ? p.reject(new Error(it.error.message)) : p.resolve(it.result); } });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((resolve, reject) => { const n = ++id; pending.set(n, {resolve, reject}); ws.send(JSON.stringify({id: n, method, params})); });
const js = async (expression) => {
  const out = await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true});
  if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
  return out.result.value;
};
await send("Runtime.enable"); await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
await send("Page.navigate", {url: base}); await sleep(3000);
const md = (text) => js(`import('/web/room.js').then(({md}) => md(${JSON.stringify(text)}))`);
const cells = (text) => js(`import('/web/room.js').then(({tableCells}) => tableCells(${JSON.stringify(text)}))`);
const dom = async (html) => js(`(() => { const d = document.createElement("div"); d.innerHTML = ${JSON.stringify(html)}; const t = d.querySelector("table"); return t ? {rows: [...t.rows].map((r) => [...r.cells].map((c) => ({tag: c.tagName, text: c.textContent, cls: c.className}))), scripts: d.querySelectorAll("script, img, [onerror]").length} : null; })()`);

let n = 0;
const t = async (name, fn) => { await fn(); n++; console.log("ok", name); };

await t("a header, separator and body rows become one table with th and td", async () => {
  const html = await md("| Name | Count |\n|---|---|\n| a | 1 |\n| b | 2 |");
  assert.ok(html.startsWith('<div class="md-table"><table><thead>') && html.endsWith("</table></div>"), html);
  const got = await dom(html);
  assert.deepEqual(got.rows.map((r) => r.map((c) => c.tag + ":" + c.text)), [["TH:Name", "TH:Count"], ["TD:a", "TD:1"], ["TD:b", "TD:2"]]);
});
await t("outer pipes are optional", async () => {
  const got = await dom(await md("A | B\n--- | ---\n1 | 2"));
  assert.deepEqual(got.rows.map((r) => r.map((c) => c.text)), [["A", "B"], ["1", "2"]]);
});
await t("alignment comes from the separator's colons", async () => {
  const got = await dom(await md("|l|r|c|\n|:---|---:|:---:|\n|1|2|3|"));
  assert.deepEqual(got.rows[1].map((c) => c.cls), ["", "al-r", "al-c"]);
});
await t("a pipe inside a backtick span or after a backslash stays in its cell", async () => {
  assert.deepEqual(await cells("| `a | b` | x \\| y | z |"), ["`a | b`", "x | y", "z"]);
  const got = await dom(await md("| cmd | note |\n|---|---|\n| `a | b` | x \\| y |"));
  assert.deepEqual(got.rows[1].map((c) => c.text), ["a | b", "x | y"]);
});
await t("cells are escaped: markup and script in a cell never become elements", async () => {
  const html = await md("| h |\n|---|\n| <script>alert(1)</script><img src=x onerror=1> |");
  assert.ok(!html.includes("<script") && !html.includes("<img"), html);
  assert.equal((await dom(html)).scripts, 0);
});
await t("cells keep inline formatting: bold, code and a link", async () => {
  const html = await md("| h |\n|---|\n| **b** `c` https://example.com/x |");
  assert.ok(html.includes("<b>b</b>") && html.includes("<code>c</code>") && html.includes('<a href="https://example.com/x"'), html);
});
await t("ragged rows pad short and drop extra cells to the header's width", async () => {
  const got = await dom(await md("| a | b |\n|---|---|\n| 1 |\n| 1 | 2 | 3 |"));
  assert.deepEqual(got.rows.map((r) => r.length), [2, 2, 2]);
  assert.deepEqual(got.rows[1].map((c) => c.text), ["1", ""]);
});
await t("a separator whose column count differs from the header is not a table", async () => {
  const html = await md("| a | b |\n|---|\n| 1 | 2 |");
  assert.ok(!html.includes("<table"), html);
});
await t("no separator row means a paragraph, exactly as before", async () => {
  assert.equal(await md("a | b\nc | d"), "<p>a | b<br>c | d</p>");
  assert.equal(await md("| a | b |"), "<p>| a | b |</p>");
});
await t("a table inside a code fence stays code", async () => {
  const html = await md("```\n| a | b |\n|---|---|\n| 1 | 2 |\n```");
  assert.ok(html.startsWith("<pre><code>") && !html.includes("<table"), html);
});
await t("text around a table renders as before: paragraph, table, paragraph", async () => {
  const html = await md("before\n\n| a |\n|---|\n| 1 |\n\nafter");
  assert.ok(html.startsWith("<p>before</p><div class=\"md-table\">") && html.endsWith("</div><p>after</p>"), html);
});
await t("a table directly after a paragraph line (no blank between) still renders", async () => {
  const html = await md("intro\n| a |\n|---|\n| 1 |");
  assert.ok(html.startsWith("<p>intro</p><div class=\"md-table\">"), html);
});
await t("the table ends at a blank line or a line without a pipe", async () => {
  const html = await md("| a |\n|---|\n| 1 |\nplain text");
  assert.ok(html.includes("</table></div><p>plain text</p>"), html);
});

await t("a separator may use any number of hyphens: |:-:| and |-| make tables (Fable F1)", async () => {
  const got = await dom(await md("| a | b |\n|:-:|-:|\n| 1 | 2 |"));
  assert.deepEqual(got.rows.map((r) => r.map((c) => c.cls)), [["al-c", "al-r"], ["al-c", "al-r"]]);
  assert.ok((await md("| a |\n|-|\n| 1 |")).startsWith('<div class="md-table">'));
});
await t("bare pipe lines are no table and keep the lines after them (Fable F2)", async () => {
  const html = await md("A\n|\n|\nB | c");
  assert.ok(!html.includes("<table"), html);
  assert.ok(html.includes("B | c"), html);
});
await t("an odd backtick in a row is plain text and no cell is lost (Fable F3)", async () => {
  assert.deepEqual(await cells("| a | `b | c |"), ["a", "`b", "c"]);
  assert.deepEqual(await cells("| `a|b` | `c |"), ["`a|b`", "`c"]);
  const got = await dom(await md("| h | i |\n|---|---|\n| a | `b | c |"));
  assert.deepEqual(got.rows[1].map((c) => c.text), ["a", "`b"]);
});

await send("Target.closeTarget", {targetId: target.id}).catch(() => {});
ws.close();
console.log(`${n}/16 md table checks passed`);
process.exit(n === 16 ? 0 : 1);
