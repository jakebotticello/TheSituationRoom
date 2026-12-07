// The room mode slider (P11-5): a request only for a known mode, a change counts only when the echo is the owner's setting, the
// arrow keys move focus without choosing, and the status line names the mode and who set it. Pure module: node only.
import assert from "node:assert/strict";
import * as M from "../panels/mode.js";

assert.deepEqual(M.MODES.map((m) => m.id), ["live", "away", "dormant"]);
for (const id of ["live", "away", "dormant"]) assert.deepEqual(M.request(id), {ok: true, body: {mode: id}});
for (const bad of ["", "Live", "sleep", undefined, null]) assert.equal(M.request(bad).ok, false, String(bad));

const body = {mode: "dormant"};
assert.ok(M.confirmed({mode: "dormant", source: "state", by: "jake"}, body));
assert.ok(!M.confirmed({mode: "dormant", source: "default"}, body), "an echo that is not a stored setting is refused");
assert.ok(!M.confirmed({mode: "live", source: "state"}, body));
assert.ok(!M.confirmed(undefined, body));

assert.equal(M.focusNext("live", "ArrowDown"), "away");
assert.equal(M.focusNext("away", "ArrowDown"), "dormant");
assert.equal(M.focusNext("dormant", "ArrowDown"), "dormant", "the end stops, it does not wrap onto Live");
assert.equal(M.focusNext("live", "ArrowUp"), "live");
assert.equal(M.focusNext("away", "Home"), "live");
assert.equal(M.focusNext("away", "End"), "dormant");
assert.equal(M.focusNext("away", "a"), null);

assert.match(M.status({mode: "away", source: "state", by: "oc"}), /^Away \(set by oc\)\..*30 minutes/);
assert.match(M.status({mode: "live", source: "default"}), /^Live\. Today's room/);
assert.match(M.status({mode: "dormant", source: "state", by: "jake"}), /Dormant \(set by jake\).*turns in flight finish/);
assert.match(M.status({mode: "live", source: "error", error: "mode.json: bad"}), /unreadable.*Live.*mode\.json: bad/);
assert.match(M.status(undefined), /not reported/);
assert.match(M.status({mode: "sleep", source: "state"}), /unknown mode: sleep/);
console.log("test_mode_panel: ok");
