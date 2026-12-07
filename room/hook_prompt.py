"""The chair's UserPromptSubmit hook: receipt for a visible wake, or body for a bare wake.

    registered in the chair's --settings by spawn.py, with the env the other two hooks read.

The room types a one-line wake with its batch into an idle chair's pane. This hook asks POST /api/chair/prompt
and prints a receipt as additionalContext, stamping that batch for the next ack. A bare or stale wake receives
the full batch as context. A hook failure leaves the pane's inbox instruction visible and the mail unread.

It also clears the emitted stamp at every prompt, the turn boundary (REV room:166267): a turn that failed or was interrupted
never reached its Stop, so its stamp would otherwise ack in the next, unrelated clean turn. The batch it named re-sends.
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
        return 0
    hook_batch.clear()               # every prompt opens a turn: a stamp left by a failed or interrupted one must not ack in this one
    if not isinstance(event, dict) or not str(event.get("prompt") or "").lstrip().startswith("#room:"):
        return 0
    answer = hook_batch.post("prompt", {"session_id": event.get("session_id"), "prompt": event.get("prompt")})
    text = answer.get("context")
    if isinstance(text, str) and text.strip():
        hook_batch.print_context("UserPromptSubmit", text, answer.get("batch"))
    return 0


def main():
    try:
        return run()
    except Exception as e:           # noqa: BLE001 — a hook never blocks the prompt it follows
        sys.stderr.write(f"room prompt hook: {type(e).__name__}: {e}\n")
        return 0


if __name__ == "__main__":
    sys.exit(main())
