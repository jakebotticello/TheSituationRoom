// Settings > Response voice (P40-1): how this room's OC writes to the owner. The room owns the choice (state/voice.json) and the
// table of voices; the page paints /api/state's `voice` or the POST echo, never its own guess. Pure: no imports, so node
// tests it directly. The room's check decides; this only refuses what the room's own options list does not hold.

// The request for the form's pick: {ok, body} or {ok: false, why}.
export function request(key, options) {
  const known = (options || []).map((o) => o.key);
  if (!known.includes(key)) return {ok: false, why: `Pick one of: ${known.join(", ") || "(the room has not reported its voices yet)"}.`};
  return {ok: true, body: {voice: key}};
}

// True only when the room's echo carries what was asked and reads it as the owner's choice (source "state").
export const confirmed = (echo, body) => echo?.source === "state" && echo.voice === body.voice;

// One line for the card from the room's `voice` state.
export function status(v) {
  if (!v) return "The room has not reported the response voice yet.";
  if (v.source === "error") return `The saved voice is unreadable, so OC uses its default: ${v.error}`;
  const label = (v.options || []).find((o) => o.key === v.voice)?.label || v.voice;
  return v.source === "state" ? `OC writes in: ${label} (set from the cockpit).` : `OC writes in: ${label} (no choice saved).`;
}

// One line for what a save did to the seated OC: the room's `notice` from the POST echo.
export function noticeLine(echo) {
  const n = echo?.notice;
  if (!n) return "";
  return n.told ? "Notice queued for the OC. The saved setting applies at its next boot." : `OC was not told: ${n.why}.`;
}
