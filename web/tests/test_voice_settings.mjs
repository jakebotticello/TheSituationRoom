// Settings > Response voice (P40-1): the form's request holds only voices the room listed, a save counts only when the echo is
// The owner's choice, and the card names the source and what the save did to the seated OC. Pure module: node only.
import assert from "node:assert/strict";
import * as V from "../panels/voice.js";

const options = [{key: "default", label: "Default"}, {key: "simple_technical", label: "Simple technical"},
                 {key: "items_first", label: "Items first, explanation after"}];

assert.deepEqual(V.request("items_first", options), {ok: true, body: {voice: "items_first"}});
assert.deepEqual(V.request("default", options), {ok: true, body: {voice: "default"}});
for (const bad of ["", "loud", undefined, null, "Items_First"]) assert.equal(V.request(bad, options).ok, false, String(bad));
assert.equal(V.request("items_first", undefined).ok, false, "no options reported yet: nothing to pick");
assert.match(V.request("loud", options).why, /simple_technical/);

const body = {voice: "items_first"};
assert.ok(V.confirmed({voice: "items_first", source: "state"}, body));
assert.ok(!V.confirmed({voice: "items_first", source: "default"}, body), "an echo that is not the owner's choice is refused");
assert.ok(!V.confirmed({voice: "simple_technical", source: "state"}, body));
assert.ok(!V.confirmed(undefined, body));

assert.match(V.status({voice: "default", source: "default", options}), /Default.*no choice saved/);
assert.match(V.status({voice: "items_first", source: "state", options}), /Items first, explanation after.*set from the cockpit/);
assert.match(V.status({voice: "default", source: "error", options, error: "x.json: bad"}), /unreadable.*default.*x\.json: bad/);
assert.match(V.status(undefined), /not reported/);

assert.equal(V.noticeLine({notice: {told: "room:9", to: ["o1"]}}), "Notice queued for the OC. The saved setting applies at its next boot.");
assert.match(V.noticeLine({notice: {told: null, why: "no OC is seated; the next OC gets this voice at boot"}}), /OC was not told: no OC is seated/);
assert.equal(V.noticeLine({}), "");
console.log("test_voice_settings: ok");
