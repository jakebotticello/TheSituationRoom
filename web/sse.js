// A header-capable EventSource (R5 / P36-1). The browser's EventSource cannot send X-Room-Token, and the room's private GETs need it,
// so this reads the same text/event-stream with fetch. What it keeps from EventSource: addEventListener / onopen / onerror / close,
// readyState (0 connecting, 1 open, 2 closed), the event's data / lastEventId, UTF-8 decoding across chunk edges, comment lines,
// multi-line data, \n \r\n and \r line ends, and a reconnect that sends Last-Event-ID so the server resumes. Differences, on purpose:
// the request is redirect:"error" (a redirect rejects the fetch, so the token never travels to another origin), a 4xx ends the stream
// for good (the token is wrong or the route is gone; retrying cannot fix it), and the retry delay is this file's own backoff.
export const CONNECTING = 0, OPEN = 1, CLOSED = 2;
const BACKOFF_MS = [1000, 2000, 5000];

export class SseStream {
  // `headers` is a function so a reconnect sends the token as it is then; `fetchFn` and `sleep` are for the tests.
  constructor(path, {headers = () => ({}), fetchFn = (...a) => fetch(...a), sleep = (ms) => new Promise((r) => setTimeout(r, ms))} = {}) {
    this.path = path; this.headers = headers; this.fetchFn = fetchFn; this.sleep = sleep;
    this.readyState = CONNECTING; this.lastEventId = "";
    this.onopen = null; this.onerror = null; this.listeners = new Map();
    this.abort = new AbortController();
    this.run();
  }
  addEventListener(type, fn) { if (!this.listeners.has(type)) this.listeners.set(type, []); this.listeners.get(type).push(fn); }
  close() { this.readyState = CLOSED; this.abort.abort(); }
  emitError(detail) { if (this.onerror) { try { this.onerror({detail}); } catch (_) { /* a handler never stops the stream */ } } }
  dispatch(type, data) {
    if (this.readyState === CLOSED) return;          // a closed stream delivers nothing more, even from a chunk already read
    const event = {type, data, lastEventId: this.lastEventId};
    for (const fn of this.listeners.get(type) || []) { try { fn(event); } catch (_) { /* one listener never stops the others */ } }
  }
  async run() {
    for (let failures = 0; this.readyState !== CLOSED;) {
      let permanent = false;
      try {
        const r = await this.fetchFn(this.path, {
          cache: "no-store", redirect: "error", signal: this.abort.signal,
          headers: {Accept: "text/event-stream", ...(this.lastEventId ? {"Last-Event-ID": this.lastEventId} : {}), ...this.headers()},
        });
        if (this.readyState === CLOSED) return;
        if (!r.ok) { permanent = r.status >= 400 && r.status < 500; throw new Error(`HTTP ${r.status}`); }
        if (!r.body) throw new Error("no body");
        this.readyState = OPEN; failures = 0;
        if (this.onopen) { try { this.onopen({}); } catch (_) { /* a handler never stops the stream */ } }
        await this.read(r.body.getReader());
      } catch (e) {
        if (this.readyState === CLOSED) return;
        this.emitError(e.message);
        if (permanent) { this.readyState = CLOSED; return; }
      }
      if (this.readyState === CLOSED) return;
      this.readyState = CONNECTING;
      this.emitError("stream ended");
      await this.sleep(BACKOFF_MS[Math.min(failures++, BACKOFF_MS.length - 1)]);
    }
  }
  async read(reader) {
    const text = new TextDecoder("utf-8"); let buf = "", data = [], type = "", pending = null;      // pending: an id: line's value, committed only at the blank line
    const line = (l) => {
      if (l === "") {
        if (pending !== null) { this.lastEventId = pending; pending = null; }
        if (data.length) this.dispatch(type || "message", data.join("\n"));
        data = []; type = ""; return;
      }
      if (l[0] === ":") return;
      const i = l.indexOf(":"), field = i < 0 ? l : l.slice(0, i);
      let value = i < 0 ? "" : l.slice(i + 1); if (value[0] === " ") value = value.slice(1);
      if (field === "data") data.push(value);
      else if (field === "event") type = value;
      else if (field === "id" && !value.includes("\0")) pending = value;
    };
    for (;;) {
      const {value, done} = await reader.read();
      if (done) break;
      buf += text.decode(value, {stream: true});
      for (let m; (m = /\r\n|\n|\r(?!$)/.exec(buf));) { line(buf.slice(0, m.index)); buf = buf.slice(m.index + m[0].length); }   // a trailing \r waits for its \n
    }
  }
}
