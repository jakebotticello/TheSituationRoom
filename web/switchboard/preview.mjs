// The preview's in-app setup card (orch#480): what the Projects page shows while the bundled TSaR room waits for its provider, and the typed
// client for /api/preview/setup. The page code is in switchboard.mjs; everything here runs without a document.
// The server decides every state (room/switchboard_preview.py); this file only words it and offers the one action each state has.
// It sends no credential (the frame's connection is the proof), judges every answer by its shape, and never shows raw vendor text: the server sends none.

export const PROVIDER_NAMES = {claude: "Claude", codex: "Codex"};
export const POLL_MS = 4000;
const STATES = ["preparing", "installing", "missing_cli", "signed_out", "connecting", "ready", "pin_mismatch", "failed", "starting", "running"];
const ACTIVATIONS = ["none", "claimed", "started", "failed"];

export class Refused extends Error {}

export function makePreviewClient({fetchFn, base = ""}) {
  async function call(method, path, body) {
    const response = await fetchFn(base + path, {method, headers: body === undefined ? {} : {"Content-Type": "application/json"},
      body: body === undefined ? undefined : JSON.stringify(body)});
    let data = null;
    try { data = await response.json(); } catch (_) { /* not JSON: the status below names it */ }
    if (response.status === 401) throw new Refused(data?.error || "the switchboard refused this request");
    if (response.status === 404) return null;                                   // an install with no preview setup: the card stays hidden
    if (!response.ok || data?.error) throw new Error(data?.error || `HTTP ${response.status}`);
    return asStatus(data);
  }
  return {
    status: () => call("GET", "/api/preview/setup"),
    install: (provider) => call("POST", "/api/preview/setup/install", {provider}),
    connect: (provider, auto = false) => call("POST", "/api/preview/setup/connect", auto ? {provider, auto: true} : {provider}),
    repair: () => call("POST", "/api/preview/setup/repair", {}),
  };
}

// The status must carry the fields the card reads; a write's echo is the status again (with one more key), so a write is judged by it too.
export function asStatus(data) {
  const ok = data && typeof data === "object" && STATES.includes(data.state) && ACTIVATIONS.includes(data.activation) && Array.isArray(data.requested)
    && data.providers && typeof data.providers === "object" && data.requested.every((p) => typeof data.providers[p]?.state === "string")
    && typeof data.first_provider === "string" && typeof data.intent === "boolean" && typeof data.navigate === "boolean";
  if (!ok) throw new Error("the switchboard returned no usable setup status");
  return data;
}

const name = (provider) => PROVIDER_NAMES[provider] || provider;

// One provider's line and its one action (or none).
export function providerRow(status, provider) {
  const state = status.providers[provider].state, first = provider === status.first_provider, label = name(provider);
  const row = {provider, text: "", action: null};
  // Connect owns the install too (the server runs the dependency step first), so the one button is Connect.
  if (state === "installing") row.text = `Installing ${label}…`;
  else if (state === "missing_cli") Object.assign(row, {text: `${label} is not installed yet.`, action: {act: "connect", label: `Install and connect ${label}`}});
  else if (state === "pin_mismatch") row.text = `${label} is installed, but not the version TSaR was tested with. Run Setup again to repair it.`;      // Setup pins it before the host starts
  else if (state === "signed_out") Object.assign(row, {text: `${label} needs you to sign in.`, action: {act: "connect", label: `Connect ${label}`}});
  else if (state === "connecting") Object.assign(row, {text: `Waiting for you to finish signing in to ${label} in your browser.`, action: {act: "connect", label: "Try the sign-in again"}});
  else if (state === "ready") {
    row.text = `${label} is signed in.`;
    if (first && !status.intent) row.action = {act: "connect", label: `Connect ${label}`};      // one click records the intent the room's start waits for
  } else if (state === "failed") row.text = `${label} cannot be checked${status.providers[provider].reason ? `: ${status.providers[provider].reason}` : "."}`;
  else row.text = `${label}: ${state}`;
  return row;
}

// The whole card: a headline for the room, the disclosure while it waits, one row per requested provider, and Repair when the start failed.
export function setupView(status) {
  const first = name(status.first_provider), waiting = status.activation === "none";
  const other = status.requested.find((p) => p !== status.first_provider), later = other ? name(other) : null;
  const heads = {
    preparing: ["", "Getting your TSaR room ready…"],
    starting: ["", "Starting your TSaR room…"],
    running: ["ok", "Your TSaR room is running."],
    failed: ["warn", status.reason ? `Your TSaR room did not start: ${status.reason}` : "Your TSaR room did not start."],
  };
  const [tone, headline] = heads[status.state] || ["", `Your TSaR room is waiting for ${first}.`];
  return {tone, headline,
    disclosure: waiting ? `TSaR opens your TSaR room and starts one chair once ${first} connects.${later ? ` Connect ${later} whenever you like; the room does not wait for it.` : ""}` : "",
    rows: status.requested.map((p) => providerRow(status, p)),
    repair: status.repair === true};
}

// First open: Setup's wizard recorded the person's choice, so the first provider's Connect starts by itself, once. -> that provider, or null when the person
// has already pressed Connect, a start is under way, the server already claimed the automatic attempt, or the provider is in a state Connect cannot start from.
export function autoConnect(status) {
  if (status.intent || status.auto || status.activation !== "none") return null;
  return ["missing_cli", "signed_out", "ready"].includes(status.providers[status.first_provider].state) ? status.first_provider : null;
}

// Poll until the room runs and every selected provider is signed in (a second provider connects after the room is up); the status is a pure read, so polling it is harmless.
export const isPolled = (status) => status.state !== "running" || status.requested.some((p) => status.providers[p].state !== "ready");

// Navigate only on a transition this page witnessed: a page opened onto an already-running room stays where it is, so Projects stays reachable.
export const shouldNavigate = (previous, next) => previous !== null && previous.navigate !== true && next.navigate === true && typeof next.room_id === "string";

// The empty console turns to its Projects view, where the card is, while setup still needs the person: until a start has been made (a room the
// person later stopped is a made start, so the console stays as it is).
export const needsCard = (status) => status !== null && status.activation !== "started";

// The start moves the bundled create on the server, and a paused view is read once and never polled: a change of activation (the first answer
// included) is when the page reads that create again.
export const startMoved = (previous, next) => next !== null && previous?.activation !== next.activation;

// The bundled create's own Resume ("Start TSaR") is not offered while its start waits for the provider; the server refuses it too.
export const hideStart = (status) => status !== null && status.activation === "none";
