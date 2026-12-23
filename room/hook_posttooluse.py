"""The chair's PostToolUse hook: after every tool call, ask the room whether an order is waiting.

    registered in the chair's --settings by spawn.py:  "<python>" "<tsar>\\room\\hook_posttooluse.py"
    env, written into those settings by spawn.py:      ROOM_URL, ROOM_CHAIR, ROOM_CHAIR_TOKEN, ROOM_CHAIR_DIR

Contract: canon/build-specs/contracts/nudge_contract.md (v2). One POST to /api/chair/posttool, which
answers {"nudge": line | null}:
    null    -> print NOTHING. The common case, and it costs the chair nothing.
    a text  -> print it as additionalContext: the whole messages of a batch (room/batches.py), which is how an `order`
               reaches a BUSY chair mid-turn (walk observation 3). It is NOT acked yet: the stamp it leaves
               (hook_batch.py) comes back as `emitted` on the next call, and only that acks it.
    failure -> a call that got no answer. Print ONE line, at most once per ten minutes (a stamp in ROOM_CHAIR_DIR):
               "ROOM: a call to the room timed out" or "... failed" for one call, and "ROOM: unreachable since HH:MM"
               only when failures have run over a minute with no success between. A success clears the outage but
               keeps the quiet, so a flap (fail, ok, fail) does not repeat the line. Worse news (unreachable) is never
               held back by the quiet. Never silence, which would hide a dead room from the chair.
               Every failure also appends one line (time, error type, the call's elapsed ms, a structured category) to
               posttool_failures.log in ROOM_CHAIR_DIR, the last 20, which a success never wipes: the evidence of a stall,
               once it has passed. The category is fields only (http=, errno=, reason=<type>), never a message or URL. A broken
               answer (protocol) or a fault in this script (hook) is worded as such and never counts toward "unreachable".

Stdlib only; runs as a bare script. Always exits 0: a PostToolUse cannot block the call it follows.
"""
import http.client
import json
import os
import re
import sys
import tempfile
import time
import urllib.error

try:
    from . import hook_batch
except ImportError:                                  # run as a bare script
    import hook_batch

TIMEOUT_S = 5
QUIET_S = 600          # the failure line at most once per ten minutes
DOWN_S = 60            # failures this long with no success between are "unreachable"; fewer are one bad call
LOG_MAX = 20           # lines kept in posttool_failures.log
START = time.monotonic()


def emit(line):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": line}}))


def stamp_path(chair):
    d = os.environ.get("ROOM_CHAIR_DIR") or tempfile.gettempdir()
    return os.path.join(d, "posttool_stamp.json" if os.environ.get("ROOM_CHAIR_DIR") else f"room-{chair or 'unknown'}-posttool_stamp.json")


def load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}          # a stamp that is not an object is no stamp


def save(path, data):
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except OSError:
        pass                   # a stamp we cannot write only costs an extra line next call


def category(exc):
    """A failure's structured category, from fields only: `http=<code>`, `errno=<n>`, else `reason=<type name>`. Never str(exc),
    its args or a URL, which can carry an address or a token."""
    for source in (exc, getattr(exc, "reason", None)):
        code = getattr(source, "code", None) if isinstance(source, urllib.error.HTTPError) else None
        if isinstance(code, int):
            return f"http={code}"
        if isinstance(getattr(source, "errno", None), int):
            return f"errno={source.errno}"
    cause = getattr(exc, "reason", None)
    return f"reason={type(cause if isinstance(cause, Exception) else exc).__name__}"


def log_failure(chair, err, now, ms=None, cat=""):
    """Append `time<TAB>error type<TAB>elapsed ms<TAB>category` to posttool_failures.log, keeping the last LOG_MAX lines. `ms` is
    the call's own request/read time; None (a failure before or outside the request) falls back to the time since this process
    started. Older three-column rows stay as they are."""
    stamp = stamp_path(chair)
    path = os.path.join(os.path.dirname(stamp), os.path.basename(stamp).replace("posttool_stamp.json", "posttool_failures.log"))
    try:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
        except OSError:
            lines = []
        ms = round((time.monotonic() - START) * 1000) if ms is None else ms
        lines.append(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now))}\t{err}\t{ms}" + (f"\t{cat}" if cat else ""))
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines[-LOG_MAX:]) + "\n")
        os.replace(path + ".tmp", path)
    except OSError:
        pass                   # a log we cannot write costs the evidence, never the call


def failed(chair, now=None, err="Error", timed_out=False, what=None, ms=None, cat="", kind="outage"):
    """Record the failure; say so unless the room has already been told within ten minutes (worse news always goes out).
    `what` names a room that answered badly (the old "<what> since HH:MM" line); else the line is by how long it has failed.
    `kind` "protocol" (the room answered in a broken way) and "hook" (this script broke) say so and never start or extend an
    outage, so neither can become "unreachable". `cat` is the structured category, in the line and the log; `ms` the call's time.
    Every sink (the line, stderr, the stamp, the log) carries only `err` and `cat`: class names, errno, an HTTP code. Never an
    exception's message, its args or the configured URL."""
    now = now or time.time()
    path = stamp_path(chair)
    st = load(path)
    outage = kind == "outage"
    down = (st.get("down_since") or now) if outage else st.get("down_since")
    said = st.get("last_said")
    hhmm = time.strftime("%H:%M", time.localtime(down or now))
    tag = f" ({cat})" if cat else ""
    if kind == "protocol":
        tier, line = 1, f"ROOM: a call to the room failed (protocol, {cat.removeprefix('reason=')}); orders are safe in room.db"
    elif kind == "hook":
        tier, line = 1, f"ROOM: the hook itself failed{tag}; the room may be fine"
    elif what:
        tier, line = 1, f"ROOM: {what} since {hhmm}; your orders wait in room.db"
    elif now - down >= DOWN_S:
        tier, line = 2, f"ROOM: unreachable since {hhmm}{tag}; your orders wait in room.db"
    else:
        tier, line = 1, f"ROOM: a call to the room {'timed out' if timed_out else 'failed'}{tag}; orders are safe in room.db"
    told = st.get("tier") or 0                       # how bad the news was the last time it went out
    if said is None or now - said >= QUIET_S or tier > told:
        emit(line)
        said, told = now, tier
    save(path, {**({"down_since": down} if down else {}), "last_said": said, "tier": told, "why": f"{err} {cat}".strip()})
    log_failure(chair, err, now, ms, cat)
    sys.stderr.write(f"room hook: {err} {cat}\n")


def main():
    """Every path exits 0 and never raises: an exception anywhere becomes the rate-limited line."""
    try:
        return run()
    except Exception as e:           # noqa: BLE001 — what run() did not classify is this script's own fault, never the room's
        try:
            failed(os.environ.get("ROOM_CHAIR"), err=f"HookError({type(e).__name__})",
                   cat=f"reason={type(e).__name__}", kind="hook")
        except Exception:            # noqa: BLE001 — even the stamp failing must not raise out of the hook
            pass
        return 0


RESPONSE_ID = re.compile(r'response_id\\*"\s*:\s*\\*"(room:\d+)')


def response_id(event):
    """The `response_id` an inbox call's answer carried, when the call was the room's inbox: the proof that exact answer
    reached the chair (it is the answer's FIRST key, so a message body quoting one cannot come first). Else None."""
    if not str(event.get("tool_name") or "").endswith("mcp__room__inbox"):
        return None
    found = RESPONSE_ID.search(json.dumps(event.get("tool_response")))
    return found.group(1) if found else None


def subagent_id(event):
    """The `agent_id` Claude Code puts on a tool call a subagent made: a non-empty string other than 'main'. Else None (the chair's own
    thread, or an event without the field: today's behavior)."""
    agent = event.get("agent_id")
    return agent if isinstance(agent, str) and agent.strip() and agent.strip() != "main" else None


def call_failed(chair, e, ms):
    """One RoomCallError as the rate-limited line. A room that did not prove itself, a missing setting and an oversize answer are NOT an
    outage ("unreachable" would be a claim nothing here supports); a bad address is worded as one but is the old line; only a call that
    never reached the room, or whose answer was lost, ages into "unreachable". The category is fields only."""
    if e.kind == "env":
        failed(chair, err="EnvMissing", cat="reason=EnvMissing", kind="hook")
    elif e.kind == "url":                              # the address never left the hook: waiting does not clear it
        failed(chair, err="BadRoomURL(bad ROOM_URL)", what="ROOM_URL is not the room's address", ms=ms, cat="reason=BadRoomURL")
    elif e.kind == "refused":
        failed(chair, err="ProofRefused", what="the room did not prove itself, so nothing was sent", cat="reason=ProofRefused", kind="refusal", ms=ms)
    elif e.kind == "overflow":
        failed(chair, err="Overflow(protocol)", kind="protocol", cat="reason=Overflow", ms=ms)
    else:                                              # unsent | maybe: the transport failed
        cause = e.cause
        if isinstance(cause, http.client.HTTPException) and not isinstance(cause, OSError):    # a half-dead room: answered, but broken
            failed(chair, err=f"{type(cause).__name__}(protocol)", kind="protocol", cat=f"reason={type(cause).__name__}", ms=ms)
        else:
            failed(chair, err=type(cause).__name__, timed_out=isinstance(cause, TimeoutError), ms=ms, cat=category(cause))
    return 0


def run():
    try:
        event = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        event = {}
    if not isinstance(event, dict):
        event = {}
    chair = os.environ.get("ROOM_CHAIR")
    agent = subagent_id(event)
    # A subagent's call is not the chair's own thread: it proves nothing about what the chair saw, so it neither sends the shared
    # `emitted` marker nor clears it, and confirms no inbox read. The main thread's next call still does (P37-2 #1).
    sent = None if agent else hook_batch.emitted()    # a batch an earlier hook printed: this call is the proof it landed
    rid = None if agent else response_id(event)
    ms = event.get("duration_ms")    # P54-19: the harness's own tool run time, when the event carries one; the room validates it
    body = {**{k: event.get(k) for k in ("session_id", "tool_name", "tool_use_id")}, **({"emitted": sent} if sent else {}),
            **({"response_id": rid} if rid else {}), **({"agent_id": agent} if agent else {}),
            **({"duration_ms": ms} if ms is not None else {})}
    began = time.monotonic()
    try:
        status, raw = hook_batch.call("/api/chair/posttool", body, TIMEOUT_S)
    except hook_batch.RoomCallError as e:
        return call_failed(chair, e, round((time.monotonic() - began) * 1000))
    if status != 200:                                 # the room answered with a refusal: waiting does not clear it, and "unreachable"
        failed(chair, err=f"HTTPError(HTTP {status})", what=f"the room refused a call (HTTP {status})",     # would send the chair to a daemon that is up
               ms=round((time.monotonic() - began) * 1000), cat=f"http={status}")
        return 0
    took = round((time.monotonic() - began) * 1000)
    try:
        answer = json.loads(raw or b"{}")
    except ValueError:
        # The room answered, but not with JSON: that is not "unreachable", and saying so would send a
        # human to the wrong diagnosis.
        failed(chair, err="NotJSON", what="no usable answer from the room", cat="reason=NotJSON", ms=took, kind="protocol")   # answered: never an outage
        return 0
    st = load(stamp_path(chair))
    if st.get("down_since"):                                          # back up: the outage is over, but the quiet is not
        save(stamp_path(chair), {k: st[k] for k in ("last_said", "tier") if k in st})
    if sent:
        hook_batch.clear()                            # the room has seen it: the answer arrived, so the ack was processed
    line = answer.get("nudge") if isinstance(answer, dict) else None
    if isinstance(line, str) and line.strip():
        hook_batch.print_context("PostToolUse", line.strip(), answer.get("batch"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
