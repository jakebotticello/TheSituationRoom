// OC pane continuity (oc#41 web half, cxu#71): the OC pane pages the owner's Conversation from GET /api/conversation, so
// history survives a new occupant AND reaches back past the old 2000-event window; "load older" pages further; a route
// that refuses falls back to the stream walk and says so. Only the exact inbox wake is hidden; replies tint by generation.
// Run against a STATIC server of the tree, never the live daemon:
//   python <worktree>/web/tests/serve.py 8799 --bind 127.0.0.1 --directory <worktree>
//   node web/tests/test_oc_continuity.mjs http://127.0.0.1:8799/web/index.html?fixtures=1 <cdp port>
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: OC continuity test requires fixtures=1");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let nextId = 0; const pending = new Map(), logs = [];
ws.addEventListener("message", (message) => {
  const item = JSON.parse(message.data);
  if (item.id && pending.has(item.id)) {
    const {resolve, reject} = pending.get(item.id); pending.delete(item.id);
    item.error ? reject(new Error(item.error.message)) : resolve(item.result);
  }
  if (item.method === "Runtime.exceptionThrown") logs.push(item.params.exceptionDetails.exception?.description || item.params.exceptionDetails.text);
});
await new Promise((resolve) => ws.addEventListener("open", resolve));
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++nextId; pending.set(id, {resolve, reject}); ws.send(JSON.stringify({id, method, params}));
});
await send("Runtime.enable");
await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
await send("Page.navigate", {url: base}); await sleep(2500);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const {room, api} = await import('/web/room.js');
  const chair = await import('/web/panels/chair.js');
  const originalGet = api.get, originalRoster = room.state.roster, originalCursor = room.state.cursor, arc = room.arc || 'HARNESS_tsar';
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const wake = '#room: 3 new, below. (Nothing below? Call mcp__room__inbox.)';
  const old = {arc, chair: 'oc', instance: 'oc', session_id: 'old-oc-session', generation: 18, role: 'OC', seat: 'OC', declared: true, origin: 'room'};
  const next = {...old, session_id: 'new-oc-session', generation: 19};
  const other = {...old, arc: 'OTHER_PROJECT', chair: 'oc_b', instance: 'oc_b', session_id: 'other-oc-session'};
  const arcBound = chair.bindCenter([old, other], arc, {arc: other.arc, chair: other.chair});
  const foreignPinIgnored = arcBound.key === old.session_id && arcBound.candidates.length === 1
    && arcBound.candidates[0].arc === arc;
  const ev = (seq, from, to, body, generation) => ({id: 'room:' + seq, seq, arc, from, to: [to], body, meta: generation ? {generation} : {}, ts: '2026-09-25T12:00:00Z'});
  // The room is 9000 events in: anything at seq < 7000 is outside the old 2000-event stream window.
  room.state.cursor = 9000;
  const ancient = ev(7, 'jake', 'oc', 'Standing order from last night');
  const page1 = [ev(8990, 'jake', 'oc', 'Before the handoff'), ev(8991, 'oc', 'jake', 'Still here after handoff', 18), ev(8995, 'oc', 'jake', 'New occupant reply', 19)];
  const identity = {arc, seat: 'OC', chair: 'oc'};
  const calls = [];
  let refuse = false;
  api.get = async (path) => {
    if (path.startsWith('/api/conversation?')) {
      const q = new URL(path, location.origin).searchParams; calls.push(q.get('before') || '');
      if (refuse) throw new Error('seat OC resolves to [] in room.toml, not exactly one chair');
      if (!q.get('before')) return {identity, events: page1, older_before: 'room:8990', more: true};
      if (q.get('before') === 'room:8990') return {identity, events: [ancient], older_before: null, more: false};
      throw new Error('unexpected before ' + q.get('before'));
    }
    if (path.startsWith('/api/stream?arc=')) return {events: [ev(8996, 'jake', 'oc', 'From the stream walk')], more: false};
    if (path.startsWith('/api/chair/')) throw new Error('fixture transcript unavailable');
    if (path.startsWith('/api/stream?from=')) return {events: [
      {id: 'room:8993', seq: 8993, arc, from: 'oc', to: ['room'], body: wake, kind: 'system', ts: '2026-09-25T12:00:03Z'},
      {id: 'room:8994', seq: 8994, arc, from: 'oc', to: ['room'], body: 'Working on the build', kind: 'say', ts: '2026-09-25T12:00:04Z'}]};
    return originalGet(path);
  };
  room.state.roster = [old];
  const body = document.createElement('div'); document.body.appendChild(body);
  const panel = chair.mount(body, {chair: old.session_id, events: 'oc', split: true});
  const conv = () => body.querySelector('[data-conversation]');
  const ids = () => [...conv().querySelectorAll('[data-id]')].map((n) => n.dataset.id);
  panel.setChair(old.session_id, 'oc');
  await wait(200);
  const before = conv().textContent;
  const oldVisible = before.includes('Before the handoff') && before.includes('Still here after handoff') && !before.includes('From the stream walk');
  room.state.roster = [next]; panel.setChair(next.session_id, 'oc');
  await wait(200);
  const after = conv().textContent;
  const survives = after.includes('Before the handoff') && after.includes('Still here after handoff');
  const ancientHiddenUntilAsked = !after.includes('Standing order from last night') && !!conv().querySelector('[data-load-older]');
  conv().querySelector('[data-load-older]').click();
  await wait(200);
  const olderPaged = ids()[0] === 'room:7' && conv().textContent.includes('Standing order from last night')
    && ancient.seq < room.state.cursor - 2000 && !conv().querySelector('[data-load-older]') && ids().length === 4;
  const pagedRight = calls.at(-1) === 'room:8990' && calls.slice(0, -1).length >= 2 && calls.slice(0, -1).every((c) => c === '');
  // A route that refuses: the stream walk shows what it can, and the pane says why it shows less.
  refuse = true; room.state.roster = [old]; panel.setChair(old.session_id, 'oc');
  await wait(200);
  const fallbackLoud = conv().textContent.includes('From the stream walk') && conv().textContent.includes('older history unavailable')
    && !conv().querySelector('[data-load-older]');
  refuse = false; room.state.roster = [next]; panel.setChair(next.session_id, 'oc');
  await wait(200);
  const activity = body.querySelector('[data-activity]').textContent;
  const wakeFiltered = !activity.includes(wake) && activity.includes('Working on the build')
    && chair.isRoomInboxWake(wake) && !chair.isRoomInboxWake(wake + ' Extra')
    && !chair.isRoomInboxWake(wake + ' ROOM: 1 say waiting from jake: [room:1 say from jake] The owner says hello')
    && chair.renderLine({type: 'user', text: wake}).length === 0
    && chair.renderLine({type: 'user', text: wake + ' ROOM: 1 say waiting from jake: [room:1 say from jake] The owner says hello'}).length === 1
    && chair.renderLine({type: 'user', text: wake + ' Extra'}).length === 1;
  const bubble = (id) => conv().querySelector('[data-id="' + id + '"]');
  const tintChanges = chair.generationClass(19) === 'gen-a'
    && chair.generationClass(20) === 'gen-b'
    && bubble('room:8991').classList.contains(chair.generationClass(18))
    && bubble('room:8995').classList.contains(chair.generationClass(19))
    && getComputedStyle(bubble('room:8991')).backgroundColor !== getComputedStyle(bubble('room:8995')).backgroundColor
    && getComputedStyle(bubble('room:8990')).backgroundColor !== getComputedStyle(bubble('room:8991')).backgroundColor;
  // Hold A's response until after B paints: a late request must not overwrite the selected arc.
  const arcA = arc, arcB = other.arc, savedArc = room.arc;
  let releaseA, aRequested = false;
  const delayedA = new Promise((resolve) => { releaseA = resolve; });
  api.get = async (path) => {
    if (path.startsWith('/api/conversation?')) {
      const requested = new URL(path, location.origin).searchParams.get('arc');
      if (requested === arcA) { aRequested = true; return delayedA; }
      return {identity: {arc: arcB, chair: other.chair},
        events: [{...ev(8997, 'jake', other.chair, 'Only B history'), arc: arcB}], more: false};
    }
    if (path.startsWith('/api/chair/')) throw new Error('fixture transcript unavailable');
    if (path.startsWith('/api/stream?from=')) return {events: []};
    return originalGet(path);
  };
  room.arc = arcA; room.state.roster = [old, other];
  const switchedBody = document.createElement('div'); document.body.appendChild(switchedBody);
  const switched = chair.mount(switchedBody, {events: 'oc', bind: () => chair.bindCenter(room.state.roster, room.arc, null)});
  switched.rebind();
  await wait(50);
  room.arc = arcB; switched.rebind();
  await wait(100);
  releaseA({identity: {arc: arcA, chair: old.chair}, events: [ev(8998, 'jake', old.chair, 'Late A history')], more: false});
  await wait(100);
  const bConversation = switchedBody.querySelector('[data-conversation]').textContent;
  const switchedHistory = aRequested && bConversation.includes('Only B history') && !bConversation.includes('Late A history');
  room.state.roster = [old]; switched.rebind();
  const bWithoutOc = switchedBody.querySelector('[data-conversation]').textContent.includes('No OC seated on ' + arcB);
  // G93 (owner 881182): the Steward window says Stew isn't seated on both empty paths; the ordinary room's text stayed above.
  const stewBody = document.createElement('div'); document.body.appendChild(stewBody);
  const stewPanel = chair.mount(stewBody, {events: 'oc', bind: () => chair.bindCenter(room.state.roster, room.arc, null), steward: () => true, ocLabel: () => 'Stew'});
  const stewText = () => stewBody.querySelector('[data-conversation]').textContent;
  room.arc = arcB; room.state.roster = [old]; stewPanel.rebind();
  await wait(100);
  const stewNoRow = stewText().includes("Stew isn't seated") && stewText().includes('Restart the Steward') && !stewText().includes('No OC seated');
  api.get = async (path) => path.startsWith('/api/conversation?') ? {identity: {arc: arcA, chair: null}, events: [], more: false} : originalGet(path);
  room.arc = arcA; room.state.roster = [old]; stewPanel.rebind();
  await wait(100);
  const stewNoHolder = stewText().includes("Stew isn't seated") && !stewText().includes('No OC seated');
  // G99 (P37-28b): in the Steward room the owner seat's row holds STEW, not OC. A declared STEW row binds the centre, shows its
  // conversation and enables the composer; a row with STEW only in roles binds too; an ordinary non-owner row still does not.
  const stew = {...old, chair: 'stew', instance: 'stew', session_id: 'stew-session', role: 'STEW', seat: 'STEW', roles: ['STEW']};
  const stewIdentity = {arc: arcA, chair: 'stew'};
  api.get = async (path) => path.startsWith('/api/conversation?')
    ? {identity: stewIdentity, events: [ev(8999, 'jake', 'stew', 'Hello Stew'), ev(9000, 'stew', 'jake', 'Back at you')], more: false} : originalGet(path);
  room.arc = arcA; room.state.roster = [stew]; stewPanel.rebind();
  await wait(150);
  const stewBound = chair.bindCenter([stew], arcA, null).key === 'stew-session'
    && chair.bindCenter([{...stew, role: undefined, seat: undefined}], arcA, null).key === 'stew-session'
    && chair.bindCenter([{...old, role: 'ENG', seat: 'ENG', roles: ['ENG']}], arcA, null).key === '';
  const stewConversation = stewText().includes('Hello Stew') && stewText().includes('Back at you') && !stewText().includes("isn't seated");
  const stewComposer = !stewBody.querySelector('[data-msg]').disabled && !stewBody.querySelector('[data-send]').disabled;
  stewPanel.stop(); stewBody.remove();
  // P37-24: the OC pane's popout link follows the bound OC and opens split, and the popout composer posts the same /api/say as the pane.
  const hrefs = [], posts = [], origPost = api.post;
  const popBody = document.createElement('div'); document.body.appendChild(popBody);
  room.arc = arcA; room.state.roster = [];
  const popPanel = chair.mount(popBody, {events: 'oc', bind: () => chair.bindCenter(room.state.roster, room.arc, null), onPop: (h) => hrefs.push(h)});
  const emptyHref = popPanel.popHref();
  room.state.roster = [old]; popPanel.rebind(); await wait(50);
  const boundHref = hrefs.at(-1) || '';
  room.state.roster = [next]; popPanel.rebind(); await wait(50);
  const plainBody = document.createElement('div'); document.body.appendChild(plainBody);
  const plainPanel = chair.mount(plainBody, {chair: 'tile-session'});
  const popFollows = !emptyHref.includes('split=1') && boundHref.includes('chair=old-oc-session') && boundHref.includes('split=1') && boundHref.includes('label=oc')
    && (hrefs.at(-1) || '').includes('chair=new-oc-session') && /split=1/.test(hrefs.at(-1) || '');
  const plainStaysUnsplit = plainPanel.popHref().includes('chair=tile-session') && !plainPanel.popHref().includes('split');
  api.post = async (path, body) => { posts.push([path, body]); return {kind: 'say', seq: 1, to: ['oc']}; };
  popBody.querySelector('[data-msg]').value = 'hello oc'; popBody.querySelector('[data-send]').click(); await wait(150);
  api.post = origPost;
  const composerPosts = posts.length === 1 && posts[0][0] === '/api/say' && posts[0][1].chair === 'oc' && posts[0][1].body === 'hello oc';
  popPanel.stop(); plainPanel.stop(); popBody.remove(); plainBody.remove();
  // The centre tabs read the live orchestrator link, and the Huddle tab's own URL is not overwritten.
  const huddlePanel = await import('/web/panels/huddle.js');
  const header = document.createElement('header'), popA = document.createElement('a'), tabBody = document.createElement('div');
  popA.className = 'pop'; popA.setAttribute('href', '/web/chair.html?chair='); header.appendChild(popA); document.body.append(header, tabBody);
  huddlePanel.centerTabs(tabBody, header, {});
  popA.dataset.popOrchestrator = '/web/chair.html?chair=k1&split=1';
  header.querySelector('[data-center-tab="huddle"]').click(); await wait(50);
  const onHuddle = popA.getAttribute('href').startsWith('/web/huddle.html') && popA.dataset.popTab === 'huddle';
  header.querySelector('[data-center-tab="orchestrator"]').click(); await wait(50);
  const tabsLive = onHuddle && popA.getAttribute('href') === '/web/chair.html?chair=k1&split=1';
  header.remove(); tabBody.remove();
  const centreAnchor = document.querySelector('[data-panel="center"] a.pop');
  const centreCurrent = !!centreAnchor && centreAnchor.dataset.popOrchestrator === centreAnchor.getAttribute('href');
  switched.stop(); switchedBody.remove(); room.arc = savedArc;
  panel.stop(); body.remove(); api.get = originalGet; room.state.roster = originalRoster; room.state.cursor = originalCursor;
  return {foreignPinIgnored, oldVisible, survives, ancientHiddenUntilAsked, olderPaged, pagedRight, fallbackLoud, wakeFiltered, tintChanges, switchedHistory, bWithoutOc, stewNoRow, stewNoHolder, stewBound, stewConversation, stewComposer, popFollows, plainStaysUnsplit, composerPosts, tabsLive, centreCurrent};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every(Boolean) && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} OC conversation paging, handoff, fallback, wake filter, generation tint :: ${JSON.stringify(got)}`);
if (logs.length) console.error(logs.join("\n"));
process.exitCode = ok ? 0 : 1;
