// oc#184, links in chat, on fixture bytes and a real browser. md() turns a web address into a new-tab link and a local drive
// path into a file link; a click on a file link POSTs the path and shows the daemon's answer beside it. A refusal shows in the daemon's own
// words. Fenced code stays unlinked. Run against a STATIC server of the tree, never the live daemon:
//   python <worktree>/web/tests/serve.py 8799 --bind 127.0.0.1 --directory <worktree>
//   node web/tests/test_file_links.mjs http://127.0.0.1:8799/web/index.html?fixtures=1 <cdp port>
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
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
await send("Runtime.enable");
await send("Network.enable");
await send("Network.setCacheDisabled", {cacheDisabled: true});   // the bytes under test, never a cached module from an earlier run
await send("Page.navigate", {url: base});
for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`)) break; await sleep(250); }
// The page's first render is one synchronous block of 200 to 600 ms in the page's own thread, and it can land after room.state exists. A click made
// before it has its 200 ms fixture timer held behind it, so the fixed sleeps below read an unpainted note. Two animation frames mean it has run.
await ev(`new Promise((r) => { requestAnimationFrame(() => requestAnimationFrame(() => r(true))); setTimeout(() => r(false), 3000); })`);
try {
  await ev(`import('/web/room.js').then(({md}) => {
    const d = document.createElement('div'); d.id = 'linktest';
    d.innerHTML = md('see https://example.com/a and C:\\\\projects\\\\sample\\\\notes.md, or C:\\\\projects\\\\sample\\\\run.py and C:\\\\Windows\\\\notepad.exe\\n\\n\`\`\`\\nC:\\\\projects\\\\sample\\\\fenced.md https://fenced.example\\n\`\`\`');
    document.body.prepend(d);
  })`);
  const links = await ev(`(() => { const d = document.getElementById('linktest');
    return {web: [...d.querySelectorAll('a[target="_blank"]')].map((a) => [a.href, a.rel]), files: [...d.querySelectorAll('a[data-open-file]')].map((a) => [a.dataset.openFile, a.getAttribute('href')]),
      fencedLinks: d.querySelectorAll('pre a').length, color: getComputedStyle(d.querySelector('a')).color}; })()`);
  check("a web address links out in a new tab with noopener", JSON.stringify(links.web) === '[["https://example.com/a","noopener noreferrer"]]', links.web);
  check("a local drive path is a file link and carries no URL", links.files.length === 3 && links.files.every(([, href]) => href === "#"), links.files);
  check("fenced code is never linked", links.fencedLinks === 0, links.fencedLinks);

  // "Opens nothing" counts the page's modals that are showing, before and after the click: any viewer the page could
  // raise is one of these.
  const modalsShown = `[...document.querySelectorAll('.projmap-diff, .agent-modal, .build-modal, .progress-modal, [role="dialog"]')].filter((m) => getComputedStyle(m).display !== 'none').length`;
  const clickFile = async (path) => {
    const link = `[...document.querySelectorAll('#linktest a[data-open-file]')].find((a) => a.dataset.openFile === ${JSON.stringify(path)})`;
    const before = await ev(modalsShown);
    await ev(`${link}.click()`); await sleep(400);
    return ev(`(() => { const a = ${link}; const n = a.nextElementSibling;
      return {note: n?.matches('.file-note') ? n.textContent.trim() : null, bad: n?.classList.contains('bad') || false, viewer: ${modalsShown} > ${before}}; })()`);
  };
  const md = await clickFile("C:\\projects\\sample\\notes.md");
  check("a file says the daemon opened it in its default app, with no viewer", md.note === "opened in its default app" && !md.bad && !md.viewer, md);
  const py = await clickFile("C:\\projects\\sample\\run.py");
  check("a script launches the same way, with no viewer", py.note === "opened in its default app" && !py.viewer, py);
  const out = await clickFile("C:\\Windows\\notepad.exe");
  check("a path outside the old root opens too, with no viewer", out.note === "opened in its default app" && !out.bad && !out.viewer, out);
  await ev(`document.querySelector('#linktest').insertAdjacentHTML('beforeend', '<a href="#" data-open-file="C:\\\\keys\\\\server.pem">k</a>')`);
  const key = await clickFile("C:\\keys\\server.pem");
  check("a refusal shows in the daemon's own words and opens nothing", key.bad && /credential file/.test(key.note) && !key.viewer, key);

  // The copy button hands the owner exactly what was written: a glob's asterisks survive, and a clicked path's note stays
  // out of the copied text. Emphasis still pairs across a code span. The clipboard is stubbed to read back what was copied.
  const copied = await ev(`import('/web/room.js').then(async ({md}) => {
    const got = []; Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText: (t) => { got.push(t); return Promise.resolve(); }}});
    const d = document.createElement('div'); d.id = 'copytest'; document.body.prepend(d);
    d.innerHTML = md('\`rm *.tmp *.log\`\\n\\n\`C:\\\\projects\\\\sample\\\\notes.md\`\\n\\n**Run \`npm test\` before push** and *keep \`*.log\` out*');
    const [glob, path] = d.querySelectorAll('p > code'), emph = d.querySelectorAll('p')[2];
    d.querySelectorAll('[data-copy]')[0].click();
    path.querySelector('a[data-open-file]').click(); await new Promise((r) => setTimeout(r, 400));
    const note = d.querySelector('.file-note')?.textContent.trim() ?? null;
    d.querySelectorAll('[data-copy]')[1].click(); await new Promise((r) => setTimeout(r, 50));
    return {shown: glob.textContent, italics: glob.querySelectorAll('i').length, got, note,
      emph: {text: emph.textContent, b: emph.querySelector('b > code')?.textContent, i: emph.querySelector('i > code')?.textContent}}; })`);
  check("a backticked glob shows and copies as written", copied.shown === "rm *.tmp *.log" && !copied.italics && copied.got[0] === "rm *.tmp *.log", copied);
  check("a clicked path's note shows, and copy still takes only the path", copied.note === "opened in its default app" && copied.got[1] === "C:\\projects\\sample\\notes.md", copied);
  check("bold and italic wrap a code span, and its glob stays literal", copied.emph.text === "Run npm test before push and keep *.log out" && copied.emph.b === "npm test" && copied.emph.i === "*.log", copied.emph);
  check("no page exceptions", !errors.length, errors);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("file_links", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
