// Settings > Phone (P20-1): mint a bearer for the phone page, see the door's state, revoke a bearer. The room owns the store (state/remote,
// sha256 only); the page paints GET /api/remote or the POST echo and shows a minted token ONCE, never storing it.
// Pure: no imports, so node tests it directly. The name grammar mirrors remote.NAME_RE; the room's check decides.

export const NAME = /^[a-z][a-z0-9]{1,15}$/;

// The request for the form: {ok, body} or {ok: false, why}.
export function request(op, name) {
  const n = String(name ?? "").trim();
  if (!["add", "revoke"].includes(op)) return {ok: false, why: `Unknown action ${op}.`};
  if (op === "add" && !NAME.test(n)) return {ok: false, why: "A device name is 2-16 lowercase letters and digits, starting with a letter."};
  if (!n) return {ok: false, why: "Name the device."};
  return {ok: true, body: {op, name: n}};
}

// The door's port request: a whole number 1024-65535 from the form, or null to turn the door off. The room also refuses the cockpit's own port.
export function portRequest(value) {
  if (value === null) return {ok: true, body: {op: "port", port: null}};
  const text = String(value ?? "").trim();
  if (!/^\d{1,5}$/.test(text)) return {ok: false, why: "A port is a whole number from 1024 to 65535."};
  const port = Number(text);
  if (port < 1024 || port > 65535) return {ok: false, why: "A port is a whole number from 1024 to 65535."};
  return {ok: true, body: {op: "port", port}};
}

// True only when the echo says what the request asked. A revoke needs the room's own `device: null` (a missing or malformed reply is
// not a revoke); an add needs the named device with its fingerprint and the one-time token; a port save needs the room's own `port`
// reading back equal (null for off).
export function confirmed(echo, body) {
  if (echo === null || typeof echo !== "object") return false;
  if (body.op === "port") return Object.hasOwn(echo, "port") && echo.port === body.port;
  if (!Object.hasOwn(echo, "device")) return false;
  const d = echo.device;
  if (body.op === "revoke") return d === null;
  return d !== null && typeof d === "object" && d.name === body.name && typeof d.fingerprint === "string" && typeof echo.token === "string" && echo.token !== "";
}

// The door's state in words: the saved port and the live socket are two facts. Saving never opens or closes anything; the socket is
// chosen at the room's next start. An error wins (the room's own error text).
export function door(status) {
  if (status?.error) return `Phone door failed: ${status.error}`;
  const saved = status?.port || null, live = status?.listening || null;
  if (live && live === saved) return `Phone door open on 127.0.0.1:${live}. Point your tunnel at that port, never at the cockpit's.`;
  if (live) return `Phone door open now on 127.0.0.1:${live}, but ${saved ? `the saved port is ${saved}` : "no port is saved"}; it changes at the room's next start.`;
  return saved ? `Phone door saved for port ${saved}, not open yet: it opens at the room's next start.` : "Phone door off: no port is saved.";
}

export const line = (d) => `${d.name} · ${d.fingerprint}${d.added ? ` · added ${d.added}` : ""}`;

// What the page says after a port save or clear (the room's echoed port): the write never opens or closes the door.
export const portSaved = (port) => port
  ? `Saved port ${port}. Nothing opened now: the door opens at the room's next start.`
  : "Cleared the saved port. An open door stays open until the room's next start, then stays off.";

// What the page says after an add: the token, once.
export const minted = (name, token) => `Bearer for ${name} (shown once, paste it on the phone page now):\n${token}`;
