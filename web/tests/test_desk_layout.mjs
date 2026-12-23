// test_desk_layout.mjs v1.1 — Grouped Desk drafts and the Desk-only permission reading/keyboard order.
import {openTab} from "../tools/cdp.mjs";
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1";
const port = Number(process.argv[3] || CDP_PORT);
if (!/[?&]fixtures=1\b/.test(base) || port === 9222) throw new Error("Fixture URL and test Chrome port required");
const tab = await openTab(port);
const evaluate = async (expression) => {
  const out = await tab.send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
  if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
  return out.result.value;
};
const until = async (expression) => {
  const deadline = performance.now() + 5000;
  do {
    if (await evaluate(expression)) return;
    await new Promise((resolve) => setTimeout(resolve, 50));
  } while (performance.now() < deadline);
  throw new Error(`Timed out: ${expression}`);
};
const key = async (name, code) => {
  await tab.send("Input.dispatchKeyEvent", {type: "keyDown", key: name, code: name, windowsVirtualKeyCode: code, ...(name === "Enter" ? {text: "\r"} : {})});
  await tab.send("Input.dispatchKeyEvent", {type: "keyUp", key: name, code: name, windowsVirtualKeyCode: code});
};
const results = {};
try {
  await tab.send("Page.navigate", {url: base});
  await until("(async () => { const {room} = await import('/web/room.js'); return Boolean(room.state && document.querySelector('#view-desk .desk-panel')); })()");
  Object.assign(results, await evaluate(`(async () => {
    const {room, api} = await import('/web/room.js');
    const drafts = await import('/web/panels/drafts.js');
    const {mountAction} = await import('/web/panels/approval-overrule.js');
    room.setArc('HARNESS_tsar'); document.querySelector('[data-go="desk"]').click();
    const body = document.querySelector('#view-desk .desk-panel'), arc = room.arc;
    const old = {get: api.get, getPrivate: api.getPrivate, post: api.post};
    const make = (id, age, tags) => ({id, ask: id, arc, file: id + '.md', from: 'desk',
      written_at: new Date().toISOString(), age_s: age,
      items: tags.map(tag => ({tag, text: 'A long question with an inline command: ' + String.fromCharCode(96) + 'git status' + String.fromCharCode(96) + ' and enough words to wrap comfortably in a compact reading column.', state: 'open'}))});
    const asks = [make('room:layout-fail', 5, ['D1']), make('room:layout-group', 50, ['D1', 'A1'])];
    const draftKeys = asks.flatMap(a => a.items.map(it => drafts.deskKey(arc, a.ask, it.tag)));
    draftKeys.forEach(k => drafts.put(k, null));
    const posts = [], row = {approval: 'room:layout-permission', chair: 'engi', state: 'denied', available: true, call_sha256: 'a'.repeat(64)};
    const preview = {...row, call: {tool: 'Edit', path: 'notes/demo.md', change: 'Change the sample caption'}};
    api.getPrivate = async path => path.startsWith('/api/approvals/overrules') ? {approvals: [row], answered: [], due: 1} : old.getPrivate(path);
    api.post = async (path, payload) => {
      posts.push({path, payload});
      if (path === '/api/approvals/preview') return preview;
      if (path !== '/api/desk/answer') throw new Error('Unexpected test POST');
      if (payload.ask === 'room:layout-fail') throw new Error('sample send failure');
      return {answered: payload.answers.map((_, i) => 'room:' + (i + 1)), filename: null};
    };
    room.emit('desk', asks); room.emit('append', {meta: {event: 'approval_test'}});
    const group = body.querySelector('[data-ask="room:layout-group"]'), items = [...group.querySelectorAll('.item')];
    const out = {
      oneCardPerAsk: body.querySelectorAll('.desk-list > .ask').length === 2 && group.querySelectorAll('.head').length === 1 && items.length === 2,
      oldestFirst: body.querySelector('.desk-list > .ask') === group,
      itemKeysUnchanged: items.every((it, i) => it.dataset.k === drafts.deskKey(arc, asks[1].ask, asks[1].items[i].tag)),
      labelledFields: items.every(it => it.querySelector('[data-text]').labels[0].textContent.startsWith('Reply') && it.querySelector('[data-disp]').labels[0].textContent.startsWith('Disposition')),
      actionLabel: items[1].querySelector('[data-check]').labels[0].textContent.trim() === 'Mark done',
      commandRendering: Boolean(items[0].querySelector('.q code')),
    };
    const type = (box, text) => { box.value = text; box.dispatchEvent(new Event('input', {bubbles: true})); };
    type(items[0].querySelector('[data-text]'), 'first independent reply');
    type(items[1].querySelector('[data-text]'), 'second independent reply');
    const failed = body.querySelector('[data-ask="room:layout-fail"] [data-text]');
    type(failed, 'keep this failed reply');
    const disp = failed.closest('.item').querySelector('[data-disp]');
    disp.value = 'deferred'; disp.dispatchEvent(new Event('change', {bubbles: true}));
    failed.focus(); failed.setSelectionRange(2, 8); room.emit('desk', asks);
    out.updatePreservesFocusedDraft = document.activeElement === failed && failed.selectionStart === 2 && failed.selectionEnd === 8;
    out.independentDrafts = draftKeys.map(k => drafts.get(k)?.text).join('|') === 'keep this failed reply|first independent reply|second independent reply';
    document.activeElement.blur();
    const defaultHost = document.createElement('section'); document.body.append(defaultHost);
    mountAction(defaultHost, row, {api});
    globalThis.deskLayoutRig = {room, api, old, drafts, asks, body, draftKeys, posts, defaultHost};
    return out;
  })()`));
  await until("Boolean(document.querySelector('#view-desk [data-overrule-preview]'))");
  await evaluate("deskLayoutRig.body.querySelector('[data-send]').click()");
  await until("deskLayoutRig.body.querySelector('.desk-feedback').textContent.includes('NOT SENT')");
  Object.assign(results, await evaluate(`(() => {
    const {body, drafts, draftKeys, posts, room, asks} = deskLayoutRig;
    room.emit('desk', asks);
    const failed = body.querySelector('[data-ask="room:layout-fail"]');
    return {
      partialSendKeepsFailedDraft: drafts.get(draftKeys[0])?.text === 'keep this failed reply' && drafts.get(draftKeys[0])?.disp === 'deferred'
        && failed.querySelector('[data-text]').value === 'keep this failed reply' && failed.querySelector('[data-disp]').value === 'deferred',
      confirmedDraftsCleared: draftKeys.slice(1).every(k => drafts.get(k) === null),
      groupedPostUnchanged: JSON.stringify(posts.find(p => p.payload.ask === 'room:layout-group')?.payload.answers) === JSON.stringify([
        {tag: 'D1', disposition: 'done', text: 'first independent reply'}, {tag: 'A1', disposition: 'done', text: 'second independent reply'}]),
      partialFeedbackNamesAsk: body.querySelector('.desk-feedback').textContent.includes('room:layout-fail.md'),
    };
  })()`));

  await evaluate("deskLayoutRig.body.querySelector('[data-overrule-preview]').focus()");
  await key("Enter", 13);
  await until("deskLayoutRig.posts.some(p => p.path === '/api/approvals/preview') && deskLayoutRig.body.querySelector('.approval-call')?.textContent.includes('notes/demo.md') && !deskLayoutRig.body.querySelector('.approval-call').hidden");
  results.keyboardPreviewCompleted = true;
  await until("document.activeElement === deskLayoutRig.body.querySelector('.approval-call') && !document.activeElement.hidden");
  Object.assign(results, await evaluate(`(() => {
    const call = deskLayoutRig.body.querySelector('.approval-call'), controls = deskLayoutRig.body.querySelector('.approval-controls');
    return {deskCallFocused: document.activeElement === call && call.tabIndex === 0,
      deskCallBeforeControls: Boolean(call.compareDocumentPosition(controls) & Node.DOCUMENT_POSITION_FOLLOWING),
      replyStartsGated: controls.querySelector('[data-overrule-reply]').disabled};
  })()`));
  await key("Tab", 9);
  results.tabToDismissAfterCall = await evaluate("Boolean(document.activeElement?.matches('[data-dismiss]'))");
  await key("Tab", 9);
  results.tabToOverrule = await evaluate("Boolean(document.activeElement?.matches('[data-overrule-issue]'))");
  await key("Tab", 9);
  results.tabToReplyInput = await evaluate("Boolean(document.activeElement?.matches('[data-overrule-word]'))");
  await tab.send("Input.insertText", {text: "chimichanga"});
  await key("Tab", 9);
  results.tabToEnabledReply = await evaluate("Boolean(document.activeElement?.matches('[data-overrule-reply]') && !document.activeElement.disabled)");
  await evaluate("deskLayoutRig.defaultHost.querySelector('[data-overrule-preview]').click()");
  await until("Boolean(deskLayoutRig.defaultHost.querySelector('[data-overrule-issue]'))");
  Object.assign(results, await evaluate(`(() => {
    const {defaultHost} = deskLayoutRig, controls = defaultHost.querySelector('.approval-controls'), call = defaultHost.querySelector('pre');
    return {defaultMountOrderUnchanged: Boolean(controls.compareDocumentPosition(call) & Node.DOCUMENT_POSITION_FOLLOWING),
      defaultMountDoesNotFocusCall: call.tabIndex === -1 && document.activeElement !== call};
  })()`));

  for (const width of [430, 1440]) {
    await tab.send("Emulation.setDeviceMetricsOverride", {width, height: 1000, deviceScaleFactor: 1, mobile: false});
    await evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))");
    results[`fitsAt${width}`] = await evaluate(`(() => {
      const body = deskLayoutRig.body, reading = body.querySelector('.desk-reading'), scroll = body.querySelector('.desk-stage > .scroll');
      const fields = [...body.querySelectorAll('input, select, button')].filter(el => el.getClientRects().length);
      const style = getComputedStyle(scroll), available = scroll.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
      return Math.abs(reading.getBoundingClientRect().width - available) <= 1 && scroll.scrollWidth <= scroll.clientWidth + 1
        && fields.every(el => el.getBoundingClientRect().right <= body.getBoundingClientRect().right + 1);
    })()`);
  }
  Object.assign(results, await evaluate(`(async () => {
    const {api, old, body} = deskLayoutRig;
    const item = tag => ({tag, text: tag + ' closed question', answer: {by: 'jake', disposition: 'done', text: 'a recorded answer', ts: new Date().toISOString()}});
    const rows = [['one', 'D1'], ['one', 'A1'], ['two', 'D1'], ['one', 'D2']].map(([ask, tag]) => ({ask, arc: 'HARNESS_tsar', from: 'desk', file: ask + '.md', written_at: new Date().toISOString(), item: item(tag)}));
    api.get = async path => path.startsWith('/api/desk/answered') ? {total: 4, answered: rows} : old.get(path);
    body.querySelector('[data-view="answered"]').click();
    await new Promise(resolve => setTimeout(resolve, 50));
    const list = body.querySelector('.desk-list');
    return {answeredAdjacentOnly: [...list.querySelectorAll('.ask')].map(el => el.dataset.ask).join('|') === 'one|two|one'
      && [...list.querySelectorAll('.item .tag')].map(el => el.textContent).join('|') === 'D1|A1|D1|D2',
      answeredReadOnly: !list.querySelector('input, select, button') && body.querySelector('[data-send]').hidden};
  })()`));
  if (tab.errors.length) results.noBrowserErrors = false;
  for (const [name, ok] of Object.entries(results)) console.log(`${ok ? "PASS" : "FAIL"} ${name}`);
  if (tab.errors.length) console.error(tab.errors.join("\n"));
  process.exitCode = Object.values(results).every(Boolean) && !tab.errors.length ? 0 : 1;
} finally {
  await evaluate(`(() => {
    const rig = globalThis.deskLayoutRig; if (!rig) return;
    Object.assign(rig.api, rig.old); rig.draftKeys.forEach(k => rig.drafts.put(k, null)); rig.defaultHost.remove();
    delete globalThis.deskLayoutRig;
  })()`).catch(() => {});
  await tab.close();
}
