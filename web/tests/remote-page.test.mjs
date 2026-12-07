// Behavior controls for web/remote.html's inline script (revw3 room:1124317): the page's own code runs in a vm against a fake DOM and a
// fetch the test resolves by hand, so a slow phone's out-of-order replies and a send that outlives its read are exercised for real.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import vm from "node:vm";

const html = readFileSync(new URL("../remote.html", import.meta.url), "utf8");
const script = /<script>([\s\S]*?)<\/script>/.exec(html)[1];
const ids = [...html.matchAll(/\sid="(\w+)"/g)].map((m) => m[1]);
const tick = () => new Promise((r) => setImmediate(r));
const settle = async () => { for (let i = 0; i < 8; i++) await tick(); };

function element(id) {
  const handlers = {};
  return {id, textContent: "", className: "", value: "", hidden: false, disabled: false, placeholder: "", options: [], children: [],
    scrollTop: 0, scrollHeight: 0, clientHeight: 0, handlers,
    addEventListener(type, fn) { handlers[type] = fn; },
    replaceChildren(...nodes) { this.children = nodes; if (id === "chair") this.options = nodes; },
    append(...nodes) { this.children.push(...nodes); }};
}

// A page with a fake network: `net.pending` holds each request until the test answers it (reply) or breaks it (fail).
function page({bearer = "tok"} = {}) {
  const els = Object.fromEntries(ids.map((id) => [id, element(id)]));
  const store = new Map(bearer ? [["tsar-remote-bearer", bearer]] : []);
  const net = {pending: [], sent: []};
  const fetch = (url, opts) => new Promise((resolve, reject) => {
    net.sent.push({url, body: opts.body ? JSON.parse(opts.body) : null});
    net.pending.push({url, resolve, reject});
  });
  const take = (match, newest) => {
    const at = net.pending.map((p, i) => (p.url.includes(match) ? i : -1)).filter((i) => i >= 0);
    assert.ok(at.length, `no pending ${match}`);
    return net.pending.splice(newest ? at.at(-1) : at[0], 1)[0];
  };
  net.reply = async (match, payload, status = 200, newest = false) => { take(match, newest).resolve({status, ok: status < 400, json: async () => payload}); await settle(); };
  // Answer whatever is still in flight with plain, current data, so a handler that awaits its refresh can finish.
  net.drain = async () => {
    while (net.pending.length) {
      const p = net.pending.shift();
      const chair = /chair=(\w+)/.exec(p.url)?.[1];
      p.resolve({status: 200, ok: true, json: async () => (p.url.includes("/state") ? STATE : thread(chair, "now"))});
      await settle();
    }
  };
  net.fail = async (match, message = "network down") => { take(match).reject(new Error(message)); await settle(); };
  const context = vm.createContext({
    document: {getElementById: (id) => els[id], createElement: (tag) => element(tag), createTextNode: (t) => ({text: t})},
    localStorage: {getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k)},
    fetch, setInterval: () => 1, clearInterval: () => {}, Option: function (text, value) { this.text = text; this.value = value; },
    encodeURIComponent, JSON, Array, Promise, Error,
  });
  vm.runInContext(script, context);
  return {els, net, store};
}

const STATE = {roster: [], chairs: ["A", "B"], default_chair: "A"};
const thread = (chair, ...bodies) => ({chair, events: bodies.map((b, i) => ({id: `room:${i + 1}`, ts: "t", from: chair, to: ["jake"], kind: "say", body: b})), older_before: null, more: false});
const shown = (p) => p.els.log.children.map((d) => d.children[1].text);

// Boot on chair A: state answers, A's conversation stays in flight.
async function booted() {
  const p = page();
  await settle();
  await p.net.reply("/api/remote/state", STATE);
  assert.equal(p.els.chair.value, "A");
  return p;
}

async function choose(p, chair) { p.els.chair.value = chair; p.els.chair.handlers.change(); await settle(); }

test("a late answer for chair A is dropped after the phone switched to B, whichever answers first", async () => {
  for (const order of ["B first", "A first"]) {
    const p = await booted();
    await choose(p, "B");
    await p.net.reply("/api/remote/state", STATE);                          // B's refresh: state, then B's conversation goes out
    if (order === "B first") {
      await p.net.reply("chair=B", thread("B", "from B"));
      await p.net.reply("chair=A", thread("A", "from A, late"));
    } else {
      await p.net.reply("chair=A", thread("A", "from A, early"));          // A's answer lands while B is still pending
      assert.deepEqual(shown(p), [], `${order}: nothing from A is drawn under B`);
      await p.net.reply("chair=B", thread("B", "from B"));
    }
    assert.deepEqual(shown(p), ["from B"], order);
  }
});

test("a slow read that started before a newer read of the same chair never overwrites it", async () => {
  const p = await booted();                                                  // read #1 of A in flight
  p.els.chair.handlers.change(); await settle();                             // the same chair again: read #2
  await p.net.reply("/api/remote/state", STATE);
  await p.net.reply("chair=A", thread("A", "newer"), 200, true);             // the newest read answers first
  await p.net.reply("chair=A", thread("A", "older, but answered last"));     // the obsolete first read answers last
  assert.deepEqual(shown(p), ["newer"]);
});

test("a send is checked and named against the chair it was sent to, not the current selection", async () => {
  const p = await booted();
  await p.net.reply("chair=A", thread("A", "hello"));
  p.els.text.value = "hi A";
  const sending = p.els.send.handlers.submit({preventDefault() {}});
  await settle();
  assert.deepEqual(p.net.sent.at(-1).body, {chair: "A", body: "hi A"});
  await choose(p, "B");                                                      // the phone moves to B while the send is in flight
  await p.net.reply("/api/remote/say", {id: "room:9", to: ["A"], seq: 9, kind: "say"});
  await p.net.drain();
  await sending;
  assert.match(p.els.status.textContent, /Sent to A\./, p.els.status.textContent);
  assert.doesNotMatch(p.els.status.className, /bad/);
  assert.equal(p.els.text.value, "");
});

test("a send the room recorded is never reported as not sent when the refresh after it fails", async () => {
  const p = await booted();
  await p.net.reply("chair=A", thread("A", "hello"));
  p.els.text.value = "hi";
  const sending = p.els.send.handlers.submit({preventDefault() {}});
  await settle();
  await p.net.reply("/api/remote/say", {id: "room:9", to: ["A"], seq: 9, kind: "say"});
  await p.net.fail("/api/remote/state", "offline");                          // the post-send refresh dies
  await sending;
  assert.match(p.els.status.textContent, /Sent to A/);
  assert.doesNotMatch(p.els.status.textContent, /Not (sent|confirmed)/);
  assert.equal(p.els.text.value, "", "a recorded send clears the composer");
});

test("a send that cannot be confirmed says so, keeps the text, and does not claim it was unsent", async () => {
  const p = await booted();
  await p.net.reply("chair=A", thread("A", "hello"));
  p.els.text.value = "keep me";
  const sending = p.els.send.handlers.submit({preventDefault() {}});
  await settle();
  await p.net.fail("/api/remote/say", "timeout");
  await sending;
  assert.match(p.els.status.textContent, /Not confirmed: timeout.*may have arrived/);
  assert.match(p.els.status.className, /bad/);
  assert.equal(p.els.text.value, "keep me");
  assert.equal(p.els.go.disabled, false);
});

test("an echo that names another chair or no event is flagged, not shown as sent", async () => {
  for (const echo of [{id: "room:9", to: ["B"]}, {to: ["A"]}, {id: "room:9"}, {id: "room:9", to: "A"}, {}]) {
    const p = await booted();
    await p.net.reply("chair=A", thread("A", "hello"));
    p.els.text.value = "hi";
    const sending = p.els.send.handlers.submit({preventDefault() {}});
    await settle();
    await p.net.reply("/api/remote/say", echo);
    await sending;
    assert.match(p.els.status.textContent, /does not match/, JSON.stringify(echo));
    assert.equal(p.els.text.value, "hi");
  }
});

test("a refused bearer returns to the gate and forgets it", async () => {
  const p = await booted();
  await p.net.reply("chair=A", {detail: "a live remote bearer is required"}, 401);
  assert.equal(p.els.gate.hidden, false);
  assert.equal(p.els.app.hidden, true);
  assert.equal(p.store.has("tsar-remote-bearer"), false);
});
