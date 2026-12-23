// The room mode slider (P11-5): Live, Away or Dormant, on a three-stop horizontal control in the nav rail above Settings.
// The room owns the mode (state/mode.json); the page paints /api/state's `mode` or the POST echo, never its own guess.
// Pure: no imports, so node tests it directly.

export const MODES = [
  {id: "live", label: "Live", hint: "Today's room: every wake runs."},
  {id: "away", label: "Away", hint: "The silence wake recurs every 30 minutes. OC decides what it can; gates only you can pass go to your phone."},
  {id: "dormant", label: "Dormant", hint: "No new wakes, silence alarms, pages or queued reviews; turns in flight finish. Your own message puts the room back to Live."},
];

// The request for a picked mode: {ok, body} or {ok: false, why}.
export function request(id) {
  return MODES.some((m) => m.id === id) ? {ok: true, body: {mode: id}} : {ok: false, why: `Unknown mode ${id}.`};
}

// True only when the room's echo carries the mode asked for and reads it as the owner's setting (source "state").
export const confirmed = (echo, body) => echo?.source === "state" && echo.mode === body.mode;

// The slider's keyboard: an arrow, Home or End -> the mode id to focus next (null for any other key). Focus only: choosing is
// a click or Enter, so arrowing through Away never idles the room on the way to Dormant.
export function focusNext(current, key) {
  const i = Math.max(0, MODES.findIndex((m) => m.id === current));
  const to = {ArrowUp: i - 1, ArrowLeft: i - 1, ArrowDown: i + 1, ArrowRight: i + 1, Home: 0, End: MODES.length - 1}[key];
  return to === undefined ? null : MODES[Math.min(MODES.length - 1, Math.max(0, to))].id;
}

// One line for the slider's tooltip from the room's `mode` state.
export function status(s) {
  if (!s) return "The room has not reported its mode yet.";
  if (s.source === "error") return `The saved mode is unreadable, so the room runs Live: ${s.error}`;
  const m = MODES.find((x) => x.id === s.mode);
  if (!m) return `The room reports an unknown mode: ${s.mode}.`;
  return `${m.label}${s.by ? ` (set by ${s.by})` : ""}. ${m.hint}`;
}
