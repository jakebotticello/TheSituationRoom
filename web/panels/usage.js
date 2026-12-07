// The room supplies reporting vendors and their ordered windows; this view knows no vendor ids.
import {fmtDateTime} from "../time.js";
const clamp = (value) => Math.max(0, Math.min(100, value));

// Freshness is UI policy, not vendor cadence: a reading shows its age from 2 min, and is STALE past 30 min. Age is the
// source event's read_at against now; a missing, invalid or future time is "unknown" and the percent is left as reported.
const QUIET_MIN = 2;
const STALE_MIN = 30;

// Whole minutes since read_at and their short text ("5m", "3h", "2d"); null when the time is missing, invalid or in the future.
function age(readAt, now) {
  const then = readAt ? Date.parse(readAt) : NaN;
  if (!Number.isFinite(then) || then > now + 60000) return null;
  const mins = Math.floor(Math.max(0, now - then) / 60000);
  return {mins, text: mins < 120 ? mins + "m" : mins < 2880 ? Math.floor(mins / 60) + "h" : Math.floor(mins / 1440) + "d"};
}

// A reporter flagged refresh "on_turn" only moves when its vendor takes a turn, so a quiet fleet is not STALE by age: it reads
// "last turn Xm ago" until a window's reset has passed (the percent is then certainly out of date). The age stays visible and
// never claims the percent is current: the account limit can move outside the room.
export function freshness(readAt, now = Date.now(), onTurn = false, windows = []) {
  const got = age(readAt, now);
  if (!got) return {stale: false, text: "last reported time unknown"};
  const {mins, text: ago} = got;
  if (mins < QUIET_MIN) return {stale: false, text: ""};
  if (onTurn) {
    const lapsed = windows.some((w) => w.resets_at && Date.parse(w.resets_at) <= now);
    return lapsed ? {stale: true, text: "STALE · reported " + ago + " ago"} : {stale: false, text: "last turn " + ago + " ago"};
  }
  return mins > STALE_MIN ? {stale: true, text: "STALE · reported " + ago + " ago"} : {stale: false, text: "reported " + ago + " ago"};
}

export function pace(reset, minutes, now = Date.now()) {
  const end = new Date(reset).getTime();
  if (!reset || !Number.isFinite(end) || !Number.isFinite(Number(minutes)) || Number(minutes) <= 0) return null;
  return clamp(100 * (1 - (end - now) / (Number(minutes) * 60000)));
}

// Pace only: red once use runs ahead of the allowance pace, yellow within 5 points under it (owner room:607630). Unknown use
// or pace stays neutral.
export function tone(used, allowancePace) {
  if (used == null || allowancePace == null) return "neutral";
  const ahead = used - allowancePace;
  return ahead > 0 ? "danger" : ahead > -5 ? "warn" : "good";
}

// "" when no reporter has a window to draw. The strip shows only dials and labels, never text in place of a dial (owner room:687772):
// a reporter with no windows, or one gone, draws nothing.
export function render(usage, esc, now = Date.now(), title = "Usage") {
  const reporters = (Array.isArray(usage?.reporters) ? usage.reporters : []).filter((r) => r.windows?.length);
  if (!reporters.length) return "";
  const renderWindow = (reporter, window, fresh) => {
    const raw = window.used_pct;
    const known = typeof raw === "number" && Number.isFinite(raw);
    const used = known ? clamp(raw) : null;
    const allowancePace = pace(window.resets_at, window.minutes, now);
    const status = tone(used, allowancePace);
    const reset = window.resets_at ? fmtDateTime(window.resets_at) : null;
    const title = `${reporter.label} ${window.label}: ${known ? used.toFixed(0) + "% used" : "usage unavailable"} · ${allowancePace == null ? "pace unavailable" : allowancePace.toFixed(0) + "% allowance pace"} · ${reset ? "reset " + reset : "reset unknown"}${fresh.text ? " · " + fresh.text : ""}${reporter.room ? " · from room " + reporter.room : ""}`;
    return '<span class="usage-gauge-wrap" data-window-id="' + esc(window.id) + '" title="' + esc(title) + '">' +
      '<span class="usage-label"><b>' + esc(reporter.label) + '</b><span>' + esc(window.label) + '</span></span>' +
      '<span class="usage-gauge ' + status + '" style="--actual:' + (used ?? 0) + '%;--pace:' + (allowancePace ?? 0) + '%"><span class="gauge-inner"><span class="gauge-core"><strong>' + (known ? used.toFixed(0) + '%' : 'N/R') + '</strong></span></span></span></span>';
  };
  const card = (reporter) => {
    const fresh = freshness(reporter.read_at, now, reporter.refresh === "on_turn", reporter.windows);
    return '<span class="usage-reporter" data-reporter-id="' + esc(reporter.id) + '">' +
      reporter.windows.map((window) => renderWindow(reporter, window, fresh)).join("") + '</span>';
  };
  return '<span class="telemetry-kicker">' + esc(title) + '</span><div class="usage-gauges">' + reporters.map(card).join("") + '</div>';
}
