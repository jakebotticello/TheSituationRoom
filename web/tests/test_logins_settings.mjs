// Settings > Logins (P54-29): the request names one listed service, a launch counts only when the echo names it, the rows keep the room's words, and no
// state is ever guessed from a click. Pure module: node only.
import assert from "node:assert/strict";
import * as L from "../panels/logins.js";

assert.deepEqual(L.SERVICES, ["claude", "codex", "github", "supabase", "railway"]);
for (const s of L.SERVICES) assert.deepEqual(L.request(s), {ok: true, body: {service: s}});
for (const bad of ["", "aws", "GitHub", undefined, null]) assert.equal(L.request(bad).ok, false, String(bad));

assert.ok(L.confirmed({launched: "github"}, {service: "github"}));
assert.ok(!L.confirmed({launched: "codex"}, {service: "github"}), "an echo for another service is refused");
assert.ok(!L.confirmed({}, {service: "github"}));
assert.ok(!L.confirmed(undefined, {service: "github"}));
assert.ok(!L.confirmed({launched: true}, {service: "github"}));

const row = (state, account = "", why = "") => ({service: "github", label: "GitHub", state, account, why});
assert.equal(L.line(row("signed_in", "pat")), "GitHub · signed in as pat");
assert.equal(L.line(row("signed_out")), "GitHub · signed out");
assert.equal(L.line(row("not_installed")), "GitHub · not installed");
assert.equal(L.line(row("unknown", "", "the status check timed out")), "GitHub · unknown (the status check timed out)");
assert.equal(L.line(row("weird")), "GitHub · unknown", "a state the page does not know reads unknown, never signed in");
assert.ok(!L.canSignIn(row("not_installed")));
for (const s of ["signed_in", "signed_out", "unknown"]) assert.ok(L.canSignIn(row(s)), s);

assert.equal(L.rows({}), null);
assert.equal(L.rows({logins: "x"}), null);
assert.deepEqual(L.rows({logins: [row("unknown"), {service: "aws"}, null]}), [row("unknown")], "a row for an unlisted service is not painted");
assert.match(L.done("GitHub"), /^Sign-in window opened for GitHub\..*Refresh/);
console.log("test_logins_settings ok");
