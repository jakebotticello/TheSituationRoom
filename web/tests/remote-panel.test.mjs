import assert from "node:assert/strict";
import test from "node:test";
import {confirmed, door, line, minted, portRequest, portSaved, request} from "../panels/remote.js";

test("a request is built only for a valid add or any named revoke", () => {
  assert.deepEqual(request("add", " myphone "), {ok: true, body: {op: "add", name: "myphone"}});
  assert.deepEqual(request("revoke", "Old Name"), {ok: true, body: {op: "revoke", name: "Old Name"}});
  for (const bad of ["", "A", "1ab", "a", "x".repeat(17), "a b"]) assert.equal(request("add", bad).ok, false, bad);
  assert.equal(request("revoke", "").ok, false);
  assert.equal(request("invite", "x").ok, false);
  assert.equal(request("add", null).ok, false);
});

test("an add counts only when the echo names the device, carries its fingerprint and the one-time token", () => {
  const body = {op: "add", name: "myphone"};
  assert.equal(confirmed({device: {name: "myphone", fingerprint: "ab12cd34"}, token: "t"}, body), true);
  assert.equal(confirmed({device: {name: "myphone", fingerprint: "ab12cd34"}}, body), false, "no token");
  assert.equal(confirmed({device: {name: "other", fingerprint: "ab12cd34"}, token: "t"}, body), false, "another device");
  assert.equal(confirmed({device: null, token: "t"}, body), false);
  assert.equal(confirmed(null, body), false);
});

test("a revoke counts only when the echo carries the room's own device: null", () => {
  const body = {op: "revoke", name: "myphone"};
  assert.equal(confirmed({device: null}, body), true);
  assert.equal(confirmed({device: {name: "myphone", fingerprint: "x"}}, body), false);
  for (const bad of [undefined, null, {}, [], "ok", 0, {device: undefined}, {devices: null}, {Device: null}, {error: "refused"}]) {
    assert.equal(confirmed(bad, body), false, JSON.stringify(bad) ?? String(bad));
  }
});

test("an add refuses a missing or malformed echo too", () => {
  const body = {op: "add", name: "myphone"};
  for (const bad of [undefined, null, {}, [], "ok", {token: "t"}, {device: "myphone", token: "t"}, {device: [], token: "t"}]) {
    assert.equal(confirmed(bad, body), false, JSON.stringify(bad) ?? String(bad));
  }
});

test("the door says off, set, open or failed, and an error wins", () => {
  assert.match(door({port: null, listening: null, error: null}), /off/);
  assert.match(door({port: 8791, listening: null, error: null}), /next start/);
  assert.match(door({port: 8791, listening: 8791, error: null}), /127\.0\.0\.1:8791/);
  assert.match(door({port: 8791, listening: null, error: "OSError: busy"}), /failed: OSError: busy/);
  assert.match(door({port: 8791, listening: 8791, error: "x"}), /failed/);
});

test("a port request is a whole number in range from the form, or null to turn the door off", () => {
  assert.deepEqual(portRequest(" 8805 "), {ok: true, body: {op: "port", port: 8805}});
  assert.deepEqual(portRequest(1024), {ok: true, body: {op: "port", port: 1024}});
  assert.deepEqual(portRequest("65535"), {ok: true, body: {op: "port", port: 65535}});
  assert.deepEqual(portRequest(null), {ok: true, body: {op: "port", port: null}});
  for (const bad of ["", "  ", "80", "1023", "65536", "123456", "88.5", "-8805", "8805a", "0x2265", undefined, "off"]) assert.equal(portRequest(bad).ok, false, String(bad));
});

test("a port save counts only when the echo's own port reads back equal; a device echo never confirms it", () => {
  assert.equal(confirmed({port: 8805}, {op: "port", port: 8805}), true);
  assert.equal(confirmed({port: null}, {op: "port", port: null}), true);
  assert.equal(confirmed({port: 8806}, {op: "port", port: 8805}), false, "another port");
  assert.equal(confirmed({port: null}, {op: "port", port: 8805}), false, "saved but echoed off");
  assert.equal(confirmed({port: "8805"}, {op: "port", port: 8805}), false, "a string is not the number");
  for (const bad of [undefined, null, {}, [], "ok", {device: null}, {error: "refused"}]) assert.equal(confirmed(bad, {op: "port", port: null}), false, JSON.stringify(bad) ?? String(bad));
});

test("the door tells the saved port and the open socket apart, and says nothing opens until the next start", () => {
  assert.match(door({port: 8805, listening: null, error: null}), /saved for port 8805, not open yet.*next start/);
  assert.match(door({port: 8805, listening: 8805, error: null}), /open on 127\.0\.0\.1:8805/);
  assert.match(door({port: 8806, listening: 8805, error: null}), /open now on 127\.0\.0\.1:8805.*saved port is 8806.*next start/);
  assert.match(door({port: null, listening: 8805, error: null}), /open now on 127\.0\.0\.1:8805.*no port is saved.*next start/);
  assert.match(door({port: null, listening: null, error: null}), /off: no port is saved/);
  assert.match(portSaved(8805), /Saved port 8805.*Nothing opened now/);
  assert.match(portSaved(null), /Cleared.*stays open until the room's next start/);
});

test("rows and the minted note carry what the room gave", () => {
  assert.equal(line({name: "myphone", fingerprint: "ab12cd34", added: "2026-11-24T00:00:00Z"}), "myphone · ab12cd34 · added 2026-11-24T00:00:00Z");
  assert.equal(line({name: "p", fingerprint: "f"}), "p · f");
  assert.match(minted("myphone", "TOKEN"), /shown once[\s\S]*TOKEN/);
});
