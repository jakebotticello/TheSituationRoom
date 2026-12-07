// The terminal pane's page (orch#161). Served at http://localhost:<port>/terminal inside the cockpit pane's iframe, with its own token
// (the <meta name="terminal-token">); it never touches the room token or any room API. xterm.js and its fit addon are the vendored
// globals Terminal and FitAddon. Output is read with fetch (the token rides a header, which EventSource cannot send); keys go out as
// one POST in flight at a time, batched, the way panels/screen.js sends a chair's keys. No innerHTML anywhere: the page has no HTML
// injection point, which is what lets its policy allow inline styles (xterm builds <style> elements).
const token = document.querySelector('meta[name="terminal-token"]')?.content || "";
const headers = {"X-Terminal-Token": token, "Content-Type": "application/json"};
const note = document.getElementById("note");
const status = document.createElement("div");
status.id = "status";
note.after(status);
const say = (text) => { if (!halted) status.textContent = text; };      // the halt notice stays up: a later Ended or Closed line must not hide it
const closer = document.createElement("button");
closer.id = "close"; closer.type = "button"; closer.textContent = "Close terminal";
status.after(closer);
closer.onclick = async () => {
  if (!session || ended) return;
  closer.disabled = true;
  try {
    const out = await post("close", {session});
    if (!out.ended) throw new Error("the room did not echo an end");
    ended = true; say(`Closed (exit ${out.ended.exit ?? "unknown"}). Press any key to start a new terminal.`);
  } catch (e) { say(`Close: ${e.message}`); }
  finally { closer.disabled = false; }
};

const term = new Terminal({cursorBlink: true, scrollback: 5000, fontFamily: 'Consolas, "Cascadia Mono", monospace', fontSize: 14,
  theme: {background: "#0b1626", foreground: "#d9e5f4"}});
const fit = new FitAddon.FitAddon();
term.loadAddon(fit);
term.open(document.getElementById("t"));
fit.fit();

let halted = false, session = null, cursor = null, ended = false, outbox = "", sending = false, generation = 0;

async function post(verb, body) {
  const r = await fetch(`/api/terminal/${verb}`, {method: "POST", headers, body: JSON.stringify(body)});
  const out = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(out.detail || `${verb} refused (${r.status})`), {status: r.status});
  return out;
}

const CHUNK = 16384;    // UTF-16 units per input POST: at most 64 KB as UTF-8, the server's limit
const utf8 = (s) => new TextEncoder().encode(s).length;

const b64 = (s) => { const raw = atob(s), bytes = new Uint8Array(raw.length); for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i); return bytes; };

async function pump() {
  if (sending || !outbox || !session || ended) return;
  let end = Math.min(outbox.length, CHUNK);
  if (end < outbox.length && /[\ud800-\udbff]/.test(outbox[end - 1])) end--;     // never split a surrogate pair
  const data = outbox.slice(0, end), sid = session, mine = generation;
  sending = true;
  let ok = false;
  try {
    const echo = await post("in", {session: sid, data});
    const want = utf8(data);
    if (echo.bytes !== want) throw new Error(`the room took ${echo.bytes} of ${want} bytes`);
    ok = true;
  } catch (e) {
    // A refusal (4xx) wrote nothing; anything else may have reached the shell, so it is not resent. Either way the
    // rest of the queue is dropped: later bytes must not run after an earlier chunk that did not land.
    // A failure from an older generation (Close, then a key started a new one) says nothing about the current session: it halts nothing,
    // and its batch is dropped, never replayed.
    if (mine === generation) {
      if (e.status === 404 || e.status === 409) {                // the session is over and nothing reached it: a key starts a fresh one
        ended = true; say("The terminal has ended. Press any key to start a new terminal.");
      } else {
        halted = true;
        status.textContent = (`Input stopped: check the shell, then reload this pane. ${e.status >= 400 && e.status < 500 ? "Not sent" : "Delivery unknown"}: ${e.message}`);
      }
    }
  } finally {
    if (mine === generation) outbox = ok ? outbox.slice(end) : "";      // the batch leaves only once its outcome is known
    sending = false;
    if (ok || mine !== generation) pump();                       // the current generation's queue may have been waiting on this send
  }
}

async function stream(mine) {
  while (mine === generation && !ended) {
    try {
      const r = await fetch(`/api/terminal/out?session=${encodeURIComponent(session)}` + (cursor === null ? "" : `&cursor=${cursor}`), {headers: {"X-Terminal-Token": token}});
      if (!r.ok) throw new Error(`output refused (${r.status})`);
      const reader = r.body.getReader(), td = new TextDecoder();
      let buf = "";
      for (;;) {
        const {value, done} = await reader.read();
        if (done || mine !== generation) break;
        buf += td.decode(value, {stream: true});
        let cut;
        while ((cut = buf.indexOf("\n\n")) >= 0) {
          const block = buf.slice(0, cut); buf = buf.slice(cut + 2);
          const kind = /^event: (.*)$/m.exec(block)?.[1], data = /^data: (.*)$/m.exec(block)?.[1];
          if (!kind || !data) continue;
          const body = JSON.parse(data);
          if (kind === "out") { if (body.reset) term.reset(); term.write(b64(body.data)); cursor = body.cursor; }
          else if (kind === "end") { ended = true; say(`Ended (${body.reason}${body.exit == null ? "" : `, exit ${body.exit}`}). Press any key to start a new terminal.`); }
        }
      }
    } catch (e) { say(`Output stream: ${e.message}; retrying`); }
    if (!ended && mine === generation) await new Promise((r) => setTimeout(r, 1000));
  }
}

async function start() {
  generation++;
  const mine = generation;
  ended = false; cursor = null; outbox = ""; session = null;     // a key typed while the open is in flight waits; it never goes to the dead session
  try {
    const view = await post("open", {cols: term.cols, rows: term.rows});
    session = view.session;
    say(view.attached ? "Reattached to the running terminal." : "");
    stream(mine);
    pump();                              // keys typed while the open was in flight
  } catch (e) { say(`Could not open the terminal: ${e.message}`); ended = true; }
}

term.onData((d) => {
  if (halted) return;                   // after a failed send nothing more goes in until the pane is reloaded
  if (ended) { start(); return; }       // a key after an end starts a fresh one
  outbox += d; pump();
});
term.attachCustomKeyEventHandler((e) => {
  if (e.type === "keydown" && e.ctrlKey && !e.altKey && e.key.toLowerCase() === "c" && term.hasSelection()) {
    navigator.clipboard?.writeText(term.getSelection()); return false;      // copy, not ^C, while text is selected
  }
  if (e.type === "keydown" && e.ctrlKey && !e.altKey && e.key.toLowerCase() === "v") return false;   // the browser's paste event carries the text
  return true;
});

let resizeTimer = null, sent = "";
const sendSize = () => {
  const size = `${term.cols}x${term.rows}`;
  if (!session || ended || size === sent) return;
  sent = size;
  post("resize", {session, cols: term.cols, rows: term.rows}).catch((e) => say(`Resize: ${e.message}`));
};
new ResizeObserver(() => { fit.fit(); clearTimeout(resizeTimer); resizeTimer = setTimeout(sendSize, 100); }).observe(document.getElementById("t"));

start();
