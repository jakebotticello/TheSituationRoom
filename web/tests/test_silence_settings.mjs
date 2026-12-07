// Settings > Silence wake (P12-4): the form's request mirrors the room's range, a save counts only when the echo is
// The owner's setting, and the status line names the source. Pure module: node only.
import assert from "node:assert/strict";
import * as S from "../panels/silence.js";

assert.deepEqual(S.request(" 45 ", true), {ok: true, body: {minutes: 45, enabled: true}});
assert.deepEqual(S.request("1", false), {ok: true, body: {minutes: 1, enabled: false}});
for (const bad of ["", "0", "1441", "2.5", "-3", "abc", "5m"]) assert.equal(S.request(bad, true).ok, false, bad);

const body = {minutes: 45, enabled: false};
assert.ok(S.confirmed({minutes: 45, enabled: false, source: "state"}, body));
assert.ok(!S.confirmed({minutes: 45, enabled: false, source: "toml"}, body), "an echo that is not the owner's setting is refused");
assert.ok(!S.confirmed({minutes: 30, enabled: false, source: "state"}, body));
assert.ok(!S.confirmed(undefined, body));

assert.match(S.status({minutes: 30, enabled: true, source: "toml"}), /On: .*30 min.*room\.toml default/);
assert.match(S.status({minutes: 45, enabled: false, source: "state"}), /Off: .*would be 45 min/);
assert.match(S.status({minutes: 30, enabled: true, source: "error", error: "x.json: bad"}), /unreadable.*ON.*x\.json: bad/);
assert.match(S.status(undefined), /not reported/);
console.log("test_silence_settings: ok");
