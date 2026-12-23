// P36-26 landing B: the Push Broker column's log (panels/pushbroker.js). Node, no browser: the module is pure over the GET /api/steward/pushlog answer.
import assert from "node:assert/strict";
import test from "node:test";
import {PATH, STATUS_PATH, ago, clock, remaining, logHtml, controlHtml, countdowns, init, initControl, STALE_S, ctlSample, ctlAnyLive, openable, controlRoomsHtml, decideStep, armedValid, decideNote, DECIDE_PATH, localRow, deskReceipt, DWELL_MS, extendStep, extendNote, EXTEND_PATH, EXTEND_UNCONFIRMED} from "../panels/pushbroker.js";

const NOW = Date.parse("2026-11-24T12:00:00Z"), at = (minutesAgo) => NOW / 1000 - minutesAgo * 60;
const row = (room, n, extra = {}) => ({id: `room:${n}`, ts: "2026-11-24T11:00:00Z", event: "push_broker", chair: "dsk", destination: "o/r", commit_oid: "abcdef0123456789",
  ref: "refs/heads/main", status: "accepted", attempt_id: "8bf4df6b", room, sampled_at: at(3), ...extra});
const view = (data, error = "") => ({data, error});

test("the path is the cache-only push log GET, and ago reads epoch seconds", () => {
  assert.equal(PATH, "/api/steward/pushlog");
  assert.deepEqual([ago(at(0.5), NOW), ago(at(5), NOW), ago(at(180), NOW), ago(at(60 * 72), NOW), ago(undefined, NOW), ago("x", NOW)], ["30s", "5m", "3h", "3d", "", ""]);
});

test("a failed or absent read says why and draws no log; it never reads as no pushes", () => {
  const failed = logHtml(view(null, "HTTP 503"));
  assert.match(failed, /Push Broker<\/span><p class="pb-unavailable">Unavailable: HTTP 503<\/p>/);
  assert.doesNotMatch(failed, /pb-row|No pushes/);
  assert.match(logHtml(view(null)), /Unavailable: reading the Steward&#39;s cache/);
});

test("no room sampled is not 'no pushes': it says nothing is known", () => {
  const html = logHtml(view({rows: [], cut: 0, limit: 100, rooms: []}), NOW);
  assert.match(html, /class="pb-empty">No room has been sampled yet, so nothing is known about pushes\./);
  assert.doesNotMatch(html, /No pushes in the rooms/);
});

test("a valid empty room is listed with its own as-of time and the column stays", () => {
  const html = logHtml(view({rows: [], cut: 0, limit: 100, rooms: [{room: "demo", sampled_at: at(7), rows: 0, more: 0}]}), NOW);
  assert.match(html, /data-room="demo"><b>demo<\/b> <span>as of 7m ago · no pushes in this sample<\/span>/);
  assert.match(html, /class="pb-empty">No pushes in the rooms' samples\./);
});

test("rows show time, room, status, chair, destination, ref and the 12-character commit, in the order the server gave them", () => {
  const data = {rows: [row("jade", 9, {status: "refused", reason: "no grant"}), row("demo", 4)], cut: 0, limit: 100,
    rooms: [{room: "demo", sampled_at: at(3), rows: 1, more: 0}, {room: "jade", sampled_at: at(3), rows: 1, more: 0}]};
  const html = logHtml(view(data), NOW);
  assert.ok(html.indexOf('data-id="room:9"') < html.indexOf('data-id="room:4"'));            // never re-sorted by the page
  assert.match(html, /data-room="jade" data-id="room:9">[^]*<b class="pb-room-name">jade<\/b> <span class="pb-status pb-refused">refused<\/span>/);
  assert.match(html, /dsk · o\/r · refs\/heads\/main · abcdef012345<\/span> <em class="pb-reason">no grant<\/em>/);
  assert.doesNotMatch(html, /abcdef0123456789/);
});

test("a producer-shaped push_refused row has no status field and reads refused; a row with neither says unreported", () => {
  const refused = {id: "room:7", ts: "2026-11-24T11:00:00Z", event: "push_refused", chair: "dsk", destination: "o/r", commit_oid: "abcdef012345", reason: "no grant", room: "jade", sampled_at: at(3)};
  const bare = {...refused, id: "room:8", event: "other"};
  const rooms = [{room: "jade", sampled_at: at(3), rows: 2, more: 0}];
  const html = logHtml(view({rows: [refused, bare], cut: 0, limit: 100, rooms}), NOW);
  assert.match(html, /data-id="room:7">[^]*<span class="pb-status pb-refused">refused<\/span>[^]*<em class="pb-reason">no grant<\/em>/);
  assert.match(html, /data-id="room:8">[^]*<span class="pb-status pb-unreported">unreported<\/span>/);
  assert.doesNotMatch(html, /undefined/);
  assert.doesNotMatch(html, /denied/);                                      // never an owner decision the event does not name
});

test("each room's older rows and the merged cut are said, with the limit", () => {
  const data = {rows: [row("demo", 1)], cut: 2, limit: 100, rooms: [{room: "demo", sampled_at: at(3), rows: 1, more: 6}]};
  const html = logHtml(view(data), NOW);
  assert.match(html, /1 row sampled · \+6 older not shown/);
  assert.match(html, /class="pb-cut">2 older rows cut at the log limit of 100\./);
  assert.doesNotMatch(logHtml(view({...data, cut: 0}), NOW), /pb-cut/);
  assert.match(logHtml(view({...data, cut: 1}), NOW), /1 older row cut/);
});

test("every interpolated field is escaped", () => {
  const evil = "<script>alert(1)</script>";
  const data = {rows: [row(evil, 1, {destination: evil, chair: evil, ref: evil, status: evil, reason: evil, id: evil})], cut: 0, limit: 100,
    rooms: [{room: evil, sampled_at: at(1), rows: 1, more: 0}]};
  const html = logHtml(view(data), NOW);
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.doesNotMatch(logHtml(view(null, evil)), /<script>/);
});

test("init reads once when active, drops an older answer, keeps the reason on a failure and never reads while inactive", async () => {
  let active = false, calls = 0, painted = 0;
  const waits = [];
  const api = {get: (path) => { calls++; assert.equal(path, PATH); return new Promise((resolve, reject) => waits.push({resolve, reject})); }};
  const box = init({api, active: () => active, repaint: () => { painted++; }});
  box.ensure(); await box.refresh();
  assert.equal(calls, 0);                                                 // not the Steward's window: no read
  active = true;
  box.ensure(); box.ensure();
  assert.equal(calls, 1);                                                 // ensure reads once
  box.refresh();                                                          // a second, newer read
  waits[1].resolve({rows: [], cut: 0, limit: 100, rooms: [{room: "a", sampled_at: 1, rows: 0, more: 0}]});
  await new Promise((r) => setTimeout(r, 0));
  waits[0].resolve({rows: [], cut: 0, limit: 100, rooms: []});            // the older one lands late and is dropped
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(box.view().data.rooms[0].room, "a");
  assert.equal(painted, 1);
  box.refresh();
  waits[2].reject(new Error("HTTP 500"));
  await new Promise((r) => setTimeout(r, 0));
  assert.deepEqual(box.view(), {data: null, error: "HTTP 500"});
  assert.match(logHtml(box.view(), NOW), /Unavailable: HTTP 500/);
});

// P36-26 C: the control half. Broker times are epoch seconds (Store utc=time.time); the page read the answer at RECV and draws it 30 s later.
const BT = 1_000_000, RECV = 5_000_000, DRAW = RECV + 30_000, RID = "a".repeat(32), OID = "abcdef0123456789abcdef0123456789abcdef01";
const pend = (extra = {}) => ({request_id: RID, destination: "o/r", commit_oid: OID, expires_utc: BT + 700, ...extra});
const status = (data = {}, extra = {}) => ({state: "observed", reason: null, age_s: 10, room_id: "demo", asks: {[RID]: "room:55"},
  data: {room_id: "demo", broker_now: BT, grant: null, pending: [pend()], ...data}, ...extra});
const cview = (s, error = "") => ({data: s, error, at: RECV});

test("the clock reads whole seconds and the remaining time subtracts the answer's age and the page's own wait, in seconds", () => {
  assert.equal(STATUS_PATH, "/api/push/status");
  assert.deepEqual([clock(0), clock(-5), clock(40), clock(245), clock(3600 * 23 + 60 * 41 + 9)], ["0s", "0s", "40s", "4m 05s", "23h 41m"]);
  assert.equal(remaining(BT + 700, status(), RECV, DRAW), 660);               // 700 - (10 age + 30 drift)
  for (const bad of [{...status(), age_s: "x"}, status({broker_now: undefined}), {...status(), data: null}]) assert.equal(remaining(BT + 700, bad, RECV, DRAW), null);
  assert.equal(remaining(NaN, status(), RECV, DRAW), null);
  assert.equal(remaining(BT + 700, status(), undefined, DRAW), null);
});

test("an observed snapshot names its one room and its age, and draws the grant and each waiting request with a countdown and one action slot", () => {
  const grant = {destination: "o/r", approved_utc: BT - 100, expires_utc: BT + 86400 - 100};
  const html = controlHtml(cview(status({grant})), DRAW);
  assert.match(html, /Room <b class="pb-ctl-room">demo<\/b> only · as of under 1m ago/);
  for (const [wait, want] of [[49_000, "under 1m"], [50_000, "1m"], [110_000, "2m"], [7200_000, "2h"]]) assert.match(controlHtml(cview(status({grant})), RECV + wait), new RegExp(`as of ${want} ago`));      // age 10 s + wait: whole minutes, moving once a minute
  assert.match(html, /<p class="pb-grant">Grant <b>o\/r<\/b> <span class="pb-left">23h 57m left<\/span> <button type="button" class="pb-extend" data-extend="4" data-expires="1086300">\+4h<\/button> <button type="button" class="pb-extend" data-extend="24" data-expires="1086300">\+24h<\/button><\/p>/);   // 86300 - 40, never tap + 24 h
  assert.match(html, /<li class="pb-req" data-request="a{32}"><b>o\/r<\/b> <span class="pb-oid">abcdef012345<\/span> <span class="pb-left">11m 00s left<\/span><button type="button" class="pb-approve" data-decide="approve" data-room="demo" data-request="a{32}" data-ask="room:55" data-destination="o\/r">Approve<\/button><button type="button" class="pb-deny" data-decide="deny" data-room="demo" data-request="a{32}" data-ask="room:55" data-destination="o\/r">Deny<\/button><\/li>/);
  assert.doesNotMatch(html, /abcdef0123456789|pb-open|Open on Desk|pb-act/);
  assert.match(controlHtml(cview(status()), DRAW), /No live grant\./);
  assert.match(controlHtml(cview(status({pending: []})), DRAW), /No push request is waiting\./);
});

test("a request with no Desk ask, an expired one (also at exactly zero) and one with an unknown time never get an action slot", () => {
  const noAsk = controlHtml(cview(status({}, {asks: {}})), DRAW);
  assert.match(noAsk, /<em class="pb-noask">no Desk ask for this request<\/em>/);
  assert.doesNotMatch(noAsk, /data-decide|Open on Desk/);
  const named = controlHtml(cview(status({pending: [pend({request_id: "constructor"})]}, {asks: {}})), DRAW);
  assert.match(named, /pb-noask/);                                              // an inherited property is not an ask
  for (const at of [BT + 30, BT + 40]) {                                        // past, and exactly zero left
    const html = controlHtml(cview(status({pending: [pend({expires_utc: at})]})), DRAW);
    assert.match(html, /<span class="pb-left pb-expired">expired<\/span><\/li>/);
    assert.doesNotMatch(html, /data-decide|pb-noask| left</);
  }
  const unknown = controlHtml(cview(status({broker_now: undefined})), DRAW);
  assert.match(unknown, /time unknown/);
  assert.doesNotMatch(unknown, /data-decide|pb-noask/);
  assert.match(controlHtml(cview(status({grant: {destination: "o/r", approved_utc: 1, expires_utc: BT + 5}})), DRAW), /Grant <b>o\/r<\/b> <span class="pb-left pb-expired">expired/);
});

test("a last-observed, unavailable, unknown or failed status draws no timer, no grant and no slot, and says why", () => {
  const stale = controlHtml(cview(status({grant: {destination: "o/r", approved_utc: 1, expires_utc: BT + 900}}, {state: "last-observed", reason: "broker poll failed"})), DRAW);
  assert.match(stale, /Room <b class="pb-ctl-room">demo<\/b>: last observed under 1m ago, not a live grant: broker poll failed\./);
  assert.doesNotMatch(stale, /data-decide|pb-grant| left|<button|pb-noask/);                                // the grant and every slot stay hidden; the cached request is drawn as last seen (P57-9)
  assert.match(controlHtml(cview(status({}, {state: "unavailable", reason: "no snapshot yet", data: null})), DRAW), /Unavailable: no snapshot yet<\/p>/);
  assert.match(controlHtml(cview(status({}, {state: "weird"})), DRAW), /Unavailable: the broker status has an unknown state/);
  assert.match(controlHtml(cview(status({}, {data: null})), DRAW), /Unavailable: the broker status carried no data/);
  assert.match(controlHtml(cview(null, "HTTP 503"), DRAW), /Unavailable: HTTP 503/);
  for (const html of [stale, controlHtml(cview(null, "HTTP 503"), DRAW)]) assert.doesNotMatch(html, /undefined|NaN/);
});

test("P57-9: after a failed poll the cached waiting request is drawn read-only as last seen; a live read still draws its clock and buttons", () => {
  const poll = (pending) => controlHtml(cview(status({pending}, {state: "last-observed", reason: "broker poll failed"})), DRAW);
  const stale = poll([pend(), pend({request_id: "b".repeat(32), destination: "p/q", expires_utc: BT + 1})]);
  assert.match(stale, /<li class="pb-req pb-lastseen" data-request="a{32}"><b>o\/r<\/b> <span class="pb-oid">abcdef012345<\/span> <em class="pb-unknown">last seen waiting, not live<\/em><\/li>/);
  assert.match(stale, /data-request="b{32}"><b>p\/q<\/b>/);                                    // an already-past expiry is not read as a countdown either
  assert.doesNotMatch(stale, /<button|data-decide|data-ask|pb-left| left|expired|time unknown|pb-open|pb-noask|not live: waiting for a fresh read/);
  assert.equal((stale.match(/<li /g) || []).length, 2);
  assert.doesNotMatch(poll([]), /pb-lastseen|<ul/);                                            // nothing cached, nothing drawn beyond the stale line
  assert.doesNotMatch(controlHtml(cview(status({pending: [pend({destination: "<script>x</script>"})]}, {state: "last-observed"})), DRAW), /<script>/);
  assert.deepEqual(countdowns(cview(status({}, {state: "last-observed"})), DRAW), []);        // no clock is ever registered for it
  const live = controlHtml(cview(status()), DRAW);                                             // the live state keeps its clock and both buttons
  assert.match(live, /pb-left">11m 00s left/);
  assert.equal((live.match(/data-decide="/g) || []).length, 2);
  assert.doesNotMatch(live, /pb-lastseen/);
});

test("countdowns lists the grant's and each request's seconds left (a grant alone included) only for an observed snapshot, and null for an unknown time", () => {
  const grant = {destination: "o/r", approved_utc: BT - 100, expires_utc: BT + 900};
  assert.deepEqual(countdowns(cview(status({grant, pending: []})), DRAW), [{key: `grant:${BT + 900}`, secs: 860}]);        // a grant with no waiting request still ticks
  assert.deepEqual(countdowns(cview(status({grant})), DRAW), [{key: `grant:${BT + 900}`, secs: 860}, {key: RID, secs: 660}]);
  assert.deepEqual(countdowns(cview(status({pending: [pend({expires_utc: BT + 30})]})), DRAW), [{key: RID, secs: -10}]);       // past: negative, the mount refreshes once
  assert.deepEqual(countdowns(cview(status({broker_now: undefined})), DRAW), [{key: RID, secs: null}]);
  for (const view of [cview(status({}, {state: "last-observed"})), cview(status({}, {state: "unavailable", data: null})), cview(null, "HTTP 503"), undefined]) {
    assert.deepEqual(countdowns(view, DRAW), []);
  }
});

test("+4h and +24h sit beside a grant only on a live, unexpired read, carry the expiry they were drawn beside, and are disabled in flight (P36-63)", () => {
  const grant = {destination: "o/r", approved_utc: 1, expires_utc: BT + 900};
  const html = controlHtml(cview(status({grant})), DRAW);
  for (const h of [4, 24]) assert.match(html, new RegExp(`data-extend="${h}" data-expires="${BT + 900}">\\+${h}h</button>`));
  const busy = controlHtml(cview(status({grant})), DRAW, {busy: true});
  assert.equal(busy.match(/data-extend="\d+" data-expires="\d+" disabled/g).length, 2);
  for (const quiet of [controlHtml(cview(status()), DRAW), controlHtml(cview(status({grant: {...grant, expires_utc: BT + 5}})), DRAW),
    controlHtml(cview(status({grant}, {state: "last-observed"})), DRAW), controlHtml(cview(status({grant})), RECV + (STALE_S + 1) * 1000)]) assert.doesNotMatch(quiet, /data-extend/);
});

test("an extend tap posts the drawn expiry only while the current live grant still carries it (P36-63)", () => {
  const grant = {destination: "o/r", approved_utc: 1, expires_utc: BT + 900}, row = localRow(cview(status({grant}))), d = {extend: "4", expires: String(BT + 900)};
  assert.deepEqual(extendStep(row, {}, d, DRAW), {step: "post", body: {hours: 4, expires_utc: BT + 900}});
  assert.deepEqual(extendStep(row, {busy: true}, d, DRAW), {step: "ignore"});
  const gone = localRow(cview(status({grant: {...grant, expires_utc: BT + 5}})));
  for (const [r, data, now] of [[row, {...d, expires: String(BT + 899)}, DRAW], [localRow(cview(status())), d, DRAW], [row, d, RECV + (STALE_S + 1) * 1000],
    [gone, {...d, expires: String(BT + 5)}, DRAW], [null, d, DRAW]]) assert.deepEqual(extendStep(r, {}, data, now), {step: "stale"});
});

test("an extension's note says added or nothing added only for an echo of that exact tap; anything else is unconfirmed (P36-63)", () => {
  const body = {hours: 4, expires_utc: 1000}, added = {room: "demo", hours: 4, status: "extended", expires_utc: 1000 + 4 * 3600};
  assert.equal(EXTEND_PATH, "/api/push/extend");
  const note = extendNote(added, body, "demo");
  assert.equal(note.bad, false);
  assert.match(note.text, /^Added 4h\. Expires .+\.$/);
  assert.doesNotMatch(note.text, /undefined|NaN|Invalid/);
  assert.deepEqual(extendNote({room: "demo", hours: 4, status: "refused", reason: "grant changed; refresh and tap again"}, body, "demo"),
    {bad: true, text: "Nothing added: grant changed; refresh and tap again."});
  for (const echo of [null, {}, {...added, room: "tsar"}, {...added, hours: 24}, {...added, expires_utc: 1000 + 86400}, {room: "demo", hours: 4, status: "refused"},
    {room: "demo", hours: 4, status: "refused", reason: ""}, {room: "demo", hours: 4, status: "refused", reason: {}}]) {
    assert.deepEqual(extendNote(echo, body, "demo"), {bad: true, text: EXTEND_UNCONFIRMED});
  }
});

test("every interpolated control field is escaped", () => {
  const evil = "<script>alert(1)</script>";
  const html = controlHtml(cview(status({room_id: evil, grant: {destination: evil, approved_utc: 1, expires_utc: BT + 900}, pending: [pend({request_id: evil, destination: evil, commit_oid: evil})]},
    {room_id: evil, asks: {[evil]: evil}})), DRAW);
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /data-ask="&lt;script&gt;/);
  assert.doesNotMatch(controlHtml(cview(status({}, {state: "last-observed", reason: evil, room_id: evil})), DRAW), /<script>/);
});

// P36-26 2a: the Steward column's per-room control. sampled_at is epoch SECONDS (S0, 30 s before NOW); the page's wait since it is NOW - S0*1000.
const S0 = NOW / 1000 - 30;
const crow = (extra = {}) => ({room: "demo", sampled_at: S0, read_s: 2, state: "observed", reason: null, age_s: 8, asks: {[RID]: "room:55"},
  data: {broker_now: BT, grant: null, pending: [pend()], pending_omitted: 0}, ...extra});
const cdata = (row, rooms = []) => ({rows: [], cut: 0, limit: 200, rooms, control: row ? [row] : []});

test("no control field reads not sampled yet, a sampled room with no row reads control not sampled, and the other states are separate lines", () => {
  for (const data of [undefined, null, {rows: [], rooms: []}]) assert.match(controlRoomsHtml(data, NOW), /Control not sampled yet\./);
  assert.match(controlRoomsHtml(cdata(crow(), [{room: "web"}]), NOW), /<b class="pb-ctl-room">web<\/b> control not sampled/);
  assert.match(controlRoomsHtml(cdata(crow({state: "unavailable", data: null, reason: "push client not running"})), NOW), /control unavailable: push client not running/);
  assert.match(controlRoomsHtml(cdata(crow({data: null})), NOW), /control carried no data/);
  assert.match(controlRoomsHtml(cdata(crow({state: "last-observed", reason: "broker poll failed"})), NOW), /last observed under 1m ago, not live: broker poll failed/);
});

test("a nonzero read_s lowers BOTH the grant and every waiting countdown by exactly that many seconds, anchored on the control's own time", () => {
  const grant = {destination: "o/r", expires_utc: BT + 900};
  const at = (read_s) => controlRoomsHtml(cdata(crow({read_s, data: {broker_now: BT, grant, pending: [pend()], pending_omitted: 0}})), NOW);
  assert.match(at(2), /Grant <b>o\/r<\/b> <span class="pb-left">14m 20s left<\/span>/);       // 900 - (8 + 2 + 30)
  assert.match(at(2), /<span class="pb-left">11m 00s left<\/span>/);                           // 700 - 40
  assert.match(at(12), /Grant <b>o\/r<\/b> <span class="pb-left">14m 10s left<\/span>/);
  assert.match(at(12), /<span class="pb-left">10m 50s left<\/span>/);
  assert.match(at(2), /as of under 1m ago/);
});

test("a live sample draws the clock and one Open <room> button per live request with an ask; the sample's own age, never a log time, decides it", () => {
  const html = controlRoomsHtml(cdata(crow()), NOW);
  assert.match(html, /<button type="button" class="pb-open-room" data-open-room="demo" data-request="a{32}" data-ask="room:55">Open demo<\/button>/);
  assert.doesNotMatch(controlRoomsHtml(cdata(crow({asks: {}})), NOW), /pb-open-room/);
  assert.match(controlRoomsHtml(cdata(crow({asks: {}})), NOW), /no Desk ask for this request/);
  assert.match(controlRoomsHtml(cdata(crow({data: {broker_now: BT, grant: null, pending: [pend({expires_utc: BT + 30})], pending_omitted: 0}})), NOW), /pb-expired">expired<\/span><\/li>/);
});

test("a sample older than STALE_S in total shows last observed, with no clock and no button; exactly STALE_S is still live", () => {
  assert.equal(STALE_S, 180);
  const live = NOW + (STALE_S - 40) * 1000, stale = live + 1000;       // total age = 8 + 2 + elapsed seconds: 180 then 181
  assert.equal(ctlSample(crow(), live).live, true);
  assert.equal(ctlSample(crow(), stale).live, false);
  const html = controlRoomsHtml(cdata(crow()), stale);
  assert.match(html, /last observed 3m ago, not live/);
  assert.match(html, /<b>o\/r<\/b> <span class="pb-oid">abcdef012345<\/span><\/li>/);          // destination and oid stay, the clock and button do not
  assert.doesNotMatch(html, /pb-open-room| left|pb-noask/);
  assert.match(controlRoomsHtml(cdata(crow({state: "last-observed"})), NOW), /not live/);
});

test("omitted requests are counted, a non-finite term is never live, and every field of the per-room control is escaped", () => {
  const data = {broker_now: BT, grant: null, pending: [pend()], pending_omitted: 3};
  assert.match(controlRoomsHtml(cdata(crow({data})), NOW), /<p class="pb-omitted">3 more pending, not shown<\/p>/);
  for (const bad of [{read_s: undefined}, {age_s: null}, {sampled_at: "x"}, {data: {...data, broker_now: undefined}}]) {
    assert.equal(ctlSample(crow(bad), NOW).live, false);
    assert.match(controlRoomsHtml(cdata(crow(bad)), NOW), /not live/);
    assert.doesNotMatch(controlRoomsHtml(cdata(crow(bad)), NOW), /pb-open-room| left/);
  }
  const evil = "<script>alert(1)</script>";
  const html = controlRoomsHtml(cdata(crow({room: evil, reason: evil, state: "last-observed", asks: {[evil]: evil}, data: {broker_now: BT, grant: {destination: evil, expires_utc: BT + 9}, pending: [pend({destination: evil})], pending_omitted: 0}})), NOW);
  assert.doesNotMatch(html, /<script>/);
});

test("the click recheck: openable is true only for the current live sample's own unexpired request with the same ask", () => {
  assert.equal(openable(crow(), RID, "room:55", NOW), true);
  assert.equal(openable(crow(), RID, "room:99", NOW), false);                                   // another ask
  assert.equal(openable(crow(), "b".repeat(32), "room:55", NOW), false);                       // a request the sample no longer holds
  assert.equal(openable(crow(), RID, "room:55", NOW + 200_000), false);                        // the sample went stale
  assert.equal(openable(crow({data: {broker_now: BT, grant: null, pending: [pend({expires_utc: BT + 30})], pending_omitted: 0}}), RID, "room:55", NOW), false);   // expired
  assert.equal(openable(crow({state: "last-observed"}), RID, "room:55", NOW), false);
  assert.equal(openable(undefined, RID, "room:55", NOW), false);
  assert.equal(ctlAnyLive(cdata(crow()), NOW), true);
  assert.equal(ctlAnyLive(cdata(crow()), NOW + 200_000), false);
  assert.equal(ctlAnyLive({rows: []}, NOW), false);
});

// G137 P3: Approve and Deny in the column card.
const dset = (over = {}) => ({decide: "approve", room: "demo", request: RID, ask: "room:55", destination: "o/r", ...over});

test("a live request with an ask draws Open, Approve and Deny with the exact room, request, ask and destination; an idle card arms nothing", () => {
  const html = controlRoomsHtml(cdata(crow()), NOW, {});
  assert.match(html, /<button type="button" class="pb-approve" data-decide="approve" data-room="demo" data-request="a{32}" data-ask="room:55" data-destination="o\/r">Approve<\/button>/);
  assert.match(html, /<button type="button" class="pb-deny" data-decide="deny" data-room="demo" data-request="a{32}" data-ask="room:55" data-destination="o\/r">Deny<\/button>/);
  assert.match(html, /pb-open-room/);
  for (const row of [crow({asks: {}}), crow({state: "last-observed"}), crow({data: {broker_now: BT, grant: null, pending: [pend({expires_utc: BT + 30})], pending_omitted: 0}})]) {
    assert.doesNotMatch(controlRoomsHtml(cdata(row), NOW, {}), /data-decide/);                    // no ask, not live, expired: no decision button at all
  }
});

test("the first Approve tap arms 'Confirm approve <destination> 24h' for that request only, and an in-flight decision disables every decide button", () => {
  const armed = {room: "demo", request: RID, ask: "room:55", destination: "o/r"};
  const html = controlRoomsHtml(cdata(crow()), NOW, {armed});
  assert.match(html, /class="pb-approve pb-armed" data-decide="approve"[^>]*>Confirm approve o\/r · 24h<\/button>/);
  assert.doesNotMatch(controlRoomsHtml(cdata(crow()), NOW, {armed: {...armed, ask: "room:99"}}), /Confirm approve/);          // another ask is not this card's arming
  assert.doesNotMatch(controlRoomsHtml(cdata(crow()), NOW, {armed: {...armed, destination: "o/other"}}), /Confirm approve/);
  const busy = controlRoomsHtml(cdata(crow()), NOW, {busy: true});
  assert.equal((busy.match(/data-decide="[a-z]+"[^>]* disabled>/g) || []).length, 2);
});

test("decideStep: Deny posts at once, Approve arms then posts only the same room, request, ask and destination, and every stale tap sends nothing", () => {
  const row = crow();
  assert.deepEqual(decideStep(row, {}, dset({decide: "deny"}), NOW), {step: "post", body: {room: "demo", request: RID, action: "deny"}, ask: "room:55"});
  const first = decideStep(row, {}, dset(), NOW);
  assert.deepEqual(first, {step: "arm", armed: {room: "demo", request: RID, ask: "room:55", destination: "o/r", at: NOW}});
  assert.deepEqual(decideStep(row, {armed: first.armed}, dset(), NOW + DWELL_MS), {step: "post", body: {room: "demo", request: RID, action: "approve"}, ask: "room:55"});
  for (const over of [{ask: "room:99"}, {destination: "o/x"}, {room: "other"}, {request: "b".repeat(32)}]) {
    assert.equal(decideStep(row, {armed: first.armed}, dset(over), NOW).step === "post", false, JSON.stringify(over));          // a changed card never confirms
  }
  assert.deepEqual(decideStep(row, {busy: true}, dset(), NOW), {step: "ignore"});                                                  // no duplicate in-flight tap
  assert.equal(decideStep(row, {armed: first.armed}, dset(), NOW + 200_000).step, "stale");                                         // the sample went stale
  assert.equal(decideStep(crow({asks: {}}), {}, dset(), NOW).step, "stale");
  assert.equal(decideStep(undefined, {}, dset(), NOW).step, "stale");
  assert.equal(decideStep(row, {}, dset({decide: "grant"}), NOW).step, "stale");
});

test("an arming survives only while its request is live, unexpired and unchanged", () => {
  const armed = {room: "demo", request: RID, ask: "room:55", destination: "o/r"};
  assert.equal(armedValid(armed, cdata(crow()), NOW), true);
  assert.equal(armedValid(armed, cdata(crow()), NOW + 200_000), false);
  assert.equal(armedValid(armed, cdata(crow({asks: {[RID]: "room:99"}})), NOW), false);
  assert.equal(armedValid(armed, cdata(crow({data: {broker_now: BT, grant: null, pending: [pend({destination: "o/x"})], pending_omitted: 0}})), NOW), false);
  assert.equal(armedValid(armed, cdata(crow({data: {broker_now: BT, grant: null, pending: [], pending_omitted: 0}})), NOW), false);
  assert.equal(armedValid(null, cdata(crow()), NOW), false);
});

test("the last decision's note is drawn above every control state, so a failed or empty refresh never hides the outcome", () => {
  const note = {text: "Approved on demo.", bad: false}, NOTE = '<p class="pb-decide-note">Approved on demo.</p>';
  for (const data of [undefined, null, {rows: [], rooms: []}, {control: null, rooms: []}]) {                                  // the read failed, or the answer has no control array
    assert.equal(controlRoomsHtml(data, NOW, {note}), NOTE + '<p class="pb-control-pending">Control not sampled yet.</p>');
  }
  assert.equal(controlRoomsHtml({control: [], rooms: []}, NOW, {note}), NOTE + '<p class="pb-control-pending">No room has sent control yet.</p>');          // empty arrays
  assert.ok(controlRoomsHtml(cdata(crow()), NOW, {note}).startsWith(NOTE + '<ul class="pb-crooms">'));                        // populated control
  const bad = controlRoomsHtml(undefined, NOW, {note: {text: "Refused: <b>x</b>", bad: true}});
  assert.match(bad, /^<p class="pb-decide-note pb-bad">Refused: &lt;b&gt;x&lt;\/b&gt;<\/p>/);                                  // escaped, and styled as a refusal
  assert.equal(controlRoomsHtml(undefined, NOW, {}), '<p class="pb-control-pending">Control not sampled yet.</p>');          // no note, nothing added
  assert.equal(controlRoomsHtml({control: [], rooms: []}, NOW), '<p class="pb-control-pending">No room has sent control yet.</p>');
});

test("decideNote judges only the room's echo: confirmed, settled, refused, unknown; a mismatched or absent echo is never a success", () => {
  const body = {room: "demo", request: RID, action: "approve"}, ASK = "room:55", deny = {...body, action: "deny"};
  const echo = (over) => ({room: "demo", request: RID, action: "approve", state: "confirmed", outcome: "approved", ask: ASK, publication: "published", ...over});
  assert.deepEqual(decideNote(echo(), body, ASK), {bad: false, text: "Approved on demo."});
  assert.deepEqual(decideNote(echo({outcome: "denied", action: "deny"}), deny, ASK), {bad: false, text: "Denied on demo."});
  assert.deepEqual(decideNote(echo({publication: "pending"}), body, ASK), {bad: false, text: "Approved on demo. The decision stands; the log is still catching up."});
  assert.deepEqual(decideNote(echo({outcome: "denied", action: "deny", publication: "pending"}), deny, ASK), {bad: false, text: "Denied on demo. The decision stands; the log is still catching up."});   // never "the grant stands" on a Deny
  assert.deepEqual(decideNote(echo({state: "settled", outcome: "approval_expired"}), body, ASK), {bad: true, text: "Not approved on demo: it was already approval_expired."});
  assert.match(decideNote(echo({state: "refused", detail: "this room has no Desk ask for that push request"}), body, ASK).text, /^Refused: this room has no Desk ask/);
  assert.doesNotMatch(decideNote(echo({state: "refused", detail: "not-enrolled: room demo is not enrolled"}), body, ASK).text, /Refused by/);      // a link error is not the room's own refusal
  assert.match(decideNote(echo({state: "unknown", detail: "timeout: no answer"}), body, ASK).text, /No answer confirmed for demo: timeout: no answer\. Read the log before trying again\.$/);
  for (const bad of [undefined, null, {}, echo({room: "other"}), echo({request: "b".repeat(32)}), echo({action: "deny"})]) {
    const note = decideNote(bad, body, ASK);
    assert.equal(note.bad, true);
    assert.match(note.text, /No answer confirmed for demo/);
    assert.doesNotMatch(note.text, /Approved on/);
    assert.doesNotMatch(note.text, /Refreshed/);                    // the note is said before the refresh starts, so it never claims one
  }
  // The echo must carry the CLICKED ask, a published/pending publication and an outcome that fits its state: else it is unknown, never a success.
  for (const bad of [echo({ask: "room:99"}), echo({ask: undefined}), echo({ask: ""}), echo({publication: "lost"}), echo({publication: undefined}),
                     echo({outcome: "denied"}), echo({outcome: undefined}), echo({outcome: "pending"}),                                        // confirmed Approve that says denied or nothing
                     echo({state: "settled", outcome: "approved"}), echo({state: "settled", outcome: "pending"}), echo({state: "settled", outcome: undefined}),   // settled that agrees with the action, or says nothing
                     echo({state: "settled", outcome: "denied", ask: "room:99"})]) {
    const note = decideNote(bad, body, ASK);
    assert.equal(note.bad, true, JSON.stringify(bad));
    assert.match(note.text, /^No answer confirmed for demo: the reply did not match the request you clicked/);
    assert.doesNotMatch(note.text, /Approved on|already/);
  }
  assert.equal(decideNote(echo(), body, undefined).bad, true);                                  // no clicked ask in hand: nothing is confirmed
  assert.equal(decideNote(echo({state: "settled", outcome: "denied"}), body, ASK).bad, true);    // settled with the matching ask stays a (bad) named outcome, not a success
  assert.match(decideNote(echo({state: "settled", outcome: "denied"}), body, ASK).text, /already denied/);
  assert.equal(DECIDE_PATH, "/api/push/decide");
});

test("initControl reads only the status path, stamps when it read, drops an older answer and drops the old status on a failed read", async () => {
  let active = false, calls = 0, painted = 0;
  const waits = [];
  const api = {get: (path) => { calls++; assert.equal(path, STATUS_PATH); return new Promise((resolve, reject) => waits.push({resolve, reject})); }};
  const box = initControl({api, active: () => active, repaint: () => { painted++; }});
  box.ensure(); await box.refresh();
  assert.equal(calls, 0);
  active = true;
  box.ensure(); box.refresh();
  waits[1].resolve(status());
  await new Promise((r) => setTimeout(r, 0));
  waits[0].resolve(status({}, {room_id: "old"}));                                // the older read lands late and is dropped
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(box.view().data.room_id, "demo");
  assert.ok(box.view().at > 0);
  assert.equal(painted, 1);
  box.refresh();
  waits[2].reject(new Error("HTTP 503"));
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(box.view().data, null);                                           // the old status is gone, not shown as live
  assert.match(controlHtml(box.view()), /Unavailable: HTTP 503/);
});

// P38-19: the room's own Control card decides through the same judgment as the Steward column (decideStep over localRow) and reads the answer by deskReceipt.
const ASK = "room:55";
test("localRow turns an observed status into the one-room control row, and is null for any other state", () => {
  assert.deepEqual(localRow(cview(status())), {room: "demo", sampled_at: RECV / 1000, read_s: 0, state: "observed", reason: null, age_s: 10, data: status().data, asks: {[RID]: ASK}});
  for (const s of [status({}, {state: "last-observed"}), status({}, {state: "unavailable", data: null}), null]) assert.equal(localRow(cview(s)), null);
  assert.equal(localRow(undefined), null);
});

test("the card draws Approve and Deny only on a live read; a read past STALE_S, an expired, no-ask or last-observed one draws none and never Open on Desk", () => {
  assert.equal((controlHtml(cview(status()), DRAW).match(/data-decide="/g) || []).length, 2);
  const stale = controlHtml(cview(status()), RECV + (STALE_S - 10 + 1) * 1000);               // 10 s age + 171 s wait = 181 s: one past the limit
  assert.doesNotMatch(stale, /data-decide|Open on Desk|pb-noask/);
  assert.match(stale, /pb-req/);                                                              // the request is still named, only the buttons go
  assert.equal((controlHtml(cview(status()), RECV + (STALE_S - 10) * 1000).match(/data-decide="/g) || []).length, 2);      // exactly STALE_S is still live
});

test("an arming, an in-flight decision and the last note draw on the card like the column's, and the note shows above every state", () => {
  const armed = {room: "demo", request: RID, ask: ASK, destination: "o/r"};
  assert.match(controlHtml(cview(status()), DRAW, {armed}), /class="pb-approve pb-armed" data-decide="approve"[^>]*>Confirm approve o\/r · 24h<\/button>/);
  assert.doesNotMatch(controlHtml(cview(status()), DRAW, {armed: {...armed, ask: "room:99"}}), /Confirm approve/);
  assert.equal((controlHtml(cview(status()), DRAW, {busy: true}).match(/data-decide="[a-z]+"[^>]* disabled>/g) || []).length, 2);
  const note = {text: "Denied; recorded room:9", bad: false}, NOTE = '<p class="pb-decide-note">Denied; recorded room:9</p>';
  for (const v of [cview(status()), cview(status({}, {state: "last-observed"})), cview(null, "HTTP 503"), cview(status({}, {state: "weird"}))]) assert.ok(controlHtml(v, DRAW, {note}).startsWith(NOTE), JSON.stringify(v));
  assert.match(controlHtml(cview(null, "HTTP 503"), DRAW, {note: {text: "<b>x</b>", bad: true}}), /^<p class="pb-decide-note pb-bad">&lt;b&gt;x&lt;\/b&gt;<\/p>/);
  assert.doesNotMatch(controlHtml(cview(status()), DRAW), /pb-decide-note/);                   // no note, nothing added
});

test("decideStep over the room's own read: Deny posts, Approve arms then posts the same request, a changed card or a stale read sends nothing", () => {
  const row = localRow(cview(status())), d = dset({room: "demo"});
  const first = decideStep(row, {}, d, DRAW);
  assert.deepEqual(first, {step: "arm", armed: {room: "demo", request: RID, ask: ASK, destination: "o/r", at: DRAW}});
  assert.deepEqual(decideStep(row, {armed: first.armed}, d, DRAW + DWELL_MS), {step: "post", body: {room: "demo", request: RID, action: "approve"}, ask: ASK});
  assert.equal(decideStep(row, {armed: first.armed}, dset({decide: "deny"}), DRAW).step, "post");                              // Deny is never held by the dwell
  assert.equal(decideStep(row, {armed: first.armed}, dset({ask: "room:99"}), DRAW).step === "post", false);
  assert.equal(decideStep(row, {armed: first.armed}, d, RECV + 200_000).step, "stale");
  assert.equal(decideStep(localRow(cview(status({}, {asks: {}}))), {}, d, DRAW).step, "stale");
  assert.equal(decideStep(null, {}, d, DRAW).step, "stale");
  assert.equal(armedValid(first.armed, {control: [row]}, DRAW), true);                          // an arm survives a clock repaint ...
  assert.equal(armedValid(first.armed, {control: [row]}, RECV + 200_000), false);               // ... and not a stale read
  assert.equal(armedValid(first.armed, {control: []}, DRAW), false);
});

test("deskReceipt: the broker's recorded status is the answer; a receipt that does not fit, or names another ask, is never a success", () => {
  const ok = (over) => ({ask: ASK, status: "approved", publication: "published", answered: ["room:7"], ...over});
  assert.deepEqual(deskReceipt(ok(), "approve", ASK), {ok: true, pending: false, opposite: false, text: "Approved for 24 hours; explicitly resubmit the push; recorded room:7"});
  assert.deepEqual(deskReceipt(ok({status: "denied"}), "deny", ASK), {ok: true, pending: false, opposite: false, text: "Denied; recorded room:7"});
  assert.deepEqual(deskReceipt(ok({status: "denied"}), "approve", ASK), {ok: true, pending: false, opposite: true, text: "Denied; your click did not change the earlier decision; recorded room:7"});
  assert.deepEqual(deskReceipt(ok({publication: "pending", answered: []}), "approve", ASK), {ok: true, pending: true, opposite: false, text: "Approved for 24 hours; explicitly resubmit the push; room publication pending"});
  assert.match(deskReceipt(ok({status: "approval_expired"}), "approve", ASK).text, /^Approval expired; explicitly resubmit for a new ask; your click did not change the earlier decision/);
  assert.match(deskReceipt(ok({status: "approval_cancelled"}), "approve", ASK).text, /^Approval cancelled; review and explicitly resubmit/);
  assert.equal(deskReceipt(ok({ask: "room:99"}), "approve", ASK).ok, false);                   // another ask than the one clicked
  assert.equal(deskReceipt(ok({ask: undefined}), "approve", ASK).ok, false);
  for (const bad of [undefined, null, {}, ok({status: "pending"}), ok({status: undefined}), ok({publication: "lost"}), ok({answered: undefined}), ok({answered: []}),
                     ok({answered: ["fake"]}), ok({answered: ["room:1", "room:2"]}), ok({publication: "pending", answered: ["room:7"]})]) {
    const r = deskReceipt(bad, "approve", ASK);
    assert.equal(r.ok, false, JSON.stringify(bad));
    assert.match(r.text, /^No answer confirmed: the reply did not match the request you clicked/);
    assert.doesNotMatch(r.text, /Approved/);
  }
});

// The dwell (orch 1242629, revw3 1242586): a confirming Approve inside DWELL_MS of the ORIGINAL arming does nothing and keeps that arm.
test("decideStep dwell: an Approve inside DWELL_MS of the arming is ignored, at DWELL_MS it posts, Deny and a stale tap are not held", () => {
  assert.equal(DWELL_MS, 500);
  const row = localRow(cview(status())), d = dset({room: "demo"}), armed = decideStep(row, {}, d, DRAW).armed;
  assert.equal(armed.at, DRAW);
  assert.deepEqual(decideStep(row, {armed}, d, DRAW), {step: "ignore"});                                  // the second half of a double-click
  assert.deepEqual(decideStep(row, {armed}, d, DRAW + DWELL_MS - 1), {step: "ignore"});
  assert.equal(decideStep(row, {armed}, d, DRAW + DWELL_MS).step, "post");                                // at the threshold, a NEW tap posts once
  assert.equal(decideStep(row, {armed}, dset({decide: "deny"}), DRAW).step, "post");                      // Deny is one tap
  assert.equal(decideStep(row, {armed}, d, RECV + 200_000).step, "stale");                                // a stale read is still stale, never ignored
  assert.equal(decideStep(row, {armed, busy: true}, d, DRAW + DWELL_MS).step, "ignore");                  // and an in-flight one stays ignored
  assert.equal(armedValid(armed, {control: [row]}, DRAW + 400), true);                                    // a repaint keeps the arm (and its stamp: it is the same object)
});

test("a request on a read that is no longer live says it waits for a fresh read, with no buttons; an expired one says nothing", () => {
  const html = controlHtml(cview(status()), RECV + (STALE_S - 10 + 1) * 1000);                           // 181 s old, request still unexpired
  assert.match(html, /<em class="pb-unknown">not live: waiting for a fresh read<\/em>/);
  assert.doesNotMatch(html, /data-decide/);
  assert.doesNotMatch(controlHtml(cview(status()), DRAW), /not live/);                                    // a live read: buttons, no note
  const expired = controlHtml(cview(status({pending: [pend({expires_utc: BT + 30})]})), RECV + (STALE_S + 100) * 1000);
  assert.doesNotMatch(expired, /not live|data-decide/);
});
