"""The Codex pane's approval hook: a Codex tool call asks the room before it runs (P23-206, lane T).

    registered once per event, by hook_table(), with an explicit `timeout`: python hook_codex.py PreToolUse | PermissionRequest
    env: ROOM_URL, ROOM_ID, ROOM_CHAIR, ROOM_CHAIR_TOKEN (as hook_pretooluse); ROOM_HOOK_LOG, an optional path, appends one JSON
    line per verdict (event, tool_input sha256, tool_use_id, the room's rung/rule/class/ask)

One POST to /api/approve through hook_batch.call, the same proved, bearer-after-proof call hook_pretooluse makes; the room answers
{decision: allow|deny, reason, rung, ...}, printed in Codex's shape for the event named on argv. Measured on codex 0.164.0:
the PreToolUse deny (A), the PermissionRequest allow and deny (C, L1), and that a printed PreToolUse allow is rejected (L1). A silent
PreToolUse allow is intent until a fresh L1 shows it clean:

    PreToolUse         a deny: {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": ...}}
                       a room allow: NOTHING on stdout, exit 0 (Codex rejects a printed allow here)
    PermissionRequest  {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": allow|deny, "message": ...}}}

🔴 A Codex hook that hits its `timeout` FAILS OPEN and is not stopped (Z, codex 0.164.0: "hook timed out after 5s", the command ran,
the hook finished afterwards), and the timeout is in SECONDS. So this hook gives up at its own HOOK_DEADLINE_S, strictly inside
HOOK_TIMEOUT_S, and DENIES; the room's hold ends by HOLD_MAX_S, inside the deadline. Anything that is not a whole 200 allow/deny from the
proved room is a deny. A non-zero exit also fails open (L1: exit 1, a PowerShell parse error, and the call went on). Not measured: a timeout's
default when the key is absent, exit 2, and unreadable output.

Stdlib only; runs as a bare script. Exits 0 with the decision on stdout (none for a PreToolUse allow); if no verdict was reached it exits 2
with the reason on stderr.
"""
import hashlib
import json
import os
import re
import sys
import threading
import time

try:
    from . import hook_batch, hook_pretooluse as base
except ImportError:                                  # run as a bare script
    import hook_batch
    import hook_pretooluse as base

EVENTS = ("PreToolUse", "PermissionRequest")
HOOK_TIMEOUT_S = 300                                 # the `timeout` written on both events; room.config.HOOK_DEADLINE_S sits inside it
HOOK_DEADLINE_S = base.HOOK_DEADLINE_S
LOG_ENV = "ROOM_HOOK_LOG"
_out = {"lock": threading.Lock(), "done": False, "sent": False, "posted": False, "event": None, "seen": {}}


SAFE_WORD = re.compile(r"[A-Za-z0-9_./:\\-]+")


def hook_table(python, script, event):
    """-> the TOML inline value of Codex's hooks.<event> (a `-c hooks.<event>=...` value) with the explicit timeout, the one place
    the registered command and its timeout are written. Codex runs the command through PowerShell, where `"python" "path" Event` is
    a parse error (exit 1, which fails the hook OPEN: P23-206 L1), so the command is written plain, `python path Event`, which every
    shell runs the same. A part with a space or a shell character is refused here, loudly, rather than quoted into a shell-specific form."""
    for part in (python, script, event):
        if not SAFE_WORD.fullmatch(part):
            raise ValueError(f"{part!r} cannot go into a hook command that every shell reads the same; use a bare `python` and a path with no spaces")
    command = json.dumps(f"{python} {script} {event}")           # a JSON string is a valid TOML basic string
    return f'[{{matcher=".*",hooks=[{{type="command",command={command},timeout={HOOK_TIMEOUT_S}}}]}}]'


def shape(event, decision, reason):
    """The JSON Codex reads for a verdict. PreToolUse takes only a deny: Codex 0.164.0 rejects `permissionDecision: allow` there
    ("unsupported permissionDecision:allow", a failed hook that lets the call go on), so emit() prints nothing for a room allow."""
    if event == "PermissionRequest":
        answer = {"behavior": decision, **({"message": reason} if decision == "deny" else {})}
        return {"hookSpecificOutput": {"hookEventName": event, "decision": answer}}
    return {"hookSpecificOutput": {"hookEventName": event, "permissionDecision": decision, "permissionDecisionReason": reason}}


def _record(decision, reason):
    """One local line for this verdict when ROOM_HOOK_LOG names a file. A log that cannot be written never touches the verdict."""
    path = os.environ.get(LOG_ENV)
    if not path:
        return
    seen = _out["seen"]
    line = {"t": time.time(), "pid": os.getpid(), "event": _out["event"], "decision": decision, "reason": reason[:300], **seen}
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
    except Exception:                                # noqa: BLE001: the log is evidence, never a gate
        pass


def emit(decision, reason, wait=-1):
    """Print the verdict, once and flushed. -> True when written whole; False when one was already claimed, the write failed, or
    the lock could not be had in `wait` seconds."""
    if not _out["lock"].acquire(timeout=wait):
        return False
    try:
        if _out["done"]:
            return False
        _out["done"] = True
        try:
            if not (_out["event"] == "PreToolUse" and decision == "allow"):
                print(json.dumps(shape(_out["event"], decision, reason)), flush=True)
        except Exception:                            # noqa: BLE001: stdout closed or broken; run() exits 2 on `sent`
            return False
        _out["sent"] = True
        _record(decision, reason)
        return True
    finally:
        _out["lock"].release()


def deny(reason):
    emit("deny", reason)
    base._stderr(f"room codex-hook: {reason}")
    return 0


def timeout_reason(deadline):
    return f"{base.PENDING} (no decision in {deadline}s)" if _out["posted"] else f"{base.NOT_ASKED} in {deadline}s"


def _expire(deadline):
    """The wall deadline, from its own thread: one complete deny, then exit before Codex's timeout fails the hook open. 0 after a
    whole verdict, else 2."""
    code = 2
    try:
        emit("deny", timeout_reason(deadline), wait=base.LOCK_WAIT_S)
        base._stderr(f"room codex-hook: no decision in {deadline}s; denied")
        if _out["sent"]:
            code = 0
    finally:
        os._exit(code)


def _mark(stage):
    if stage == "opener_start":                      # the real /api/approve begins to be written: an ask may now be pending
        _out["posted"] = True


def _refusal(e, deadline):
    if e.kind == "env":
        return "ROOM: ROOM_URL / ROOM_CHAIR / ROOM_CHAIR_TOKEN / ROOM_ID not set or malformed in the chair's settings; denied"
    if e.kind == "url":
        return f"ROOM: ROOM_URL is not the local room ({e}); denied"
    if e.kind == "refused":
        return "ROOM: the room did not prove itself, so the call was not sent; denied"
    if isinstance(e.cause, TimeoutError):
        return timeout_reason(deadline)
    if e.kind == "unsent":
        return f"ROOM: the room is unreachable ({type(e.cause).__name__}); denied"
    if e.kind == "maybe":
        return f"ROOM: the room's answer was lost after the call began to leave ({type(e.cause).__name__}); an ask may be pending; denied"
    return f"ROOM: {e}; denied"


def _identify(event):
    """What the local log keys on: the input's hash, never its text."""
    tool_input = json.dumps(event.get("tool_input"), sort_keys=True)
    _out["seen"].update(tool=event.get("tool_name"), input_sha256=hashlib.sha256(tool_input.encode("utf-8")).hexdigest(),
                        tool_use_id=event.get("tool_use_id"), session_id=event.get("session_id"))


def _decide(deadline, end):
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    except ValueError:
        return deny("ROOM: the hook could not read its tool call; denied")
    if not isinstance(event, dict):
        return deny("ROOM: the hook could not read its tool call; denied")
    _identify(event)
    body = {k: event[k] for k in base.FORWARD if k in event}
    try:
        status, raw = hook_batch.call("/api/approve", body, max(0.1, end - time.monotonic()), mark=_mark)
    except hook_batch.RoomCallError as e:
        return deny(_refusal(e, deadline))
    if status != 200:                                # only a 200 is believed: a refusal is a deny whatever its JSON says
        try:
            detail = json.loads(raw or b"{}").get("detail") or f"HTTP {status}"
        except (ValueError, AttributeError):
            detail = f"HTTP {status}"
        return deny(f"ROOM: the room refused the check ({status}: {detail}); denied")
    try:
        answer = json.loads(raw or b"{}")
    except ValueError:
        return deny("ROOM: no readable decision from the room; denied")
    if not isinstance(answer, dict):
        return deny("ROOM: no readable decision from the room; denied")
    decision, reason = answer.get("decision"), answer.get("reason")
    if decision not in ("allow", "deny"):
        return deny(f"ROOM: the room answered {decision!r}, not allow or deny; denied")
    _out["seen"].update({k: answer.get(k) for k in ("rung", "rule", "class", "ask")})
    emit(decision, reason if isinstance(reason, str) and reason else f"ROOM: {decision}")
    return 0


def main(event, deadline=HOOK_DEADLINE_S):
    _out.update(done=False, sent=False, posted=False, event=event, seen={})
    end = time.monotonic() + deadline
    watchdog = threading.Timer(deadline, _expire, args=(deadline,))
    watchdog.daemon = True
    watchdog.start()
    try:
        return _decide(deadline, end)
    finally:
        watchdog.cancel()


def run(argv=None):
    """main(), and a deny on ANY exception, including an event name that is not one of EVENTS. A verdict that never reached stdout is
    exit 2."""
    argv = sys.argv if argv is None else argv
    event = argv[1] if len(argv) == 2 and argv[1] in EVENTS else None
    if event is None:
        _out.update(done=False, sent=False, posted=False, event="PreToolUse", seen={})
        deny(f"ROOM: the hook was registered for an event it does not know ({argv[1:]!r}); denied")
    else:
        try:
            main(event, base.deadline_s())
        except BaseException as e:                   # noqa: BLE001: nothing escapes without a decision
            deny(f"ROOM: the hook failed ({type(e).__name__}: {e}); denied")
    if not _out["sent"]:
        base._stderr("room codex-hook: no verdict reached stdout; denied")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(run())
