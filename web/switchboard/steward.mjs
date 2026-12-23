// The Steward page: what the machine-level Steward reports about itself and the rooms it manages, with its settings, seat recovery
// and restart. The views are pure (health and project rows in, escaped HTML out) so node can test them; the page below fetches,
// paints and posts. A read that fails is named on the page, never shown as an empty card.
export const POLL_MS = 5000;

export const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));

// The machine's working zone, as the cockpit writes it (web/time.js fmtDateTime: mm/dd/yy HH:MM). This origin doesn't serve time.js, so the zone
// comes in the health answer (time_zone, the machine config's, P49-23); an answer without one, an older Steward, reads UTC like the daemon's default.
export const fmtEt = (epochSeconds, zone = "UTC") => {
  const d = new Date(epochSeconds * 1000);
  return `${new Intl.DateTimeFormat("en-US", {timeZone: zone, day: "2-digit", month: "2-digit", year: "2-digit"}).format(d)} ${new Intl.DateTimeFormat("en-GB", {timeZone: zone, hour: "2-digit", minute: "2-digit", hourCycle: "h23"}).format(d)}`;
};

const short = (text) => String(text ?? "").slice(0, 12);

// GET /api/health -> the Steward card. Only what the Steward reports: version, selected install, boot, process, start time.
export function stewardView(health) {
  if (!health || typeof health.version !== "string" || typeof health.boot_id !== "string" || !Number.isFinite(health.started)
      || !health.installed || typeof health.installed !== "object")
    throw new Error("the Steward's health answer is missing or malformed");
  const installed = health.installed.error ? `unreadable: ${health.installed.error}` : health.installed.ref ? short(health.installed.ref) : "nothing installed";
  const rows = [["Running Version", short(health.version)], ["Installed Version", installed], ["Boot", short(health.boot_id)],
                ["Process", health.pid ?? "unknown"], ["Started", fmtEt(health.started, health.time_zone || "UTC")]];
  return `<h2>Steward Service</h2><dl class="kv">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>`;
}

// GET /api/health's flags -> the flags card: the four switchboard flags as this boot read them. Read-only; the flags file is the owner's,
// edited outside any seat. A Steward that predates the flags says so, never all-off.
const FLAGS = [["letters", "Letters Between Rooms"], ["telegram", "Telegram"], ["universal", "Universal Docs"], ["canon", "Canon MCP"]];
const SOURCES = {file: "from the flags file", env: "from a test override", default: "default", unknown: "source unknown"};
export function settingsView(health) {
  const flags = health?.flags;
  if (flags === undefined)
    return `<h2>Switchboard Flags</h2><p class="msg warn">Unavailable: this Steward does not report its flags. They show after its next start on a newer version.</p>`;
  if (!flags || typeof flags !== "object" || Object.keys(flags).length !== FLAGS.length
      || FLAGS.some(([name]) => typeof flags[name]?.on !== "boolean" || !Object.hasOwn(SOURCES, flags[name]?.source)))
    throw new Error("the Steward's flags answer is missing or malformed");
  const row = ([name, label]) => `<dt>${esc(label)}</dt><dd><span class="${flags[name].on ? "up" : "down"}">${flags[name].on ? "on" : "off"}</span>`
    + ` <span class="dim">${esc(SOURCES[flags[name].source])}</span></dd>`;
  return `<h2>Switchboard Flags</h2><p class="dim">Effective since this Steward start. A change to the flags file takes effect at the next Steward start.</p>`
    + `<dl class="kv">${FLAGS.map(row).join("")}</dl>`;
}

// GET /api/health's components -> the agent card. The Steward agent is the OC of the builtin Steward room, which room.host runs on its own
// port beside this switchboard; the owner talks to it in that room's own window, the way they talk to any OC, and this card only takes them there
// (target _top: the whole cockpit window moves, as the room picker does). It is never a registry room, so there is nothing to create. A
// switchboard with no host composed reports no components: the Steward host isn't running.
export function agentView(health) {
  const head = `<h2>Steward Agent</h2>`;
  if (health?.components === undefined) return head + `<p class="msg warn">The Steward host isn't running: this switchboard runs without it.</p>`;
  const steward = health.components?.steward;
  if (!steward || typeof steward.state !== "string" || !Number.isInteger(steward.port))
    throw new Error("the Steward's component answer is missing or malformed");
  if (steward.state !== "up")
    return head + `<p class="msg warn">The Steward is ${esc(steward.state)}${steward.reason ? `: ${esc(steward.reason)}` : ""}.</p>`;
  return head + `<p>You talk to the Steward in its own window, the same way you talk to an OC.</p>`
    + `<p><a class="button" data-steward-open href="http://127.0.0.1:${steward.port}/" target="_top">Open the Steward's window</a></p>`;
}

// GET /api/steward/settings -> the settings card: the owner's two Steward settings, editable. Save is one POST; only the switchboard's echo
// of what is on disk says it saved (tsar_Project_Canon §0.4). The timers that act on these values aren't installed yet, and the card says so.
export const SETTING_FIELDS = [["checkin_min", "Check in on every room every", "minutes", 5, 240],
                               ["grace_min", "Wake the Steward when a required seat has been empty for", "minutes", 1, 60]];
export const NOT_IN_EFFECT = "Not in effect yet: the Steward's check-in timer and the rooms' empty-seat timers aren't installed. These values are saved for them.";
export function stewardSettingsView(settings, result = null) {
  if (!settings || !["file", "default"].includes(settings.source)
      || SETTING_FIELDS.some(([key, , , low, high]) => !Number.isInteger(settings[key]) || settings[key] < low || settings[key] > high))
    throw new Error("the Steward's settings answer is missing or malformed");
  const field = ([key, label, unit, low, high]) => `<dt><label for="steward-${key}">${esc(label)}</label></dt><dd><input id="steward-${key}"`
    + ` data-setting="${key}" type="number" min="${low}" max="${high}" step="1" value="${settings[key]}"> ${esc(unit)}</dd>`;
  return `<h2>Steward Settings</h2><p class="dim"><span data-settings-source>${settings.source === "default" ? "Defaults: nothing has been saved yet." : "Saved."}</span> ${esc(NOT_IN_EFFECT)}</p>`
    + `<dl class="kv">${SETTING_FIELDS.map(field).join("")}</dl><p><button type="button" data-settings-save>Save</button></p>`
    + (result ? `<p class="msg ${result.ok ? "ok" : "warn"}" data-settings-result>${esc(result.text)}</p>` : "");
}

// A failed save is said inside the form the owner typed in: no read and no repaint, so what they typed stays, marked unconfirmed.
export const UNCONFIRMED = "Unconfirmed: the values below are what you typed.";
export function showSaveFailure(card, text) {
  card.querySelector("[data-settings-source]").textContent = UNCONFIRMED;
  let line = card.querySelector("[data-settings-result]");
  if (!line) { line = card.ownerDocument.createElement("p"); line.dataset.settingsResult = ""; card.append(line); }
  line.className = "msg warn";
  line.textContent = text;
}

// One POST of exactly the two values; the answer must read back as what was sent, from the file, or the save is not claimed.
export async function saveSettings(fetchFn, values) {
  const out = await body(await fetchFn("/api/steward/settings", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(values)}));
  if (out?.source !== "file" || SETTING_FIELDS.some(([key]) => out[key] !== values[key]))
    throw new Error("the Steward said OK, but its settings read back differently. Do not assume they changed.");
  return out;
}

// The restart card (G54). A restart stops this very host, so the POST's answer is only "the helper started"; success is claimed from the
// helper's receipt (it outlives the host) read back from the NEW host, and only when that receipt's boot is the live boot and is new.
export const RESTART_PATH = "/api/steward/restart";
export const RESTART_WAIT_MS = 150000, RESTART_POLL_MS = 2000;
export function restartView(step) {
  const head = `<h2>Restart the Steward</h2><p class="dim">Stops and starts the Steward host on the installed version. The Steward's window and this page drop for a minute.</p>`;
  const msg = step.text ? `<p tabindex="-1" class="msg ${step.ok ? "ok" : "warn"}" data-restart-result>${esc(step.text)}</p>` : "";
  if (step.step === "working") return head + `<p><button type="button" disabled>Restarting…</button></p>` + msg;
  if (step.step === "confirm")
    return head + `<p><button type="button" data-restart-go>Yes, restart the Steward</button> <button type="button" data-restart-cancel>Cancel</button></p>` + msg;
  return head + `<p><button type="button" data-restart-ask>Restart the Steward</button></p>` + msg;
}

// One POST of exactly {}: 202 with this op's id and the boot it saw, or the restart was not started.
export async function startRestart(fetchFn) {
  const out = await body(await fetchFn(RESTART_PATH, {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"}));
  if (typeof out?.op_id !== "string" || typeof out?.old_boot_id !== "string") throw new Error("the Steward said OK, but named no restart operation. Do not assume it restarted.");
  return out;
}

// GET /api/steward/restart -> {receipt, boot_id} for operation `op` -> {state: pending|ok|failed, text}. ok needs the receipt to be this op's,
// state ok, its boot equal to the live boot and neither the old boot nor the one seen before the click.
export function restartVerdict(answer, op) {
  const receipt = answer?.receipt;
  if (!receipt || receipt.op_id !== op.op_id) return {state: "pending", text: "Waiting for this restart's receipt."};
  if (receipt.state === "failed") {
    const restored = receipt.restored === true ? " The old Steward was started again." : receipt.restored === false ? ` Starting it again FAILED: ${receipt.restore_error || "no reason given"}. The Steward may be down.` : "";
    return {state: "failed", text: `Restart FAILED at ${receipt.phase || "an unknown phase"}: ${receipt.error || "no reason given"}.${restored}`};
  }
  if (receipt.state !== "ok") return {state: "pending", text: `Restarting (${receipt.state}).`};
  if (!receipt.boot_id || [receipt.old_boot_id, op.old_boot_id].includes(receipt.boot_id))
    return {state: "failed", text: "The helper said OK, but the boot is not new. Do not assume it restarted."};
  if (answer.boot_id !== receipt.boot_id)
    return {state: "failed", text: `The helper said OK for boot ${short(receipt.boot_id)}, but the Steward running is boot ${short(answer.boot_id)}.`};
  return {state: "ok", text: `Restarted. The Steward is on boot ${short(receipt.boot_id)} (was ${short(op.old_boot_id)}).`};
}

// Poll through the outage: a read that fails or is refused is the host being down, which a restart expects, and is never a verdict. Ends on
// ok, failed or the deadline ("no result"), and says which.
export async function watchRestart(fetchFn, op, {sleep, now, waitMs = RESTART_WAIT_MS, pollMs = RESTART_POLL_MS}) {
  const deadline = now() + waitMs;
  let last = "Waiting for this restart's receipt.";
  for (;;) {
    try {
      const verdict = restartVerdict(await read(fetchFn, RESTART_PATH), op);
      if (verdict.state !== "pending") return verdict;
      last = verdict.text;
    } catch (_) { last = "The Steward is down; that is expected during a restart."; }
    if (now() >= deadline) return {state: "failed", text: `No result after ${Math.round(waitMs / 1000)} s. Last seen: ${last} Check the TSaRSwitchboardRestart task and restart.json.`};
    await sleep(pollMs);
  }
}

// The seat card (P38-23). The restart card above restarts the host; this one reads the Steward's own OC seat and, when it is vacant or dead,
// asks the Steward room to bring it back (steward_seat.recover, unchanged). The POST's answer is acceptance only: a recovery is claimed once
// the seat reads up with a generation, and, after a fresh start of a seat that had one, a different generation (a resume keeps its own).
export const SEAT_PATH = "/api/steward/seat", SEAT_RECOVER_PATH = "/api/steward/seat/recover";
export const SEAT_WAIT_MS = 60000, SEAT_POLL_MS = 2000, RECOVER_POST_MS = 90000;
const RELEASED = "released, not started";     // steward_seat.RELEASED: the recover's 200 when the release held and the start did not
const SEAT_STATES = {vacant: "Vacant: nobody is in the Steward's seat.", dead: "Dead: the seat's process is gone.", up: "Up.",
                     unknown: "Unknown: the seat is changing or its state can't be read. It refreshes on its own."};
export function seatCheck(seat) {
  if (!seat || typeof seat.seat !== "string" || !seat.seat || !Object.hasOwn(SEAT_STATES, seat.state) || !(seat.generation === null || Number.isInteger(seat.generation)))
    throw new Error("the Steward's seat answer is missing or malformed");
  return seat;
}

// `step` is the last click's {working, ok, text, seat, generation}. The button is offered only for a vacant or dead seat. A result is shown
// only while the seat still reads as it did: a recovery (ok) while it is up on the same seat and generation it named, a failure while the
// seat is not up, so neither a stale REFUSED beside State: up nor an old "Recovered ... generation N" after the seat returns on M.
export function seatView(seat, step = null) {
  seatCheck(seat);
  const head = `<h2>Steward Seat</h2><dl class="kv"><dt>Seat</dt><dd>${esc(seat.seat)}</dd><dt>State</dt><dd><span class="${seat.state === "up" ? "up" : "down"}">${esc(seat.state)}</span>`
    + ` <span class="dim">${esc(SEAT_STATES[seat.state])}</span></dd><dt>Generation</dt><dd>${esc(seat.generation ?? "none")}</dd></dl>`;
  const offered = seat.state === "vacant" || seat.state === "dead";
  const button = step?.working ? `<p><button type="button" disabled>Recovering…</button></p>`
    : offered ? `<p><button type="button" data-seat-recover>Recover the Steward seat</button></p>` : "";
  const shown = step?.text && (step.working || (step.ok ? seat.state === "up" && seat.seat === step.seat && seat.generation === step.generation : seat.state !== "up"));
  return head + button + (shown ? `<p tabindex="-1" class="msg ${step.ok || step.working ? "ok" : "warn"}" data-seat-result>${esc(step.text)}</p>` : "");
}

// One POST of exactly {}. 200 with outcome started or recovered and how resume or fresh, for a named seat, or the recovery was not started. A
// request that never completes is UNRESOLVED (the seat may have been started) and is never retried here.
export async function startRecover(fetchFn) {
  let response;
  try { response = await fetchFn(SEAT_RECOVER_PATH, {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}", signal: AbortSignal.timeout(RECOVER_POST_MS)}); }
  catch (e) { throw Object.assign(new Error(`the request did not complete (${e.message}), so the seat may or may not have been started. Read the card; do not assume.`), {unresolved: true}); }
  const out = await body(response);          // a non-2xx throws here, as a refusal; a 2xx with no readable body is null: the seat may already be starting
  if (out === null) throw Object.assign(new Error(`the Steward answered HTTP ${response.status} but its answer could not be read, so the seat may or may not have been started. Read the card; do not assume.`), {unresolved: true});
  if (out?.outcome === RELEASED)           // the dead seat was released and its start failed: the seat moved, so this is no refusal
    throw Object.assign(new Error(`the seat was released but its start failed (${out.reason ?? "no reason given"}). Read the card for the seat's state.`), {partial: true});
  if (typeof out?.seat !== "string" || !["started", "recovered"].includes(out.outcome) || !["resume", "fresh"].includes(out.how))
    throw new Error(`the Steward said OK but did not report a started seat (${out?.outcome ?? "no outcome"}${out?.reason ? `: ${out.reason}` : ""}). Do not assume it recovered.`);
  return out;
}

// before = the seat read at the click, post = the accepted POST, after = a later read -> {state: ok|pending|failed, text}.
export function recoverVerdict(before, post, after) {
  if (after.seat !== before.seat || post.seat !== before.seat) return {state: "failed", text: `The seat changed during the recovery: ${before.seat}, ${post.seat}, ${after.seat}. Do not assume it recovered.`};
  if (after.state !== "up") return {state: "pending", text: `Accepted (${post.outcome}, ${post.how}). Waiting for the seat to come up; it reads ${after.state}.`};
  if (!Number.isInteger(after.generation)) return {state: "failed", text: "The seat reads up but names no generation. Do not assume it recovered."};
  if (post.how === "fresh" && before.generation !== null && after.generation === before.generation)
    return {state: "failed", text: `A fresh start was accepted, but the seat is still on generation ${after.generation}. Do not assume it recovered.`};
  return {state: "ok", seat: after.seat, generation: after.generation, text: `Recovered. ${after.seat} is up on generation ${after.generation} (${post.how}).`};
}

// Poll the seat until it reads up, a verdict fails, or the deadline; a failed read is named, never a verdict.
export async function watchSeat(fetchFn, before, post, {sleep, now, waitMs = SEAT_WAIT_MS, pollMs = SEAT_POLL_MS}) {
  const deadline = now() + waitMs;
  let last = "Waiting for the seat to come up.";
  for (;;) {
    try {
      const verdict = recoverVerdict(before, post, seatCheck(await read(fetchFn, SEAT_PATH)));
      if (verdict.state !== "pending") return verdict;
      last = verdict.text;
    } catch (e) { last = `The seat could not be read: ${e.message}.`; }
    if (now() >= deadline) return {state: "failed", text: `Not recovered: the seat did not read up within ${Math.round(waitMs / 1000)} s. Last seen: ${last}`};
    await sleep(pollMs);
  }
}

// GET /api/projects -> the rooms card.
export function roomsView(rows) {
  if (!Array.isArray(rows) || rows.some((r) => !r || typeof r.id !== "string")) throw new Error("the Steward's room list is missing or malformed");
  if (!rows.length) return `<h2>Rooms</h2><p class="dim">No room is registered.</p>`;
  const row = (r) => `<tr><td><b>${esc(r.display_name || r.id)}</b><br><span class="dim">${esc(r.id)} · port ${esc(r.port)}</span>${r.hidden ? ' <span class="tag">hidden</span>' : ""}</td>`
    + `<td><span class="${r.up ? "up" : "down"}">${r.up ? "up" : "down"}</span></td><td>${esc(short(r.code_ref) || "unknown")}</td><td>${esc(r.error || "")}</td></tr>`;
  return `<h2>Rooms</h2><table><thead><tr><th>Room</th><th>Status</th><th>Version</th><th>Problem</th></tr></thead><tbody>${rows.map(row).join("")}</tbody></table>`;
}

// ?card=<id> (orch#217): the cockpit's Steward card frames this page showing one card. Only an id of a card on this page counts; anything
// else shows the whole page, never a blank one.
export const CARD_IDS = ["steward-seat", "steward-restart", "steward-settings", "settings-card", "agent-card", "rooms-card", "telegram-queue", "steward-card"];
export const cardParam = (search) => { const id = new URLSearchParams(search).get("card"); return CARD_IDS.includes(id) ? id : null; };

// ?op=<op_id>&old=<boot_id> on the restart card: resume watching a restart the cockpit saw submitted. Both must be plain ids, or it is a fresh card.
const ID = /^[\w.-]{1,64}$/;
export const resumeParam = (search) => { const q = new URLSearchParams(search), op_id = q.get("op"), old_boot_id = q.get("old");
                                         return ID.test(op_id ?? "") && ID.test(old_boot_id ?? "") ? {op_id, old_boot_id} : null; };

async function body(response) {
  let data = null;
  try { data = await response.json(); } catch (_) { /* not JSON: the status below names it */ }
  if (response.status === 401) throw new Error(data?.error || "the Steward refused this request");
  if (!response.ok || data?.error) throw new Error(data?.error || `HTTP ${response.status}`);
  return data;
}

export async function read(fetchFn, path) { return body(await fetchFn(path)); }

export const unavailable = (title, message) => `<h2>${esc(title)}</h2><p class="msg warn">Unavailable: ${esc(message)}</p>`;

// GET /api/telegram/queue -> {hidden, html}. A 404 means the Steward's telegram flag is off, so the card stays hidden; a refusal, a failed
// read or malformed metadata is named on the card and never shown as an empty queue. `loadView` supplies queue.mjs's queueView.
export async function queueCard(fetchFn, loadView) {
  let response;
  try { response = await fetchFn("/api/telegram/queue"); } catch (e) { return {hidden: false, html: unavailable("Telegram Queue", e.message)}; }
  if (response.status === 404) return {hidden: true, html: ""};
  try { return {hidden: false, html: (await loadView())(await body(response))}; }
  catch (e) { return {hidden: false, html: unavailable("Telegram Queue", e.message)}; }
}

import {startAppearance} from "./appearance.mjs";
export {themeParam, appearanceSnapshot, initialAppearance, parentOriginFor, appearanceFromMessage, applyAppearance, startAppearance} from "./appearance.mjs";

// ---- the page (browser only; the tests above run without a document) -------------------------------------------------------
if (typeof document !== "undefined") {
  const $ = (id) => document.getElementById(id);
  startAppearance(window);
  document.body.dataset.stewardReady = "1";      // the frame's render check (frame/host.py PAGE_MARK_JS): set only once this module has run
  const picked = cardParam(location.search);
  if (picked) { document.body.dataset.card = picked; $(picked).classList.add("card-pick"); }
  // one read per path; each card it feeds renders, or names its own failure
  const paint = async (path, cards, pick = (data) => data) => {
    let data, failure;
    try { data = pick(await read((...a) => fetch(...a), path)); } catch (e) { failure = e.message; }
    for (const [id, title, view] of cards) {
      try { $(id).innerHTML = failure === undefined ? view(data) : unavailable(title, failure); }
      catch (e) { $(id).innerHTML = unavailable(title, e.message); }
    }
  };
  const loadView = async () => (await import("/queue.mjs")).queueView;
  const paintQueue = async () => { const card = await queueCard((...a) => fetch(...a), loadView); $("telegram-queue").hidden = card.hidden; $("telegram-queue").innerHTML = card.html;
                                   $("card-note").hidden = picked !== "telegram-queue" || !card.hidden; };
  // The seat card is painted by the poll too, except while a recovery runs: its own click paints it then. seatBusy is checked again after the
  // read, so a poll that began before the click never paints over the working state.
  let seatStep = null, seatBusy = false, seatShown;
  const seatCard = $("steward-seat"), fetchNow = (...a) => fetch(...a);
  // written only when it changes, so the poll never takes focus off the seat's button or result
  const putSeat = (html) => { if (html !== seatShown) seatCard.innerHTML = seatShown = html; };
  // to a card's next control or result line after a click, never away from something the owner has focused elsewhere since
  const focusIn = (card, selector) => {
    if (document.activeElement === document.body || card.contains(document.activeElement)) card.querySelector(selector)?.focus();
  };
  const paintSeat = async () => {
    if (seatBusy) return;
    let html;
    try { html = seatView(await read(fetchNow, SEAT_PATH), seatStep); } catch (e) { html = unavailable("Steward Seat", e.message); }
    if (!seatBusy) putSeat(html);
  };
  const refresh = () => Promise.all([paint("/api/health", [["agent-card", "Steward Agent", agentView], ["steward-card", "Steward Service", stewardView],
                                                           ["settings-card", "Switchboard Flags", settingsView]]),
                                     paint("/api/projects", [["rooms-card", "Rooms", roomsView]], (data) => data?.projects),
                                     paintSeat(), paintQueue()]);
  refresh();
  setInterval(refresh, POLL_MS);
  seatCard.addEventListener("click", async (e) => {
    if (seatBusy || !e.target.closest("[data-seat-recover]")) return;
    seatBusy = true;
    let step;
    try {
      const before = seatCheck(await read(fetchNow, SEAT_PATH));
      putSeat(seatView(before, {working: true, text: "Asking the Steward room to bring the seat back…"}));
      const post = await startRecover(fetchNow);
      putSeat(seatView(before, {working: true, text: `Accepted (${post.outcome}, ${post.how}). Waiting for the seat to come up…`}));
      const verdict = await watchSeat(fetchNow, before, post, {sleep: (ms) => new Promise((r) => setTimeout(r, ms)), now: () => Date.now()});
      step = {ok: verdict.state === "ok", text: verdict.text, seat: verdict.seat, generation: verdict.generation};
    } catch (err) { step = {ok: false, text: `Recover ${err.unresolved ? "UNRESOLVED" : err.partial ? "PARTIAL" : "REFUSED"}: ${err.message}`}; }
    seatStep = step; seatBusy = false;
    await paintSeat();
    focusIn(seatCard, "[data-seat-result]");
  });
  // The settings card is painted on load and after a confirmed save only (from that save's verified echo), never by the poll, so a value
  // the owner is typing is never repainted away.
  const settingsCard = $("steward-settings");
  settingsCard.addEventListener("click", async (e) => {
    const save = e.target.closest("[data-settings-save]");
    if (!save) return;
    const values = Object.fromEntries([...settingsCard.querySelectorAll("[data-setting]")].map((input) => [input.dataset.setting, Number(input.value)]));
    save.disabled = true;
    try {
      const saved = await saveSettings(fetchNow, values);
      settingsCard.innerHTML = stewardSettingsView(saved, {ok: true, text: "Saved. " + NOT_IN_EFFECT});
    } catch (err) {
      showSaveFailure(settingsCard, `Save REFUSED: ${err.message}`);
      save.disabled = false;
    }
    focusIn(settingsCard, "[data-settings-save]");
  });
  paint("/api/steward/settings", [["steward-settings", "Steward Settings", stewardSettingsView]]);
  // The restart card is painted by its own clicks only, never by the poll: the host going down must not repaint it away.
  const restartCard = $("steward-restart");
  const paintRestart = (step, focus) => { restartCard.innerHTML = restartView(step); if (focus) focusIn(restartCard, focus); };
  paintRestart({step: "idle"});
  // Framed by the cockpit (orch#217), this page tells its parent the submitted op, because the cockpit reloads itself on the new boot and drops
  // this frame; the reloaded cockpit reopens the card with ?op=&old= and `watch` below shows that op's verdict from the helper's receipt.
  const tell = (message) => { const parentOrigin = location.ancestorOrigins?.[0]; if (parentOrigin) parent.postMessage(message, parentOrigin); };
  const watch = async (op) => {
    paintRestart({step: "working", text: "Restarting. The Steward is down for a minute; this page waits for the new boot."});
    const verdict = await watchRestart((...a) => fetch(...a), op, {sleep: (ms) => new Promise((r) => setTimeout(r, ms)), now: () => Date.now()});
    tell({steward: "restart-done", op_id: op.op_id});
    paintRestart({step: "idle", ok: verdict.state === "ok", text: verdict.text}, "[data-restart-result]");
  };
  restartCard.addEventListener("click", async (e) => {
    if (e.target.closest("[data-restart-ask]")) return paintRestart({step: "confirm"}, "[data-restart-cancel]");   // a repeated Enter cancels
    if (e.target.closest("[data-restart-cancel]")) return paintRestart({step: "idle"}, "[data-restart-ask]");
    if (!e.target.closest("[data-restart-go]")) return;
    paintRestart({step: "working", text: "Starting the restart helper…"});
    let op;
    try { op = await startRestart((...a) => fetch(...a)); }
    catch (err) { return paintRestart({step: "idle", ok: false, text: `Restart REFUSED: ${err.message}`}, "[data-restart-result]"); }
    tell({steward: "restart-op", op: {op_id: op.op_id, old_boot_id: op.old_boot_id}});
    await watch(op);
  });
  const resumed = picked === "steward-restart" ? resumeParam(location.search) : null;
  if (resumed) watch(resumed);
}
