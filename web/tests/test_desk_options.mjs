// P46-15: an item with parsed options is an approve/deny-style card on the REAL Desk panel: one button per option, one click posts that
// item's answer (disposition answered, text = the option, verbatim) through the same post() and its answer-id echo check. Its stale text,
// checkbox or dropdown draft never lights Send or goes around the buttons. A real approvable ask keeps its own Approve/Deny buttons even when
// its item lists options, and an ordinary item keeps its box, checkbox and Send.
// Fixture bytes only (fixtures=1); every post is intercepted in the page.
//   node web/tests/test_desk_options.mjs [url] [cdp port]
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: the options pin requires fixtures=1");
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
const run = async (expression) => {
  const out = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression});
  if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
  return out.result.value;
};

await send("Runtime.enable");
await send("Page.navigate", {url: base}); await sleep(1800);
const got = await run(`(async () => {
  const {room, api} = await import('/web/room.js');
  const deskPanel = await import('/web/panels/desk.js');
  const drafts = await import('/web/panels/drafts.js');
  const arc = room.arc || 'HARNESS_tsar';
  const OPTS = ['Ship now', 'Hold', '<b>Ship Tuesday</b>'];
  const mk = (id, approvable, items) => ({ask: id, id, arc, file: id + '.md', from: 'desk', written_at: new Date().toISOString(), age_s: 5, approvable, items});
  const opt = (state) => ({tag: 'A1', text: 'ship it?', state, options: OPTS});
  const old = {post: api.post}; const posts = [];
  api.post = async (path, payload) => { posts.push({path, payload}); return {answered: ['room:1'], filename: null}; };
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const body = document.createElement('div'); document.body.append(body);
  deskPanel.mount(body);
  const sec = (id) => body.querySelector('[data-ask="' + id + '"]'), sendBtn = () => body.querySelector('[data-send]');
  const out = {};
  room.emit('desk', [mk('room:card', false, [opt('open')]), mk('room:del', true, [opt('open')]),
                     mk('room:plain', false, [{tag: 'A1', text: 'plain?', state: 'open'}]), mk('room:done', false, [opt('closed'), {tag: 'A2', text: 'still open', state: 'open'}])]); await wait(80);      // an ask with every item closed is not painted, so one stays open
  const card = sec('room:card'), del = sec('room:del'), plain = sec('room:plain'), closed = sec('room:done');
  // the card: one button per option, escaped, and none of the old controls
  const buttons = [...card.querySelectorAll('button[data-option]')];
  out.oneButtonPerOption = buttons.length === 3 && buttons.map((b) => b.textContent).join('|') === OPTS.join('|');
  out.optionTextIsEscaped = !card.querySelector('button b') && buttons[2].textContent === '<b>Ship Tuesday</b>';
  out.cardHasNoBoxCheckboxOrSelect = !card.querySelector('input[data-text], [data-check], select, [data-choice]');
  out.cardOptionsLineIsGone = !card.querySelector('.options');
  // a real approvable ask is unchanged even though its item lists options
  out.approvableKeepsItsTwoButtons = [...del.querySelectorAll('[data-choice]')].map((b) => b.dataset.choice).join() === 'approve,deny' && !del.querySelector('[data-option]');
  // an ordinary item and a closed option item are unchanged
  out.plainUnchanged = !!plain.querySelector('input[data-text]') && !!plain.querySelector('select[data-disp]') && !plain.querySelector('[data-option]');
  out.aClosedOptionItemIsNotPaintedAtAll = !closed.querySelector('[data-option]') && closed.querySelectorAll('.item').length === 1 && !closed.querySelector('.options');      // the open view paints open items only
  out.sendStartsOff = sendBtn().disabled === true && sendBtn().textContent === 'Send 0 answers';
  // a stale draft on the option item (text, a done tick, a dropdown pick) is never collected and Send never posts it
  const staleKey = drafts.deskKey(arc, 'room:card', 'A1');
  drafts.put(staleKey, {text: 'old reply', disp: 'deferred', checked: true});
  room.emit('desk', [mk('room:card', false, [opt('open')])]); await wait(80);
  out.staleDraftNeverLightsSend = sendBtn().disabled === true && sendBtn().textContent === 'Send 0 answers';
  posts.length = 0; sendBtn().click(); await wait(60);
  out.staleDraftNeverPosted = posts.length === 0;
  // one click posts exactly that option, once, verbatim, as answered
  body.querySelector('button[data-option="1"]').click(); await wait(80);
  out.clickPostsOneAnsweredWithTheOptionText = posts.length === 1 && posts[0].path === '/api/desk/answer' && posts[0].payload.ask === 'room:card'
    && JSON.stringify(posts[0].payload.answers) === JSON.stringify([{tag: 'A1', disposition: 'answered', text: 'Hold'}]);
  // the echo check is post()'s own: a reply that records nothing is reported, not shown as sent
  api.post = async () => ({answered: [], filename: null}); posts.length = 0;
  room.emit('desk', [mk('room:card', false, [opt('open')])]); await wait(80);
  body.querySelector('button[data-option="0"]').click(); await wait(80);
  const said = body.querySelector('.note.bad')?.textContent || '';      // post() rewrites the result's class to note ok|bad, so .result no longer matches
  out.noEchoIsReportedNotSent = /NOT SENT/.test(said) && !/recorded room:/.test(said);      // the failure text itself says "recorded no answer"
  api.post = old.post; drafts.put(staleKey, null); body.remove();
  return out;
})()`);
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });

const ok = Object.values(got).every(Boolean) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} desk option card pin :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
