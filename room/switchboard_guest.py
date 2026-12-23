"""The switchboard's guest tools (P23-81 S2): an app on the one `tsar` MCP entry becomes a room's guest by `join`.

    join(room, guest)         become the live guest the owner copied the join prompt for (Settings > Guests); binds this session to (room, guest)
    leave(room)               drop that binding (the guest itself stays registered in the room)
    guest_<tool>(room?, ...)  say, ask, inbox, checkin, history, log, rows, status, board, note, canon as the bound guest

All of them are session tools (switchboard_canon's matrix): they need the verified sid and its credential, so a binding belongs to
one session and no other. `room` may be left out when the session has exactly one binding. The tool list is GuestRoom.TOOLS, the
guest's own table, so the room stays the authority on what a guest may do. A call is relayed by guest.relay to that room's
/guest/mcp with the guest's X-Room-Guest and bearer, read from the room's state\\guests like room.guest does: the token never
reaches the app. A binding is the room and guest NAMES, saved in the verified session's own record (canon_sessions), so it survives a
switchboard restart for as long as the session does (30 days idle) and is reachable only with that session's credential. Only `leave`
removes it: a refusal from the room (401/403) or an unreadable token keeps it as a handle and fails the call, and the room checks the
guest's token on every call, so a revoked guest is refused whatever is kept. A new session, or one idle past its TTL, joins again with a
fresh prompt. The same guest may be bound by several sessions (revoke is the kill switch)."""
import json
import threading
import urllib.error
import urllib.request

from . import canon_sessions, claude_knock, guest, local_http, peer
from .guest_room import GuestRoom

PREFIX = "guest_"
TIMEOUT_S = 10
REFUSED = "join refused"
ROOM_PROP = {"room": {"type": "string", "description": "the room id; optional when this session has joined exactly one room"}}
BINDINGS = "guests"                                         # the session record's key: {room: guest}
_lock = threading.Lock()
# A join says which KEY NAMES its client sent, so a person can see whether an app's own metadata carries a session or thread id. Names
# only, never a value, a length or a count; memory only, the newest SIDS_MAX sessions, each list cut to NAMES_MAX names of NAME_LEN chars.
_clients = {}                                                # {sid: {"clientInfo": [...], "capabilities": [...], "_meta": [...]}}
SIDS_MAX, NAMES_MAX, NAME_LEN = 256, 20, 40


def owns(name):
    return name in ("join", "leave") or (isinstance(name, str) and name.startswith(PREFIX) and name[len(PREFIX):] in GuestRoom.TOOLS)


def tools_list():
    out = [{"name": "join", "description": "Become a TSaR guest: the room and guest name from the join prompt the owner copied from "
                                           "Settings > Guests. Needs no code, and joining again after a drop is the same call.",
            "inputSchema": {"type": "object", "additionalProperties": False, "required": ["room", "guest"],
                            "properties": {"room": {"type": "string"}, "guest": {"type": "string"},
                                           "wake": {"type": "string", "enum": ["auto", "self_armed", "none"],
                                                    "description": "auto (default) arms the room's wake: for a Claude Code session, "
                                                                   "or for a Codex thread when thread is passed; "
                                                                   "self_armed or none opts out"},
                                           "thread": {"type": "string",
                                                      "description": "Codex guests only, with wake auto: this app's own Codex thread id "
                                                                     "(a lowercase UUID). Without it a Codex guest stays self-armed"}}}},
           {"name": "leave", "description": "Stop acting as your guest in a room. The guest stays registered there.",
            "inputSchema": {"type": "object", "additionalProperties": False, "required": ["room"],
                            "properties": {"room": {"type": "string"}}}}]
    out += [{"name": PREFIX + name, "description": "As your joined guest. " + spec["description"],
             "inputSchema": {"type": "object", "additionalProperties": False, "required": spec["required"],
                             "properties": {**ROOM_PROP, **spec["properties"]}}}
            for name, spec in GuestRoom.TOOLS.items()]
    return out


def _result(text, error=False):
    return {"content": [{"type": "text", "text": text}], "isError": error}


def _held(record):
    """The record's {room: guest} names, shape-checked. A malformed value is an error, never an empty binding."""
    held = record.get(BINDINGS, {})
    if not (isinstance(held, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in held.items())):
        raise canon_sessions.StoreError("the saved guest bindings are not {room: guest} names")
    return held


def _bound(store, sid):
    """-> this session's {room: guest}. Raises StoreError for an unreadable store, an expired session or a malformed value."""
    record = store.get(sid)
    if record is None:
        raise canon_sessions.StoreError("the session is unknown or expired")
    return dict(_held(record))


def _bind(store, sid, room_id, name):
    """Save (name) or remove (None) one room's binding in the session record; -> the name it held. Saved before it returns, or
    raises StoreError and changes nothing."""
    def change(record):
        held = dict(_held(record))
        had = held.pop(room_id, None)
        if name is not None:
            held[room_id] = name
        record[BINDINGS] = held
        return had
    return store.update(sid, change)


def _names(value):
    """The sorted key names of a dict (strings only, each cut to NAME_LEN), at most NAMES_MAX with a trailing "..." when more existed;
    None when `value` is not a dict. Nothing else about the dict is read."""
    if not isinstance(value, dict):
        return None
    names = sorted({k[:NAME_LEN] for k in value if isinstance(k, str)})
    return names[:NAMES_MAX] + (["..."] if len(names) > NAMES_MAX else [])


def note_client(sid, message):
    """Keep the key names of an INCOMING initialize's clientInfo, capabilities and _meta for session `sid` (never the answer's _meta,
    which carries the session credential). The oldest sessions drop past SIDS_MAX."""
    params = message.get("params") if isinstance(message, dict) else None
    if isinstance(params, dict):
        seen = {key: _names(params.get(key)) for key in ("clientInfo", "capabilities", "_meta")}
        with _lock:
            _clients.pop(sid, None)
            _clients[sid] = seen
            while len(_clients) > SIDS_MAX:
                del _clients[next(iter(_clients))]


def _client_text(sid, message):
    """The join reply's key-names line for this verified session. A session this process did not see initialize (evicted, or a restart
    in between) is 'unavailable'; that says nothing about whether the client sent any key."""
    with _lock:
        seen = _clients.get(sid)
    params = message.get("params") if isinstance(message, dict) else None
    show = lambda names: "none or not an object" if names is None else json.dumps(names)
    init = "initialize keys unavailable" if seen is None else \
        f"initialize clientInfo {show(seen['clientInfo'])}, capabilities {show(seen['capabilities'])}, _meta {show(seen['_meta'])}"
    return f"Client key names seen (names only): {init}; this join's _meta {show(_names(params.get('_meta') if isinstance(params, dict) else None))}."


def _unarmed(why):
    return {"kind": "unarmed", "why": why[:200]}


def _proof(request, thread=None):
    """The wake a guest's join can claim, derived from the join's own connection and never from the guest: this connection's owning
    process (the stdio proxy), its nearest claude.exe or codex.exe ancestor, and for Claude that process's ~/.claude/sessions record,
    whose pid and procStart must be that ancestor's. -> {"kind": "claude_remote", session, pid, proc_start}, or for a Codex ancestor
    the thread the guest named, {"kind": "codex_queue", thread} (the room checks only its shape), or {"kind": "unarmed", why}."""
    port = getattr(request, "client_port", None)
    pid = peer.owner_pid(port, request.server.server_address[1]) if isinstance(port, int) else None
    if pid is None:
        return _unarmed("no single process owns this MCP connection, so its Claude Code session cannot be found")
    found = peer.vendor_ancestor(pid, ("claude.exe", "codex.exe"))
    if isinstance(found, str):
        return _unarmed(found)
    ancestor, created, image = found
    if image == "codex.exe":                        # the nearest vendor decides: a Claude above a Codex is not this guest's session
        if thread is None:
            return _unarmed("a Codex guest arms its wake by passing its thread id to join (thread); none was given, so it stays "
                            "self-armed, or an OC sets it with guest op wake")
        return {"kind": "codex_queue", "thread": thread}
    try:
        rec = json.loads((claude_knock.SESSIONS / f"{ancestor}.json").read_text(encoding="utf-8"))
        if not (isinstance(rec, dict) and rec.get("pid") == ancestor and int(rec.get("procStart")) == created
                and isinstance(rec.get("sessionId"), str) and claude_knock.UUID_RE.fullmatch(rec["sessionId"])):
            raise ValueError
    except (OSError, ValueError, TypeError):
        return _unarmed(f"no Claude Code session record matches process {ancestor}")
    return {"kind": "claude_remote", "session": rec["sessionId"], "pid": ancestor, "proc_start": created}


def _claim(room_id, name, wake):
    """POST the guest name and the wake to the room's /guest/claim with no Origin; -> the room's `wake` answer (or None if it gave
    none). Raises GuestError with the text to answer."""
    endpoint, directory = guest.locate(room_id)
    request = urllib.request.Request(endpoint.rsplit("/", 1)[0] + "/claim", method="POST",
                                     data=json.dumps({"guest": name, "wake": wake}).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
    try:
        status, body = local_http.answer(lambda: local_http.open_local(request, timeout=TIMEOUT_S))
    except (urllib.error.URLError, OSError) as exc:
        raise guest.GuestError(f"room {room_id!r} is not reachable: {exc}")
    if status in (401, 403):
        raise guest.GuestError(REFUSED)
    if status != 200:
        try:                                        # the room's own reason (a room that predates `wake` says what it takes), bounded
            reason = json.loads(body).get("detail")
        except (ValueError, AttributeError):
            reason = None
        raise guest.GuestError(f"room {room_id!r} did not take the claim ({status})" + (f": {reason[:200]}" if isinstance(reason, str) else ""))
    try:
        answer = json.loads(body)
        echoed, wake_echo = answer.get("name"), answer.get("wake")
    except (ValueError, AttributeError):
        echoed, wake_echo = None, None
    if echoed != name:                              # a bare 200 is not a claim (Project Canon 0.4): the room must name this guest
        raise guest.GuestError(f"room {room_id!r} answered the claim without naming guest {name!r}; not joined")
    guest.read_token(name, directory)               # the claim holds only if the token file this switchboard will use is there
    return wake_echo if isinstance(wake_echo, dict) else None


def _wake_text(echo, opted):
    """What the room said it did with the wake, in the guest's words: the ROOM's answer, never this module's belief."""
    if not isinstance(echo, dict) or not isinstance(echo.get("effective"), dict):
        return "wake: the room reported none, so assume you are self-armed and poll guest_checkin on a timer."
    now = echo["effective"]
    held = {"claude_remote": f"the room knocks your Claude Code session {str(now.get('session'))[:8]}.. when mail waits",
            "codex_queue": "the room queues a line on your Codex thread when mail waits",
            "none": "the room never wakes you"}.get(now.get("kind"), "you are self-armed: poll guest_checkin on a timer")
    if echo.get("armed"):
        warning = (" No local Codex session file was found for this thread, so room wakes can't reach it while it's missing. If this "
                   "chat runs on the Codex app's Long-lived (cloud) host, start a new chat on the Local host and join again.")
        return f"wake armed: {held}.{warning if echo.get('no_rollout') else ''}"
    if opted and not echo.get("reason"):
        return f"wake set as you asked: {held}."
    return f"wake NOT {'applied' if opted else 'armed'}: {echo.get('reason')}. In force: {held}."


def _join(store, sid, args, request=None, message=None):
    unknown = sorted(set(args) - {"room", "guest", "wake", "thread"})
    missing = [k for k in ("room", "guest") if not isinstance(args.get(k), str) or not args[k]]
    wake, thread = args.get("wake", "auto"), args.get("thread")
    if wake not in ("auto", "self_armed", "none"):
        unknown.append("wake")
    if "thread" in args and not (wake == "auto" and isinstance(thread, str) and claude_knock.UUID_RE.fullmatch(thread)):
        unknown.append("thread")                    # only a lowercase UUID, and only for the auto wake that can use it
    if unknown or missing:
        return _result(f"join takes room, guest, optionally wake auto|self_armed|none and, with auto, thread (a lowercase UUID) "
                       f"(refused: {', '.join(unknown + missing)})", True)
    room_id, name = args["room"], args["guest"]
    try:
        echo = _claim(room_id, name, _proof(request, thread) if wake == "auto" else {"kind": wake})
    except guest.GuestError as exc:
        return _result(str(exc), True)
    try:
        _bind(store, sid, room_id, name)
    except canon_sessions.StoreError as exc:           # the room took the join; say so, and claim nothing durable
        return _result(f"NOT joined: the room accepted the join but this switchboard could not save it ({exc}). Nothing is spent: "
                       "call join again.", True)
    return _result(f"joined room {room_id} as guest {name}. {_wake_text(echo, wake != 'auto')} {_client_text(sid, message)} "
                   "Call the guest_ tools; say, inbox and checkin are the usual three.")


def _leave(store, sid, args):
    unknown = sorted(set(args) - {"room"})
    if unknown or not isinstance(args.get("room"), str):
        return _result("leave takes room" + (f" (refused: {', '.join(unknown)})" if unknown else ""), True)
    try:
        had = _bind(store, sid, args["room"], None)
    except canon_sessions.StoreError as exc:
        return _result(f"not left: the join could not be updated ({exc})", True)
    return _result(f"left room {args['room']}" if had else f"this session was not joined to {args['room']}", had is None)


def _guest_call(store, sid, tool, args):
    args = dict(args)
    room_id = args.pop("room", None)
    try:
        bound = _bound(store, sid)
    except canon_sessions.StoreError as exc:
        return _result(f"this session's joins cannot be read ({exc}); nothing was sent", True)
    if room_id is None:
        if len(bound) != 1:
            return _result("this session has joined no room; call join first" if not bound
                           else f"this session has joined {sorted(bound)}; name one as `room`", True)
        room_id = next(iter(bound))
    name = bound.get(room_id)
    if name is None:
        return _result(f"this session has not joined room {room_id!r}", True)
    try:
        endpoint, directory = guest.locate(room_id)
        token = guest.read_token(name, directory)
    except guest.GuestError as exc:
        return _result(f"{exc}; your join to {room_id!r} is kept; `leave` it or join again with a fresh prompt if the guest is gone", True)
    line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}})
    try:
        out = json.loads(guest.post(line, name, token, endpoint, room_id) or "{}")
    except guest.RelayError as exc:
        if exc.status in (401, 403):                # the room refused this call; the join is kept as a handle, never as access
            return _result(f"{exc}; the room did not accept this guest's credential for this call. Your join to {room_id!r} is kept; "
                           "`leave` it, or join again with a fresh prompt if the guest was revoked", True)
        return _result(str(exc), True)
    except ValueError:
        return _result(f"room {room_id!r} answered something that is not JSON", True)
    if "result" in out:
        return out["result"]
    return _result((out.get("error") or {}).get("message") or "the room gave no answer", True)


def call(message, sid, request=None, store=None):
    """The JSON-RPC answer to a tools/call of a tool this module owns, for the verified session `sid`. `request` is the HTTP
    request, which a join reads for its connection's process. `store` is the SessionStore that verified `sid`, passed in by the
    caller (never read from canon_sessions.CURRENT, which is not set when guest calls dispatch)."""
    params = message["params"]
    name, args = params["name"], params.get("arguments") or {}
    if not isinstance(args, dict):
        return {"jsonrpc": "2.0", "id": message.get("id"), "error": {"code": -32602, "message": "arguments must be an object"}}
    if name == "join":
        result = _join(store, sid, args, request, message)
    elif name == "leave":
        result = _leave(store, sid, args)
    else:
        result = _guest_call(store, sid, name[len(PREFIX):], args)
    return {"jsonrpc": "2.0", "id": message.get("id"), "result": result}
