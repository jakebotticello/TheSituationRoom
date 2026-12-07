// Composer pin on fixture bytes. Uploads and sends are intercepted in the page; no live chair receives a message.
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: chair attachment pin requires fixtures=1");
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
await send("Runtime.enable");
await send("Page.navigate", {url: base}); await sleep(1800);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const {room, api} = await import('/web/room.js');
  const {mount} = await import('/web/panels/chair.js');
  const oldRoster = room.state.roster, oldGet = api.get, oldPost = api.post, oldUpload = api.upload;
  const arc = room.arc || 'HARNESS_tsar';
  const chair = {arc, chair: 'attach-pin', instance: 'attach-pin', session_id: 'attach-session', origin: 'room', declared: true};
  room.state.roster = [chair];
  api.get = async (path) => path.startsWith('/api/chair/') ? {lines: [], cursor: 0, total: 0} : {messages: [], events: []};
  const posts = [], uploads = [];
  api.post = async (path, payload) => { posts.push({path, payload}); return path === '/api/say'
    ? {seq: posts.length, kind: payload.kind, to: [payload.chair]} : {filename: 'fixture.md'}; };
  api.upload = async (path, blob) => {
    uploads.push({url: path, type: blob.type, bytes: blob.size});
    return {id: 'file-' + uploads.length};
  };
  const body = document.createElement('div'); document.body.append(body);
  const panel = mount(body, {chair: chair.session_id}); panel.setChair(chair.session_id);
  const composer = body.querySelector('[data-say]'), input = body.querySelector('[data-msg]');
  const image = new File(['image'], 'screenshot.png', {type: 'image/png'});
  const file = new File(['text'], 'notes.txt', {type: 'text/plain'});
  const fixtureUpload = await oldUpload('/api/attachment?name=fixture.txt', file);
  const paste = new Event('paste', {bubbles: true, cancelable: true});
  Object.defineProperty(paste, 'clipboardData', {value: {files: [image]}});
  input.dispatchEvent(paste);
  const pastePreview = paste.defaultPrevented && composer.querySelector('[data-files]').textContent.includes('screenshot.png')
    && composer.querySelector('[data-files]').textContent.includes('0.0 KB');
  const drop = new Event('drop', {bubbles: true, cancelable: true});
  Object.defineProperty(drop, 'dataTransfer', {value: {files: [file]}});
  composer.dispatchEvent(drop);
  const dropPreview = drop.defaultPrevented && composer.querySelectorAll('.chair-file').length === 2
    && composer.querySelector('[data-files]').textContent.includes('notes.txt');
  composer.querySelector('.chair-file button').click();
  const removeWorks = composer.querySelectorAll('.chair-file').length === 1
    && !composer.querySelector('[data-files]').textContent.includes('screenshot.png');
  input.value = 'read this'; composer.querySelector('[data-send]').click();
  await new Promise((resolve) => setTimeout(resolve, 100));
  const sent = uploads.length === 1 && uploads[0].url.endsWith('notes.txt') && uploads[0].bytes === file.size
    && posts[0]?.path === '/api/say' && posts[0].payload.body === 'read this'
    && posts[0].payload.chair === chair.instance && posts[0].payload.attachments?.join() === 'file-1'
    && composer.querySelector('[data-files]').hidden;
  input.value = 'plain'; composer.querySelector('[data-send]').click();
  await new Promise((resolve) => setTimeout(resolve, 40));
  const textOnly = posts[1]?.path === '/api/say' && !('attachments' in posts[1].payload);
  // owner room:134766: a refusal shows between Attach and Send, under the box, and never pushes Send off the pane.
  api.post = async () => { throw new Error('refused: ' + 'the room would not take this message '.repeat(8)); };
  input.value = 'refuse me'; composer.querySelector('[data-send]').click();
  await new Promise((resolve) => setTimeout(resolve, 40));
  const box = (el) => el.getBoundingClientRect(), slot = composer.querySelector('.result');
  const r = box(slot), attach = box(composer.querySelector('[data-attachwrap]')), sendBox = box(composer.querySelector('[data-send]'));
  const errorSlot = slot.textContent.startsWith('NOT SENT: refused') && r.left >= attach.right && r.right <= sendBox.left
    && r.top >= box(input).bottom && sendBox.right <= box(composer).right;
  panel.stop(); body.remove(); api.upload = oldUpload; api.post = oldPost; api.get = oldGet; room.state.roster = oldRoster;
  return {pastePreview, dropPreview, removeWorks, fixtureUpload: String(fixtureUpload.id).startsWith('fixture-attachment-'), sent, textOnly, errorSlot};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every(Boolean) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} chair composer attachment pin :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
