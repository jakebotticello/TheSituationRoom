// oc#148, diff-line comments on the Project map's Git tab, on fixture bytes. A Diff button on a worktree row opens its
// working-tree diff; only ADDED lines take a comment, and the modal names the chair a comment reaches. A comment is
// shown as sent only from the daemon's echo (the say's id and chair). A stale diff is refused and offers a reload, and a
// worktree with no bound chair says so and offers no comment box. Run: node web/tests/test_diff_comment.mjs [fixtures-url] [cdp-port].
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
const modal = () => ev(`(() => { const m = document.querySelector('.projmap-diff'); return {open: Boolean(m && !m.hidden), text: m?.innerText || "",
  title: m?.querySelector('[data-diff-title]')?.textContent, commentable: [...m.querySelectorAll('.dl')].filter((l) => l.querySelector('[data-comment]'))
  .map((l) => l.dataset.file + ':' + l.dataset.line), forms: m.querySelectorAll('form.dl-form').length}; })()`);
const openRow = async (wt) => { await ev(`document.querySelector('[data-diff="${wt}"]').click()`); await sleep(500); };
const typeAndSend = async (line, text) => {
  await ev(`document.querySelector('.projmap-diff .dl[data-line="${line}"] [data-comment]').click()`);
  await ev(`(() => { const ta = document.querySelector('.projmap-diff form.dl-form textarea'); ta.value = ${JSON.stringify(text)}; })()`);
  await ev(`document.querySelector('.projmap-diff form.dl-form').requestSubmit()`);
  await sleep(600);
  return ev(`document.querySelector('.projmap-diff [data-status]').textContent`);
};
await send("Runtime.enable");
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 900, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base});
for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`)) break; await sleep(250); }
try {
  await ev(`document.querySelector('.nav-item[data-go="map"]').click()`);
  await ev(`document.querySelector('#view-map [data-tab="git"]').click()`);
  await sleep(500);

  await openRow("_scratch/wt/projmap");
  const m = await modal();
  check("a Diff button opens that worktree's diff and names the chair a comment reaches", m.open && /Comments go to eng_cc1/.test(m.text) && /projmap/.test(m.title), m);
  check("only added lines take a comment (a context and a removed line do not)", JSON.stringify(m.commentable) === '["room/server.py:11","room/server.py:12"]', m.commentable);
  check("a binary file is named, not shown, and untracked files are counted as omitted", /binary, not shown/.test(m.text) && /2 untracked files omitted/.test(m.text), m.text);

  const ok = await typeAndSend(12, "why a comment here?");
  check("a comment is shown as sent from the daemon's echo: the say's id and its chair", /^Sent to eng_cc1 as room:9990\.$/.test(ok), ok);

  // The diff moves on under the open modal: the daemon refuses the stale snapshot, and the modal offers a reload.
  await ev(`import('/web/fixtures.js?fixtures=1').then((f) => f.moveDiff())`);
  const stale = await typeAndSend(11, "second");
  check("a stale diff is refused by name and offers a reload", /diff changed/.test(stale)
    && await ev(`Boolean(document.querySelector('.projmap-diff [data-diff-reload]'))`), stale);
  await ev(`document.querySelector('.projmap-diff [data-diff-reload]').click()`);
  await sleep(500);
  check("reloading takes the new snapshot, and a comment goes through again", /^Sent to eng_cc1 as room:9990\.$/.test(await typeAndSend(11, "third")), await modal());

  // A worktree nobody is bound to: the modal says so and offers no comment box.
  await ev(`document.querySelector('.projmap-diff [data-diff-close]').click()`);
  await openRow(".");
  const bare = await modal();
  check("an unbound worktree says so and offers no comment button", /No chair is bound to this worktree/.test(bare.text) && bare.commentable.length === 0, bare);
  await ev(`document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))`);
  check("Escape closes the modal", !(await modal()).open, null);
  check("no page exceptions", !errors.length, errors);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("diff_comment", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
