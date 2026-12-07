"""P49-39: why a room did not boot, kept where the owner's switchboard can read it.

A room that refuses to boot (`room: not booting: ...`) used to say so on stderr only, so its switchboard row read just "down".
`guarded` wraps the one start call in room/__main__.py: a refusal is written to `<room_home>/boot_failure.json` in the record
shape room/host.py keeps for the Steward ({phase: "failed", reason, since}) and re-raised unchanged; a start that returns clears
any older file, so a leftover never outlives the next good boot. Writing and clearing are best effort (stderr on OSError, never
a change to the exit or a leaked runtime). Failures before the room's row resolves (registry, machine config, preflight) have no
home to write to and stay stderr-only. The file is the LAST failed start: a later pre-row failure or an intentional stop leaves it
as it was, so a reader shows it with its `since`, never as proof of the current attempt.
"""
import datetime
import json
import os
import sys

from . import jsonstore

NAME = "boot_failure.json"
PREFIX = "room: not booting"
MAX_REASON = 500


def _path(home):
    return os.path.join(str(home), NAME)


def _say(what, exc):
    print(f"boot_failure: {what}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)


def record(home, text):
    """Write the failed record for `text`; an OSError is named on stderr and nothing else changes."""
    since = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    try:
        jsonstore.write_atomic(_path(home), {"phase": "failed", "reason": str(text)[:MAX_REASON], "since": since})
    except OSError as exc:
        _say("not recorded", exc)


def clear(home):
    try:
        os.unlink(_path(home))
    except FileNotFoundError:
        pass
    except OSError as exc:
        _say("not cleared", exc)


def read(home):
    """-> {reason, since} for a well-formed failed record under `home`, else None: no home, no file, unreadable or any other shape."""
    if not home:
        return None
    try:
        with open(_path(home), encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("phase") != "failed":
        return None
    reason, since = doc.get("reason"), doc.get("since")
    if not isinstance(reason, str) or not reason or not isinstance(since, str) or not since:
        return None
    return {"reason": reason[:MAX_REASON], "since": since}


def guarded(home, start):
    """`start()`'s runtime. A SystemExit reading `room: not booting...` is recorded under `home` and re-raised as it was; a start that
    returns clears the old record. No home (the caller bound none): neither."""
    try:
        runtime = start()
    except SystemExit as exc:
        if home and isinstance(exc.code, str) and exc.code.startswith(PREFIX):
            record(home, exc.code)
        raise
    if home:
        clear(home)
    return runtime
