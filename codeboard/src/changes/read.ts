// One bridge read per key, shared by the Changes view and the source inspector.
import {useEffect, useState} from "react";

export type Read<T> = {state: "reading"} | {state: "read"; value: T} | {state: "failed"; detail: string};

export const message = (error: unknown): string => (error instanceof Error ? error.message : String(error));

/** An answer for an earlier key is dropped. A null key reads nothing. `again` asks the same key afresh. */
export function useRead<T>(key: string | null, read: () => Promise<T>): {got: Read<T> | null; again(): void} {
  const [attempt, setAttempt] = useState(0);
  const asked = key === null ? null : `${attempt} ${key}`;
  const [held, setHeld] = useState<{asked: string; got: Read<T>}>();
  useEffect(() => {
    if (asked === null) return;
    let current = true;
    read().then(
      (value) => current && setHeld({asked, got: {state: "read", value}}),
      (error) => current && setHeld({asked, got: {state: "failed", detail: message(error)}}),
    );
    return () => void (current = false);
  }, [asked]);
  const got: Read<T> | null = asked === null ? null : held?.asked === asked ? held.got : {state: "reading"};
  return {got, again: () => setAttempt(attempt + 1)};
}
