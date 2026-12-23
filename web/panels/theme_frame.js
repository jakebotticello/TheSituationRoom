// The frame receives an initial appearance snapshot in its URL, then updates without replacing its document.
// Resolve roles here with the cockpit's own palette; the other origin never needs a copy of its arithmetic.
import {paletteVars, seedOrDefault} from "./room-palette.mjs";

export const cockpitTheme = (root) => (root.dataset.theme === "light" ? "light" : "dark");

export function cockpitAppearance(root) {
  const tsarTheme = cockpitTheme(root);
  if (root.dataset.window === "steward") return {tsarTheme, tsarNeutral: true};
  const tsarSeed = seedOrDefault(root.style?.getPropertyValue("--arc-theme").trim());
  return {tsarTheme, tsarSeed, tsarPalette: paletteVars(tsarSeed, tsarTheme)};
}

// The address carries either the resolved room roles or an explicit neutral snapshot, with its parent binding.
// Dark is the default; card/op/old and the fragment survive. String themes remain supported for older callers.
export function themedSrc(src, appearance, parentOrigin = globalThis.location?.origin) {
  if (!/^https?:\/\//i.test(src)) return src;
  const url = new URL(src);
  const theme = typeof appearance === "string" ? appearance : appearance.tsarTheme;
  if (theme === "light") url.searchParams.set("theme", "light"); else url.searchParams.delete("theme");
  if (typeof appearance !== "string") {
    if (appearance.tsarNeutral === true) {
      url.searchParams.set("roomNeutral", "1");
      url.searchParams.delete("roomSeed"); url.searchParams.delete("roomPalette");
    } else {
      url.searchParams.delete("roomNeutral");
      url.searchParams.set("roomSeed", appearance.tsarSeed);
      url.searchParams.set("roomPalette", JSON.stringify(appearance.tsarPalette));
    }
    url.searchParams.set("parentOrigin", parentOrigin);
  }
  return url.toString();
}

// Follow mode, seed and window identity without replacing the child. Load always resends the latest snapshot,
// including changes during navigation. The exact child origin and the returned teardown own the lifetime.
export function followTheme(frame, origin, root = document.documentElement, Observer = MutationObserver) {
  let last = "";
  const send = (force = false) => {
    const theme = cockpitTheme(root), seed = seedOrDefault(root.style?.getPropertyValue("--arc-theme").trim());
    const key = `${theme}|${root.dataset.window === "steward" ? "neutral" : seed}`;
    if (!frame.contentWindow || (!force && key === last)) return;
    last = key;
    frame.contentWindow.postMessage(cockpitAppearance(root), origin);
  };
  const watch = new Observer(() => send());
  const loaded = () => send(true);
  watch.observe(root, {attributes: true, attributeFilter: ["data-theme", "style", "data-window"]});
  frame.addEventListener("load", loaded);
  return () => { watch.disconnect(); frame.removeEventListener("load", loaded); };
}
