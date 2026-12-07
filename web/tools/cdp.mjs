// One Chrome DevTools Protocol tab for the web tests: a fresh tab on a headless Chrome's debugging port.
// `send(method, params)` resolves with the result or rejects with the protocol error; `errors` collects the page's
// uncaught exceptions and console errors, and any `on` handler that throws; `on(method, fn)` calls fn(params) for every
// event of that method; `close()` closes the tab and the socket.
export async function openTab(port) {
  const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  let id = 0; const pending = new Map(), errors = [], listeners = new Map();
  ws.addEventListener("message", (m) => {
    const it = JSON.parse(m.data);
    if (it.id && pending.has(it.id)) { const p = pending.get(it.id); pending.delete(it.id); it.error ? p.reject(new Error(it.error.message)) : p.resolve(it.result); return; }
    if (it.method === "Runtime.exceptionThrown") errors.push(it.params.exceptionDetails?.exception?.description || it.params.exceptionDetails?.text);
    if (it.method === "Runtime.consoleAPICalled" && it.params.type === "error") errors.push(it.params.args.map((a) => a.value ?? a.description).join(" "));
    for (const fn of listeners.get(it.method) || []) {
      try { fn(it.params); } catch (e) { errors.push(`${it.method} handler threw: ${e?.message || e}`); }
    }
  });
  await new Promise((r) => ws.addEventListener("open", r));
  const send = (method, params = {}) => new Promise((resolve, reject) => { const n = ++id; pending.set(n, {resolve, reject}); ws.send(JSON.stringify({id: n, method, params})); });
  const on = (method, fn) => { listeners.set(method, [...(listeners.get(method) || []), fn]); };
  await send("Runtime.enable");
  const close = async () => { await send("Target.closeTarget", {targetId: target.id}).catch(() => {}); ws.close(); };
  return {send, errors, on, close};
}

// The page's failed resource loads, for a test that must fail loud on them (orch#103). A network failure comes as
// Network.loadingFailed (its URL from Network.requestWillBeSent; a canceled load is not a failure), an HTTP error such
// as a 404 only as the browser's own network Log entry. Both are kept as they come, never merged, so no errorText is
// lost. The browser's own request for exactly <origin>/favicon.ico is not the page's, and a static server 404s it, so it
// is skipped. Call it with Network and Log enabled and before the navigate. -> the live list of failure lines.
export function watchLoads(tab) {
  const urls = new Map(), failed = [];
  const favicon = (url) => { try { return url === `${new URL(url).origin}/favicon.ico`; } catch { return false; } };
  tab.on("Network.requestWillBeSent", (p) => urls.set(p.requestId, p.request.url));
  tab.on("Network.loadingFailed", (p) => {
    const url = urls.get(p.requestId);
    if (!p.canceled && !favicon(url)) failed.push(`${url || `request ${p.requestId}`} (${p.type}): ${p.errorText}`);
  });
  tab.on("Log.entryAdded", ({entry}) => {
    if (entry.source === "network" && entry.level === "error" && !favicon(entry.url)) failed.push(`${entry.url || "(no url)"}: ${entry.text}`);
  });
  return failed;
}
