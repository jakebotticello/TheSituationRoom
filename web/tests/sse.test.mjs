import assert from "node:assert/strict";
import test from "node:test";
import {SseStream, CLOSED, OPEN, CONNECTING} from "../sse.js";

const enc = new TextEncoder();
// A response whose body yields the given byte chunks, then ends (or stays open when `hold` is a promise).
const response = (chunks, {status = 200, hold = null} = {}) => ({
  ok: status >= 200 && status < 300, status,
  body: {getReader() {
    let i = 0;
    return {async read() {
      if (i < chunks.length) return {value: chunks[i++], done: false};
      if (hold) await hold;
      return {value: undefined, done: true};
    }};
  }},
});
const instant = () => Promise.resolve();
const until = async (fn) => { for (let i = 0; i < 200 && !fn(); i++) await new Promise((r) => setTimeout(r, 5)); assert.ok(fn(), "timed out"); };

test("events are framed: named, default, multi-line data, comments, \\r\\n and \\r ends, id", async () => {
  const got = [];
  const calls = [];
  const s = new SseStream("/events", {headers: () => ({"X-Room-Token": "tok"}), sleep: instant,
    fetchFn: async (path, init) => { calls.push({path, init}); return response([enc.encode(": heartbeat\r\n\r\nevent: hello\r\ndata: {\"a\":1}\r\n\r\nid: b:7\ndata: one\ndata: two\n\nevent: x\rdata: y\n\n")], {hold: new Promise(() => {})}); }});
  s.addEventListener("hello", (e) => got.push(["hello", e.data, e.lastEventId]));
  s.addEventListener("message", (e) => got.push(["message", e.data, e.lastEventId]));
  s.addEventListener("x", (e) => got.push(["x", e.data]));
  await until(() => got.length === 3);
  assert.deepEqual(got, [["hello", '{"a":1}', ""], ["message", "one\ntwo", "b:7"], ["x", "y"]]);
  assert.equal(calls[0].init.headers["X-Room-Token"], "tok");
  assert.equal(calls[0].init.redirect, "error");
  s.close();
});

test("UTF-8 split across chunk edges decodes whole", async () => {
  const bytes = enc.encode("data: café ☃\n\n"), cut = bytes.indexOf(0xc3) + 1;     // between the two bytes of é
  const got = [];
  const s = new SseStream("/events", {sleep: instant, fetchFn: async () => response([bytes.slice(0, cut), bytes.slice(cut)], {hold: new Promise(() => {})})});
  s.addEventListener("message", (e) => got.push(e.data));
  await until(() => got.length === 1);
  assert.equal(got[0], "café ☃");
  s.close();
});

test("a reconnect sends Last-Event-ID and the token again; an end of stream is an error, not a close", async () => {
  const seen = [], states = [];
  let n = 0;
  const s = new SseStream("/api/chair/oc/feed", {headers: () => ({"X-Room-Token": "tok"}), sleep: instant, fetchFn: async (path, init) => {
    seen.push(init.headers);
    return n++ === 0 ? response([enc.encode("id: boot:5\nevent: feed\ndata: {}\n\n")]) : response([], {hold: new Promise(() => {})});
  }});
  s.onerror = () => states.push(s.readyState);
  await until(() => seen.length >= 2);
  assert.equal(seen[0]["Last-Event-ID"], undefined);
  assert.equal(seen[1]["Last-Event-ID"], "boot:5");
  assert.equal(seen[1]["X-Room-Token"], "tok");
  assert.ok(states.includes(CONNECTING));
  s.close();
  assert.equal(s.readyState, CLOSED);
});

test("a 403 ends the stream for good; a 503 and a network error are retried", async () => {
  let forbidden = 0;
  const f = new SseStream("/events", {sleep: instant, fetchFn: async () => { forbidden++; return response([], {status: 403}); }});
  await until(() => f.readyState === CLOSED);
  await new Promise((r) => setTimeout(r, 30));
  assert.equal(forbidden, 1);
  let tries = 0;
  const r = new SseStream("/events", {sleep: instant, fetchFn: async () => {
    tries++;
    if (tries === 1) return response([], {status: 503});
    if (tries === 2) throw new TypeError("network");
    return response([], {hold: new Promise(() => {})});
  }});
  let opened = false; r.onopen = () => { opened = true; };
  await until(() => opened);
  assert.equal(tries, 3);
  assert.equal(r.readyState, OPEN);
  r.close();
});

test("a redirect is refused by the fetch and never retried with the token elsewhere", async () => {
  let init;
  const s = new SseStream("/events", {sleep: instant, fetchFn: async (_p, i) => { init = i; throw new TypeError("redirect mode is set to error"); }});
  await until(() => init);
  assert.equal(init.redirect, "error");
  s.close();
});

test("close aborts the request", async () => {
  let signal;
  const s = new SseStream("/events", {sleep: instant, fetchFn: async (_p, i) => { signal = i.signal; return response([], {hold: new Promise(() => {})}); }});
  await until(() => signal);
  s.close();
  assert.equal(signal.aborted, true);
  assert.equal(s.readyState, CLOSED);
});

// ---- the id is committed at the blank line, not at the id: line (Fable F1), and close() stops delivery (F2) ----
const resumeIds = async (bodies) => {      // the Last-Event-ID each successive connection sent, for the given response bodies
  const sent = []; let n = 0;
  const s = new SseStream("/api/chair/oc/feed", {sleep: instant, fetchFn: async (_p, init) => {
    sent.push(init.headers["Last-Event-ID"]);
    return n < bodies.length ? response([enc.encode(bodies[n++])]) : response([], {hold: new Promise(() => {})});
  }});
  await until(() => sent.length > bodies.length);
  s.close();
  return sent;
};

test("an event cut off before its blank line does not move the resume id: the reconnect sends the OLD one", async () => {
  const sent = await resumeIds(["id: boot:5\nevent: feed\ndata: {}\n\n", "id: boot:9\nevent: feed\ndata: {\"half\"\n"]);
  assert.deepEqual(sent, [undefined, "boot:5", "boot:5"]);
});

test("a complete event moves the resume id to the NEW one and carries it", async () => {
  const got = [], sent = []; let n = 0;
  const s = new SseStream("/events", {sleep: instant, fetchFn: async (_p, init) => {
    sent.push(init.headers["Last-Event-ID"]);
    return n++ === 0 ? response([enc.encode("id: boot:5\ndata: a\n\nid: boot:6\ndata: b\n\n")]) : response([], {hold: new Promise(() => {})});
  }});
  s.addEventListener("message", (e) => got.push([e.data, e.lastEventId]));
  await until(() => sent.length >= 2);
  s.close();
  assert.deepEqual(got, [["a", "boot:5"], ["b", "boot:6"]]);
  assert.equal(sent[1], "boot:6");
});

test("an id with no data still commits at its blank line, and an id holding a NUL is ignored", async () => {
  assert.deepEqual(await resumeIds(["id: only:1\n\n"]), [undefined, "only:1"]);
  assert.deepEqual(await resumeIds(["id: ok:1\ndata: x\n\n", "id: bad\u0000id\ndata: y\n\n"]), [undefined, "ok:1", "ok:1"]);
});

test("after close() the rest of an already-read chunk is not delivered", async () => {
  const got = [];
  const s = new SseStream("/events", {sleep: instant, fetchFn: async () => response([enc.encode("data: one\n\ndata: two\n\ndata: three\n\n")], {hold: new Promise(() => {})})});
  s.addEventListener("message", (e) => { got.push(e.data); if (got.length === 1) s.close(); });
  await until(() => got.length >= 1);
  await new Promise((r) => setTimeout(r, 30));
  assert.deepEqual(got, ["one"]);
  assert.equal(s.readyState, CLOSED);
});
