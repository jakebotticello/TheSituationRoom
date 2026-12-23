// Public appearance only: each framed page uses the same validated parent binding.
export const themeParam = (search) => (new URLSearchParams(search).get("theme") === "light" ? "light" : "dark");
const PALETTE_ROLES = ["canvas", "rail", "card", "raised", "input", "incoming", "bubble", "selected", "code", "divider",
  "ink", "ink-2", "edge", "on-fill", "fill", "fill-hover", "fill-press", "accent-ink", "marker"].map((n) => `--room-${n}`);
export function appearanceSnapshot(packet) {
  if (!packet || typeof packet !== "object" || !["light", "dark"].includes(packet.tsarTheme)) return null;
  if (Object.hasOwn(packet, "tsarNeutral")) return packet.tsarNeutral === true
    && !Object.hasOwn(packet, "tsarSeed") && !Object.hasOwn(packet, "tsarPalette")
    ? {tsarTheme: packet.tsarTheme, tsarNeutral: true} : null;
  if (!/^#[0-9A-F]{6}$/.test(packet.tsarSeed)) return null;
  const values = packet.tsarPalette;
  if (!values || typeof values !== "object" || Array.isArray(values) || Object.keys(values).length !== PALETTE_ROLES.length
      || PALETTE_ROLES.some((n) => !Object.hasOwn(values, n) || typeof values[n] !== "string" || !/^#[0-9a-f]{6}$/i.test(values[n]))
      || values["--room-marker"].toUpperCase() !== packet.tsarSeed) return null;
  return {tsarTheme: packet.tsarTheme, tsarSeed: packet.tsarSeed,
    tsarPalette: Object.fromEntries(PALETTE_ROLES.map((n) => [n, values[n].toUpperCase()]))};
}
export function initialAppearance(search) {
  const q = new URLSearchParams(search), raw = q.get("roomPalette");
  if (q.has("roomNeutral")) return q.get("roomNeutral") === "1" && !q.has("roomSeed") && !q.has("roomPalette")
    ? appearanceSnapshot({tsarTheme: q.get("theme") ?? "dark", tsarNeutral: true}) : null;
  if (!raw || raw.length > 2048) return null;
  try { return appearanceSnapshot({tsarTheme: q.get("theme") ?? "dark", tsarSeed: q.get("roomSeed"), tsarPalette: JSON.parse(raw)}); }
  catch (_) { return null; }
}
export function parentOriginFor(search, referrer, ownOrigin) {
  try {
    const raw = new URLSearchParams(search).get("parentOrigin"), url = new URL(raw), own = new URL(ownOrigin);
    if (url.origin !== raw || url.protocol !== "http:" || !["127.0.0.1", "localhost", "[::1]"].includes(url.hostname)
        || url.hostname !== own.hostname || url.username || url.password || url.search || url.hash
        || Number(url.port || 80) < 1 || Number(url.port || 80) > 65535) return null;
    if (referrer && new URL(referrer).origin !== raw) return null;
    return raw;
  } catch (_) { return null; }
}
export const appearanceFromMessage = (event, parent, origin) =>
  (origin && event.source === parent && event.origin === origin ? appearanceSnapshot(event.data) : null);
export function applyAppearance(root, packet) {
  const snapshot = appearanceSnapshot(packet);
  if (!snapshot) return false;
  root.dataset.theme = snapshot.tsarTheme;
  if (snapshot.tsarNeutral) {
    for (const name of PALETTE_ROLES) root.style.removeProperty(name);
    delete root.dataset.roomPalette;
  } else {
    for (const [name, value] of Object.entries(snapshot.tsarPalette)) root.style.setProperty(name, value);
    root.dataset.roomPalette = "on";
  }
  globalThis.performance?.mark("tsar-appearance", {detail: {seed: snapshot.tsarSeed, mode: snapshot.tsarTheme}});
  return true;
}
export function startAppearance(view) {
  const doc = view.document, root = doc.documentElement;
  root.dataset.theme = themeParam(view.location.search);
  if (view.parent === view) return;
  doc.body.dataset.framed = "1";
  const origin = parentOriginFor(view.location.search, doc.referrer, view.location.origin);
  const initial = initialAppearance(view.location.search);
  let status;
  if (!origin || !applyAppearance(root, initial)) {
    status = doc.createElement("p"); status.className = "dim appearance-status"; status.setAttribute("role", "status");
    status.textContent = "Room appearance is unavailable in this view.";
    doc.body.prepend(status);
  }
  view.addEventListener("message", (event) => {
    const packet = appearanceFromMessage(event, view.parent, origin);
    if (packet && applyAppearance(root, packet)) { status?.remove(); status = null; }
  });
}
