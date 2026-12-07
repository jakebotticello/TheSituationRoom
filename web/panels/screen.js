// panels/screen.js — the literal screen of a room chair. The feed is raw VT output, not a transcript;
// this small terminal keeps the cursor/grid semantics the cockpit needs without importing a second app.
import {room, api} from "/web/room.js";

const decoder = () => new TextDecoder("utf-8");

export class VtScreen {
  constructor(cols = 120, rows = 36) { this.resize(cols, rows); }
  resize(cols, rows) {
    cols = Math.max(20, Number(cols) || 120); rows = Math.max(8, Number(rows) || 36);
    const old = this.grid || [];
    this.cols = cols; this.rows = rows;
    this.grid = Array.from({length: rows}, (_, y) => Array.from({length: cols}, (_, x) => old[y]?.[x] || " "));
    this.x = Math.min(this.x || 0, cols - 1); this.y = Math.min(this.y || 0, rows - 1);
    this.saved = this.saved || {x: 0, y: 0}; this.pending = this.pending || "";
  }
  reset() { this.grid = Array.from({length: this.rows}, () => Array(this.cols).fill(" ")); this.x = this.y = 0; this.pending = ""; }
  scroll() { this.grid.shift(); this.grid.push(Array(this.cols).fill(" ")); this.y = this.rows - 1; }
  lineFeed() { if (++this.y >= this.rows) this.scroll(); }
  put(ch) { if (this.x >= this.cols) { this.x = 0; this.lineFeed(); } this.grid[this.y][this.x++] = ch; }
  eraseLine(mode) {
    const from = mode === 1 ? 0 : this.x, to = mode === 0 ? this.cols : this.x + 1;
    for (let x = from; x < to; x++) this.grid[this.y][x] = " ";
  }
  eraseDisplay(mode) {
    if (mode === 2 || mode === 3) { this.reset(); return; }
    if (mode === 0) { this.eraseLine(0); for (let y = this.y + 1; y < this.rows; y++) this.grid[y].fill(" "); }
    if (mode === 1) { this.eraseLine(1); for (let y = 0; y < this.y; y++) this.grid[y].fill(" "); }
  }
  csi(params, final) {
    const clean = params.replace(/^[?>!]/, ""), nums = clean.split(";").map((n) => n === "" ? 0 : Number(n));
    const n = (i = 0, fallback = 1) => Number.isFinite(nums[i]) && nums[i] !== 0 ? nums[i] : fallback;
    if (final === "A") this.y = Math.max(0, this.y - n());
    else if (final === "B") this.y = Math.min(this.rows - 1, this.y + n());
    else if (final === "C") this.x = Math.min(this.cols - 1, this.x + n());
    else if (final === "D") this.x = Math.max(0, this.x - n());
    else if (final === "E") { this.y = Math.min(this.rows - 1, this.y + n()); this.x = 0; }
    else if (final === "F") { this.y = Math.max(0, this.y - n()); this.x = 0; }
    else if (final === "G" || final === "`") this.x = Math.min(this.cols - 1, n() - 1);
    else if (final === "d") this.y = Math.min(this.rows - 1, n() - 1);
    else if (final === "H" || final === "f") { this.y = Math.min(this.rows - 1, n(0) - 1); this.x = Math.min(this.cols - 1, n(1) - 1); }
    else if (final === "J") this.eraseDisplay(nums[0] || 0);
    else if (final === "K") this.eraseLine(nums[0] || 0);
    else if (final === "s") this.saved = {x: this.x, y: this.y};
    else if (final === "u") { this.x = this.saved.x; this.y = this.saved.y; }
    else if (final === "P") this.grid[this.y].splice(this.x, n(), ...Array(n()).fill(" "));
    else if (final === "@") this.grid[this.y].splice(this.x, 0, ...Array(n()).fill(" ")), this.grid[this.y].length = this.cols;
    else if (final === "X") for (let x = this.x; x < Math.min(this.cols, this.x + n()); x++) this.grid[this.y][x] = " ";
    else if (final === "S") for (let i = 0; i < n(); i++) this.scroll();
  }
  write(text) {
    const input = this.pending + text; this.pending = "";
    for (let i = 0; i < input.length; i++) {
      const ch = input[i];
      if (ch === "\x1b") {
        if (i + 1 >= input.length) { this.pending = input.slice(i); break; }
        const kind = input[++i];
        if (kind === "[") {
          let j = i + 1; while (j < input.length && !/[\x40-\x7e]/.test(input[j])) j++;
          if (j >= input.length) { this.pending = input.slice(i - 1); break; }
          this.csi(input.slice(i + 1, j), input[j]); i = j;
        } else if (kind === "]") {
          let j = i + 1; while (j < input.length && input[j] !== "\x07" && !(input[j] === "\x1b" && input[j + 1] === "\\")) j++;
          if (j >= input.length) { this.pending = input.slice(i - 1); break; }
          i = input[j] === "\x1b" ? j + 1 : j;
        } else if (kind === "7") this.saved = {x: this.x, y: this.y};
        else if (kind === "8") { this.x = this.saved.x; this.y = this.saved.y; }
        else if (kind === "D") this.lineFeed();
        else if (kind === "M") { if (this.y > 0) this.y--; else { this.grid.pop(); this.grid.unshift(Array(this.cols).fill(" ")); } }
        else if (kind === "c") this.reset();
      } else if (ch === "\r") this.x = 0;
      else if (ch === "\n" || ch === "\x0b" || ch === "\x0c") this.lineFeed();
      else if (ch === "\b") this.x = Math.max(0, this.x - 1);
      else if (ch === "\t") this.x = Math.min(this.cols - 1, (Math.floor(this.x / 8) + 1) * 8);
      else if (ch >= " " && ch !== "\x7f") this.put(ch);
    }
  }
  text() { return this.grid.map((row) => row.join("").replace(/\s+$/, "")).join("\n").replace(/\s+$/, ""); }
}

export function decode64(value, td) {
  const raw = atob(value || ""), bytes = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
  return td.decode(bytes, {stream: true});
}

export function mount(root) {
  root.innerHTML = `<div class="screen-toolbar"><span data-screen-status>Screen idle</span><span class="spacer"></span><span data-screen-hint>Waiting for the screen…</span><button class="screen-stop" type="button" data-screen-stop disabled>Stop turn</button></div>
    <pre class="chair-screen" data-chair-screen aria-label="Chair screen"></pre>
    <div class="screen-keys" aria-label="Terminal keys" hidden><button data-key="escape">Esc</button><button data-key="left">←</button><button data-key="up">↑</button><button data-key="down">↓</button><button data-key="right">→</button><button data-key="enter">Enter</button></div>
    <div class="screen-say" hidden><textarea data-screen-say rows="2" aria-label="Message to this seat" placeholder="No terminal behind this seat. Type a message · Enter sends, Shift+Enter adds a line"></textarea><button type="button" data-screen-send>Send</button><span class="screen-say-result" data-screen-say-result role="status"></span></div>`;
  const pre = root.querySelector("[data-chair-screen]"), status = root.querySelector("[data-screen-status]"), stopButton = root.querySelector("[data-screen-stop]"), hint = root.querySelector("[data-screen-hint]"), keyRow = root.querySelector(".screen-keys");
  const sayRow = root.querySelector(".screen-say"), sayBox = root.querySelector("[data-screen-say]"), sayButton = root.querySelector("[data-screen-send]"), sayResult = root.querySelector("[data-screen-say-result]");
  let writable = null, row = null, source = null, generation = null, terminal = new VtScreen(), td = decoder(), outbox = "", sending = false, binding = 0, stopping = false, saying = false;
  // Input is offered only once the first feed event says this seat has a terminal behind its Screen (readonly_screen); until
  // then, and for a stream or Codex seat, the screen takes no focus and no keys. Focus goes in once, on that first writable event.
  const setWritable = (on) => {
    writable = on; keyRow.hidden = !on; sayRow.hidden = on;   // a seat with no terminal gets the say box instead of keys
    hint.textContent = on ? "Click the screen, then type" : "Read-only: no terminal behind this seat";
    if (on) { pre.tabIndex = 0; pre.setAttribute("role", "textbox"); pre.setAttribute("aria-label", "Interactive chair screen"); pre.focus(); }
    else { pre.removeAttribute("tabindex"); pre.removeAttribute("role"); pre.setAttribute("aria-label", "Chair screen, read-only"); outbox = ""; }
  };
  const paint = () => { pre.textContent = terminal.text() || "Waiting for screen output…"; };
  const close = () => { if (source) source.close(); source = null; outbox = ""; sending = false; };
  const paintStop = () => { stopButton.disabled = stopping || !row?.instance || generation == null; stopButton.textContent = stopping ? "Stopping…" : "Stop turn"; };
  // One POST in flight per binding (oc#78): keys typed while it is out wait in `outbox` and go together, in order, when
  // it returns, so a slow round trip makes bigger batches instead of a queue of POSTs. A failed POST names itself and
  // frees the slot for the keys typed after it (cxc2 23920); only a rebind (close) drops the outbox.
  const pump = () => {
    if (sending || !outbox || !row?.instance || generation == null) return;
    const token = binding, target = row.instance, gen = generation, keys = outbox;
    outbox = ""; sending = true; status.textContent = `Sending to ${target}…`;
    api.post("/api/chair/keys", {chair: target, generation: gen, keys}).then((out) => {
      if (token === binding) status.textContent = `${target} · generation ${gen} · ${out.bytes ?? keys.length} byte${(out.bytes ?? keys.length) === 1 ? "" : "s"} sent`;
    }, (e) => {
      if (token === binding) status.textContent = `Not sent · ${e.message}`;
    }).finally(() => { if (token === binding) { sending = false; pump(); } });
  };
  // The say box (read-only seats): one POST /api/say per click, the same path and echo rule as the Conversation composer.
  // The draft leaves the box only on a confirmed echo (seq and kind "say"); a failed or unconfirmed send keeps it. The
  // binding token guards the async completion, so a rebind can neither clear new text nor show an old seat's result.
  const sayReport = (text, bad) => { sayResult.textContent = text; sayResult.classList.toggle("bad", !!bad); };
  const resetSay = () => { saying = false; sayBox.value = ""; sayButton.disabled = false; sayReport("", false); };
  const sendSay = async () => {
    const body = sayBox.value.trim();
    if (writable !== false || saying || !body || !row?.instance) return;
    const token = binding, target = row.instance;
    saying = true; sayButton.disabled = true; sayReport(`Sending to ${target}…`, false);
    try {
      const out = await api.post("/api/say", {chair: target, kind: "say", body});
      if (token !== binding) return;
      if (!out || out.seq == null || out.kind !== "say") { sayReport(`The daemon said OK but its answer has no ${out && out.seq == null ? "seq" : "matching kind"}. Do not assume ${target} got it`, true); return; }
      if (sayBox.value.trim() === body) sayBox.value = "";   // text typed while it was out stays
      sayReport(`say #${out.seq} → ${[].concat(out.to).join(", ")}`, false);
    } catch (e) {
      if (token === binding) sayReport(`NOT SENT · ${e.message}`, true);
    } finally { if (token === binding) { saying = false; sayButton.disabled = false; } }
  };
  sayButton.addEventListener("click", sendSay);
  sayBox.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); sendSay(); } });
  const send = (keys) => { if (writable !== true || !keys || !row?.instance || generation == null) return; outbox += keys; pump(); };
  const keyValue = (e) => {
    const named = {Enter: "\r", Escape: "\x1b", ArrowUp: "\x1b[A", ArrowDown: "\x1b[B", ArrowRight: "\x1b[C", ArrowLeft: "\x1b[D", Backspace: "\x7f", Tab: "\t", Delete: "\x1b[3~", Home: "\x1b[H", End: "\x1b[F", PageUp: "\x1b[5~", PageDown: "\x1b[6~"};
    if (named[e.key]) return named[e.key];
    if (e.ctrlKey && !e.altKey && !e.metaKey && /^[a-z]$/i.test(e.key)) return String.fromCharCode(e.key.toUpperCase().charCodeAt(0) - 64);
    return !e.ctrlKey && !e.altKey && !e.metaKey && e.key.length === 1 ? e.key : "";
  };
  const hasSelection = () => {
    const selected = getSelection();
    return !!selected && !selected.isCollapsed && pre.contains(selected.anchorNode) && pre.contains(selected.focusNode);
  };
  pre.addEventListener("keydown", (e) => {
    const ctrl = e.ctrlKey && !e.altKey && !e.metaKey, key = e.key.toLowerCase();
    if (ctrl && key === "c" && hasSelection()) return;
    if (ctrl && key === "v") return; // Let the paste event carry actual clipboard text.
    if (ctrl && key === "d") { e.preventDefault(); return; } // EOF needs an explicit raw-send affordance.
    const keys = keyValue(e); if (!keys) return;
    e.preventDefault();
    if (e.key === "Escape") e.stopPropagation();
    send(keys);
  });
  pre.addEventListener("paste", (e) => { const text = e.clipboardData?.getData("text"); if (!text) return; e.preventDefault(); send(text); });
  const screenKeys = {escape: "\x1b", left: "\x1b[D", up: "\x1b[A", down: "\x1b[B", right: "\x1b[C", enter: "\r"};
  root.querySelector(".screen-keys").addEventListener("click", (e) => { const b = e.target.closest("[data-key]"); if (b) { send(screenKeys[b.dataset.key]); pre.focus(); } });
  stopButton.addEventListener("click", async () => {
    if (stopping || !row?.instance || generation == null) return;
    const token = binding, target = row.instance, gen = generation;
    stopping = true; paintStop(); status.textContent = `Stopping ${target}'s current turn…`;
    try {
      const out = await api.post("/api/chair/interrupt", {chair: target, generation: gen});
      if (token !== binding) return; // The modal followed a handoff while this request was in flight.
      status.textContent = `${target} · generation ${gen} · stop sent${out?.event ? ` · ${out.event}` : ""}`;
    } catch (e) {
      if (token !== binding) return;
      status.textContent = `Stop refused · ${e.message}`;
    } finally {
      if (token === binding) { stopping = false; paintStop(); }
    }
  });
  return {
    start(next) {
      binding++; close(); row = next; generation = null; writable = null; keyRow.hidden = true; sayRow.hidden = true; resetSay(); pre.removeAttribute("tabindex"); hint.textContent = "Waiting for the screen…"; stopping = false; terminal = new VtScreen(); td = decoder(); paint(); paintStop();
      if (!row?.instance) { status.textContent = "No chair selected"; return; }
      const token = binding, target = row.instance;
      status.textContent = `Connecting to ${target}…`;
      const stream = room.stream(`/api/chair/${encodeURIComponent(target)}/feed`); source = stream;
      stream.addEventListener("feed", (e) => {
        if (token !== binding || source !== stream) return;
        try {
          const chunk = JSON.parse(e.data); generation = chunk.generation; paintStop();
          if (writable === null) setWritable(chunk.readonly_screen !== true);
          terminal.resize(chunk.cols, chunk.rows); if (chunk.reset) { terminal.reset(); td = decoder(); }
          terminal.write(decode64(chunk.data, td)); room.whenFree(paint);
          if (!stopping) status.textContent = `${target} · generation ${generation} · ${terminal.cols}×${terminal.rows}`;
        } catch (err) { status.textContent = `Screen unreadable · ${err.message}`; }
      });
      stream.addEventListener("feed_error", (e) => { if (token !== binding || source !== stream) return; try { status.textContent = `Screen unavailable · ${JSON.parse(e.data).detail}`; } catch (_) { status.textContent = "Screen unavailable"; } });
      stream.onerror = () => { if (token === binding && source === stream) status.textContent = generation == null ? `Screen unavailable for ${target}` : `Reconnecting to ${target}…`; };
    },
    stop() { binding++; close(); row = null; generation = null; writable = null; sayRow.hidden = true; resetSay(); stopping = false; paintStop(); status.textContent = "Screen idle"; },
  };
}
