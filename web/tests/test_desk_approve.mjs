// P45-8 (end of the run) also pins the ordinary item: nothing preselected, a pick alone closes it with no text.
// P45-6: on a delete request or prune rule (ask.approvable) the REAL Desk panel shows only Approve and Deny: no reply box, no done
// checkbox, no dropdown, and one click posts that single item with no text. An ordinary ask keeps its box, checkbox and Send.
// A tap on an approval that is gone posts nothing and says so. Push approvals are not on the Desk (P34-3): test_pushbroker and test_push_control_mount pin the card.
// Fixture bytes only (fixtures=1); every post is intercepted in the page.
//   node web/tests/test_desk_approve.mjs [url] [cdp port]
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: the approve pin requires fixtures=1");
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
  const arc = room.arc || 'HARNESS_tsar';
  const mk = (id, approvable) => ({ask: id, id, arc, file: id + '.md', from: 'desk', written_at: new Date().toISOString(), age_s: 5, approvable,
                                   items: [{tag: 'A1', text: 'delete the thing?', state: 'open'}]});
  const old = {post: api.post}; const posts = [];
  api.post = async (path, payload) => { posts.push({path, payload}); return {answered: ['room:1'], filename: null}; };
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const body = document.createElement('div'); document.body.append(body);
  deskPanel.mount(body);
  const result = body.querySelector('.result');
  room.emit('desk', [mk('room:del', true), mk('room:plain', false)]); await wait(60);
  const sec = (id) => body.querySelector('[data-ask="' + id + '"]');
  const del = sec('room:del'), plain = sec('room:plain'), out = {};
  out.deleteHasTwoButtons = [...del.querySelectorAll('[data-choice]')].map((b) => b.dataset.choice).join() === 'approve,deny';
  out.deleteHasNoBoxCheckboxOrSelect = !del.querySelector('input[data-text], [data-check], select');
  out.plainUnchanged = !!plain.querySelector('input[data-text]') && !!plain.querySelector('[data-check]') && !!plain.querySelector('select[data-disp]') && !plain.querySelector('[data-choice]');
  del.querySelector('[data-choice="deny"]').click(); await wait(60);
  out.denyPostedOnce = posts.length === 1 && posts[0].path === '/api/desk/answer' && posts[0].payload.ask === 'room:del'
    && JSON.stringify(posts[0].payload.answers) === JSON.stringify([{tag: 'A1', disposition: 'deny', text: ''}]);
  room.emit('desk', [mk('room:del', true)]); await wait(60);
  body.querySelector('[data-choice="approve"]').click(); await wait(60);
  out.approvePosted = posts.length === 2 && posts[1].payload.answers[0].disposition === 'approve';
  // empty-draft Send stays off
  out.sendStaysOff = body.querySelector('[data-send]').disabled === true;
  // P45-8 red control: a stale done draft on an approvable item is never sent, and Send does not light for it
  const drafts = await import('/web/panels/drafts.js');
  const staleKey = drafts.deskKey(arc, 'room:del', 'A1');
  drafts.put(staleKey, {text: '', disp: 'done', checked: true});
  posts.length = 0;
  room.emit('desk', [mk('room:del', true)]); await wait(60);
  const sendBtn = body.querySelector('[data-send]');
  out.staleDoneNotCollected = sendBtn.disabled === true && sendBtn.textContent === 'Send 0 answers';
  sendBtn.click(); await wait(60);
  out.staleDoneNeverPosted = posts.length === 0;
  drafts.put(staleKey, null);
  // P45-8: an ordinary item starts with nothing chosen; a pick alone closes it with no text; text alone shows done first
  room.emit('desk', [mk('room:plain', false)]); await wait(60);
  const sel = () => body.querySelector('select[data-disp]'), box = () => body.querySelector('input[data-text]');
  const fire = (el, type) => el.dispatchEvent(new Event(type, {bubbles: true}));
  out.noPreselect = sel().value === '' && sel().selectedOptions[0].disabled === true && sendBtn.disabled === true;
  out.choicesAreTheServersThree = [...sel().options].filter((o) => !o.disabled).map((o) => o.value || o.text).join() === 'done,deferred,withdrawn';
  box().value = 'why'; fire(box(), 'input');
  out.textShowsDone = sel().value === 'done' && sendBtn.disabled === false;
  box().value = ''; fire(box(), 'input');
  out.emptyTextTakesBackItsOwnPick = sel().value === '' && sendBtn.disabled === true;
  sel().value = 'deferred'; fire(sel(), 'change');
  out.pickAloneEnablesSend = sendBtn.disabled === false && sendBtn.textContent === 'Send 1 answer';
  posts.length = 0; sendBtn.click(); await wait(60);
  out.pickAlonePostsWithNoText = posts.length === 1 && JSON.stringify(posts[0].payload.answers) === JSON.stringify([{tag: 'A1', disposition: 'deferred', text: ''}]);
  // P45-12: a delete request's full list is one closed, labelled <details> on the one card; names are escaped; an ordinary ask has none
  const detail = Array.from({length: 99}, (_, n) => ({name: n === 0 ? '<b>x</b>.txt' : 'entry_' + n + '.txt', bytes: 1048576}));
  room.emit('desk', [{...mk('room:big', true), detail}, mk('room:plain', false)]); await wait(60);
  const dl = sec('room:big').querySelector('details.delete-list');
  out.listIsOneClosedDetails = !!dl && !dl.open && dl.querySelectorAll('li').length === 99;
  out.listLabelNamesCountSizeAndTheAction = !!dl && dl.querySelector('summary').textContent === '99 entries · 99.0 MB · open the full list before approving';
  out.listNamesAreEscaped = !!dl && !dl.querySelector('li b') && dl.querySelector('li').textContent.startsWith('<b>x</b>.txt');
  out.plainHasNoList = !sec('room:plain').querySelector('details');
  for (const choice of ['approve', 'deny']) {
    document.activeElement.blur(); room.emit('desk', [mk('room:gone', true)]); await wait(60);
    body.querySelector('[data-choice="' + choice + '"]').focus(); room.emit('desk', []); await wait(60);      // focus inside the Desk holds the repaint: the old button is still on screen
    posts.length = 0; result.textContent = ''; body.querySelector('[data-choice="' + choice + '"]').click(); await wait(60);
    out[choice + 'OnAVanishedAskSaysSoAndPostsNothing'] = posts.length === 0 && result.textContent === 'That request changed; nothing was sent.';
  }
  api.post = async () => ({answered: ['room:3'], filename: null});
  document.activeElement.blur(); room.emit('desk', [mk('room:ordinary-approval', true)]); await wait(60);
  body.querySelector('[data-choice="approve"]').click(); await wait(60);
  out.ordinaryApprovalEchoUnchanged = result.textContent === 'recorded room:3'
    && result.classList.contains('ok');
  api.post = old.post; body.remove();
  return out;
})()`);
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });

const ok = Object.values(got).every(Boolean) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} desk approve/deny pin :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
