// panels/pushbroker.js — the Push Broker column's joint push and denial log (P36-26 landing B, owner room:802321).
// Pure: the markup comes from the one cache-only GET /api/steward/pushlog answer ({rows, cut, limit, rooms}), so node tests the exact HTML.
// It decides nothing itself (the broker stays the sole grant owner); the control half's Approve/Deny (G137 P3) only asks the room that owns the request, and
// judges that room's echo. A bounded sample is never drawn as
// the whole log: every room says when it was read and how many older rows it kept back, and the merged log says how many it cut.
// controlHtml (P36-26 C) draws ONE room's live grant and waiting requests from GET /api/push/status, with Approve and Deny per live ask (the Desk's own answer path)
// and, beside a live grant, the owner's +4h and +24h (P36-63).
import {fmtDateTime} from "../time.js";
import {esc} from "../links.js";

export const PATH = "/api/steward/pushlog";
export const STATUS_PATH = "/api/push/status";
const KICKER = '<span class="telemetry-kicker">Push Broker</span>';

// "5m" / "3h" / "2d" for a span of seconds.
const span = (secs) => secs < 120 ? `${secs}s` : secs < 7200 ? `${Math.floor(secs / 60)}m` : secs < 172800 ? `${Math.floor(secs / 3600)}h` : `${Math.floor(secs / 86400)}d`;
// ... since an epoch-seconds sample time; "" when the time is not a number.
export function ago(at, now = Date.now()) {
  return Number.isFinite(at) ? span(Math.max(0, Math.floor(now / 1000 - at))) : "";
}

// A countdown from whole seconds left: "23h 41m", "4m 05s", "40s".
export function clock(secs) {
  const s = Math.max(0, Math.floor(secs)), h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60);
  return h ? `${h}h ${String(m).padStart(2, "0")}m` : m ? `${m}m ${String(s % 60).padStart(2, "0")}s` : `${s}s`;
}

const unavailable = (why) => `${KICKER}<p class="pb-unavailable">Unavailable: ${esc(why)}</p>`;
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

// One line per room that was read, even a room with no pushes: when it was read and what that read left out.
function roomLine(r, now) {
  const when = ago(r.sampled_at, now);
  const shown = r.rows === 0 ? "no pushes in this sample" : `${plural(r.rows, "row")} sampled`;
  const more = r.more > 0 ? ` · +${r.more} older not shown` : "";
  return `<li class="pb-room" data-room="${esc(r.room)}"><b>${esc(r.room)}</b> <span>as of ${when ? esc(when) + " ago" : "an unknown time"} · ${esc(shown)}${esc(more)}</span></li>`;
}

// A push_refused event carries no status field; it reads "refused" (the event's own word, never an owner "denied" decision). Anything else
// without a status says so, never a blank or a "pb-undefined" class.
const statusOf = (r) => r.status || (r.event === "push_refused" ? "refused" : "unreported");

function logRow(r) {
  const when = fmtDateTime(r.ts), oid = String(r.commit_oid ?? "").slice(0, 12), status = statusOf(r);
  const detail = [r.chair, r.destination, r.ref, oid].filter((x) => x).map(esc).join(" · ");
  return `<li class="pb-row" data-room="${esc(r.room)}" data-id="${esc(r.id)}"><span class="pb-when">${esc(when)}</span> <b class="pb-room-name">${esc(r.room)}</b>`
    + ` <span class="pb-status pb-${esc(status)}">${esc(status)}</span> <span class="pb-detail">${detail}</span>`
    + `${r.reason ? ` <em class="pb-reason">${esc(r.reason)}</em>` : ""}</li>`;
}

// The column's HTML from one view {data, error}. A failed read says why; rooms:[] says no room was sampled, never "no pushes".
export function logHtml(view, now = Date.now()) {
  const data = view?.data;
  if (!data) return unavailable(view?.error || "reading the Steward's cache");
  const rooms = Array.isArray(data.rooms) ? data.rooms : [], rows = Array.isArray(data.rows) ? data.rows : [];
  if (!rooms.length) return `${KICKER}<p class="pb-empty">No room has been sampled yet, so nothing is known about pushes.</p>`;
  const cut = data.cut > 0 ? `<p class="pb-cut">${esc(plural(data.cut, "older row"))} cut at the log limit of ${esc(data.limit)}.</p>` : "";
  const body = rows.length ? `<ul class="pb-rows">${rows.map(logRow).join("")}</ul>` : `<p class="pb-empty">No pushes in the rooms' samples.</p>`;
  return `${KICKER}<ul class="pb-rooms">${rooms.map((r) => roomLine(r, now)).join("")}</ul>${body}${cut}`;
}

// Seconds left on an expiry. expires_utc, broker_now and age_s are epoch seconds on the broker's clock (Store utc=time.time), so the broker's clock
// when the page read the answer is broker_now + age_s, and the page's own wait since is (now - at) / 1000. Never the tap time plus 24 h.
// null when any term is not a number: the time is then unknown, never "plenty left".
export function remaining(expires, status, at, now = Date.now()) {
  const done = [expires, status?.data?.broker_now, status?.age_s, at].every(Number.isFinite);
  return done ? expires - (status.data.broker_now + status.age_s + (now - at) / 1000) : null;
}

const left = (secs) => secs === null ? `<span class="pb-left pb-unknown">time unknown</span>` : secs <= 0 ? `<span class="pb-left pb-expired">expired</span>`
  : `<span class="pb-left">${esc(clock(secs))} left</span>`;

// The countdowns an observed snapshot draws, as [{key, secs}]: the grant's and each waiting request's (secs null = time unknown). Any other state has none.
export function countdowns(view, now = Date.now()) {
  const status = view?.data, data = status?.state === "observed" ? status.data : null;
  if (!data) return [];
  const rows = Array.isArray(data.pending) ? data.pending.map((p) => ({key: p.request_id, secs: remaining(p.expires_utc, status, view.at, now)})) : [];
  return data.grant ? [{key: `grant:${data.grant.expires_utc}`, secs: remaining(data.grant.expires_utc, status, view.at, now)}, ...rows] : rows;
}

// A waiting request gets Approve and Deny only while it is live (a read no older than STALE_S) and this arc has a Desk ask for it. A request with
// no ask says so, and an unexpired one on a read that is no longer live says it is waiting for a fresh read (a tab coming back after a while).
// The buttons are decideButtons': the tap's recheck is decideStep over localRow, and the answer goes to the Desk's own path.
function pendingRow(p, status, at, now, ui, live) {
  const secs = remaining(p.expires_utc, status, at, now), ask = Object.hasOwn(status.asks || {}, p.request_id) ? status.asks[p.request_id] : null;
  const act = secs === null || secs <= 0 ? "" : !live ? `<em class="pb-unknown">not live: waiting for a fresh read</em>` : typeof ask === "string" && ask
    ? decideButtons(status.room_id, p, ask, ui)
    : `<em class="pb-noask">no Desk ask for this request</em>`;
  return `<li class="pb-req" data-request="${esc(p.request_id)}"><b>${esc(p.destination)}</b> <span class="pb-oid">${esc(String(p.commit_oid ?? "").slice(0, 12))}</span> ${left(secs)}${act}</li>`;
}

// A request the cache still holds after a failed poll (P57-9): said as last seen, never as live. No countdown, no button and no action slot, and
// never pendingRow, which counts down and can draw a fresh-read prompt.
const lastSeenRow = (p) => `<li class="pb-req pb-lastseen" data-request="${esc(p.request_id)}"><b>${esc(p.destination)}</b> <span class="pb-oid">${esc(String(p.commit_oid ?? "").slice(0, 12))}</span> <em class="pb-unknown">last seen waiting, not live</em></li>`;

// The room's own /api/push/status view as the one-room control row the Steward column's tap judgment (decideStep, armedValid, openable) already reads.
// null unless the read is an observed snapshot; the buttons never draw from anything else.
export function localRow(view) {
  const status = view?.data;
  return status?.state === "observed" ? {room: status.room_id, sampled_at: view.at / 1000, read_s: 0, state: status.state, reason: status.reason, age_s: status.age_s, data: status.data, asks: status.asks} : null;
}

// An age in whole minutes, "under 1m" first: the text then moves once a minute, so a stopped clock leaves it honest.
const coarse = (aged) => aged < 60 ? "under 1m" : aged < 7200 ? `${Math.floor(aged / 60)}m` : span(aged);

// The control half from one view {data: the /api/push/status answer, error, at: when this page read it, in ms}. Only an observed snapshot shows
// timers or action slots; a last-observed one says so and draws nothing live, and a failed read draws nothing at all.
// `ui` is the page's decision state {armed, busy, note: {text, bad}}: the last outcome is said above the card on every state, until the next tap.
export function controlHtml(view, now = Date.now(), ui = {}) {
  const note = ui.note ? `<p class="pb-decide-note${ui.note.bad ? " pb-bad" : ""}">${esc(ui.note.text)}</p>` : "";
  return note + controlBody(view, now, ui);
}
function controlBody(view, now, ui) {
  const status = view?.data;
  if (!status) return unavailable(view?.error || "reading the broker status");
  const room = `<b class="pb-ctl-room">${esc(status.room_id)}</b>`;
  if (status.state === "unavailable") return unavailable(status.reason || "the broker reports no state");
  if (status.state !== "observed" && status.state !== "last-observed") return unavailable("the broker status has an unknown state");
  const aged = Number.isFinite(status.age_s) && Number.isFinite(view.at) ? Math.max(0, Math.floor(status.age_s + (now - view.at) / 1000)) : null;
  const age = aged === null ? "" : coarse(aged);
  if (status.state === "last-observed") {
    const seen = Array.isArray(status.data?.pending) ? status.data.pending : [];
    return `${KICKER}<p class="pb-ctl-stale">Room ${room}: last observed${age ? ` ${esc(age)} ago` : ""}, not a live grant${status.reason ? `: ${esc(status.reason)}` : ""}.</p>`
      + (seen.length ? `<ul class="pb-reqs">${seen.map(lastSeenRow).join("")}</ul>` : "");
  }
  const data = status.data, pending = Array.isArray(data?.pending) ? data.pending : [];
  if (!data) return unavailable("the broker status carried no data");
  const g = data.grant, secs = g ? remaining(g.expires_utc, status, view.at, now) : null;
  const live = ctlSample(localRow(view), now).live;
  const grant = !g ? `<p class="pb-grant pb-none">No live grant.</p>` : `<p class="pb-grant">Grant <b>${esc(g.destination)}</b> ${left(secs)}${live && secs > 0 ? extendButtons(g, ui) : ""}</p>`;
  const rows = pending.length ? `<ul class="pb-reqs">${pending.map((p) => pendingRow(p, status, view.at, now, ui, live)).join("")}</ul>` : `<p class="pb-empty">No push request is waiting.</p>`;
  return `${KICKER}<p class="pb-ctl-head">Room ${room} only · as of ${age ? esc(age) + " ago" : "an unknown time"}</p>${grant}${rows}`;
}

// P36-26 2a: each room's control sample in the Steward's push log answer (data.control: [{room, sampled_at, read_s, state, reason, age_s, data, asks}]).
// sampled_at is the control's own time in epoch SECONDS (never a log row's), so remaining() gets at = sampled_at * 1000 and a status whose age_s also
// carries the seconds the link read took; the total source age is age_s + read_s + the page's wait since sampled_at. A clock runs only for an
// observed sample no older than STALE_S with every term finite; anything else is "last observed", with no clock and no button.
export const STALE_S = 180;
export function ctlSample(row, now = Date.now()) {
  const ok = [row?.sampled_at, row?.age_s, row?.read_s, row?.data?.broker_now].every(Number.isFinite);
  const total = ok ? row.age_s + row.read_s + now / 1000 - row.sampled_at : null;
  return {total, live: row?.state === "observed" && total !== null && total <= STALE_S,
    secs: (expires) => remaining(expires, {data: {broker_now: row?.data?.broker_now}, age_s: ok ? row.age_s + row.read_s : NaN}, row?.sampled_at * 1000, now)};
}
const ctlRows = (data) => Array.isArray(data?.control) ? data.control : [];
// True while any room has a live sample: the page's clock runs for as long as this holds (a sample going stale is a change the clock must paint).
export const ctlAnyLive = (data, now = Date.now()) => ctlRows(data).some((r) => ctlSample(r, now).live);
// The one-click recheck: this request is in that room's CURRENT live sample, unexpired, with the same ask the button was drawn from.
export function openable(row, requestId, ask, now = Date.now()) {
  const s = ctlSample(row, now), p = (row?.data?.pending || []).find((q) => q.request_id === requestId);
  return s.live && !!p && s.secs(p.expires_utc) > 0 && Object.hasOwn(row.asks || {}, requestId) && row.asks[requestId] === ask;
}

// G137 P3: the owner's Approve and Deny, on a live, unexpired request that has this arc's Desk ask. The broker still owns scope, expiry and the first
// answer; this half only draws the buttons and judges the room's echo. A tap carries room, request, ask and destination as the card drew them.
export const DECIDE_PATH = "/api/push/decide";
// A confirming Approve inside this many ms of the arming tap does nothing and leaves the same arm: a double-click is one gesture, not a confirmation.
// The stamp is the ORIGINAL arming's (`armed.at`); no repaint or read resets it. Shared by the room card and the Steward column.
export const DWELL_MS = 500;
const sameArm = (a, room, p, ask) => !!a && a.room === room && a.request === p.request_id && a.ask === ask && a.destination === p.destination;
// One request's two decide buttons (Open is built in ctlRequest). The first Approve tap arms "Confirm approve <destination> · 24h" (it grants 24 h of push); Deny is one click. `busy` disables both.
function decideButtons(room, p, ask, ui) {
  const at = `data-room="${esc(room)}" data-request="${esc(p.request_id)}" data-ask="${esc(ask)}" data-destination="${esc(p.destination)}"`;
  const off = ui?.busy ? " disabled" : "", armed = sameArm(ui?.armed, room, p, ask);
  return `<button type="button" class="pb-approve${armed ? " pb-armed" : ""}" data-decide="approve" ${at}${off}>${armed ? `Confirm approve ${esc(p.destination)} · 24h` : "Approve"}</button>`
    + `<button type="button" class="pb-deny" data-decide="deny" ${at}${off}>Deny</button>`;
}

// What one tap on a decide button does, judged against the CURRENT sample at the moment of the tap: "ignore" (a decision is already in flight),
// "stale" (the request is no longer live and unexpired with the same ask: repaint, clear any arming), "arm" (first Approve tap), or "post" (a Deny, or
// the confirming Approve for the same room, request, ask and destination, at least DWELL_MS after the arming) with the exact body. A confirming tap
// inside the dwell is "ignore": nothing is sent and the arming stays.
export function decideStep(row, ui, d, now = Date.now()) {
  if (ui?.busy) return {step: "ignore"};
  const p = (row?.data?.pending || []).find((q) => q.request_id === d.request);
  if (!p || !openable(row, d.request, d.ask, now) || p.destination !== d.destination || (d.decide !== "approve" && d.decide !== "deny")) return {step: "stale"};
  const body = {room: d.room, request: d.request, action: d.decide};
  if (d.decide === "approve" && sameArm(ui?.armed, d.room, p, d.ask) && now - ui.armed.at < DWELL_MS) return {step: "ignore"};
  if (d.decide === "deny" || sameArm(ui?.armed, d.room, p, d.ask)) return {step: "post", body, ask: d.ask};      // the ask stays LOCAL click context: the POST is still {room, request, action}
  return {step: "arm", armed: {room: d.room, request: d.request, ask: d.ask, destination: p.destination, at: now}};
}

// An arming survives a clock repaint only while its request is still live and unexpired with the same ask and destination.
export function armedValid(armed, data, now = Date.now()) {
  const row = (data?.control || []).find((r) => r.room === armed?.room), p = (row?.data?.pending || []).find((q) => q.request_id === armed?.request);
  return !!p && p.destination === armed.destination && openable(row, armed.request, armed.ask, now);
}

// The room's echo to a decision, judged only on what the ROOM said: it must name this room and request and one of four states. A confirmed or settled
// echo must also carry the CLICKED ask (`ask`, the page's own click context, never sent), a publication of published or pending, and an outcome that fits
// its state: the action's own word when confirmed, another terminal word when settled. Anything else is "unknown", never a success.
// -> {text, bad}; the caller refreshes the log once after any outcome.
const WORDS = {approve: "approved", deny: "denied"}, TERMINAL = ["approved", "denied", "approval_expired", "approval_cancelled"];
export function decideNote(echo, body, ask) {
  const word = body.action === "approve" ? "Approved" : "Denied";
  if (!echo || echo.room !== body.room || echo.request !== body.request || echo.action !== body.action) {
    return {bad: true, text: `No answer confirmed for ${body.room}: the reply did not match this request. Read the log before trying again.`};
  }
  if (echo.state === "confirmed" || echo.state === "settled") {
    const fits = echo.state === "confirmed" ? echo.outcome === WORDS[body.action] : TERMINAL.includes(echo.outcome) && echo.outcome !== WORDS[body.action];
    if (!(typeof ask === "string" && ask && echo.ask === ask && ["published", "pending"].includes(echo.publication) && fits)) {
      return {bad: true, text: `No answer confirmed for ${body.room}: the reply did not match the request you clicked. Read the log before trying again.`};
    }
  }
  if (echo.state === "confirmed") {
    return {bad: false, text: `${word} on ${body.room}.${echo.publication === "pending" ? " The decision stands; the log is still catching up." : ""}`};
  }
  if (echo.state === "settled") return {bad: true, text: `Not ${body.action === "approve" ? "approved" : "denied"} on ${body.room}: it was already ${echo.outcome}.`};
  if (echo.state === "refused") return {bad: true, text: `Refused: ${echo.detail || "no reason given"}.`};
  return {bad: true, text: `No answer confirmed for ${body.room}${echo.detail ? ": " + echo.detail : ""}. Read the log before trying again.`};
}

// P36-63: the owner's +4h and +24h on the room card's live, unexpired grant. A button carries the expiry it was drawn beside, and the broker adds only while
// that is still the grant's expiry, so an old card or a second tap adds nothing. `busy` disables both.
export const EXTEND_PATH = "/api/push/extend";
const extendButtons = (g, ui) => [4, 24].map((h) => ` <button type="button" class="pb-extend" data-extend="${h}" data-expires="${esc(g.expires_utc)}"${ui?.busy ? " disabled" : ""}>+${h}h</button>`).join("");

// What one tap on an extend button does against the CURRENT view: "ignore" (a tap is already in flight), "stale" (that grant is no longer shown live and
// unexpired with the expiry the button carried) or "post" with the exact body.
export function extendStep(row, ui, d, now = Date.now()) {
  if (ui?.busy) return {step: "ignore"};
  const g = row?.data?.grant, s = ctlSample(row, now);
  if (!g || !s.live || !(s.secs(g.expires_utc) > 0) || String(g.expires_utc) !== d.expires) return {step: "stale"};
  return {step: "post", body: {hours: Number(d.extend), expires_utc: g.expires_utc}};
}

// The room's echo to an extension, judged on this room, the asked hours and, when added, exactly that much more than the expiry sent.
// -> {text, bad}; anything else is unconfirmed, never a success and never "nothing added".
export const EXTEND_UNCONFIRMED = "Extension unconfirmed; read the card before tapping again.";
export function extendNote(echo, body, room) {
  const mine = echo?.room === room && echo.hours === body.hours;
  if (mine && echo.status === "extended" && echo.expires_utc === body.expires_utc + body.hours * 3600) return {bad: false, text: `Added ${body.hours}h. Expires ${fmtDateTime(echo.expires_utc * 1000)}.`};
  if (mine && echo.status === "refused" && typeof echo.reason === "string" && echo.reason) return {bad: true, text: `Nothing added: ${echo.reason}.`};
  return {bad: true, text: EXTEND_UNCONFIRMED};
}

// The Control card's receipt rule for an answer to a push-approval ask (POST /api/desk/answer). The echo is the answer: a status the broker recorded,
// a publication of published or pending, the recorded room id when published, and `ask`, the card's click context. Never builds a success from click data, never from a 200.
// -> {ok: true, text, pending, opposite}, `opposite` when the recorded status is not the one clicked; {ok: false, text} for any receipt that does not fit.
const VERDICTS = {approved: "Approved for 24 hours; explicitly resubmit the push", denied: "Denied",
  approval_expired: "Approval expired; explicitly resubmit for a new ask", approval_cancelled: "Approval cancelled; review and explicitly resubmit"};
export function deskReceipt(echo, disposition, ask) {
  const pending = echo?.publication === "pending";
  if (!echo || !Object.hasOwn(VERDICTS, echo.status) || !["published", "pending"].includes(echo.publication) || !Array.isArray(echo.answered)
      || echo.answered.length !== (pending ? 0 : 1) || (!pending && !/^room:\d+$/.test(echo.answered[0])) || echo.ask !== ask) {
    return {ok: false, text: "No answer confirmed: the reply did not match the request you clicked. Read the log before trying again."};
  }
  const opposite = echo.status !== WORDS[disposition];
  return {ok: true, pending, opposite, text: VERDICTS[echo.status] + (opposite ? "; your click did not change the earlier decision" : "")
    + (pending ? "; room publication pending" : `; recorded ${echo.answered[0]}`)};
}

function ctlRequest(room, p, s, row, ui) {
  const secs = s.live ? s.secs(p.expires_utc) : null, ask = Object.hasOwn(row.asks || {}, p.request_id) ? row.asks[p.request_id] : null;
  const act = !s.live || secs === null || secs <= 0 ? "" : typeof ask === "string" && ask
    ? `<button type="button" class="pb-open-room" data-open-room="${esc(room)}" data-request="${esc(p.request_id)}" data-ask="${esc(ask)}">Open ${esc(room)}</button>${decideButtons(room, p, ask, ui)}`
    : `<em class="pb-noask">no Desk ask for this request</em>`;
  return `<li class="pb-req" data-request="${esc(p.request_id)}"><b>${esc(p.destination)}</b> <span class="pb-oid">${esc(String(p.commit_oid ?? "").slice(0, 12))}</span>${s.live ? " " + left(secs) : ""}${act}</li>`;
}

// One room's block: its own explicit line for every state (unavailable, last observed or stale, live, no data), never a blank.
function ctlRoom(room, row, now, ui) {
  const head = `<b class="pb-ctl-room">${esc(room)}</b>`, li = (body) => `<li class="pb-croom" data-room-ctl="${esc(room)}">${body}</li>`;
  if (!row) return li(`${head} control not sampled`);
  if (row.state === "unavailable") return li(`${head} control unavailable: ${esc(row.reason || "no reason given")}`);
  if (!row.data) return li(`${head} control carried no data`);
  const s = ctlSample(row, now), g = row.data.grant, pending = Array.isArray(row.data.pending) ? row.data.pending : [];
  const when = s.total === null ? "at an unknown time" : `${coarse(Math.max(0, Math.floor(s.total)))} ago`;
  const state = s.live ? `as of ${when}` : `last observed ${when}, not live${row.reason ? `: ${esc(row.reason)}` : ""}`;
  const grant = !g ? `<p class="pb-grant pb-none">No live grant.</p>` : `<p class="pb-grant">Grant <b>${esc(g.destination)}</b>${s.live ? " " + left(s.secs(g.expires_utc)) : ""}</p>`;
  const rows = pending.length ? `<ul class="pb-reqs">${pending.map((p) => ctlRequest(room, p, s, row, ui)).join("")}</ul>` : `<p class="pb-empty">No push request is waiting.</p>`;
  const more = row.data.pending_omitted > 0 ? `<p class="pb-omitted">${esc(row.data.pending_omitted)} more pending, not shown</p>` : "";
  return li(`${head} · ${state}${grant}${rows}${more}`);
}

// The Steward column's control top half: one block per room the log knows (a control row, or a sampled room with none). No `control` field at all
// (an older Steward) reads "not sampled yet", never "no grants".
// `ui` is the page's decision state {armed, busy, note: {text, bad}}: the last outcome is said above the rooms until the next tap.
export function controlRoomsHtml(data, now = Date.now(), ui = {}) {
  const note = ui.note ? `<p class="pb-decide-note${ui.note.bad ? " pb-bad" : ""}">${esc(ui.note.text)}</p>` : "";
  if (!Array.isArray(data?.control)) return `${note}<p class="pb-control-pending">Control not sampled yet.</p>`;
  const byRoom = new Map(data.control.map((r) => [r.room, r]));
  const names = [...new Set([...byRoom.keys(), ...(Array.isArray(data.rooms) ? data.rooms.map((r) => r.room) : [])])].sort();
  return names.length ? `${note}<ul class="pb-crooms">${names.map((n) => ctlRoom(n, byRoom.get(n), now, ui)).join("")}</ul>` : `${note}<p class="pb-control-pending">No room has sent control yet.</p>`;
}

// One read when the window turns out to be the Steward's, then on refresh() (the page's own minute timer); an older read is dropped.
// No collector or timer of its own. The log and the control half share one reader and keep their own state.
function reader(path, {api, active, repaint}) {
  const st = {data: null, error: "", at: 0, stamp: 0, tried: false};
  async function refresh() {
    if (!active()) return;
    st.tried = true;
    const mine = ++st.stamp;
    try {
      const out = await api.get(path);
      if (mine !== st.stamp) return;
      st.data = out; st.error = ""; st.at = Date.now();
    } catch (e) {
      if (mine !== st.stamp) return;
      st.data = null; st.error = e.message;       // a failed read drops the old answer: an old cache is never drawn as live
    }
    repaint();
  }
  return {view: () => ({data: st.data, error: st.error}), at: () => st.at, refresh, ensure: () => { if (!st.tried) refresh(); }};
}

export const init = (ctx) => reader(PATH, ctx);

// The control half's reader: the same view plus `at`, when this page read the answer, which the timers need.
export function initControl(ctx) {
  const r = reader(STATUS_PATH, ctx);
  return {...r, view: () => ({...r.view(), at: r.at()})};
}
