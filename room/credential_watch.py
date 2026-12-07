"""The Steward's credential-readiness watcher (P21-60 S2): issuing a fleet's credentials waits for every room to be up and fenced, so
three events arm ONE finite thread that retries `Store.ensure_fleet` until that is true and then ends with ONE named result line.

    arm_start(room)     a page Start was accepted: ready when the room answers /api/identity as itself and the fleet gate is clear.
                        90 s, every 1 s.
    arm_restart(room)   a page Restart was accepted: ready only when THIS restart's receipt (its op_id) says ok with a boot that is
                        not the old one, the room answers with that boot and the fleet gate is clear. The old daemon still answering after the 202 never
                        counts; a failed or superseded receipt ends it. 90 s, every 1 s.
    arm_boot()          the Steward's boot pass came back blocked (room.install restarts the Steward while the rooms restart, and
                        its CLI restart never passes the page's POSTs). Ready when the full fleet gate is clear. 10 min, every 5 s.

Ready means: the fleet gate is clear on fresh probe rows, so `ensure_fleet` runs (its own gate runs again) and its result is said. A
room that is ready while a peer is still unfenced keeps waiting, and the line at the window's end names that peer. A newer
arm for the same key supersedes the older one, which ends saying so and never issues. No arm runs after a pass that issued or found
everything present, and nothing here loops past its window: the last line is `timeout`, `superseded`, `error` or the result.
"""
import threading
import time

from . import local_http, room_tasks, switchboard_creds

START_WINDOW_S, START_TICK_S = 90, 1
BOOT_WINDOW_S, BOOT_TICK_S = 600, 5
BOOT_KEY = "*"

_GENERATION, _GUARD = {}, threading.Lock()


def _say(text):
    print(text, flush=True)


def _answers_as(room_id, port):
    """The room's /api/identity when the port answers as `room_id`, else None. A refused connection and any other probe failure are both
    'not yet'; the window, not this call, ends the wait."""
    try:
        identity = local_http.identity(port, 1)
    except (OSError, ValueError):
        return None
    return identity if isinstance(identity, dict) and identity.get("room_id") == room_id else None


def _fleet(credentials, probe):
    """settle() for the fleet gate alone: ready when every registered room is up, error-free and fenced, else wait naming who is not."""
    ids, blocked = credentials.fleet_blockers(probe())
    return ("wait", "; ".join(blocked)) if blocked else ("ready", "")


def _lines(credentials, probe, proceed):
    """The fleet pass's result as one phrase (each room's line without its 'credentials ' lead), or None when `proceed` said no
    inside the pass. The rows are probed inside the pass, after any wait for the fleet lock, so the gate runs on fresh ones."""
    lines = credentials.ensure_fleet(probe, proceed)
    return None if lines is None else "; ".join(line.removeprefix("credentials ") for line in lines)


def run(settle, finish, say, *, window_s, tick_s, current, sleep=time.sleep, clock=time.monotonic):
    """Poll `settle()` -> ("wait", why) | ("ready", "") | ("stop", why) until ready, stopped, superseded (`current()` false) or the
    window ends; on ready say `finish(proceed)`, where `proceed()` is true only while this arm is current and inside its window and
    the issuing pass asks it at the point of writing. Always ends with exactly one `say`; a superseded or expired arm issues nothing."""
    deadline, why = clock() + window_s, ""

    def proceed():
        return current() and clock() < deadline

    while True:
        if not current():
            return say("superseded by a newer arm; this one issued nothing")
        try:
            verdict, why = settle()
        except Exception as exc:                       # a bad moment is a wait; the window ends it
            verdict, why = "wait", f"probe failed ({type(exc).__name__})"
        if verdict == "stop":
            return say(why)
        if verdict == "ready":
            try:
                text = finish(proceed)
            except Exception as exc:
                return say(f"error: issuance failed ({type(exc).__name__})")
            if text is not None:
                return say(text)
            if not current():
                return say("superseded by a newer arm; this one issued nothing")
            return say(f"timeout {window_s} s; the window ended before it issued")
        if clock() >= deadline:
            return say(f"timeout {window_s} s{'; last: ' + why if why else ''}")
        sleep(tick_s)


def _arm(key, label, settle, finish, window_s, tick_s, say):
    with _GUARD:
        generation = _GENERATION[key] = _GENERATION.get(key, 0) + 1
    thread = threading.Thread(
        target=run, args=(settle, finish, lambda text: say(f"credentials after {label}: {text}")),
        kwargs={"window_s": window_s, "tick_s": tick_s, "current": lambda: _GENERATION.get(key) == generation},
        name=f"credential-watch-{key}", daemon=True)
    thread.start()
    return thread


def arm_start(room_id, port, credentials, probe, say=_say):
    """After an accepted Start of `room_id` on `port`."""
    def settle():
        return _fleet(credentials, probe) if _answers_as(room_id, port) else ("wait", "the room has not answered yet")
    return _arm(room_id, f"start {room_id}", settle, lambda proceed: _lines(credentials, probe, proceed), START_WINDOW_S, START_TICK_S, say)


def arm_restart(room_id, port, op_id, before, credentials, probe, say=_say):
    """After an accepted Restart (`op_id`) of `room_id`, which was on boot `before` (None when it was down)."""
    def settle():
        receipt = room_tasks.read_receipt(room_id)
        if receipt is None:
            return "wait", "no restart receipt yet"
        if receipt.get("op_id") != op_id:
            return "stop", "superseded: the restart receipt is another operation's; this arm issued nothing"
        if receipt.get("state") == "failed":
            return "stop", f"restart {op_id[:8]} failed (phase {receipt.get('phase')}); nothing issued"
        boot, old = receipt.get("boot_id"), receipt.get("old_boot_id")
        if receipt.get("state") != "ok" or not boot or boot == old or boot == before:
            return "wait", f"restart {op_id[:8]} is {receipt.get('state')}"
        live = _answers_as(room_id, port)
        return _fleet(credentials, probe) if live and live.get("boot_id") == boot else ("wait", "the new boot has not answered yet")
    return _arm(room_id, f"restart {room_id}", settle, lambda proceed: _lines(credentials, probe, proceed), START_WINDOW_S, START_TICK_S, say)


def arm_boot(credentials, probe, say=_say):
    """After a Steward boot pass that issued nothing: retry the whole fleet gate until it clears."""
    def settle():
        return _fleet(credentials, probe)
    return _arm(BOOT_KEY, "boot", settle, lambda proceed: _lines(credentials, probe, proceed), BOOT_WINDOW_S, BOOT_TICK_S, say)
