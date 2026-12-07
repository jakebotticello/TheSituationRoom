// Run: node web/tests/test_preview_setup.mjs
// The preview setup card (orch#480): the client sends no credential and judges every answer by its shape, a 404 is "no preview setup",
// each state offers its one action, the page navigates only on a transition it witnessed, and the bundled create's own Start is hidden while setup waits. No DOM.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {asStatus, hideStart, isPolled, makePreviewClient, providerRow, Refused, setupView, shouldNavigate} from "../switchboard/preview.mjs";

const reply = (status, body) => ({status, ok: status >= 200 && status < 300, json: async () => body});
const status = (over = {}) => ({create_id: "a".repeat(32), room_id: null, preference: "claude", first_provider: "claude", requested: ["claude"],
  providers: {claude: {state: "signed_out"}}, intent: false, activation: "none", state: "signed_out", reason: null, repair: false, navigate: false, ...over});

function board(handlers) {
  const seen = [];
  const fetchFn = async (url, init = {}) => {
    seen.push({url, method: init.method, headers: init.headers, body: init.body && JSON.parse(init.body)});
    const handler = handlers[`${init.method} ${url}`];
    return handler ? handler(init.body && JSON.parse(init.body)) : reply(404, {error: `no such route: ${url}`});
  };
  return {fetchFn, seen};
}
const rejects = async (promise, type, pattern) => { try { await promise; } catch (e) { assert.ok(e instanceof type, `${e}`); assert.match(e.message, pattern); return; } assert.fail("did not reject"); };

// the client: no credential, the typed routes, and a 404 reads as no preview setup
{ const b = board({"GET /api/preview/setup": () => reply(200, status()), "POST /api/preview/setup/connect": (body) => reply(200, status({state: "connecting", intent: true, providers: {claude: {state: "connecting"}}, connected: body.provider}))});
  const client = makePreviewClient({fetchFn: b.fetchFn});
  assert.equal((await client.status()).state, "signed_out");
  assert.equal(b.seen[0].headers.Authorization, undefined);
  const out = await client.connect("claude");
  assert.deepEqual([out.state, out.intent, out.connected], ["connecting", true, "claude"]);
  assert.deepEqual(b.seen[1].body, {provider: "claude"}); }
{ const client = makePreviewClient({fetchFn: board({}).fetchFn});
  assert.equal(await client.status(), null); }                                   // 404: the card stays hidden
{ const client = makePreviewClient({fetchFn: board({"GET /api/preview/setup": () => reply(401, {error: "machine request refused"})}).fetchFn});
  await rejects(client.status(), Refused, /machine request refused/); }
{ const client = makePreviewClient({fetchFn: board({"GET /api/preview/setup": () => reply(409, {error: "claude is not installed"})}).fetchFn});
  await rejects(client.status(), Error, /claude is not installed/); }
// a status that lacks the fields the card reads is a named failure, never a half-painted card
{ const client = makePreviewClient({fetchFn: board({"GET /api/preview/setup": () => reply(200, {state: "running"})}).fetchFn});
  await rejects(client.status(), Error, /no usable setup status/);
  assert.throws(() => asStatus(status({state: "nonsense"})), /no usable setup status/);
  assert.throws(() => asStatus(status({providers: {}})), /no usable setup status/); }
// the repair route sends an empty body, the install route one provider
{ const b = board({"POST /api/preview/setup/repair": () => reply(200, status()), "POST /api/preview/setup/install": () => reply(200, status())});
  const client = makePreviewClient({fetchFn: b.fetchFn});
  await client.repair(); await client.install("claude");
  assert.deepEqual([b.seen[0].body, b.seen[1].body], [{}, {provider: "claude"}]); }

// each provider state offers its one action
{ const row = (state, over = {}) => providerRow(status({providers: {claude: {state}}, ...over}), "claude");
  assert.deepEqual(row("missing_cli").action, {act: "connect", label: "Install and connect Claude"});     // Connect owns the install
  assert.equal(row("pin_mismatch").action.act, "connect");
  assert.deepEqual([row("installing").text, row("installing").action], ["Installing Claude…", null]);
  assert.deepEqual(row("signed_out").action, {act: "connect", label: "Connect Claude"});
  assert.equal(row("connecting").action.label, "Try the sign-in again");
  assert.equal(row("ready").action.act, "connect");                                // signed in, intent not recorded: one click records it
  assert.equal(row("ready", {intent: true}).action, null);                        // the intent is in: nothing to press
  assert.match(row("failed").text, /cannot be checked/);
  assert.equal(providerRow(status({providers: {claude: {state: "failed", reason: "not measured"}}}), "claude").text, "Claude cannot be checked: not measured"); }
// Both: the second provider is a row of its own, and a signed-in second one offers nothing
{ const both = status({preference: "both", requested: ["claude", "codex"], providers: {claude: {state: "signed_out"}, codex: {state: "ready"}}});
  const view = setupView(both);
  assert.deepEqual(view.rows.map((r) => [r.provider, r.action?.act ?? null]), [["claude", "connect"], ["codex", null]]); }

// the card: the disclosure while the start waits, the headline per state, Repair only when the server says so
{ const waiting = setupView(status());
  assert.match(waiting.disclosure, /opens your TSaR room and starts one chair once Claude connects/);
  assert.match(waiting.headline, /waiting for Claude/);
  assert.equal(waiting.repair, false);
  assert.equal(setupView(status({state: "starting", activation: "claimed"})).disclosure, "");
  assert.equal(setupView(status({state: "running", activation: "started", navigate: true, room_id: "tsar"})).tone, "ok");
  const failed = setupView(status({state: "failed", activation: "failed", repair: true, reason: "the create writer refused the start (Refusal)"}));
  assert.deepEqual([failed.tone, failed.repair], ["warn", true]);
  assert.match(failed.headline, /did not start: the create writer refused/);
  assert.equal(setupView(status({state: "preparing"})).headline, "Getting your TSaR room ready…"); }

// polling stops at running; navigation only on a transition this page saw
assert.equal(isPolled(status()), true);
assert.equal(isPolled(status({state: "running"})), false);
{ const running = status({state: "running", activation: "started", navigate: true, room_id: "tsar"});
  assert.equal(shouldNavigate(null, running), false);                            // opened onto a running room: stay on Projects
  assert.equal(shouldNavigate(status({state: "starting"}), running), true);
  assert.equal(shouldNavigate(running, running), false);
  assert.equal(shouldNavigate(status({state: "starting"}), {...running, room_id: null}), false); }

// the bundled create's own Start is hidden while its start waits for the provider, and shown once the start is claimed, or with no preview setup
assert.equal(hideStart(status()), true);
assert.equal(hideStart(status({activation: "claimed"})), false);
assert.equal(hideStart(status({activation: "failed"})), false);
assert.equal(hideStart(null), false);

// the page loads the card by a dynamic import, serves the card's markup, and never sends the person's Start while setup waits
{ const here = new URL("../switchboard/", import.meta.url);
  assert.match(readFileSync(new URL("switchboard.mjs", here), "utf8"), /import\("\.\/preview\.mjs"\)/);
  const html = readFileSync(new URL("index.html", here), "utf8");
  assert.match(html, /<section class="card" id="preview-card" hidden>/);
  assert.match(html, /id="preview-body"/); }

console.log("preview setup: ok");
