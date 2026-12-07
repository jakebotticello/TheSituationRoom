// Settings > Silence wake (P12-4): the quiet threshold and the on/off switch for the alarm that wakes OC when the room
// goes quiet. The room owns the value (state/silence.json over room.toml's default); the page paints /api/state's
// `silence` or the POST echo, never its own guess. Pure: no imports, so node tests it directly. The range mirrors
// roomconfig.SILENCE_QUIET_RANGE; the room's check is the one that decides.

export const RANGE = [1, 1440];

// The request for the form's text and switch: {ok, body} or {ok: false, why}.
export function request(text, enabled) {
  const t = String(text ?? "").trim();
  const minutes = /^\d+$/.test(t) ? Number(t) : NaN;
  if (!(minutes >= RANGE[0] && minutes <= RANGE[1])) return {ok: false, why: `Minutes is a whole number, ${RANGE[0]} to ${RANGE[1]}.`};
  return {ok: true, body: {minutes, enabled: !!enabled}};
}

// True only when the room's echo carries what was asked and reads it as the owner's (source "state").
export const confirmed = (echo, body) =>
  echo?.source === "state" && echo.minutes === body.minutes && echo.enabled === body.enabled;

// One line for the card from the room's `silence` state.
export function status(s) {
  if (!s) return "The room has not reported the silence setting yet.";
  if (s.source === "error") return `The saved setting is unreadable, so the room.toml default runs with the alarm ON: ${s.error}`;
  const from = s.source === "state" ? "set from the cockpit" : "the room.toml default";
  return s.enabled ? `On: OC is woken after ${s.minutes} min of room silence (${from}).`
                   : `Off: no silence wake and no pending notice (${from}, would be ${s.minutes} min).`;
}
