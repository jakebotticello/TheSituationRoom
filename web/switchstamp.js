// switchstamp.js — P54-50: where a room switch spends its time. A switch is a full page navigation into the target room, so the
// OLD page logs `switch_start` and puts one id in the target's URL (?_sw=), and the NEW page logs one `switch` line once its dashboard
// and boot id are painted: marks since the navigation began (Navigation Timing t0), plus the five slowest requests by PATH only.
// Lines go to frame.log through the frame's js_api (FrameApi.stamp); outside the frame they are a console.info.
const ID = /^[\w.-]{1,80}$/, MAX = 600;
// A line written before the frame's bridge is up (pywebview adds window.pywebview.api after the page starts) waits in `held`, at most
// HOLD lines, and goes out in order on pywebviewready: the new page's one `switch` line can be ready before the bridge is.
const HOLD = 8, held = [];
function flush() {
  while (held.length) {
    try { window.pywebview.api.stamp(held.shift()); } catch (_) { /* best effort, line by line */ }
  }
}
export const out = {line(text) {
  try {
    const api = window.pywebview?.api;
    if (api?.stamp) api.stamp(text);
    else if (held.length < HOLD) { held.push(text); window.addEventListener("pywebviewready", flush, {once: true}); }
  } catch (_) { /* the log is best effort: a switch never waits on it */ }
  console.info(text);
}};
const marks = {};
let id = "-", reported = false;

// First write wins: a later state read or reconnect never moves a stamp.
export function mark(name) { if (!(name in marks)) marks[name] = performance.now(); }

// The old page, before it navigates (and before any probe of the target): -> the switch id to carry in the URL.
export function begin(from, to, at = Date.now()) {
  const sw = `${from}-${to}-${at}`.replace(/[^\w.-]/g, "_").slice(0, 80);
  out.line(`switch_start from=${from} to=${to} sw=${sw} at=${at}`);
  return sw;
}
export function cancel(sw) { out.line(`switch_cancel sw=${sw}`); }
export function withId(url, sw) { const u = new URL(url); u.searchParams.set("_sw", sw); return u.href; }

// The new page, once at its top: take the id from the URL and leave the address clean (a reload is not the same switch).
export function adopt() {
  const q = new URLSearchParams(location.search), v = q.get("_sw");
  if (v === null) return;
  id = ID.test(v) ? v : "-";
  q.delete("_sw");
  const rest = q.toString();
  history.replaceState(null, "", location.pathname + (rest ? "?" + rest : "") + location.hash);
}

const ms = (v) => Number.isFinite(v) ? Math.round(v) : "-";
const path = (url) => { try { return new URL(url).pathname; } catch (_) { return "?"; } };     // never the query or fragment: a query can carry a token

export function line(roomId, view, nav = performance.getEntriesByType("navigation")[0] || {}, res = performance.getEntriesByType("resource")) {
  // path:blocked/wait/duration in ms; blocked and wait are "-" where the browser hides the request phases
  const slow = [...res].sort((a, b) => b.duration - a.duration).slice(0, 5)
    .map((r) => `${path(r.name)}:${ms(r.requestStart ? r.requestStart - r.startTime : NaN)}/${ms(r.requestStart ? r.responseStart - r.requestStart : NaN)}/${ms(r.duration)}`);
  const head = `switch room=${roomId} sw=${id} t0=${ms(performance.timeOrigin)} html=${ms(nav.responseStart)} dcl=${ms(nav.domContentLoadedEventEnd)}`
    + ` start=${ms(marks.start)} events=${ms(marks.events)} state_sent=${ms(marks.state_sent)} state_recv=${ms(marks.state_recv)}`
    + ` content=${ms(marks.content)} view=${view} res=${res.length}`;
  let text = `${head} slow=${slow.join(",")}`;
  while (text.length > MAX && slow.length) { slow.pop(); text = `${head} slow=${slow.join(",")}`; }
  return text.slice(0, MAX);
}

// The page calls this each time the room's status says it holds a state: the FIRST such call waits for two animation frames (the paint
// of the dashboard and the boot pill that status just wrote), stamps `content`, and reports. A hidden page paints nothing, so it does not wait.
export function painted(roomId, view) {
  if (reported) return;
  reported = true;
  const done = () => { mark("content"); out.line(line(roomId, view)); };
  if (document.visibilityState === "hidden") setTimeout(done, 0);
  else requestAnimationFrame(() => requestAnimationFrame(done));
}
