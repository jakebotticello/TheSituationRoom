// walk_proxy.mjs — the walk runner's filtering proxy (walk390 r3 §3.2; orch 594502 A/B, REV 594465/594486).
// Chrome reaches the network only through this proxy (--proxy-server, --proxy-bypass-list=<-loopback>, no DIRECT fallback),
// so it governs PROXIED BROWSER URL TRAFFIC from every context: page, iframe, worker, service worker, popup. It is not
// OS-level isolation, and public destinations are not restricted.
//  · CONNECT host:port only, on an accepted port (443). A plain-http request is refused unless the spec allows http, a test seam.
//  · it resolves the name itself and refuses when ANY answer is non-public, when the lookup fails or answers nothing; then it
//    connects to the address it checked, so nothing re-resolves between the check and the connect.
//  · an exception is an exact IP-literal host:port the test's spec names; the daemon never composes one.
// Every refusal is recorded as {via: "proxy", kind: "connect" | "http", host, port, addr?, reason}.
import dns from "node:dns";
import http from "node:http";
import net from "node:net";

const V4 = [["0.0.0.0", 8], ["10.0.0.0", 8], ["100.64.0.0", 10], ["127.0.0.0", 8], ["169.254.0.0", 16], ["172.16.0.0", 12],
  ["192.0.0.0", 24], ["192.168.0.0", 16], ["198.18.0.0", 15], ["224.0.0.0", 4], ["240.0.0.0", 4]];
const V6 = [["::", 128], ["::1", 128], ["64:ff9b:1::", 48], ["fc00::", 7], ["fe80::", 10], ["ff00::", 8]];   // 64:ff9b:1::/48: local-use NAT64 (RFC 8215)
const BLOCKED = new net.BlockList();
for (const [a, n] of V4) BLOCKED.addSubnet(a, n, "ipv4");
for (const [a, n] of V6) BLOCKED.addSubnet(a, n, "ipv6");

// "2002:7f00:1::" -> [0x2002, 0x7f00, 1, 0, 0, 0, 0, 0]; a trailing dotted quad becomes the last two hextets.
function hextets(addr) {
  let s = addr.toLowerCase().split("%")[0];
  const quad = /(\d+)\.(\d+)\.(\d+)\.(\d+)$/.exec(s);
  if (quad) {
    const [p, q, r, t] = quad.slice(1).map(Number);
    s = s.slice(0, -quad[0].length) + `${((p << 8) | q).toString(16)}:${((r << 8) | t).toString(16)}`;
  }
  const [head, tail] = s.includes("::") ? s.split("::") : [s, null];
  const h = head ? head.split(":") : [], t = tail ? tail.split(":") : [];
  return [...h, ...Array(tail === null ? 0 : 8 - h.length - t.length).fill("0"), ...t].map((x) => parseInt(x, 16));
}
const v4At = (h, i) => `${h[i] >> 8}.${h[i] & 255}.${h[i + 1] >> 8}.${h[i + 1] & 255}`;
const zero = (h, from, to) => h.slice(from, to).every((x) => x === 0);

// Whether `addr` is an address the walk never connects to. Anything that is not an IP address counts as non-public.
export function nonPublic(addr) {
  const family = net.isIP(addr);
  if (family === 4) return BLOCKED.check(addr, "ipv4");
  if (family !== 6) return true;
  if (BLOCKED.check(addr, "ipv6")) return true;
  const h = hextets(addr);
  if (zero(h, 0, 5) && (h[5] === 0xffff || h[5] === 0)) return nonPublic(v4At(h, 6));          // ::ffff:a.b.c.d and ::a.b.c.d
  if (h[0] === 0x64 && h[1] === 0xff9b && zero(h, 2, 6)) return nonPublic(v4At(h, 6));         // NAT64 64:ff9b::/96
  if (h[0] === 0x2002) return nonPublic(v4At(h, 1));                                              // 6to4 2002::/16
  return false;
}

// -> {addr} to connect to, or {reason, addr?}. `lookup` is dns.promises.lookup's shape (a test seam).
export async function resolve(host, lookup = dns.promises.lookup) {
  if (net.isIP(host)) return nonPublic(host) ? {reason: `non-public address ${host}`, addr: host} : {addr: host};
  let answers;
  try {
    answers = await lookup(host, {all: true, verbatim: true});
  } catch (e) {
    return {reason: `dns: ${e.code || e.message}`};
  }
  if (!answers?.length) return {reason: "dns: empty answer"};
  const bad = answers.find((a) => nonPublic(a.address));
  return bad ? {reason: `non-public address ${bad.address}`, addr: bad.address} : {addr: answers[0].address};
}

// -> {port, refusals, close()}. `lookup` and `connect` (net.connect's (port, host) shape) are the test seams.
export async function startProxy({ports = [443], allow = [], http: plainHttp = false, lookup, connect = net.connect} = {}) {
  const accepted = new Set(ports.map(Number)), exceptions = new Set(allow), refusals = [];
  const refuse = (kind, host, port, {reason, addr}) => refusals.push({via: "proxy", kind, host, port, ...(addr ? {addr} : {}), reason});
  const decide = (host, port) => {
    if (net.isIP(host) && exceptions.has(net.isIP(host) === 6 ? `[${host}]:${port}` : `${host}:${port}`)) return {addr: host};
    if (!accepted.has(port)) return {reason: `port ${port} is not accepted`};
    return resolve(host, lookup);
  };
  const server = http.createServer(async (req, res) => {          // a plain-http request arrives in absolute form
    let u;
    try { u = new URL(req.url); } catch { req.socket.destroy(); return; }
    const host = u.hostname.replace(/^\[|\]$/g, ""), port = Number(u.port || 80);
    const d = plainHttp ? await decide(host, port) : {reason: "plain http is not accepted"};
    // A refusal drops the connection, as a refused CONNECT does: the page sees a network error, never a proxy-made response.
    if (d.reason) { refuse("http", host, port, d); req.socket.destroy(); return; }
    const up = http.request({host: d.addr, port, method: req.method, path: u.pathname + u.search, headers: req.headers,
      setHost: false}, (r) => { res.writeHead(r.statusCode, r.headers); r.pipe(res); });
    up.on("error", () => res.destroy());
    req.pipe(up);
  });
  server.on("connect", async (req, sock, head) => {
    sock.on("error", () => {});
    const m = /^\[?([^\]]*?)\]?:(\d+)$/.exec(req.url || "");
    if (!m) { refuse("connect", req.url, null, {reason: "malformed CONNECT"}); sock.end("HTTP/1.1 400 Bad Request\r\n\r\n"); return; }
    const host = m[1].toLowerCase(), port = Number(m[2]);
    // A socket handed to 'connect' is not read, so a client that drops it during the lookup goes unseen. Reading it (and
    // holding what arrives, normally nothing before the 200) is what lets the check after the lookup see the drop.
    const early = [], hold = (chunk) => early.push(chunk);
    sock.on("data", hold);
    const d = await decide(host, port);
    sock.off("data", hold); sock.pause();
    if (d.reason) { refuse("connect", host, port, d); sock.end("HTTP/1.1 403 Forbidden\r\n\r\n"); return; }
    if (sock.destroyed || sock.readableEnded) { sock.destroy(); return; }   // the browser (or close()) dropped it: dial nothing
    const up = connect(port, d.addr);
    sock.on("close", () => up.destroy());
    up.on("connect", () => {
      sock.write("HTTP/1.1 200 Connection Established\r\n\r\n");
      for (const chunk of [head, ...early]) if (chunk?.length) up.write(chunk);
      up.pipe(sock); sock.pipe(up);
    });
    up.on("error", () => sock.destroy());
  });
  const socks = new Set();                                         // tunnels included: server.close alone waits on them
  server.on("connection", (s) => { socks.add(s); s.on("close", () => socks.delete(s)); });
  await new Promise((res, rej) => { server.once("error", rej); server.listen(0, "127.0.0.1", res); });
  return {port: server.address().port, refusals,
    close: () => new Promise((res) => { for (const s of socks) s.destroy(); server.close(() => res()); })};
}
