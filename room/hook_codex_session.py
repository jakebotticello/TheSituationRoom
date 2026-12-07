"""P23-206 stage 2 (S2.2a): the Codex pane's SessionStart hook. It writes ONE file, the binding receipt, and nothing else.

    registered once, by codex_pane, as `python <this file> SessionStart`; env: ROOM_CHAIR_DIR (the room-owned generation dir)

It is not an approval hook (hook_codex.py is), calls no network and prints nothing: Codex gets exit 0 and no output. A failure here leaves
NO receipt, so the adapter's state stays "starting" and nothing is typed (a hook that fails opens at the vendor, which for a receipt is
the safe direction). The receipt is written, atomically, on ANY run that reaches this code with ROOM_CHAIR_DIR set, even when stdin is
unreadable: then it carries no session_id, which the adapter reads as no receipt. That is also what makes the file a positive
tripwire for the step-1 inspection (an empty ROOM_CHAIR_DIR afterwards means this hook never ran).

Fields kept, strings only, each capped: the stage-1 PreToolUse payload showed session_id, cwd and transcript_path; SessionStart's own
field names (source, model) are UNMEASURED, so they are kept when present and never required.
"""
import json
import os
import sys
import tempfile
import time

RECEIPT = "codex_session.json"
EVENT = "SessionStart"
KEEP = ("session_id", "cwd", "transcript_path", "source", "model", "hook_event_name")
CAP = 1000


def receipt_of(raw, now=None):
    """-> the receipt dict for the hook's stdin bytes: the kept string fields that are there, and the room's own `at` and `pid`."""
    try:
        event = json.loads((raw or b"").decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        event = {}
    event = event if isinstance(event, dict) else {}
    got = {k: event[k][:CAP] for k in KEEP if isinstance(event.get(k), str)}
    return {**got, "at": time.time() if now is None else now, "pid": os.getpid()}


def write_receipt(chair_dir, receipt):
    """Atomic: a temp file in the same directory, then os.replace, so a reader never sees half a receipt."""
    fd, tmp = tempfile.mkstemp(prefix=RECEIPT + ".", suffix=".tmp", dir=chair_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(receipt, fh)
        os.replace(tmp, os.path.join(chair_dir, RECEIPT))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def run(argv=None, stdin=None):
    argv = sys.argv if argv is None else argv
    if len(argv) != 2 or argv[1] != EVENT:
        print(f"hook_codex_session: expected the one argument {EVENT}, got {argv[1:]!r}", file=sys.stderr)
        return 2
    chair_dir = os.environ.get("ROOM_CHAIR_DIR")
    if not chair_dir:
        return 0
    stream = stdin if stdin is not None else sys.stdin.buffer
    try:
        raw = stream.read()
    except (OSError, ValueError):
        raw = b""
    try:
        write_receipt(chair_dir, receipt_of(raw))
    except OSError as e:
        print(f"hook_codex_session: no receipt written ({type(e).__name__})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(run())
