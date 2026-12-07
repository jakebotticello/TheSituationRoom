// One action at a time for a panel, with the room's refusal shown where the person asked.
import {useState} from "react";
import {message} from "../blocks/basic/forms.tsx";

export function useRun() {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string>();
  const run = (work: () => Promise<unknown>): void => {
    setBusy(true);
    setProblem(undefined);
    work().catch((error) => setProblem(message(error))).finally(() => setBusy(false));
  };
  return {busy, run, alert: problem ? <p className="cb-fault" role="alert">{problem}</p> : null};
}
