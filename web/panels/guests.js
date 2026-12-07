// Settings > Guests (oc#202): add a guest by name, copy its join prompt, see its unread and last seen, revoke it. The room owns the registry
// (state/guests); the page paints GET /api/guests or the POST echo, never its own guess, and no token ever reaches it.
// Pure: its only import is the pure time.js, so node tests it directly. The name grammar mirrors guests.NAME_RE; the room's check decides.
import {fmtDateTime} from "../time.js";

export const NAME = /^[a-z][a-z0-9]{1,15}$/;

// The request for the form: {ok, body} or {ok: false, why}.
export function request(op, name) {
  const n = String(name ?? "").trim();
  if (!["add", "revoke", "invite", "unseat", "reseat"].includes(op)) return {ok: false, why: `Unknown action ${op}.`};
  if (op === "add" && !NAME.test(n)) return {ok: false, why: "A guest name is 2-16 lowercase letters and digits, starting with a letter."};
  if (!n) return {ok: false, why: "Name the guest."};   // revoke, unseat, reseat: any listed name goes through, the room decides
  return {ok: true, body: {op, name: n}};
}

// True only when the room's echo carries the guest the request named in the state it asked for.
export function confirmed(echo, body) {
  const g = echo?.guest;
  if (!g || g.name !== body.name) return false;
  if (body.op === "invite") return g.revoked === false && typeof echo.prompt === "string" && echo.prompt !== "";
  const fingerprint = typeof echo.fingerprint === "string";
  switch (body.op) {
    case "add": return g.revoked === false && fingerprint;
    case "reseat": return g.revoked === false && g.unseated === false && fingerprint;   // a new token, and the row is live again
    case "unseat": return g.revoked === true && g.unseated === true;     // credential ended, name kept
    default: return g.revoked === true && g.unseated === false;          // revoke for good: the unseated marker is gone too
  }
}

// What Settings offers on one row (P46-38): a live guest can be unseated or burned, an unseated one reseated or burned, a burned one nothing.
export const actions = (g) => g.revoked ? (g.unseated ? ["reseat", "revoke"] : []) : ["invite", "unseat", "revoke"];

// The page's words after a write the echo confirmed, and the verb for one the room refused.
export const done = (op, name) => ({
  add: added(name),
  unseat: `Unseated ${name}: its access has stopped and the name is kept.`,
  reseat: `Reseated ${name}. Click Copy join prompt on its row; the guest rejoins with that prompt.`,
  revoke: `Revoked ${name} for good.`,
}[op]);
export const failedVerb = {add: "added", unseat: "unseated", reseat: "reseated", revoke: "revoked"};

// A guest's last authenticated call, in words (contract §4: no presence claim). Date and time: the room can stay up for days.
export const seen = (g) => g.last_seen == null ? "not seen since the room started" : `last seen ${fmtDateTime(g.last_seen * 1000)}`;

// The guests the roster shows (oc#223): revoked ones are left off.
export const live = (list) => (Array.isArray(list) ? list : []).filter((g) => !g.revoked);

// The cockpit Roster card's guest rows (oc#223): one per live guest after the seats, `esc` the page's HTML escaper. Its own
// classes, not .team-card or .team-row: the card's drag, drop and open handlers and the page tests' seat counts key on those.
export function cardRows(list, err, esc) {
  const rows = live(list).map((g) => `<div class="team-guest-row"><article class="team-guest" data-guest="${esc(g.name)}" title="${esc(line(g))}">`
    + `<span class="team-identity"><strong>${esc(g.name)}</strong><span class="team-role">guest</span></span>`
    + `<span class="team-work"><span class="team-task">${esc(g.unread)} unread</span><span class="team-activity">${esc(seen(g))}</span></span>`
    + `<span class="team-guest-join">${joinControl(g.name, esc)}</span>`
    + `<span class="seat-compact"><strong>${esc(g.name)}</strong><span class="seat-chip">guest</span><span class="seat-state">${esc(g.unread)} unread</span></span></article></div>`);   // P39: the folded Roster's card
  return rows.join("") + (err ? `<div class="note bad">guests unreadable: ${esc(err)}</div>` : "");
}

// How the room nudges the guest (oc#227, orch#106): the row says "no wake" rather than let the owner assume one.
export const wakeWord = (g) => g.wake_failing ? "wake failing" : ({codex_queue: "wakes by Codex queue", claude_remote: "wakes by Remote Control knock", self_armed: "self-armed (the room never pushes)"}[g.wake?.kind] || "no wake");

// One row's text: unread, wake and last seen, or unseated (name kept, reseat it) or revoked.
export function line(g) {
  if (g.revoked && g.unseated) return `${g.name} · unseated (name kept; reseat it to use it again)`;
  return g.revoked ? `${g.name} · revoked` :`${g.name} · ${g.unread} unread · ${wakeWord(g)} · ${seen(g)}`;
}

// What the page says after an add: no config edit, one click on the guest's row (P23-81).
export const added = (name) => `Added ${name}. Click Copy join prompt on its row and paste it into the app's session: no config edit.`;

// The join prompt (P23-81): the room builds it at the click and the page keeps nothing. It holds no code.
export const joinNote = (name, prompt, copied) => `Join prompt for ${name}${copied ? " (copied)" : " (copy it now)"}:\n${prompt}`;

// P23-110: Copy join prompt from any surface (Settings row, Roster card, Roster list). The click is this one function with its
// network and clipboard INJECTED, so a test drives the real path. The guard and the note live here too, so every surface shares
// them per guest: a second click anywhere while a prompt is being made or copied does nothing.
const minting = new Set(), notes = new Map(), NOTE_MS = 30000;
export const busy = (name) => minting.has(name);
export function noteOf(name, now = Date.now()) {
  const n = notes.get(name);
  if (n && now - n.at > NOTE_MS) notes.delete(name);
  return notes.get(name) || null;
}
export function resetInvites() { minting.clear(); notes.clear(); }      // tests only

// -> null when this guest's prompt is already being made, else {ok, copied, prompt, bad, text}. A copied prompt is never kept in the
// note (only a failed copy shows it, once, to be copied by hand); a failed echo never says copied. `changed` repaints a surface.
export async function invite(name, {post, clipboard, changed = () => {}, now = Date.now}) {
  const req = request("invite", name), who = req.ok ? req.body.name : String(name ?? "").trim();
  if (minting.has(who)) return null;
  const done = (res) => { notes.set(who, {text: res.text, bad: res.bad, at: now()}); changed(); return res; };
  if (!req.ok) return done({ok: false, bad: true, text: req.why});
  minting.add(who); changed();
  let res;
  try {
    const echo = await post("/api/guests", req.body);
    if (!confirmed(echo, req.body)) throw new Error("the room's echo does not match what was asked; do not assume it changed");
    const copied = await Promise.resolve().then(() => clipboard(echo.prompt)).then(() => true, () => false);
    res = {ok: true, copied, prompt: echo.prompt, bad: false, text: copied ? `Join prompt for ${who} copied.` : joinNote(who, echo.prompt, false)};
  } catch (err) { res = {ok: false, bad: true, text: `Not invited: ${err.message}`}; }
  minting.delete(who);                  // before the repaint, so the button is enabled again when the note shows
  return done(res);
}

// The button and the guest's own note, for the two Roster surfaces; `esc` the page's HTML escaper.
export function joinControl(name, esc) {
  const n = noteOf(name), b = busy(name);
  return `<button class="quiet" data-invite="${esc(name)}"${b ? " disabled" : ""}>${b ? "Making join prompt…" : "Copy join prompt"}</button>`
    + (n ? `<span class="note${n.bad ? " bad" : ""} join-note" data-invite-note="${esc(name)}">${esc(n.text)}</span>` : "");
}
