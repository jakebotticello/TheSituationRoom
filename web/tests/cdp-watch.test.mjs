import assert from "node:assert/strict";
import test from "node:test";
import {watchLoads} from "../tools/cdp.mjs";

// A tab whose events this test dispatches itself: the `on` seam openTab gives, with no Chrome behind it (orch#103).
const fakeTab = () => { const listeners = new Map();
  return {on: (method, fn) => listeners.set(method, [...(listeners.get(method) || []), fn]),
          fire: (method, params) => (listeners.get(method) || []).forEach((fn) => fn(params))}; };

test("a network failure is named by its URL, type and errorText", () => {
  const tab = fakeTab(), failed = watchLoads(tab);
  tab.fire("Network.requestWillBeSent", {requestId: "7.1", request: {url: "http://127.0.0.1:8801/web/panels/desk.js"}});
  tab.fire("Network.loadingFailed", {requestId: "7.1", type: "Script", errorText: "net::ERR_CONNECTION_RESET", canceled: false});
  assert.deepEqual(failed, ["http://127.0.0.1:8801/web/panels/desk.js (Script): net::ERR_CONNECTION_RESET"]);
});

test("a canceled load is not a failure, and a failure with no request seen still says which", () => {
  const tab = fakeTab(), failed = watchLoads(tab);
  tab.fire("Network.requestWillBeSent", {requestId: "1", request: {url: "http://x/a.js"}});
  tab.fire("Network.loadingFailed", {requestId: "1", type: "Script", errorText: "net::ERR_ABORTED", canceled: true});
  tab.fire("Network.loadingFailed", {requestId: "9", type: "Fetch", errorText: "net::ERR_CONNECTION_REFUSED"});
  assert.deepEqual(failed, ["request 9 (Fetch): net::ERR_CONNECTION_REFUSED"]);
});

test("an HTTP error comes from the network log; other log entries are not load failures", () => {
  const tab = fakeTab(), failed = watchLoads(tab);
  tab.fire("Log.entryAdded", {entry: {source: "network", level: "error", url: "http://x/web/panels/desk.js",
    text: "Failed to load resource: the server responded with a status of 404 (File not found)"}});
  tab.fire("Log.entryAdded", {entry: {source: "javascript", level: "error", text: "not a load"}});
  tab.fire("Log.entryAdded", {entry: {source: "network", level: "warning", text: "not an error"}});
  assert.deepEqual(failed, ["http://x/web/panels/desk.js: Failed to load resource: the server responded with a status of 404 (File not found)"]);
});

test("only the browser's own <origin>/favicon.ico is skipped; an icon the page asks for still counts", () => {
  const tab = fakeTab(), failed = watchLoads(tab), e404 = "Failed to load resource: the server responded with a status of 404 (File not found)";
  tab.fire("Log.entryAdded", {entry: {source: "network", level: "error", url: "http://127.0.0.1:8801/favicon.ico", text: e404}});
  tab.fire("Network.requestWillBeSent", {requestId: "f", request: {url: "http://127.0.0.1:8801/favicon.ico"}});
  tab.fire("Network.loadingFailed", {requestId: "f", type: "Other", errorText: "net::ERR_CONNECTION_RESET"});
  tab.fire("Log.entryAdded", {entry: {source: "network", level: "error", url: "http://127.0.0.1:8801/web/x.ico", text: e404}});
  tab.fire("Log.entryAdded", {entry: {source: "network", level: "error", url: "http://127.0.0.1:8801/favicon.ico?v=2", text: e404}});
  assert.deepEqual(failed, [`http://127.0.0.1:8801/web/x.ico: ${e404}`, `http://127.0.0.1:8801/favicon.ico?v=2: ${e404}`]);
});
