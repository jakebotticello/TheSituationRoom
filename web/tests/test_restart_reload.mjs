// oc#30 (oc g48 room:31021): a new boot_id reloads the page, so a landing is live in the frame window after the
// restart that ships it. Node only: room.js is imported with the few browser globals its top level reads stubbed.
import assert from "node:assert/strict";

async function load(search) {
  globalThis.location = {search};
  globalThis.localStorage = {getItem: () => null, setItem() {}};
  return import(`../room.js?case=${encodeURIComponent(search)}`);         // a fresh module per case
}

// live page: every path that sees a new boot reloads once
const live = await load("");
let reloads = 0; live.room.reload = () => { reloads++; };
live.room.refetchState = async () => {};
const seen = []; live.room.on("reset", (nb) => seen.push(nb));
live.room.bootId = "b1"; live.room.state = {x: 1}; live.room.cursor = 9;
live.room.reset("b2");
assert.equal(reloads, 1, "a new boot reloads the page");
assert.deepEqual(seen, ["b2"], "the reset event still fires first (the restart banner)");
assert.equal(live.room.state, null);
live.room.bootId = "b2"; reloads = 0;
live.room.append({boot_id: "b3", seq: 1});
assert.equal(reloads, 1, "an appended event from another boot reloads too");
live.room.bootId = "b3"; reloads = 0;
live.room.append({boot_id: "b3", seq: 2});
assert.equal(reloads, 0, "control: the same boot never reloads");

// fixtures: the page's own fake restart never reloads
const fx = await load("?fixtures=1");
let fxReloads = 0; fx.room.reload = () => { fxReloads++; };
fx.room.bootId = "f1"; fx.room.reset("f2");
assert.equal(fxReloads, 0, "fixtures never reload");
console.log("PASS restart reload: new boot reloads once (reset and append), same boot and fixtures never do");
