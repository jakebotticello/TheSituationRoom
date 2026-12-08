// Escape dismisses one visible cockpit popup in paint order, after local key actions.
// Run with run_page.mjs against a static worktree fixtures page; no live room writes.
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";

const base = process.argv[2], port = process.argv[3] || CDP_PORT;
if (!isFixturesUrl(base)) throw new Error("REFUSED: fixtures URL required");
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl), pending = new Map(), errors = [];
let id = 0, checks = 0, fails = 0;
ws.addEventListener("message", ({data}) => {
  const item = JSON.parse(data);
  if (pending.has(item.id)) {
    const {resolve, reject} = pending.get(item.id); pending.delete(item.id);
    item.error ? reject(new Error(item.error.message)) : resolve(item.result);
  }
  if (item.method === "Runtime.exceptionThrown") errors.push(item.params.exceptionDetails.exception?.description || item.params.exceptionDetails.text);
});
await new Promise((resolve) => ws.addEventListener("open", resolve));
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const next = ++id; pending.set(next, {resolve, reject}); ws.send(JSON.stringify({id: next, method, params}));
});
const ev = async (expression) => {
  const r = await send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
  return r.result.value;
};
const check = (name, ok, got) => { checks++; if (!ok) fails++; console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : " :: " + JSON.stringify(got)}`); };
const escape = async () => {
  await send("Input.dispatchKeyEvent", {type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27});
  await send("Input.dispatchKeyEvent", {type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27});
};
try {
  await send("Runtime.enable");
  await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false});
  await send("Page.navigate", {url: base});
  await ev(`(async () => {
    for (let i = 0; i < 100; i++) {
      if (document.querySelector('.team-card') && document.querySelector('#walk .progress-node')) return;
      await new Promise(r => setTimeout(r, 50));
    }
    throw new Error('Fixture cockpit did not load');
  })()`);
  await ev(`(() => {
    window.popup = (s) => { const el = document.querySelector(s); if (!el) throw new Error('Missing ' + s); return el; };
    window.escAt = (el, options = {}) => el.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true, cancelable: true, ...options}));
    popup('#projectProgress').click(); popup('.team-card').click(); popup('[data-open-build]').click();
    document.activeElement?.blur();
  })()`);
  let state = await ev(`['.progress-modal', '.build-modal', '.agent-modal:not(.room-oc-modal)'].map(s => !popup(s).hidden)`);
  check("three actual modal owners can be open together", state.every(Boolean), state);
  await escape();
  state = await ev(`['.progress-modal', '.build-modal', '.agent-modal:not(.room-oc-modal)'].map(s => !popup(s).hidden)`);
  check("one physical Escape closes z1010 progress only", String(state) === "false,true,true", state);
  // Reopening the earlier agent root must not make it topmost over the later build root.
  await ev(`popup('.team-card').click(); document.activeElement?.blur()`);
  await escape();
  state = await ev(`['.build-modal', '.agent-modal:not(.room-oc-modal)'].map(s => !popup(s).hidden)`);
  check("equal-z roots follow DOM order, not most recently opened", String(state) === "false,true", state);
  await escape();
  check("next Escape closes the remaining agent", await ev(`popup('.agent-modal:not(.room-oc-modal)').hidden`));

  const results = await ev(`(async () => {
    const {room, registerDismissible} = await import('/web/room.js');
    const out = [], check = (name, ok) => out.push({name, ok: !!ok});
    // Real toolbar root, including its normal text input, not the always-visible panel.
    popup('.nav-item[data-go="stream"]').click();
    const menu = popup('#view-stream .menu-trigger'), panel = menu.closest('.panel'), toolbar = panel.querySelector(':scope > .body > .toolbar');
    menu.click(); check('toolbar opens and its actual root is registered', panel.classList.contains('filters-open') && toolbar.hasAttribute('data-dismissible'));
    const text = toolbar.querySelector('input:not([type]), input[type="text"], input[type="search"]') || toolbar.appendChild(document.createElement('input'));
    escAt(text); check('Escape from a plain input closes its pane menu', !panel.classList.contains('filters-open'));
    const holder = document.createElement('div'), probe = document.createElement('div');
    probe.style.cssText = 'position:fixed;z-index:2000;width:50px;height:50px'; holder.appendChild(probe); document.body.appendChild(holder);
    let closed = 0; registerDismissible(probe, () => { closed++; probe.hidden = true; });
    for (const [property, value] of [['display', 'none'], ['visibility', 'hidden']]) {
      holder.style[property] = value; escAt(document.body); check('hidden ancestor via ' + property + ' is skipped', closed === 0); holder.style[property] = '';
    }
    holder.hidden = true; escAt(document.body); check('hidden attribute on ancestor is skipped', closed === 0); holder.hidden = false;
    holder.remove(); escAt(document.body); check('disconnected popup is skipped', closed === 0);
    document.body.appendChild(holder); escAt(document.body, {isComposing: true}); check('IME Escape is preserved', closed === 0);
    const local = document.createElement('input'); probe.appendChild(local);
    local.addEventListener('keydown', e => e.preventDefault()); escAt(local); check('a consumed local Escape does not dismiss a popup', closed === 0);
    const native = document.createElement('select'); probe.appendChild(native); escAt(native); check('native select Escape is preserved', closed === 0);
    const area = document.createElement('textarea'); probe.appendChild(area); escAt(area); check('textarea Escape dismisses the popup', closed === 1); holder.remove();

    // Actual permissions markup is recreated by each team repaint.
    popup('.nav-item[data-go="dashboard"]').click();
    const row = room.state.roster.find(r => r.origin === 'room' && r.chair && document.querySelector('.team-card[data-session="' + r.session_id + '"]'));
    if (!row) throw new Error('No fixture room chair');
    room.state.config = {...room.state.config, permissions: {readonly_shell: 'shell'}, chairs: {[row.chair]: {roles: [], permissions: []}}};
    room.emit('roster', room.state.roster);
    const toggle = () => popup('.team-card[data-session="' + row.session_id + '"] [data-team-perm-open]');
    toggle().click(); const old = popup('.team-row.perm-open .team-perms');
    room.emit('roster', room.state.roster); const perms = popup('.team-row.perm-open .team-perms');
    check('team repaint registers a fresh popup and disconnects the old root', old !== perms && !old.isConnected && perms.hasAttribute('data-dismissible'));
    check('permissions use the row z3 layer rather than their inner z4', getComputedStyle(perms.closest('.team-row')).zIndex === '3' && getComputedStyle(perms).zIndex === '4');
    // A test-only sibling at z3 before the roster row: row DOM order must win.
    const sibling = document.createElement('div'); sibling.style.cssText = 'position:fixed;z-index:3;width:20px;height:20px';
    document.body.prepend(sibling); let siblingClosed = false; registerDismissible(sibling, () => { siblingClosed = true; sibling.hidden = true; });
    escAt(document.body); check('permissions close globally by ancestor z plus DOM order', !siblingClosed && perms.hidden && !perms.closest('.team-row').classList.contains('perm-open'));
    sibling.remove();
    menu.click(); toggle().click(); escAt(document.body);
    check('a toolbar in an inactive view cannot consume the permissions key', panel.classList.contains('filters-open') && !document.querySelector('.team-row.perm-open'));
    popup('.nav-item[data-go="stream"]').click(); escAt(document.body);
    check('the visible toolbar closes on the next key', !panel.classList.contains('filters-open'));

    // Hidden dashboard/folded ancestors must not eat a key for an invisible menu.
    menu.click(); const region = panel.closest('.view');
    region.style.visibility = 'hidden'; escAt(document.body); check('fold-style hidden ancestor leaves menu untouched', panel.classList.contains('filters-open')); region.style.visibility = '';
    popup('.nav-item[data-go="map"]').click(); escAt(document.body);
    check('inactive view menu is skipped', panel.classList.contains('filters-open'));
    const qo = popup('#view-map [data-qo]'); qo.value = 'room'; qo.dispatchEvent(new Event('input', {bubbles: true}));
    const list = popup('#view-map [data-qo-list]'); check('quick-open list is registered when it appears', !list.hidden && list.hasAttribute('data-dismissible'));
    // Diff shell is opened by its owner; it closes from the comment textarea.
    qo.focus(); await new Promise(r => setTimeout(r, 150)); popup('#view-map [data-tab="git"]').click();
    for (let i = 0; i < 40 && !document.querySelector('#view-map [data-diff]'); i++) await new Promise(r => setTimeout(r, 50));
    popup('#view-map [data-diff]').click(); const diff = popup('.projmap-diff');
    escAt(qo); check('quick-open local clear consumes Escape before diff dismissal', qo.value === '' && list.hidden && !diff.hidden);
    const comment = document.createElement('textarea'); diff.querySelector('.projmap-diff-body').appendChild(comment);
    escAt(comment); check('Escape in a diff textarea closes diff', diff.hidden);
    qo.value = 'room'; qo.dispatchEvent(new Event('input', {bubbles: true})); escAt(document.body);
    check('quick-open closes globally with its usual clear callback', qo.value === '' && list.hidden);
    popup('.nav-item[data-go="stream"]').click(); escAt(document.body);
    check('returning to the visible view lets Escape close its menu', !panel.classList.contains('filters-open'));

    // Local directive cancellation must not close an unrelated open modal.
    popup('.nav-item[data-go="dashboard"]').click();
    const edit = popup('[data-dir-start]'); edit.click(); const editor = popup('[data-dir-edit]');
    popup('[data-open-build]').click(); escAt(editor);
    check('directive edit cancel consumes its key before the modal handler', !document.querySelector('[data-dir-edit]') && !popup('.build-modal').hidden);
    escAt(document.body); check('the following key closes Build Board', popup('.build-modal').hidden);
    return out;
  })()`);
  for (const r of results) check(r.name, r.ok);
  check("no page exceptions", errors.length === 0, errors);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("popup_escape", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
