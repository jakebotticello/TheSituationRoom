import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {PATH, WAIT_MS, identity, checkedResult, client, mount, resultText} from "../switchboard/github-accounts.mjs";

const nonce = "a".repeat(32), sent = {nonce, label: "work", owner: "octo"};
const pub = `ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI${"A".repeat(43)} tsar-broker:work`;
const created = {...sent, outcome: "created", pub};
const response = (out, ok = true) => ({ok, json: async () => out});

assert.deepEqual(identity(" work ", " OcTo "), {label: "work", owner: "octo"});
for (const [label, owner] of [["bad/id", "octo"], ["work", ".."], ["", "octo"]]) assert.throws(() => identity(label, owner));
for (const outcome of ["created", "present"]) assert.equal(checkedResult({...created, outcome}, sent).pub, pub);
for (const bad of [{...created, nonce: "b".repeat(32)}, {...created, owner: "elsewhere"}, {...created, label: "elsewhere"},
  {...created, pub: ""}, {...created, pub: pub + "\n"}, {...created, pub: pub.replace(":work", ":other")}, {...created, outcome: "success"}])
  assert.throws(() => checkedResult(bad, sent));
assert.deepEqual(checkedResult({...sent, outcome: "unknown", pub: "raw output", private_path: "never shown"}, sent), {...sent, outcome: "unknown"});
assert.match(resultText(created), /^Key enrolled; add it on GitHub/);
assert.match(resultText({...sent, outcome: "unknown"}), /same label and owner/);

// The exact submission body and read URLs: Refresh and result reads cannot start a runner task.
{
  const seen = [], api = client(async (path, options) => {
    seen.push({path, ...options});
    return response(path === PATH ? {...sent, started: true, outcome: "pending"}
      : path.startsWith(PATH + "/result") ? created : {accounts: [{label: "work", owner: "octo"}]});
  });
  const submitted = await api.enroll("work", "OcTo");
  assert.deepEqual(JSON.parse(seen[0].body), {label: "work", owner: "octo"});
  assert.equal(seen[0].method, "POST");
  assert.equal((await api.result(submitted)).pub, pub);
  assert.deepEqual(await api.accounts(), [{label: "work", owner: "octo"}]);
  assert.deepEqual(seen.slice(1).map(({path, method, body}) => [path, method, body]),
    [[`${PATH}/result?nonce=${nonce}`, "GET", undefined], ["/api/rooms/accounts", "GET", undefined]]);
  const bad = client(async () => response({accounts: null}));
  await assert.rejects(bad.accounts(), /No usable enrolled/);
  await assert.rejects(client(async () => response({error: "unavailable"}, false)).accounts(), /unavailable/);
  await assert.rejects(client(async () => response({...sent, started: false, outcome: "created", pub})).enroll("work", "octo"), /not confirmed/);
  assert.deepEqual(await client(async () => response({...sent, started: true, outcome: "unknown"})).enroll("work", "octo"), {...sent, outcome: "unknown"});
}

class Element {
  constructor() { this.textContent = ""; this.hidden = false; this.disabled = false; this.handlers = {}; this.children = []; }
  addEventListener(kind, fn) { this.handlers[kind] = fn; }
  replaceChildren(...children) { this.children = children; }
  async fire(kind) { return this.handlers[kind]?.({preventDefault() {}}); }
}
function dom() {
  const nodes = new Map();
  const doc = {getElementById(id) { if (!nodes.has(id)) nodes.set(id, new Element()); return nodes.get(id); }, createElement: () => new Element()};
  doc.getElementById("enrollment").elements = {label: {value: "work"}, owner: {value: "octo"}};
  return doc;
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}
const turn = () => new Promise((resolve) => setImmediate(resolve));

// A duplicate submit during a real pending promise enqueues once; copy receives only the checked public line.
{
  const doc = dom(), $ = (id) => doc.getElementById(id);
  let finish, submissions = 0, reads = 0, copies = [];
  const api = {accounts: async () => [{label: "work", owner: "octo"}],
    enroll: async () => { submissions++; return {...sent, outcome: "pending"}; },
    result: async () => { reads++; return new Promise((resolve) => { finish = resolve; }); }};
  await mount(doc, api, {clipboard: {writeText: async (value) => copies.push(value)}}).ready;
  const running = $("enrollment").fire("submit");
  await Promise.resolve();
  assert.equal($("enrollment-fields").disabled, true);
  await $("enrollment").fire("submit");
  assert.equal(submissions, 1);
  finish(created);
  await running;
  assert.equal($("enrollment-fields").disabled, false);
  assert.equal($("public-key").textContent, pub);
  assert.equal($("public-result").hidden, false);
  await $("copy").fire("click");
  assert.deepEqual(copies, [pub]);
  api.result = async () => { reads++; return {...created, outcome: "present"}; };
  await $("refresh").fire("click");
  assert.equal(submissions, 1); assert.equal(reads, 2);
}

// Start failures and a finite timeout stay unknown; a later Refresh can show a late present result without re-enrollment.
for (const startFailed of [false, true]) {
  const doc = dom(), $ = (id) => doc.getElementById(id);
  let submissions = 0, ticks = 0, late = false;
  const api = {accounts: async () => [], enroll: async () => { submissions++; return {...sent, outcome: startFailed ? "unknown" : "pending"}; },
    result: async () => late ? {...created, outcome: "present"} : {...sent, outcome: startFailed ? "unknown" : "pending"}};
  await mount(doc, api, {now: () => ticks, sleep: async () => { ticks += WAIT_MS; }}).ready;
  await $("enrollment").fire("submit");
  assert.equal($("public-result").hidden, true);
  assert.match($("result-note").textContent, /unknown/i);
  assert.equal($("enrollment-fields").disabled, false);
  late = true;
  await $("refresh").fire("click");
  assert.equal($("public-key").textContent, pub);
  assert.equal(submissions, 1);
}

// Accounts unavailable remains visibly unavailable, and a failed request never paints success or copies output.
{
  const doc = dom(), $ = (id) => doc.getElementById(id);
  const api = {accounts: async () => { throw new Error("broker unavailable"); }, enroll: async () => { throw new Error("submission unknown"); }};
  await mount(doc, api).ready;
  assert.match($("list-note").textContent, /Accounts unavailable/);
  await $("enrollment").fire("submit");
  assert.equal($("public-result").hidden, true);
  assert.match($("result-note").textContent, /not confirmed/);
}

// A single flaky GET is retried inside the same wait, while repeated read failures still reach its finite deadline.
for (const alwaysFails of [false, true]) {
  const doc = dom(), $ = (id) => doc.getElementById(id);
  let submissions = 0, reads = 0, ticks = 0;
  const api = {accounts: async () => [], enroll: async () => { submissions++; return {...sent, outcome: "pending"}; },
    result: async () => {
      reads++;
      if (alwaysFails || reads === 1) throw new Error("brief 503");
      return reads === 2 ? {...sent, outcome: "pending"} : created;
    }};
  await mount(doc, api, {now: () => ticks, sleep: async () => {
    assert.equal($("enrollment-fields").disabled, true);
    ticks += alwaysFails ? WAIT_MS : 2000;
  }}).ready;
  await $("enrollment").fire("submit");
  assert.equal(submissions, 1);
  assert.equal(reads, alwaysFails ? 2 : 3);
  assert.equal($("enrollment-fields").disabled, false);
  assert.match($("result-note").className, alwaysFails ? /warn/ : /ok/);
  assert.equal($("public-result").hidden, alwaysFails);
}

// A lost POST reply has no invented nonce: Refresh only lists, and the page explicitly warns about the queued request.
{
  const doc = dom(), $ = (id) => doc.getElementById(id), seen = [];
  const api = client(async (path) => {
    seen.push(path);
    if (path === PATH) throw new Error("reply timed out");
    return response({accounts: []});
  });
  await mount(doc, api).ready;
  await $("enrollment").fire("submit");
  assert.match($("result-note").textContent, /may be queued; retry the same label and owner/);
  assert.match($("result-note").className, /warn/);
  await $("refresh").fire("click");
  assert.equal(seen.filter((path) => path === PATH).length, 1);
  assert.equal(seen.some((path) => path.includes("/result")), false);
}

// Two ordinary Refresh clicks cannot let an older list success or error overwrite the later list.
for (const oldFails of [false, true]) {
  const doc = dom(), $ = (id) => doc.getElementById(id), old = deferred(), latest = deferred();
  const api = {accounts: async () => []};
  await mount(doc, api).ready;
  let reads = 0;
  api.accounts = () => ++reads === 1 ? old.promise : latest.promise;
  const first = $("refresh").fire("click"), second = $("refresh").fire("click");
  latest.resolve([{label: "new", owner: "octo"}]);
  await second;
  if (oldFails) old.reject(new Error("old error")); else old.resolve([{label: "old", owner: "octo"}]);
  await first;
  assert.equal($("accounts").children[0].textContent, "new · octo");
  assert.equal($("list-note").textContent, "Enrolled Accounts");
}

// Same-nonce result reads also follow issue order: an older pending response cannot hide the newer checked key.
{
  const doc = dom(), $ = (id) => doc.getElementById(id), old = deferred(), latest = deferred();
  const api = {accounts: async () => [], enroll: async () => ({...sent, outcome: "unknown"}),
    result: async () => ({...sent, outcome: "unknown"})};
  await mount(doc, api).ready;
  await $("enrollment").fire("submit");
  let reads = 0;
  api.result = () => ++reads === 1 ? old.promise : latest.promise;
  const first = $("refresh").fire("click"); await turn();
  const second = $("refresh").fire("click"); await turn();
  latest.resolve(created); await second;
  old.resolve({...sent, outcome: "pending"}); await first;
  assert.equal($("public-key").textContent, pub);
  assert.match($("result-note").className, /ok/);
}

// A new Enroll invalidates both old result successes and old errors; progress and later failures cannot keep success styling.
for (const oldFails of [false, true]) {
  const doc = dom(), $ = (id) => doc.getElementById(id), old = deferred(), latest = deferred();
  const next = {...sent, nonce: "b".repeat(32)};
  const api = {accounts: async () => [], enroll: async () => ({...sent, outcome: "pending"}), result: async () => created};
  await mount(doc, api).ready;
  await $("enrollment").fire("submit");
  assert.match($("result-note").className, /ok/);
  api.result = (request) => request.nonce === nonce ? old.promise : latest.promise;
  const refresh = $("refresh").fire("click"); await turn();
  const posting = deferred();
  api.enroll = () => posting.promise;
  const submitting = $("enrollment").fire("submit");
  assert.equal($("result-note").className.trim(), "msg");
  posting.resolve({...next, outcome: "pending"}); await turn();
  const progress = $("result-note").textContent;
  if (oldFails) old.reject(new Error("old result error")); else old.resolve({...sent, outcome: "unknown"});
  await refresh;
  assert.equal($("result-note").textContent, progress);
  assert.equal($("result-note").className.trim(), "msg");
  latest.resolve({...created, nonce: next.nonce}); await submitting;
  api.result = async () => { throw new Error("current read failed"); };
  await $("refresh").fire("click");
  assert.match($("result-note").className, /warn/);
  api.enroll = async () => { throw new Error("post failed"); };
  await $("enrollment").fire("submit");
  assert.match($("result-note").className, /warn/);
}

const html = readFileSync(new URL("../switchboard/github-accounts.html", import.meta.url), "utf8").replace(/<!--[\s\S]*?-->/g, "");
assert.match(html, /Pending runner maintenance also runs and may interrupt broker services/);
assert.match(html, /separate from GitHub CLI sign-in/);
assert.match(html, /GitHub access has not been verified/);
assert.match(html, /id="copy"[^>]*>Copy public key/);
console.log("GitHub account enrollment checks passed");
