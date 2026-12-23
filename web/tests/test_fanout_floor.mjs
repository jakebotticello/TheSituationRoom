// test_fanout_floor.mjs — P54-50: a "state" refetch no longer re-reads the 1.9 MB phase ledger or the arc-wide permission list.
// The walk panel's /api/phases read and the Desk's /api/approvals/overrules read each wait for a 30 s floor since the last good read and for
// none in flight when the trigger is a "state" event; the "phases" event, an approval append and an arc change stay immediate. Fixtures only.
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
let got;
try {
  await tab.send("Page.navigate", {url: base});
  await evaluate(`(async () => { const {room} = await import('/web/room.js'); for (let i = 0; i < 100 && !(room.state && document.getElementById('walk')); i++) await new Promise((r) => setTimeout(r, 50)); })()`);
  got = await evaluate(`(async () => {
    const {room, api} = await import('/web/room.js');
    const wait = (ms) => new Promise((r) => setTimeout(r, ms));
    await wait(800);                                              // the mount reads (walk and Desk) have finished: the floor is running
    const seen = {phases: 0, overrules: 0}, old = {get: api.get, getPrivate: api.getPrivate};
    api.get = async (path, ...rest) => { if (String(path).startsWith('/api/phases')) seen.phases++; return old.get.call(api, path, ...rest); };
    api.getPrivate = async (path, ...rest) => { if (String(path).startsWith('/api/approvals/overrules')) seen.overrules++; return old.getPrivate.call(api, path, ...rest); };
    const snap = () => ({...seen}), out = {};
    for (let i = 0; i < 8; i++) { room.emit('state', room.state); await wait(30); }
    await wait(300);
    out.stateBurstInFloor = snap();                               // want 0 and 0: both panels read within the last 30 s
    room.emit('phases', {version: 1}); await wait(300);
    out.afterPhasesEvent = snap();                                // want phases +1: the event is not throttled
    room.emit('append', {meta: {event: 'approval_test'}}); await wait(300);
    out.afterApprovalAppend = snap();                             // want overrules +1: an approval event is not throttled
    room.emit('arc', room.arc); await wait(300);
    out.afterArcChange = snap();                                  // want overrules +1 again: an arc change is not throttled
    const base = snap(), realNow = Date.now;
    Date.now = () => realNow() + 31000;                           // the floor has passed
    try {
      for (let i = 0; i < 5; i++) room.emit('state', room.state); // a burst: the first read is in flight for the rest
      await wait(500);
    } finally { Date.now = realNow; }
    out.burstAfterFloor = {phases: seen.phases - base.phases, overrules: seen.overrules - base.overrules};   // want 1 and 1
    api.get = old.get; api.getPrivate = old.getPrivate;
    return out;
  })()`);
} finally {
  await tab.close?.();
}
const d = (a, b) => ({phases: b.phases - a.phases, overrules: b.overrules - a.overrules});
const ok = got.stateBurstInFloor.phases === 0 && got.stateBurstInFloor.overrules === 0
  && d(got.stateBurstInFloor, got.afterPhasesEvent).phases === 1
  && d(got.afterPhasesEvent, got.afterApprovalAppend).overrules === 1
  && d(got.afterApprovalAppend, got.afterArcChange).overrules === 1
  && got.burstAfterFloor.phases === 1 && got.burstAfterFloor.overrules === 1;
console.log(`${ok ? "PASS" : "FAIL"} state events inside the floor read neither the phase ledger nor the permission list; the event paths stay immediate; one read per floor :: ${JSON.stringify(got)}`);
if (!ok) process.exitCode = 1;
