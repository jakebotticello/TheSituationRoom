// P23-80: the Commands tab. A command shows EXACTLY as the OC posted it, nothing in the page is markup, a failed copy says
// "copy failed" and reads "copy" again, and a copy press makes no request at all: the card never runs a command. What
// lands on the clipboard is SKIPPED here (see SKIPPED below). Run against a STATIC server of the tree, never the live daemon:
//   python <worktree>/web/tests/serve.py 8799 --bind 127.0.0.1 --directory <worktree>
//   node web/tests/test_cmds.mjs http://127.0.0.1:8799/web/index.html?fixtures=1 <cdp port>
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: the commands test requires fixtures=1");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let id = 0; const pending = new Map();
ws.addEventListener("message", (m) => { const it = JSON.parse(m.data); if (it.id && pending.has(it.id)) { const p = pending.get(it.id); pending.delete(it.id); it.error ? p.reject(new Error(it.error.message)) : p.resolve(it.result); } });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((resolve, reject) => { const n = ++id; pending.set(n, {resolve, reject}); ws.send(JSON.stringify({id: n, method, params})); });
const js = async (expression) => {          // a page-side throw fails the test by its own words, never as a silent undefined
  const out = await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true});
  if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
  return out.result.value;
};
await send("Runtime.enable");
await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
await send("Browser.grantPermissions", {origin: new URL(base).origin, permissions: ["clipboardReadWrite", "clipboardSanitizedWrite"]}).catch(() => {});
await send("Page.navigate", {url: base}); await sleep(2500);

const checks = [];
const check = (name, ok, got) => checks.push({name, ok: !!ok, got});
const NASTY = ["Get-ChildItem $env:TEMP | % { $_.Name }", "echo `tick` \"quoted\" 'single' %PATH% 100%s", "  lead and trail  ",
  "tab\there\nsecond line\nthird", "https://example.com/a?b=1&c=*bold*", "<b>not bold</b> &amp; <script>window.__ran = 1</script>", "naïve — 日本語 😀"];
const batches = [{id: "Cone", arc: "A", title: "One command", by: "oc", items: [{text: NASTY[0], label: ""}]},
                 {id: "Cmany", arc: "A", title: "A batch", by: "oc", items: NASTY.slice(1).map((text, n) => ({text, label: n ? "" : "step one"}))}];

await js(`(async () => {
  const {api} = await import('/web/room.js'); const cmds = await import('/web/panels/cmds.js');
  window.__requests = []; const get = api.get; api.get = async (p) => { window.__requests.push(p); return {arc: 'A', batches: ${JSON.stringify(batches)}}; };
  const realFetch = window.fetch; window.fetch = (...a) => { window.__requests.push('fetch ' + a[0]); return realFetch(...a); };
  document.body.replaceChildren(); const b = document.createElement('div'); b.id = 'probe-cmds'; b.style.cssText = 'position:fixed;left:0;top:0;width:900px;height:700px;background:#123;overflow:auto';
  document.body.appendChild(b);
  cmds.init(() => { b.innerHTML = cmds.body(); }, () => true); b.addEventListener('click', (e) => cmds.onClick(e));
  await cmds.refresh(); return 1; })()`);
await sleep(300);

const shown = await js(`[...document.querySelectorAll('#probe-cmds .cmd-text')].map((n) => n.textContent)`);
check("the page shows each command exactly as posted", JSON.stringify(shown) === JSON.stringify([NASTY[0], ...NASTY.slice(1)]), shown);
check("no command text became markup", (await js(`document.querySelectorAll('#probe-cmds script, #probe-cmds b').length`)) === 0 && (await js(`window.__ran`)) === undefined, null);
check("a one-command batch has no Copy all, a larger one has it", (await js(`document.querySelectorAll('#probe-cmds [data-cmd-all]').length`)) === 1, null);

// SKIPPED, on purpose (REV 616263): what lands on the clipboard (each command, Copy all, the "copied" word). Headless Chrome
// will not read or write the clipboard without a focused document and a real gesture, and three runs on that plumbing were
// not worth a fourth. HOME: the installed-frame copy walk (Copy one, Copy all, paste equals the stored strings).
// TRIGGER: a live Commands copy failure, or the next maintenance of this harness.
const SKIPPED = ["copy 1..7 puts exactly that command on the clipboard", "a copy press says copied", "Copy all puts the batch on the clipboard"];
const press = async (sel) => { await js(`document.querySelector(${JSON.stringify(sel)}).click(); 1`); await sleep(300); };
await js(`window.__requests.length = 0; 1`);
await press(`#probe-cmds [data-cmd-all="Cmany"]`);
await press(`#probe-cmds [data-cmd-copy="Cone:0"]`);
check("pressing copy makes no request of any kind", (await js(`window.__requests.length`)) === 0, await js(`window.__requests`));

await js(`navigator.clipboard.writeText = () => Promise.reject(new Error('denied')); document.execCommand = () => false; 1`);
await press(`#probe-cmds [data-cmd-copy="Cone:0"]`);
check("when every way to copy fails, the button says copy failed", (await js(`document.querySelector('#probe-cmds [data-cmd-copy="Cone:0"]').textContent`)) === "copy failed", null);
await sleep(1700);
check("the button reads copy again after a moment", (await js(`document.querySelector('#probe-cmds [data-cmd-copy="Cone:0"]').textContent`)) === "copy", null);

// orch#173: Completed is the one write. Every batch has the button; a press posts exactly {arc, id}; while it posts that
// batch's button is disabled and a second press sends nothing; a refusal shows under that batch only; a clear that took
// leaves with the batch on the refresh.
check("every batch has a Completed button", (await js(`document.querySelectorAll('#probe-cmds [data-cmd-done]').length`)) === 2, null);
await js(`(async () => {
  const {api} = await import('/web/room.js'); window.__posts = []; window.__release = null;
  api.post = (p, body) => { window.__posts.push([p, body]); return new Promise((res, rej) => { window.__release = {res, rej}; }); }; return 1; })()`);
await press(`#probe-cmds [data-cmd-done="Cone"]`);
await press(`#probe-cmds [data-cmd-done="Cone"]`);
const pageArc = await js(`import('/web/room.js').then((m) => m.room.arc || "")`);     // the arc the press was made in
check("a press posts exactly {arc, id} to /api/cmds/clear, once",
  pageArc && JSON.stringify(await js(`window.__posts`)) === JSON.stringify([["/api/cmds/clear", {arc: pageArc, id: "Cone"}]]), await js(`window.__posts`));
check("while it posts that batch's button is disabled and the other is not",
  (await js(`document.querySelector('#probe-cmds [data-cmd-done="Cone"]').disabled`)) === true &&
  (await js(`document.querySelector('#probe-cmds [data-cmd-done="Cmany"]').disabled`)) === false, null);
await js(`window.__release.rej(new Error('Cone is not an active batch in A')); 1`); await sleep(400);
check("a refusal shows the server's words under that batch and frees the button",
  (await js(`document.querySelector('#probe-cmds .cmd-batch .lists-error')?.textContent`)) === "Cone is not an active batch in A" &&
  (await js(`document.querySelector('#probe-cmds [data-cmd-done="Cone"]').disabled`)) === false, await js(`document.querySelector('#probe-cmds').innerHTML.slice(0, 400)`));
await js(`(async () => {
  const {api} = await import('/web/room.js'); const left = ${JSON.stringify(batches.slice(1))};
  api.get = async () => ({arc: 'A', batches: left}); api.post = async (p, body) => { window.__posts.push([p, body]); return {action: 'clear'}; }; return 1; })()`);
await press(`#probe-cmds [data-cmd-done="Cone"]`);
check("a clear that took leaves with the batch on the refresh",
  (await js(`[...document.querySelectorAll('#probe-cmds [data-cmd-done]')].map((b) => b.dataset.cmdDone)`)).join() === "Cmany", null);

await send("Target.closeTarget", {targetId: target.id}).catch(() => {});
ws.close();
const failed = checks.filter((c) => !c.ok);
for (const c of checks) console.log(`${c.ok ? "PASS" : "FAIL"} ${c.name}${c.ok ? "" : ` (got ${JSON.stringify(c.got)})`}`);
for (const s of SKIPPED) console.log(`SKIP ${s} (installed-frame copy walk; REV 616263)`);
console.log(failed.length ? `FAILED ${failed.length} of ${checks.length}` : `OK ${checks.length} of ${checks.length} run, ${SKIPPED.length} clipboard groups SKIPPED: not a full pass`);
process.exit(failed.length ? 1 : 0);
