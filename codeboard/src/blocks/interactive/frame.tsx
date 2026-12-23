// The framed drawing on screen: sandboxed to scripts only, told where the player is, and heard on one subject.
import {useEffect, useMemo, useRef, useState} from "react";
import {useRoomTheme} from "../../app/theme.ts";
import type {Anchor, BoardDocument, Drawing} from "../../contracts/types.ts";
import {anchorNamed, stageDocument, type PlayerState, type StageMessage} from "./stage.ts";

const STILL = "(prefers-reduced-motion: reduce)";

function useReducedMotion(): boolean {
  const [still, setStill] = useState(() => !!window.matchMedia?.(STILL).matches);
  useEffect(() => {
    const media = window.matchMedia?.(STILL);
    const changed = () => setStill(!!media?.matches);
    media?.addEventListener("change", changed);
    return () => media?.removeEventListener("change", changed);
  }, []);
  return still;
}

type FramedProps = {drawing: Drawing; anchors: Anchor[]; state: PlayerState; title: string; pick: (anchor: Anchor) => void};

/** A drawing from outside this room (an import, or any share) is never run: no frame, and none of its markup, style or
 *  script in the page, only this fixed text. What runs in one can signal an outside host by preconnect or WebRTC, which no
 *  page policy stops, and nothing the reader can press changes that. A drawing made in this room runs as it always did. */
export function Stage({board, ...framed}: FramedProps & {board: BoardDocument}) {
  if (board.origin !== "imported") return <Framed {...framed} />;
  return (
    <p className="cbi-outside">
      <span>Drawing from outside this room</span>
      <span>Imported and shared drawings are not run.</span>
    </p>
  );
}

function Framed({drawing, anchors, state, title, pick}: FramedProps) {
  const frame = useRef<HTMLIFrameElement>(null);
  const reducedMotion = useReducedMotion();
  const source = useMemo(() => stageDocument(drawing), [drawing.markup, drawing.style, drawing.script]);

  const theme = useRoomTheme();
  const message: StageMessage = {...state, theme, reducedMotion};
  // An opaque origin has no address to name, and nothing in the message is private.
  const send = () => frame.current?.contentWindow?.postMessage(message, "*");
  useEffect(() => void send());

  const latest = useRef({anchors, pick});
  latest.current = {anchors, pick};
  useEffect(() => {
    const heard = (event: MessageEvent) => {
      // Only our own outer frame: a drawing posting past it, or any other window, is not listened to.
      if (!frame.current?.contentWindow || event.source !== frame.current.contentWindow) return;
      const anchor = anchorNamed(event.data, latest.current.anchors);
      if (anchor) latest.current.pick(anchor);
    };
    window.addEventListener("message", heard);
    return () => window.removeEventListener("message", heard);
  }, []);

  return <iframe ref={frame} className="cbi-stage" title={title} sandbox="allow-scripts" referrerPolicy="no-referrer"
    srcDoc={source} onLoad={send} />;
}
