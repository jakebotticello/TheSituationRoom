// test_perm_toggles.mjs — oc#105: a chair's permission toggles render on the Dashboard roster CARDS, not only in the
// Full roster table, and a tick on a card is a tick, never an open of the agent modal.
// Run: node web/tests/test_perm_toggles.mjs [url] [cdp-port]   (headless Chrome first; see web/tools/shot.mjs)
// Records its result on the test board as web.perm_toggles (web/tools/testboard.mjs).
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";
// Every assertion counts DOM ELEMENTS (tsar_Project_Canon §0.1). Fixtures carry no config, so the page's own room.state
// gets one offered permission and one configured chair, as /api/state publishes them (roomconfig; cc9 room:44788).
// 🔴 Aborts unless the URL carries fixtures=1: the tick's POST must land on the fixture, never the live daemon.
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) { console.error("ABORT: not a fixtures URL: " + base); process.exit(2); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let fails = 0, checks = 0;
const check = (name, ok, got) => { console.log(`${ok ? "PASS" : "FAIL"} ${name}${got !== undefined ? " :: " + JSON.stringify(got) : ""}`); checks++; if (!ok) fails++; };

const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl);
let id = 0; const pending = new Map(), errors = [];
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id); msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text); });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
const ev = async (expr) => { const r = await send("Runtime.evaluate", {expression: expr, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
await send("Runtime.enable");
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base});
for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state?.roster?.length))`)) break; await sleep(250); }

try {
  // The chair under test: the first room-origin card on the Dashboard.
  const chair = await ev(`(async () => {
    const {room} = await import('/web/room.js');
    const keys = [...document.querySelectorAll('.team-card')].map((c) => c.dataset.session).filter(Boolean);
    const row = room.state.roster.find((r) => r.origin === 'room' && r.chair && keys.includes(r.session_id));
    if (!row) return null;
    room.state.config = {...(room.state.config || {}),
                         permissions: {readonly_shell: 'read-only shell', edit_skills: 'Edit Skills', git_push: 'Git Push'},
                         launch_permissions: ['edit_skills'], chairs: {[row.chair]: {vendor: row.vendor, roles: [], permissions: []}}};
    room.emit('roster', room.state.roster);
    return {chair: row.chair, session: row.session_id};
  })()`);
  check("a room chair has a Dashboard roster card", !!chair, chair);
  if (chair) {
    await sleep(100);
    const sel = `.team-card[data-session="${chair.session}"] .team-perms input[data-seat-perm="${chair.chair}"][data-perm="readonly_shell"]`;
    const toggle = `.team-card[data-session="${chair.session}"] [data-team-perm-open]`;
    check("the card's Permissions button counts granted of offered", await ev(`document.querySelector('${toggle}')?.textContent.trim()`) === "Permissions 0/3 ▾");
    await ev(`document.querySelector('${toggle}')?.click()`); await sleep(50);
    const hasBox = await ev(`document.querySelectorAll('${sel}').length`) === 1;
    check("the Permissions popover carries the chair's read-only shell box", hasBox);
    check("the card shows the short shell label", await ev(`document.querySelector('${sel}')?.closest('label')?.textContent.trim()`) === "shell");
    // owner room:78132, 88902: the card shows the owner's names, with no "(next spawn)" (that stays in the tooltip and the Full roster).
    const cardLabel = (perm) => ev(`document.querySelector('.team-card[data-session="${chair.session}"] .team-perms input[data-perm="${perm}"]')?.closest('label')?.textContent.trim()`);
    check("the card shows Git Push, not gpush", await cardLabel("git_push") === "Git Push", await cardLabel("git_push"));
    check("the card shows Edit Skills with no suffix", await cardLabel("edit_skills") === "Edit Skills", await cardLabel("edit_skills"));
    check("the box shows the granted value (not granted)", await ev(`document.querySelector('${sel}')?.checked`) === false);
    check("the box is visible, not clipped to nothing", await ev(`(() => { const b = document.querySelector('${sel}')?.getBoundingClientRect(); return !!b && b.width > 0 && b.height > 0; })()`));
    // Space on the box: the card's keydown must not open the modal.
    await ev(`document.querySelector('${sel}')?.dispatchEvent(new KeyboardEvent('keydown', {key: ' ', bubbles: true}))`);
    // A click on the box: it POSTs (the fixture refuses /api/seat by name) and never opens the agent modal.
    await ev(`document.querySelector('${sel}')?.click()`);
    await sleep(900);
    // Needs the box: with no box nothing was pressed, and "no modal" would pass for nothing.
    check("a tick never opens the agent modal", hasBox && await ev(`(() => { const m = document.querySelector('.agent-modal'); return !m || m.hidden; })()`));
    const note = await ev(`document.querySelector('.team-card[data-session="${chair.session}"] .team-perm-result')?.textContent || ''`);
    check("the card shows the room's answer to the tick", note.includes(`Permission readonly_shell for ${chair.chair}`), note);
    // Exercise the same click path with two controlled room replies. No request reaches the daemon.
    const receipts = await ev(`(async () => {
      const {api, room} = await import('/web/room.js');
      const post = api.post, refetch = room.refetchState;
      const name = ${JSON.stringify(chair.chair)}, selector = ${JSON.stringify(sel)};
      let enabled = false, reply;
      const tick = async (answer) => {
        reply = answer;
        document.querySelector(selector).click();
        for (let i = 0; i < 20; i++) {
          await new Promise((resolve) => setTimeout(resolve, 20));
          const note = document.querySelector('.team-perm-result');
          if (note && note.textContent.includes(answer.event || 'no seat_permission event'))
            return {text: note.textContent, tone: note.className, checked: document.querySelector(selector)?.checked};
        }
        const note = document.querySelector('.team-perm-result');
        return {text: note?.textContent || '', tone: note?.className || '', checked: document.querySelector(selector)?.checked};
      };
      try {
        api.post = async (_path, body) => { enabled = body.enabled; return reply; };
        room.refetchState = async () => { room.state.config.chairs[name].permissions = enabled ? ['readonly_shell'] : []; };
        return [await tick({seat: name, event: 'room:9001'}), await tick({seat: name})];
      } finally { api.post = post; room.refetchState = refetch; }
    })()`);
    // owner room:78632: a recorded tick paints no line; the checked box is the proof.
    check("an event-backed tick leaves no note and the box ticked",
          receipts[0].checked === true && receipts[0].text === '' && receipts[0].tone === '', receipts[0]);
    check("a tick without an event cannot claim success",
          receipts[1].checked === false && receipts[1].tone.includes('bad') && receipts[1].text.includes('no seat_permission event'), receipts[1]);
    // The Full roster view mounts on first open; it must still carry the box from the one shared permBoxes.
    await ev(`(async () => { document.querySelector('.nav-item[data-go="roster"]').click();
      const {room} = await import('/web/room.js'); room.emit('roster', room.state.roster); })()`);
    await sleep(300);
    check("the Full roster table still carries it (one shared permBoxes)",
          await ev(`document.querySelectorAll('.view[data-view="roster"] tbody input[data-seat-perm="${chair.chair}"][data-perm="readonly_shell"]').length`) === 1);
    check("the Full roster keeps the full label",
          await ev(`document.querySelector('.view[data-view="roster"] tbody input[data-seat-perm="${chair.chair}"][data-perm="readonly_shell"]')?.closest('label')?.textContent.trim()`) === "read-only shell");
    check("the Full roster keeps the next-spawn suffix",
          await ev(`document.querySelector('.view[data-view="roster"] tbody input[data-seat-perm="${chair.chair}"][data-perm="edit_skills"]')?.closest('label')?.textContent.trim()`) === "Edit Skills (next spawn)");
  }
  check("no page exceptions", !errors.length, errors);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`);
  ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("perm_toggles", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
