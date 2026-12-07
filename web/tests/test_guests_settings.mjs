// Settings > Guests (oc#202): the form's request mirrors the room's name grammar, a write counts only when the echo is the
// guest in the asked-for state, and the lines never carry a token. Pure module: node only.
import assert from "node:assert/strict";

// time.js reads the page's room-zone meta once at load; the last-seen oracle below is a New York clock, so import guests.js with that meta in place.
const savedDocument = globalThis.document;
globalThis.document = {querySelector: (sel) => sel === 'meta[name="room-zone"]' ? {content: "America/New_York"} : null};
let G;
try { G = await import("../panels/guests.js"); } finally { globalThis.document = savedDocument; }

assert.deepEqual(G.request("add", " cowork "), {ok: true, body: {op: "add", name: "cowork"}});
assert.deepEqual(G.request("revoke", "chatgpt"), {ok: true, body: {op: "revoke", name: "chatgpt"}});
for (const bad of ["", "a", "Cowork", "co-work", "1abc", "x".repeat(17), "oc room"]) assert.equal(G.request("add", bad).ok, false, bad);
assert.equal(G.request("delete", "cowork").ok, false);
assert.deepEqual(G.request("revoke", "Old-Guest"), {ok: true, body: {op: "revoke", name: "Old-Guest"}}, "revoke is not held to the add grammar");
assert.equal(G.request("revoke", "  ").ok, false);

const add = {op: "add", name: "cowork"}, rev = {op: "revoke", name: "cowork"};
assert.ok(G.confirmed({guest: {name: "cowork", revoked: false}, fingerprint: "ab12"}, add));
assert.ok(!G.confirmed({guest: {name: "cowork", revoked: false}}, add), "an add echo with no fingerprint is refused");
assert.ok(!G.confirmed({guest: {name: "cowork", revoked: true}, fingerprint: "ab12"}, add));
assert.ok(!G.confirmed({guest: {name: "other", revoked: false}, fingerprint: "ab12"}, add));
assert.ok(!G.confirmed({guest: null, fingerprint: "x"}, add));
assert.ok(G.confirmed({guest: {name: "cowork", revoked: true, unseated: false}}, rev));
assert.ok(!G.confirmed({guest: {name: "cowork", revoked: false, unseated: false}}, rev), "a revoke the room did not apply is refused");
assert.ok(!G.confirmed({guest: {name: "cowork", revoked: true, unseated: true}}, rev), "a revoke that left the row unseated is half applied");
assert.ok(!G.confirmed({guest: {name: "cowork", revoked: true}}, rev), "a revoke echo with no unseated flag is not the full stored state");
assert.ok(!G.confirmed(undefined, rev));

// P46-38: unseat and reseat. The request names them; each echo counts only in the full stored state it asked for.
assert.deepEqual(G.request("unseat", " cowork "), {ok: true, body: {op: "unseat", name: "cowork"}});
assert.deepEqual(G.request("reseat", "cowork"), {ok: true, body: {op: "reseat", name: "cowork"}});
assert.equal(G.request("unseat", "  ").ok, false);
const uns = {op: "unseat", name: "cowork"}, res = {op: "reseat", name: "cowork"};
assert.ok(G.confirmed({guest: {name: "cowork", revoked: true, unseated: true}}, uns));
assert.ok(!G.confirmed({guest: {name: "cowork", revoked: false, unseated: false}}, uns), "an unseat the room did not apply is refused");
assert.ok(!G.confirmed({guest: {name: "cowork", revoked: true, unseated: false}}, uns), "a permanent revoke is not an unseat");
assert.ok(!G.confirmed({guest: {name: "cowork", revoked: true}}, uns), "an unseat echo with no unseated flag is refused");
assert.ok(G.confirmed({guest: {name: "cowork", revoked: false, unseated: false}, fingerprint: "ab12"}, res));
assert.ok(!G.confirmed({guest: {name: "cowork", revoked: false, unseated: false}}, res), "a reseat echo with no fingerprint is refused");
assert.ok(!G.confirmed({guest: {name: "cowork", revoked: true, unseated: true}, fingerprint: "ab12"}, res), "a reseat that left the row unseated is refused");
assert.ok(!G.confirmed({guest: {name: "cowork", revoked: false}, fingerprint: "ab12"}, res), "a reseat echo with no unseated flag is refused");
assert.ok(!G.confirmed({guest: {name: "other", revoked: false, unseated: false}, fingerprint: "ab12"}, res));
const seatedRow = {name: "cowork", revoked: false, unseated: false}, unseatedRow = {name: "cowork", revoked: true, unseated: true}, burned = {name: "cowork", revoked: true, unseated: false};
assert.deepEqual(G.actions(seatedRow), ["invite", "unseat", "revoke"]);
assert.deepEqual(G.actions(unseatedRow), ["reseat", "revoke"], "an unseated row can be burned without a new token");
assert.deepEqual(G.actions(burned), []);
assert.deepEqual(G.live([seatedRow, unseatedRow, burned]), [seatedRow], "an unseated guest leaves the roster");
assert.equal(G.line(unseatedRow), "cowork · unseated (name kept; reseat it to use it again)");
assert.equal(G.line(burned), "cowork · revoked");
assert.match(G.done("unseat", "cowork"), /^Unseated cowork.*name is kept/);
assert.match(G.done("reseat", "cowork"), /^Reseated cowork\..*Copy join prompt/);
assert.equal(G.done("revoke", "cowork"), "Revoked cowork for good.");
assert.equal(G.done("add", "cowork"), G.added("cowork"));
assert.deepEqual(Object.keys(G.failedVerb).sort(), ["add", "reseat", "revoke", "unseat"]);

assert.match(G.line({name: "cowork", revoked: false, unread: 2, last_seen: null}), /cowork · 2 unread · no wake · not seen since the room started/);
assert.match(G.line({name: "chatgpt", revoked: false, unread: 1, last_seen: null, wake: {kind: "codex_queue", thread: "t"}}), /wakes by Codex queue/);
assert.equal(G.wakeWord({wake: {kind: "self_armed"}}), "self-armed (the room never pushes)");
assert.equal(G.wakeWord({wake: {kind: "claude_remote", session: "s"}}), "wakes by Remote Control knock");
assert.equal(G.wakeWord({wake: {kind: "codex_queue"}, wake_failing: true}), "wake failing");
assert.match(G.line({name: "cowork", revoked: false, unread: 0, last_seen: 1790000000}), /last seen/);
assert.ok(G.line({name: "cowork", revoked: false, unread: 0, last_seen: 1790000000}).includes("last seen 09/21/26 10:13"), "last seen carries its ET mm/dd/yy date");
assert.equal(G.line({name: "cowork", revoked: true, unread: 0, last_seen: null}), "cowork · revoked");
// oc#223: the roster shows live guests only, with the same last-seen words.
assert.deepEqual(G.live([{name: "a", revoked: false}, {name: "b", revoked: true}]).map((g) => g.name), ["a"]);
assert.deepEqual(G.live(undefined), []);
assert.equal(G.seen({last_seen: null}), "not seen since the room started");
assert.ok(G.seen({last_seen: 1790000000}).startsWith("last seen "));
// oc#223: the Roster card's guest rows. A live guest is one row with the guest chip, unread and last seen; a revoked one
// is none; a failed read is named; and no row wears the seat card's class, whose drag and open handlers know only seats.
const id = (v) => String(v);
const html = G.cardRows([{name: "cowork", revoked: false, unread: 2, last_seen: null}, {name: "old", revoked: true, unread: 0, last_seen: null}], null, id);
assert.equal((html.match(/class="team-guest"/g) || []).length, 1);
assert.match(html, /cowork.*guest.*2 unread.*not seen since the room started/s);
assert.ok(!html.includes("old") && !html.includes("team-card") && !html.includes("team-row") && !html.includes("unreadable"));
assert.equal(G.cardRows([], null, id), "");
assert.match(G.cardRows([], "503: guests are not enabled", id), /guests unreadable: 503: guests are not enabled/);
assert.equal(G.cardRows(undefined, null, id), "");
// P23-81: an add points the owner at Copy join prompt, never at a config edit; the invite echo counts only with a prompt.
assert.match(G.added("cowork"), /Added cowork\..*Copy join prompt.*no config edit/);
assert.ok(!/mcp|connector|PYTHONPATH|ROOM_ID/i.test(G.added("cowork")), "no config block in the add text");
assert.deepEqual(G.request("invite", " cowork "), {ok: true, body: {op: "invite", name: "cowork"}});
const inv = {op: "invite", name: "cowork"};
assert.ok(G.confirmed({guest: {name: "cowork", revoked: false}, prompt: "Join TSaR ..."}, inv));
assert.ok(!G.confirmed({guest: {name: "cowork", revoked: false}}, inv), "an invite echo with no prompt is refused");
assert.ok(!G.confirmed({guest: {name: "cowork", revoked: false}, prompt: ""}, inv));
assert.ok(!G.confirmed({guest: {name: "cowork", revoked: true}, prompt: "p"}, inv));
assert.equal(G.joinNote("cowork", "PROMPT", true), "Join prompt for cowork (copied):\nPROMPT");
assert.match(G.joinNote("cowork", "PROMPT", false), /copy it now/);
// P23-110: Copy join prompt from any surface. invite() takes its post and clipboard as dependencies; one guard and one note per guest
// are shared by every surface. A failed echo never says copied; a copied prompt is not kept in the note; a failed copy shows it once.
const OK = (name) => ({guest: {name, revoked: false}, prompt: `Join ${name} CODE`});
const lag = () => new Promise((r) => setTimeout(r, 5));
{
  G.resetInvites();
  const wrote = [], posts = [];
  const deps = (over = {}) => ({post: async (p, b) => { posts.push([p, b]); await lag(); return OK(b.name); }, clipboard: async (t) => { wrote.push(t); }, ...over});
  const first = G.invite("cowork", deps()), second = G.invite("cowork", deps());      // a second click while the first is being made
  assert.ok(G.busy("cowork"));
  assert.equal(await second, null, "the repeat click does nothing");
  const r = await first;
  assert.deepEqual([posts.length, wrote.length, r.ok, r.copied, r.bad], [1, 1, true, true, false]);
  assert.deepEqual(posts[0], ["/api/guests", {op: "invite", name: "cowork"}]);
  assert.equal(r.text, "Join prompt for cowork copied.");
  assert.ok(!G.noteOf("cowork").text.includes("CODE"), "a copied prompt is not kept in the note");
  assert.ok(!G.busy("cowork"));
  const two = await Promise.all([G.invite("cowork", deps()), G.invite("chatgpt", deps())]);      // another guest is not held by this one
  assert.ok(two.every((x) => x && x.ok));
  // The guard is per guest across surfaces: the module holds it, so a card click and a list click are the same guard.
  const a = G.invite("cowork", deps()), b = G.invite("cowork", deps({clipboard: async () => { throw new Error("must not run"); }}));
  assert.equal(await b, null); await a;
  // The repaint after the note must find the guest free again (the page test saw the button stay disabled until the next tick).
  const seenBusy = []; await G.invite("cowork", deps({changed: () => seenBusy.push(G.busy("cowork"))}));
  assert.deepEqual(seenBusy, [true, false], "changed fires once while making and once, idle, with the note");
  // A failed echo never says copied and never touches the clipboard.
  const before = wrote.length;
  const bad = await G.invite("cowork", deps({post: async () => ({guest: {name: "other", revoked: false}, prompt: "p"})}));
  assert.deepEqual([bad.ok, bad.bad, wrote.length], [false, true, before]);
  assert.match(bad.text, /^Not invited: the room's echo does not match/);
  assert.ok(!/copied/.test(bad.text) && !G.busy("cowork"), "busy clears after a failure");
  assert.match((await G.invite("cowork", deps({post: async () => { throw new Error("503: guests are not enabled"); }}))).text, /^Not invited: 503/);
  assert.ok(!(await G.invite("cowork", deps({post: async () => ({guest: {name: "cowork", revoked: false}})}))).ok, "an echo with no prompt is refused");
  // A failed copy (rejected, or no clipboard at all) shows the prompt once, to copy by hand, and is not "copied".
  for (const clipboard of [async () => { throw new Error("denied"); }, () => { throw new TypeError("no clipboard"); }]) {
    const f = await G.invite("cowork", deps({clipboard}));
    assert.deepEqual([f.ok, f.copied], [true, false]);
    assert.match(f.text, /copy it now.*Join cowork CODE/s);
  }
  assert.equal((await G.invite("  ", deps())).ok, false, "a blank name is refused before any post");
  // The note expires, and renders on both Roster surfaces with its own button, disabled while the prompt is made.
  G.resetInvites();
  const t0 = 1000; await G.invite("cowork", deps({now: () => t0}));
  assert.ok(G.noteOf("cowork", t0 + 1000) && G.noteOf("cowork", t0 + 31000) === null);
  await G.invite("cowork", deps({now: () => Date.now()}));
  const idle = G.joinControl("cowork", id);
  assert.match(idle, /<button class="quiet" data-invite="cowork">Copy join prompt<\/button>.*data-invite-note="cowork"/s);
  assert.match(G.cardRows([{name: "cowork", revoked: false, unread: 0, last_seen: null}], null, id), /data-invite="cowork".*join-note/s);
  const slow = G.invite("cowork", deps());
  assert.match(G.joinControl("cowork", id), /data-invite="cowork" disabled>Making join prompt/);
  await slow;
  G.resetInvites();
  assert.ok(!G.joinControl("cowork", id).includes("join-note"), "no note, no span");
}
console.log("test_guests_settings: ok");
