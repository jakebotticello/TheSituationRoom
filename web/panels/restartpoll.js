// The Restart button's success rule, pure so a node test can run it. Success needs the helper's receipt for THIS
// operation to say ok AND the room's own answer to carry that receipt's new boot: a page that merely reconnects, or
// an earlier operation's ok, never counts.
export const POLL_MS = 2000, POLL_LIMIT_MS = 150000;

const firstLine = (text) => String(text || "").trim().split("\n")[0].slice(0, 300);

// receipt: the helper's restart.json (or null); live: {room_id, boot_id} from the room's port (or null).
// opId null means the 202 never arrived: adopt a receipt ACCEPTED since the click (accepted_at never changes; ts moves at every stage) (sinceMs), never an older one.
export function restartVerdict({id, opId, sinceMs, receipt, live}) {
  const mine = receipt && (opId ? receipt.op_id === opId : Number(receipt.accepted_at) * 1000 >= sinceMs);
  if (!mine) return {done: false, opId, tone: "", text: "Waiting for the restart to start…"};
  const bound = receipt.op_id;
  if (receipt.state === "failed") {
    const why = firstLine(receipt.error);
    const text = receipt.phase === "stopped" ? `Restart failed and the room is stopped. Press Start. ${why}`
      : receipt.phase === "up" ? `Restart failed, but the room is still answering. ${why}`
      : `Restart failed and the room's state is unconfirmed (it may be up or down). Check it; press Start if it is down. ${why}`;
    return {done: true, opId: bound, tone: "warn", text};
  }
  if (receipt.state !== "ok") return {done: false, opId: bound, tone: "", text: "Restarting…"};
  const confirmed = live && live.room_id === id && live.boot_id && live.boot_id === receipt.boot_id
    && (!receipt.old_boot_id || live.boot_id !== receipt.old_boot_id);
  return confirmed
    ? {done: true, opId: bound, tone: "ok", text: `Restarted. New boot ${String(live.boot_id).slice(0, 8)}.`}
    : {done: false, opId: bound, tone: "", text: "Restarted; confirming the new boot…"};
}

export const unconfirmedText = (seconds, receipt) => `Restart unconfirmed after ${seconds} s: ` +
  (receipt ? `the helper last reported "${receipt.state}".` : "the helper wrote no receipt.") +
  " The room may be down; check it, then press Start if it is.";
