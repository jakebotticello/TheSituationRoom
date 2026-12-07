"""The chair's Stop hook: a turn that ended cleanly proves the batch it carried landed.

Claude Code fires Stop when a turn finishes, not when the user interrupts it, and an API error fires StopFailure instead
(not wired here). So this hook acks and an abort does not: it sends the id the last hook stamped (room/hook_batch.py) to POST
/api/chair/turnend and clears the stamp on the room's answer. No stamp, no call. Always exits 0, prints nothing.
"""
import json
import sys

try:
    from . import hook_batch
except ImportError:                                  # run as a bare script
    import hook_batch


def run():
    try:
        event = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        event = {}
    batch = hook_batch.emitted()
    if batch is None:
        return 0
    hook_batch.post("turnend", {"session_id": event.get("session_id") if isinstance(event, dict) else None, "emitted": batch})
    hook_batch.clear()
    return 0


def main():
    try:
        return run()
    except Exception as e:           # noqa: BLE001 — a failed ack only costs a re-send
        sys.stderr.write(f"room stop hook: {type(e).__name__}: {e}\n")
        return 0


if __name__ == "__main__":
    sys.exit(main())
