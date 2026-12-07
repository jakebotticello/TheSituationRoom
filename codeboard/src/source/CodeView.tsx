// Holds one Monaco reader for as long as this element is on screen. Key it by what it shows: it never swaps contents.
// Only the cited lines move: every new `opened` reveals them again.
import {useEffect, useRef, useState} from "react";
import {message} from "../changes/read.ts";
import type {Shown, Viewer} from "./monaco.ts";

export function CodeView({ready, opened, ...shown}: Shown & {opened: unknown; ready: (viewer: Viewer | undefined) => void}) {
  const host = useRef<HTMLDivElement>(null);
  const viewer = useRef<Viewer>(undefined);
  const latest = useRef(shown);                            // the reader loads late: it starts from what is asked by then
  latest.current = shown;
  const [problem, setProblem] = useState<string>();
  useEffect(() => {
    let current = true;
    import("./monaco.ts").then(({createViewer}) => {
      if (!current) return;
      viewer.current = createViewer(host.current!, latest.current);
      ready(viewer.current);
    }).catch((error) => current && setProblem(message(error)));
    return () => {
      current = false;
      viewer.current?.dispose();
      viewer.current = undefined;
      ready(undefined);
    };
  }, []);
  useEffect(() => viewer.current?.setTheme(shown.theme), [shown.theme]);
  useEffect(() => viewer.current?.reveal(shown.lines), [opened]);
  if (!problem) return <div ref={host} className="cb-code-view" />;
  return (
    <>
      <p className="cb-fault" role="alert">The code reader did not start: {problem}. The plain text follows.</p>
      <pre className="cb-code-view" tabIndex={0} aria-label={shown.label}>{shown.text}</pre>
    </>
  );
}
