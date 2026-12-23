/* test_api_auth.mjs v1.2: fake DOM and API, no real keys or network. */
import assert from "node:assert/strict";
import {confirmed, mount} from "../panels/api-auth.mjs";

class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.events = {}; this.value = ""; this.textContent = ""; }
  append(...children) { this.children.push(...children); }
  setAttribute(key, value) { this[key] = value; }
  addEventListener(kind, fn) { this.events[kind] = fn; }
  fire(kind) { return this.events[kind]?.({}); }
}
globalThis.document = {createElement: (tag) => new Element(tag)};
const root = new Element("section"), sent = [];
const WHY = "API billing is unavailable for Codex: test reason.";
const rows = [{vendor: "claude", key_set: false, updated_at: null, auth_mode: "sub", max_chars: 1280, api_unavailable: null},
  {vendor: "codex", key_set: true, updated_at: null, auth_mode: "sub", max_chars: 1280, api_unavailable: WHY}];
let finish;
const api = {get: async () => ({vendors: rows}), post: async (route, body) => {
  sent.push([route, body]);
  return new Promise((resolve) => { finish = resolve; });
}};
const panel = mount(root, api);
await panel.refresh();
const claude = root.children[0], controls = claude.children[2];
const [input, set, clear, mode] = controls.children;
assert.equal(input.type, "password");
assert.equal(input.maxLength, 1280, "ASCII key limit is the native 2560-byte UTF-16LE blob cap");
assert.equal(root.children[1].children[2].children[0].maxLength, 1280, "the same bound applies to OpenAI keys");
rows[0].max_chars = 64; await panel.refresh();
assert.equal(input.maxLength, 64, "the field bound comes from the server's constant");
rows[0].max_chars = 1280; await panel.refresh();
assert.equal(mode.value, "sub");
assert.equal(mode.children[1].disabled, true, "API choice requires a stored key");
const note = root.children.at(-1);
// P54-46: OpenAI API billing is drawn as unavailable with its reason, Subscription stays selectable, and a stored API choice says so.
const codexState = root.children[1].children[1], codexMode = root.children[1].children[2].children[3];
assert.equal(codexMode.children[1].disabled, true, "the unavailable API choice is disabled even with a key set");
assert.equal(codexMode.children[1].textContent, "API billing (unavailable)");
assert.equal(mode.children[1].textContent, "API billing", "an available vendor keeps its plain label");
assert.ok(codexState.textContent.includes(WHY), "the reason is on the card");
assert.equal(codexMode.value, "sub");
assert.equal(codexMode.disabled, false, "Subscription stays selectable");
rows[1].auth_mode = "api"; await panel.refresh();
assert.equal(codexMode.value, "api");
assert.match(codexState.textContent, /stored choice is API, so launches are refused until Subscription is selected/);
assert.equal(codexMode.disabled, false, "a stored API choice can still be switched to Subscription");
assert.equal(codexMode.children[1].disabled, true);
rows[1].auth_mode = "sub"; await panel.refresh();
delete rows[1].api_unavailable; await panel.refresh();
assert.match(note.textContent, /Could not read API key and billing state/, "a row without the unavailable field is a bad state, never a working API mode");
rows[1].api_unavailable = WHY; await panel.refresh();
assert.equal(note.textContent, "");
input.value = " \t inert-test-value\n ";
const pending = set.fire("click");
assert.equal(input.value, "", "clear the password field before waiting for the request");
assert.equal(sent.length, 1);
assert.deepEqual(sent[0], ["/api/provider-auth", {action: "set_key", vendor: "claude", key: "inert-test-value"}]);
assert.equal(input.disabled, true);
await set.fire("click");
assert.equal(sent.length, 1, "a pending request cannot be submitted twice");
finish({vendor: "claude", key_set: true, updated_at: null, auth_mode: "sub", max_chars: 1280, api_unavailable: null});
await pending;
assert.equal(note.textContent, "Key saved.");
assert.equal(mode.children[1].disabled, false);
assert.equal(input.value, "");

input.value = " \t\n ";
await set.fire("click");
assert.equal(input.value, "");
assert.equal(sent.length, 1, "whitespace alone never submits a key");
assert.match(note.textContent, /Enter a key/);

for (const error of [new Error("HTTP 400: billing state could not be read"), new TypeError("Network request failed"), null]) {
  api.post = async () => { throw error; };
  input.value = "inert-error-value";
  await set.fire("click");
  if (error) assert.ok(note.textContent.startsWith(error.message), "the server or transport reason is visible");
  assert.match(note.textContent, /not confirmed.*Refresh/);
  assert.equal(mode.disabled, true, "a refusal can follow a saved mutation, so billing remains unknown");
  assert.equal(input.value, "");
}
const longReason = "Reason ".repeat(100);
api.post = async () => { throw new Error(longReason); };
input.value = "inert-error-value";
await set.fire("click");
assert.equal(note.textContent, longReason.slice(0, 300) + " · The change was not confirmed. Refresh to read the stored state.");

assert.equal(confirmed({vendor: "claude", key_set: true, auth_mode: "api", max_chars: 1280, api_unavailable: null}, {action: "set_mode", vendor: "claude", auth_mode: "api"}), true);
assert.equal(confirmed({vendor: "claude", key_set: true, auth_mode: "sub", max_chars: 1280, api_unavailable: null}, {action: "set_mode", vendor: "claude", auth_mode: "api"}), false);
assert.equal(confirmed({vendor: "claude", key_set: false, auth_mode: "sub", max_chars: 1280, api_unavailable: null}, {action: "set_key", vendor: "claude"}), false);
assert.equal(confirmed({vendor: "claude", key_set: true, auth_mode: "api", max_chars: 1280}, {action: "set_mode", vendor: "claude", auth_mode: "api"}), false, "a row without the unavailable field is not trusted");
assert.equal(confirmed({vendor: "claude", key_set: true, auth_mode: "api", max_chars: 1280, api_unavailable: 7}, {action: "set_mode", vendor: "claude", auth_mode: "api"}), false);
api.post = async () => ({vendor: "other", key_set: true, auth_mode: "api"});
input.value = "another-inert-value";
await set.fire("click");
assert.match(note.textContent, /not confirmed/);
assert.equal(mode.disabled, true, "an unknown write outcome needs a fresh read before billing can change");
assert.equal(input.value, "");
console.log("test_api_auth ok");
