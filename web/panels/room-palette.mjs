// The room's palette (P53-5, Cockpit Design Guide, Tokens and Palette §2.1). The current room's saved theme_color is the seed; every
// surface is a stated percentage of the seed over a neutral base, mixed in sRGB, so contrast stays predictable through stacking.
// applyPalette writes the result as --room-* custom properties on the cockpit root; room.css maps its existing roles onto them, and a
// page that never calls applyPalette keeps room.css's literal fallbacks. Pure arithmetic apart from applyPalette's root writes.

export const DEFAULT_SEED = "#6AA9FF";

// Surface role -> [neutral base, seed %], per mode (guide §2.1 table). The decorative divider is the last row of each.
const SURFACES = {
  dark: {
    canvas: ["#0B1016", 12], rail: ["#0B1016", 8], card: ["#141B22", 14], raised: ["#1A242E", 18], input: ["#0F151B", 10],
    incoming: ["#19222B", 16], bubble: ["#1B2932", 24], selected: ["#1A242E", 23], code: ["#0D1319", 8], divider: ["#333F4C", 10],
  },
  light: {
    canvas: ["#EEF1F4", 10], rail: ["#F7F9FB", 6], card: ["#FFFFFF", 6], raised: ["#F4F6F8", 10], input: ["#FFFFFF", 7],
    incoming: ["#FFFFFF", 9], bubble: ["#EFF3F7", 17], selected: ["#EDF2F6", 18], code: ["#F5F7FA", 6], divider: ["#D7DEE5", 8],
  },
};
// Fixed ink and required control edge: independent of the seed (guide §2.1).
const INKS = {
  dark: {ink: "#EAF0F5", ink2: "#CAD5DF", edge: "#A4B0BF", label: "#0B1016", end: "#FFFFFF", fillFrom: 8, inkFrom: 20},
  light: {ink: "#17212B", ink2: "#404D5C", edge: "#58687A", label: "#FFFFFF", end: "#000000", fillFrom: 15, inkFrom: 24},
};
const NOT_BACKGROUNDS = new Set(["divider"]);
// The owner's bubble starts at its table percent and steps up to this ceiling while ink and secondary ink still read 4.5 on it, so a seed
// that can afford a lighter bubble gets one and a seed that cannot (white) keeps the table value. Its ring is decorative, so the
// control-edge 3 is not asked of it. Light is its table value (P54-14).
const BUBBLE_CEILING = {dark: 30, light: 17};

export const fromHex = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
export const toHex = (rgb) => "#" + rgb.map((v) => v.toString(16).padStart(2, "0")).join("").toUpperCase();
// `part` of b over a, 0..1, each channel rounded to the nearest integer.
export const mix = (a, b, part) => a.map((v, i) => Math.round(v * (1 - part) + b[i] * part));
const linear = (v) => { const c = v / 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; };
const luminance = (rgb) => 0.2126 * linear(rgb[0]) + 0.7152 * linear(rgb[1]) + 0.0722 * linear(rgb[2]);
export function contrast(a, b) {
  const x = luminance(a), y = luminance(b);
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}

// An opaque six-digit hex, upper-cased; anything else (missing, short, alpha, a name) is the default.
export const seedOrDefault = (value) => (typeof value === "string" && /^#[0-9a-fA-F]{6}$/.test(value) ? value.toUpperCase() : DEFAULT_SEED);

// From `start` percent toward `end`, one point at a time, the first mix of the seed that passes `ok`. 100% is `end` itself, which
// passes against every surface and label of this table, so the loop always stops.
function walk(seed, end, start, ok) {
  let rgb = mix(seed, end, start / 100);
  for (let p = start + 1; !ok(rgb) && p <= 100; p++) rgb = mix(seed, end, p / 100);
  return rgb;
}

export function derive(seedValue, mode) {
  const m = mode === "light" ? "light" : "dark", seed = fromHex(seedOrDefault(seedValue)), k = INKS[m];
  const surfaces = Object.fromEntries(Object.entries(SURFACES[m]).map(([role, [base, pct]]) => [role, mix(fromHex(base), seed, pct / 100)]));
  const [bubbleBase, bubbleFloor] = SURFACES[m].bubble;
  const bubbleAt = (pct) => mix(fromHex(bubbleBase), seed, pct / 100), reads = (c) => contrast(fromHex(k.ink), c) >= 4.5 && contrast(fromHex(k.ink2), c) >= 4.5;
  let bubble = BUBBLE_CEILING[m];
  while (bubble > bubbleFloor && !reads(bubbleAt(bubble))) bubble--;
  surfaces.bubble = bubbleAt(bubble);
  const backgrounds = Object.entries(surfaces).filter(([role]) => !NOT_BACKGROUNDS.has(role)).map(([, rgb]) => rgb);
  const end = fromHex(k.end), label = fromHex(k.label);
  const fill = walk(seed, end, k.fillFrom, (c) => contrast(label, c) >= 4.5 && backgrounds.every((b) => contrast(c, b) >= 3));
  const accentInk = walk(seed, end, k.inkFrom, (c) => backgrounds.every((b) => contrast(c, b) >= 4.5));
  return {
    mode: m, seed, surfaces, ink: fromHex(k.ink), ink2: fromHex(k.ink2), edge: fromHex(k.edge), label, fill,
    fillHover: mix(fill, end, 0.06), fillPress: mix(fill, end, 0.10), accentInk,
  };
}

// CSS custom property -> value, for one seed and mode. The raw seed is only the narrow decorative marker.
export function paletteVars(seedValue, mode) {
  const d = derive(seedValue, mode), v = {};
  for (const [role, rgb] of Object.entries(d.surfaces)) v[`--room-${role}`] = toHex(rgb);
  Object.assign(v, {
    "--room-ink": toHex(d.ink), "--room-ink-2": toHex(d.ink2), "--room-edge": toHex(d.edge), "--room-on-fill": toHex(d.label),
    "--room-fill": toHex(d.fill), "--room-fill-hover": toHex(d.fillHover), "--room-fill-press": toHex(d.fillPress),
    "--room-accent-ink": toHex(d.accentInk), "--room-marker": toHex(d.seed),
  });
  return v;
}

const NAMES = Object.keys(paletteVars(DEFAULT_SEED, "dark"));
// data-room-palette marks a painted root: room.css keys the hover and pressed fills on it, since a var() with no value cannot fall back
// to the old brightness filter.
export function clearPalette(root) {
  for (const name of NAMES) root.style.removeProperty(name);
  delete root.dataset.roomPalette;
}

// Paint `root` with the palette of `seed` in the mode its data-theme says. The Steward window keeps its own neutral identity (guide §2.3),
// so it is cleared, not painted. Returns the painted variables, or null when cleared.
export function applyPalette(root, seed) {
  if (root.dataset.window === "steward") { clearPalette(root); return null; }
  const vars = paletteVars(seed, root.dataset.theme === "light" ? "light" : "dark");
  for (const [name, value] of Object.entries(vars)) root.style.setProperty(name, value);
  root.dataset.roomPalette = "on";
  return vars;
}
