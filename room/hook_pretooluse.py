"""The chair's PreToolUse hook: every tool call asks the room before it runs (p3 §4.2, §4.6).

    registered in the chair's --settings by spawn.py at "timeout": 300, never async
    env, written into those settings by spawn.py:  ROOM_URL, ROOM_CHAIR, ROOM_CHAIR_TOKEN

One POST to /api/approve, which answers {decision: allow|deny, reason, rung, ...}, printed as:

    {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                            "permissionDecision": "allow"|"deny", "permissionDecisionReason": ...}}

🔴 A PreToolUse hook that hits its settings timeout FAILS OPEN. So this hook never lets that happen:
it gives up at its own HOOK_DEADLINE_S, strictly inside the 300, and DENIES, naming why. The room
unreachable, a 4xx, a 5xx, an unreadable answer, a missing env: every one is an explicit deny. The
only allow this script ever prints is one the room sent.

Stdlib only; runs as a bare script. Exits 0 with the decision on stdout. If no verdict could be written to stdout (it
is closed or broken) it exits 2 with the reason on stderr, the vendor's blocking deny, never a silent 0.
"""
import json
import os
import sys
import threading
import time

try:
    from . import hook_batch
except ImportError:                                  # run as a bare script
    import hook_batch

HOOK_DEADLINE_S = 270      # room.config.HOOK_DEADLINE_S; the daemon's hold ends by HOLD_MAX_S = 240
FORWARD = ("tool_name", "tool_input", "tool_use_id", "session_id", "cwd", "permission_mode")
PENDING = "ROOM: escalation pending, ask the room"
NOT_ASKED = "ROOM: no decision, and the room was not asked (the hook never sent the call)"
LOCK_WAIT_S = 2            # the watchdog's wait for a stdout lock the main path may hold inside a hung print
# done: a verdict has been claimed (written or being written); sent: one reached stdout whole and flushed;
# posted: the call was handed to the room, so a timeout after it may leave an ask pending.
_out = {"lock": threading.Lock(), "done": False, "sent": False, "posted": False}


def emit(decision, reason, wait=-1):
    """Print the verdict, once and flushed. -> True when it was written whole; False when one was already claimed (the
    watchdog and the main path race), the write failed, or the lock could not be had in `wait` seconds."""
    if not _out["lock"].acquire(timeout=wait):
        return False
    try:
        if _out["done"]:
            return False
        _out["done"] = True
        try:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                                     "permissionDecisionReason": reason}}), flush=True)
        except Exception:                            # noqa: BLE001: stdout closed or broken; run() exits 2 on `sent`
            return False
        _out["sent"] = True
        return True
    finally:
        _out["lock"].release()


def _stderr(text):
    try:
        sys.stderr.write(text + "\n")
        sys.stderr.flush()
    except Exception:                                # noqa: BLE001: a log line must never decide the exit
        pass


def deny(reason):
    emit("deny", reason)
    _stderr(f"room pre-hook: {reason}")
    return 0


def timeout_reason(deadline):
    return f"{PENDING} (no decision in {deadline}s)" if _out["posted"] else f"{NOT_ASKED} in {deadline}s"


def _expire(deadline):
    """oc#147: the wall deadline. Fires from its own thread, so a stalled stdin or a response trickling under the socket
    timeout still ends in one complete deny, then the process exits before the vendor's timeout fails the hook open.
    The exit never depends on winning the emit or on a log line: 0 after a whole verdict, else 2 (a blocking deny)."""
    code = 2
    try:
        emit("deny", timeout_reason(deadline), wait=LOCK_WAIT_S)
        _stderr(f"room pre-hook: no decision in {deadline}s; denied")
        if _out["sent"]:
            code = 0
    finally:
        os._exit(code)


def main(deadline=HOOK_DEADLINE_S):
    _out.update(done=False, sent=False, posted=False)
    end = time.monotonic() + deadline
    watchdog = threading.Timer(deadline, _expire, args=(deadline,))
    watchdog.daemon = True
    watchdog.start()
    try:
        return _decide(deadline, end)
    finally:
        watchdog.cancel()


def _mark(stage):
    """attest's stage marks: the call counts as handed to the room only when the REAL /api/approve begins to be written, so a refused or
    failed proof can never read as a permission ask left pending."""
    if stage == "opener_start":
        _out["posted"] = True


def _refused(e, deadline):
    """The deny for a call that did not complete; every kind is one, and the bearer is never sent on a refused proof."""
    if e.kind == "env":
        return deny("ROOM: ROOM_URL / ROOM_CHAIR / ROOM_CHAIR_TOKEN / ROOM_ID not set or malformed in the chair's settings; denied")
    if e.kind == "url":
        return deny(f"ROOM: ROOM_URL is not the local room ({e}); denied")
    if e.kind == "refused":
        return deny("ROOM: the room did not prove itself, so the call was not sent; denied")
    if isinstance(e.cause, TimeoutError):
        return deny(timeout_reason(deadline))
    if e.kind == "unsent":
        return deny(f"ROOM: the room is unreachable ({type(e.cause).__name__}); denied")
    if e.kind == "maybe":
        return deny(f"ROOM: the room's answer was lost after the call began to leave ({type(e.cause).__name__}); an ask may be pending; denied")
    return deny(f"ROOM: {e}; denied")


def _decide(deadline, end):
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    except ValueError:
        return deny("ROOM: the hook could not read its tool call; denied")
    if not isinstance(event, dict):
        return deny("ROOM: the hook could not read its tool call; denied")
    body = {k: event[k] for k in FORWARD if k in event}
    try:
        status, raw = hook_batch.call("/api/approve", body, max(0.1, end - time.monotonic()), mark=_mark)
    except hook_batch.RoomCallError as e:
        return _refused(e, deadline)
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
    decision = answer.get("decision") if isinstance(answer, dict) else None
    reason = answer.get("reason") if isinstance(answer, dict) else None
    if decision not in ("allow", "deny"):
        return deny(f"ROOM: the room answered {decision!r}, not allow or deny; denied")
    emit(decision, reason if isinstance(reason, str) and reason else f"ROOM: {decision}")
    return 0


def deadline_s():
    """HOOK_DEADLINE_S, or less: ROOM_HOOK_DEADLINE_S can only SHORTEN it (tests), never push it
    toward the 300 s cap where the hook would fail open."""
    try:
        return max(0.1, min(float(os.environ.get("ROOM_HOOK_DEADLINE_S", HOOK_DEADLINE_S)), HOOK_DEADLINE_S))
    except ValueError:
        return HOOK_DEADLINE_S


def run():
    """main(), and a deny on ANY exception. A hook with no decision leaves it to the vendor (a prompt in the pane
    under `manual`, a silent deny under the chairs' `dontAsk`), and neither is the room deciding (p3 §4.1): every
    path must decide. A verdict that never reached stdout is exit 2, the vendor's blocking deny."""
    try:
        code = main(deadline_s())
    except BaseException as e:      # noqa: BLE001 — the whole point: nothing escapes without a decision
        code = deny(f"ROOM: the hook failed ({type(e).__name__}: {e}); denied")
    if not _out["sent"]:
        _stderr("room pre-hook: no verdict reached stdout; denied")
        return 2
    return code


if __name__ == "__main__":
    sys.exit(run())
