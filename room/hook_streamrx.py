"""The stream chair's UserPromptSubmit receipt: the sha256 of the exact prompt bytes, on stderr.

    registered in a stream chair's --settings by spawn.py (stream=True), beside the room's own prompt hook.

Claude Code starts one UserPromptSubmit hook per submitted message, in order, and reports each one's stderr in the
stream's `hook_response`. room/stream.py reads `ROOMRX <sha256>` there and matches it, in order, to the messages it
sent: the turn-start receipt, byte for byte. Stdin is read as UTF-8 bytes: a text-mode read decodes with the Windows
code page and turns every non-ASCII character into mojibake (probe 10-7, F3). Exit 0, and stdout carries only the
one-line interrupt note, so nothing here can block a prompt.
"""
import hashlib
import json
import os
import sys

PREFIX = "ROOMRX "                # the receipt line on stderr; room/stream.py reads it
INTERRUPTED = "interrupted"       # the flag file in the chair's dir that room/stream.py writes at an interrupt


def run():
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    except ValueError:
        return 0
    prompt = event.get("prompt") if isinstance(event, dict) else None
    if isinstance(prompt, str):
        sys.stderr.write(PREFIX + hashlib.sha256(prompt.encode("utf-8")).hexdigest() + "\n")
    note()
    return 0


def note():
    """After the room interrupted a turn (stream.StreamProc.interrupt writes the flag), the next prompt's context says so,
    once, in one line. Context, never an instruction to retry or to stop (OC 272721 C). The prompt's bytes are untouched."""
    where = os.environ.get("ROOM_CHAIR_DIR")
    flag = os.path.join(where, INTERRUPTED) if where else None
    if not flag or not os.path.isfile(flag):
        return
    os.remove(flag)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                             "additionalContext": "Room: your previous turn was interrupted before it finished."}}))


if __name__ == "__main__":
    try:
        sys.exit(run())
    except Exception as e:           # noqa: BLE001 — a hook never blocks the prompt it follows
        sys.stderr.write(f"room stream receipt hook: {type(e).__name__}: {e}\n")
        sys.exit(0)
