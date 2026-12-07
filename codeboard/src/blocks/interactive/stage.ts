// The drawing runtime's two documents. An author's markup, style and script run in a frame with an opaque origin whose
// policy loads nothing, inside an outer frame of ours whose policy is what stops that inner frame navigating itself
// away. Neither document holds anything of the room's. jsdom runs none of this: a browser probe is what proves it.
import type {Theme} from "../../contracts/bridge.ts";
import type {Anchor, Drawing, Id} from "../../contracts/types.ts";

/** Only inline code and data: images load, the policy passes no request and no child frame navigates to an address.
 *  Preconnect and WebRTC still signal out (frame.tsx). */
export const STAGE_POLICY = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; frame-src 'none'";

/** Where the player is. The ids are the block's own. */
export interface PlayerState {
  scenario?: Id;
  step?: Id;
  state?: Id;
  marker?: Id;
  timeMs?: number;
  durationMs?: number;
  playing: boolean;
}

/** All a drawing is ever told. */
export type StageMessage = PlayerState & {theme: Theme; reducedMotion: boolean};

// Runs ahead of the author's markup: it reflects the player onto the document, so a drawing needs no script of its own,
// and reports a click on anything carrying data-anchor. It sits in a block so its names never collide with the author's.
const RUNTIME = `
{
  let held;
  const paint = () => {
    if (!held) return;
    const root = document.documentElement, at = held.step ?? held.state ?? held.marker;
    root.dataset.theme = held.theme;
    root.dataset.scenario = held.scenario ?? "";
    root.dataset.playing = String(held.playing);
    root.dataset.motion = held.reducedMotion ? "reduced" : "full";
    root.style.setProperty("--cbi-time", String(held.timeMs ?? 0));
    root.style.setProperty("--cbi-progress", String(held.durationMs ? (held.timeMs ?? 0) / held.durationMs : 0));
    for (const element of document.querySelectorAll("[data-step]")) {
      const here = element.getAttribute("data-step").split(/\\s+/).includes(at);
      element.toggleAttribute("data-current", here);
      element.toggleAttribute("data-off", at !== undefined && !here);
    }
  };
  addEventListener("message", (event) => {
    if (event.source !== parent) return;
    held = event.data;
    paint();
  });
  addEventListener("DOMContentLoaded", paint);
  addEventListener("click", (event) => {
    const hit = event.target.closest?.("[data-anchor]");
    if (hit) parent.postMessage({anchor: hit.getAttribute("data-anchor")}, "*");
  });
}
`;

const BASE = `
:root{color-scheme:dark;background:#15181e;color:#e5e8ee}
:root[data-theme=light]{color-scheme:light;background:#fff;color:#16202b}
body{margin:8px;font:14px system-ui,sans-serif}
[data-anchor]{cursor:pointer}
[data-off]{opacity:.3}
`;

// The outer frame passes messages between the player and the drawing, and does nothing else.
const RELAY = `
const inner = document.querySelector("iframe");
addEventListener("message", (event) => {
  if (event.source === parent) inner.contentWindow.postMessage(event.data, "*");
  else if (event.source === inner.contentWindow) parent.postMessage(event.data, "*");
});
`;

const page = (head: string, body: string): string =>
  `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${STAGE_POLICY}">`
  + `${head}</head><body>${body}</body></html>`;

// The parser ends a script or style at its closing tag wherever that is written. In a string, regex or comment,
// "<\/" reads the same to JavaScript and CSS and ends nothing.
const within = (tag: "script" | "style", text = ""): string => text.replace(new RegExp(`</(?=${tag})`, "gi"), "<\\/");

/** The author's document. Its base is itself: inheriting the host's would make a "#part" link a trip away, which the
 *  outer frame refuses, taking the drawing with it. */
export const drawingDocument = (drawing: Drawing): string => page(
  `<base href="about:srcdoc"><style>${BASE}</style><script>${RUNTIME}</script><style>${within("style", drawing.style)}</style>`,
  `${drawing.markup}<script>${within("script", drawing.script)}</script>`,
);

/** What the host frames: our outer document, holding the author's. */
export function stageDocument(drawing: Drawing): string {
  const inner = drawingDocument(drawing).replaceAll("&", "&amp;").replaceAll('"', "&quot;");
  return page(
    "<style>html,body{margin:0;height:100%}iframe{border:0;width:100%;height:100%;display:block}</style>",
    `<iframe sandbox="allow-scripts" title="drawing" srcdoc="${inner}"></iframe><script>${RELAY}</script>`,
  );
}

/** The one thing a drawing may say: {anchor: id}, naming an anchor its block declares. Anything else is nothing. */
export function anchorNamed(data: unknown, anchors: Anchor[]): Anchor | undefined {
  if (typeof data !== "object" || data === null || Object.keys(data).join() !== "anchor") return undefined;
  return anchors.find((anchor) => anchor.id === (data as {anchor: unknown}).anchor);
}
