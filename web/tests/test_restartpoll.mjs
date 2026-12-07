// Run: node web/tests/test_restartpoll.mjs
// The Restart button's success rule: this operation's receipt plus the room's own new boot, never a bare reconnect.
import assert from "node:assert/strict";
import {restartVerdict, unconfirmedText} from "../panels/restartpoll.js";

const ok = {op_id: "op1", state: "ok", boot_id: "bbbbbbbbbbbb", old_boot_id: "aaaaaaaaaaaa", accepted_at: 2000, ts: 2000};
const live = {room_id: "alpha", boot_id: "bbbbbbbbbbbb"};
const v = (over) => restartVerdict({id: "alpha", opId: "op1", sinceMs: 1000, receipt: ok, live, ...over});

assert.equal(v({}).done, true);
assert.equal(v({}).tone, "ok");
// an earlier operation's ok never satisfies this request
assert.deepEqual([v({receipt: {...ok, op_id: "old"}}).done, v({receipt: null}).done], [false, false]);
// ok on the receipt is not enough: the room must answer with that boot, as that room
for (const wrong of [null, {room_id: "alpha", boot_id: "aaaaaaaaaaaa"}, {room_id: "other", boot_id: "bbbbbbbbbbbb"},
                     {room_id: "alpha", boot_id: ""}, {room_id: "alpha", boot_id: "cccccccccccc"}]) {
  assert.equal(v({live: wrong}).done, false, JSON.stringify(wrong));
}
// a down room has no old boot to compare; a new one is still required
assert.equal(v({receipt: {...ok, old_boot_id: null}}).done, true);
assert.equal(v({receipt: {...ok, old_boot_id: null, boot_id: ""}, live: {room_id: "alpha", boot_id: ""}}).done, false);
// accepted and running keep polling
for (const state of ["accepted", "running"]) assert.equal(v({receipt: {...ok, state}}).done, false);
// a failure is final and says what state the room is in
const failed = (phase) => v({receipt: {...ok, state: "failed", phase, error: "boom\nmore"}});
assert.match(failed("stopped").text, /room is stopped\. Press Start\. boom$/);
assert.match(failed("up").text, /still answering/);
assert.match(failed("unknown").text, /unconfirmed \(it may be up or down\)/);
assert.equal(failed("stopped").tone, "warn");
// a lost 202 (opId null) adopts only a receipt accepted since the click, however fresh its stage ts, then binds to it
assert.equal(v({opId: null, receipt: {...ok, accepted_at: 0.5, ts: 9999}}).done, false);
assert.equal(v({opId: null}).opId, "op1");
assert.match(unconfirmedText(150, {state: "accepted"}), /unconfirmed after 150 s.*"accepted"/);
assert.match(unconfirmedText(150, null), /wrote no receipt/);
console.log("PASS restartpoll");
