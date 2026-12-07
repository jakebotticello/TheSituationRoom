import {useSyncExternalStore} from "react";
import type {Theme} from "../contracts/bridge.ts";

/** The theme the page is stamped with, which is what room.css paints (P52-39): `data-theme="light"` is light, anything
 *  else dark. The cockpit pins dark; a share page stamps itself from the system (transfer/viewer.tsx). */
export function roomTheme(): Theme {
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

/** Calls `changed` when a new stamp flips the theme. Returns the stop. */
export function watchTheme(changed: (theme: Theme) => void): () => void {
  let last = roomTheme();
  const observer = new MutationObserver(() => {
    const next = roomTheme();
    if (next === last) return;
    last = next;
    changed(next);
  });
  observer.observe(document.documentElement, {attributes: true, attributeFilter: ["data-theme"]});
  return () => observer.disconnect();
}

export const useRoomTheme = (): Theme => useSyncExternalStore(watchTheme, roomTheme);
