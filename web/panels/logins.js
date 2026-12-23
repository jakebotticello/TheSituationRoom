// Settings > Logins (P54-29): one row per outside service, its state read from that service's own status command by the room (GET /api/logins),
// and a Sign in button that asks the room to open the vendor's own login in a visible Terminal window. The room owns every probe and every
// credential stays in the vendor's store: the page paints rows and never a token. A POST's `launched` echo says only that the window was
// asked for, so a row's state changes only on the next GET. Pure: no imports, node tests it directly.

export const SERVICES = ["claude", "codex", "github", "supabase", "railway"];
export const STATE_WORD = {signed_in: "signed in", signed_out: "signed out", not_installed: "not installed", unknown: "unknown"};

// The request for a Sign in button: {ok, body} or {ok: false, why}. The room refuses any other service by name.
export function request(service) {
  return SERVICES.includes(service) ? {ok: true, body: {service}} : {ok: false, why: `Unknown service ${service}.`};
}

// True only when the room's echo names the service that was asked for.
export const confirmed = (echo, body) => echo?.launched === body.service;

// The rows to paint from a GET answer, or null when the answer is not a list of rows.
export const rows = (out) => Array.isArray(out?.logins) ? out.logins.filter((r) => SERVICES.includes(r?.service)) : null;

export const line = (r) => `${r.label} · ${STATE_WORD[r.state] ?? "unknown"}${r.account ? ` as ${r.account}` : ""}${r.why ? ` (${r.why})` : ""}`;

// A not-installed row has no login to open.
export const canSignIn = (r) => r.state !== "not_installed";

export const done = (label) => `Sign-in window opened for ${label}. Finish it there, then press Refresh.`;
